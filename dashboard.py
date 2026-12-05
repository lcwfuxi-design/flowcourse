"""刷课控制台：首次使用引导（登录 → 选课）+ 进度看板。

数据来源：
  1. 任务点剩余量、剩余播放时长 —— 调接口逐章扫描（慢，后台每 10 分钟一次）
  2. 当前播放章节 —— 读 auto_all.log 尾部（毫秒级）
  3. 任务点总数 —— 首次选课时用浏览器读课程页头部，存进 totals.json
"""
import configparser
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, jsonify, request
from werkzeug.serving import ThreadedWSGIServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

app = Flask(__name__)

CONFIG_PATH = os.path.join(HERE, "config.ini")
TOTALS_PATH = os.path.join(HERE, "totals.json")
PY = sys.executable

STATE = {"updated": None, "courses": [], "error": None}
SETUP = {"running": False, "done": 0, "total": 0, "current": "", "error": None, "finished": False}
LOCK = threading.Lock()

INTERVAL = 600
PLAYBACK_RATE = 1.0
OVERHEAD = 1.15


# ---------------- 配置读写 ----------------

def read_config():
    cfg = configparser.ConfigParser()
    cfg.read(CONFIG_PATH, encoding="utf-8")
    return cfg


def is_configured():
    cfg = read_config()
    if not cfg.has_section("common"):
        return False
    user = (cfg["common"].get("username") or "").strip()
    has_user = bool(user) and user.lower() not in ("xxx", "your_username")
    has_cookie = os.path.exists(os.path.join(HERE, "cookies.txt"))
    if not has_user and not has_cookie:
        return False
    try:
        with open(TOTALS_PATH, encoding="utf-8") as fh:
            return bool(json.load(fh))
    except (OSError, ValueError):
        return False


def _set_common(pairs):
    """按行改 [common] 段的键，保留注释和其他段。

    不用 configparser 整体重写：那样会把 config.example.ini 里的说明注释全丢掉，
    连 [tiku] 里留的备用 Key 注释也一起没了，之后在任务台就切不回 DeepSeek 档位。
    """
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            lines = [ln if ln.endswith("\n") else ln + "\n" for ln in fh.read().splitlines(keepends=True)]
    except OSError:
        lines = []

    if not lines:
        lines = ["[common]\n"]

    out, sec, seen, header_at = [], "", set(), None
    for line in lines:
        if re.match(r"^\s*\[(.+?)\]", line):
            sec = re.match(r"^\s*\[(.+?)\]", line).group(1).strip().lower()
            if sec == "common":
                header_at = len(out)
            out.append(line)
            continue
        m = re.match(r"^(\s*)([\w_]+)(\s*)=([^\n]*?)(\n)$", line)
        if m and sec == "common" and m.group(2).lower() in pairs:
            key = m.group(2).lower()
            out.append("%s%s%s= %s\n" % (m.group(1), m.group(2), m.group(3), pairs[key]))
            seen.add(key)
            continue
        out.append(line)

    if header_at is None:
        out.append("[common]\n")
        header_at = len(out) - 1
    missing = [k for k in pairs if k not in seen]
    if missing:
        out[header_at + 1:header_at + 1] = ["%s = %s\n" % (k, pairs[k]) for k in missing]

    with open(CONFIG_PATH, "w", encoding="utf-8", newline="") as fh:
        fh.write("".join(out))


def save_credentials(username, password):
    _set_common({"username": username, "password": password, "use_cookies": "false"})


def load_totals():
    try:
        with open(TOTALS_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


# ---------------- 数据采集 ----------------

def tail_text(path, n=600):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-n:])
    except OSError:
        return ""


def playing_now():
    log = os.path.join(HERE, "auto_all.log")
    try:
        if time.time() - os.path.getmtime(log) > 600:
            return None, 0, 0
    except OSError:
        return None, 0, 0
    chapter, cur, dur = None, 0, 0
    for ln in reversed(tail_text(log).splitlines()):
        m = re.search(r"\[(.+?)\]\s*进度\s*(\d+)s\s*/\s*(\d+)s", ln)
        if m:
            chapter, cur, dur = m.group(1).strip(), int(m.group(2)), int(m.group(3))
            break
    return chapter, cur, dur


def scan_course(cx, course_id, name, total):
    course = next((x for x in cx.get_course_list() if x.get("courseId") == course_id), None)
    if not course:
        return {"id": course_id, "name": name, "error": "未加入该课程"}

    points = cx.get_course_point(course["courseId"], course["clazzId"], course["cpi"])["points"]
    vids, works, secs = 0, 0, 0
    for p in points:
        jobs, _ = cx.get_job_list(course, p)
        for j in jobs:
            t = j.get("type")
            if t == "video":
                vids += 1
                dur = int(j.get("attDuration") or 0) or 600
                pt = int(j.get("playTime") or 0) // 1000
                secs += max(0, dur - pt) if pt < dur - 3 else dur
            elif t == "workid":
                works += 1
        time.sleep(0.25)

    pending = vids + works
    done = max(0, (total or 0) - pending)
    return {"id": course_id, "name": name, "total": total, "done": done, "pending": pending,
            "pending_video": vids, "pending_work": works, "remain_seconds": secs,
            "pct": round(done * 100.0 / total, 1) if total else None}


def refresh_loop():
    from api.base import Account, Chaoxing
    from api.logger import logger
    logger.remove()
    logger.add(os.path.join(HERE, "dashboard.log"), level="ERROR")

    while True:
        try:
            if is_configured():
                common = dict(read_config()["common"])
                totals = load_totals()
                cx = Chaoxing(Account(common["username"], common["password"]))
                if cx.login(login_with_cookies=True).get("status"):
                    rows = [scan_course(cx, cid, m.get("name", cid), m.get("total"))
                            for cid, m in totals.items()]
                    with LOCK:
                        STATE.update({"updated": datetime.now().strftime("%H:%M:%S"),
                                      "courses": rows, "error": None})
                else:
                    with LOCK:
                        STATE["error"] = "登录失效，请点右上角重新登录"
        except Exception as exc:
            with LOCK:
                STATE["error"] = str(exc)[:160]
        time.sleep(INTERVAL)


def capture_totals(courses):
    """用浏览器读每门课的「已完成任务点 a/b」，把 b 作为总数。"""
    for idx, c in enumerate(courses):
        with LOCK:
            SETUP.update({"done": idx, "total": len(courses), "current": c["name"]})
        total = 0
        try:
            proc = subprocess.run(
                [PY, "-u", os.path.join(HERE, "browser_runner.py"),
                 "--course", c["name"], "--dry"],
                cwd=HERE, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            m = re.search(r"已完成任务点[:：]\s*(\d+)\s*/\s*(\d+)", proc.stdout or "")
            total = int(m.group(2)) if m else 0
        except Exception:
            total = 0

        if total:
            data = load_totals()
            data[c["id"]] = {"name": c["name"], "total": total,
                             "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
            tmp = TOTALS_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, TOTALS_PATH)

    cfg = read_config()
    if cfg.has_section("common"):
        cfg["common"]["course_list"] = ",".join(c["id"] for c in courses)
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            cfg.write(fh)

    with LOCK:
        SETUP.update({"running": False, "finished": True, "current": ""})


# ---------------- 路由 ----------------

@app.route("/api/login", methods=["POST"])
def api_login():
    body = request.get_json(silent=True) or {}
    user = (body.get("username") or "").strip()
    pwd = (body.get("password") or "").strip()
    if not user or not pwd:
        return jsonify({"ok": False, "msg": "账号和密码都要填"})

    from api.base import Account, Chaoxing
    from api.logger import logger
    logger.remove()
    logger.add(os.path.join(HERE, "dashboard.log"), level="ERROR")

    try:
        cx = Chaoxing(Account(user, pwd))
        res = cx.login(login_with_cookies=False)
        if not res.get("status"):
            return jsonify({"ok": False, "msg": res.get("msg", "登录失败"),
                            "captcha": bool(res.get("captcha"))})
        courses = [{"id": c["courseId"], "name": c["title"]} for c in cx.get_course_list()]
        save_credentials(user, pwd)
        return jsonify({"ok": True, "courses": courses})
    except Exception as exc:
        return jsonify({"ok": False, "msg": str(exc)[:160]})



@app.route("/api/login_cookie", methods=["POST"])
def api_login_cookie():
    """验证码过不去时的兜底：直接用浏览器里导出的 Cookie 登录。"""
    body = request.get_json(silent=True) or {}
    cookie = (body.get("cookie") or "").strip()
    if not cookie:
        return jsonify({"ok": False, "msg": "Cookie 不能为空"})
    if "=" not in cookie:
        return jsonify({"ok": False, "msg": "格式不对，应该是 k=v; k=v 这样"})

    from api.base import Account, Chaoxing
    from api.logger import logger
    logger.remove()
    logger.add(os.path.join(HERE, "dashboard.log"), level="ERROR")

    try:
        with open(os.path.join(HERE, "cookies.txt"), "w", encoding="utf-8") as fh:
            fh.write(cookie)
        cx = Chaoxing(Account("", ""))
        res = cx.login(login_with_cookies=True)
        if not res.get("status"):
            return jsonify({"ok": False, "msg": "Cookie 无效或已过期，请在浏览器里重新登录后再导出"})
        courses = [{"id": c["courseId"], "name": c["title"]} for c in cx.get_course_list()]
        _set_common({"use_cookies": "true"})
        return jsonify({"ok": True, "courses": courses})
    except Exception as exc:
        return jsonify({"ok": False, "msg": str(exc)[:160]})


@app.route("/api/setup", methods=["POST"])
def api_setup():
    body = request.get_json(silent=True) or {}
    courses = body.get("courses") or []
    if not courses:
        return jsonify({"ok": False, "msg": "至少选一门课"})
    with LOCK:
        if SETUP["running"]:
            return jsonify({"ok": False, "msg": "正在读取中，请稍候"})
        SETUP.update({"running": True, "done": 0, "total": len(courses),
                      "current": "", "error": None, "finished": False})
    threading.Thread(target=capture_totals, args=(courses,), daemon=True).start()
    return jsonify({"ok": True})


# ---------------- 答题通道（CodeBuddy CLI） ----------------

def _cli_from_config():
    cfg = read_config()
    if cfg.has_section("tiku"):
        val = (cfg["tiku"].get("workbuddy_cli") or "").strip()
        if val and os.path.exists(val):
            return val
    return ""


def _find_cli():
    """按「配置里写的 → PATH → 常见安装目录」的顺序找 codebuddy。"""
    from shutil import which
    hit = _cli_from_config()
    if hit:
        return hit
    for name in ("codebuddy", "codebuddy.cmd", "codebuddy.exe"):
        found = which(name)
        if found:
            return found
    roots = [
        os.path.expanduser(os.path.join("~", "AppData", "Local", "Programs")),
        os.path.expanduser(os.path.join("~", "AppData", "Roaming", "npm")),
        r"C:\Program Files",
        r"C:\Program Files (x86)",
    ]
    for root in roots:
        if not os.path.isdir(root):
            continue
        depth_base = root.count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root):
            if dirpath.count(os.sep) - depth_base > 4:
                dirnames[:] = []
                continue
            for fn in filenames:
                if fn.lower() in ("codebuddy", "codebuddy.cmd", "codebuddy.exe"):
                    return os.path.join(dirpath, fn)
    return ""


def _looks_logged_in():
    """只能给个大概判断，且**空目录不算**。

    之前只要 ~/.codebuddy 这个目录存在就报"有登录凭据"，误报很严重
    （装完 CLI 还没登录也会建这个目录）。现在要求里面有 .json 之类的凭证文件，
    否则返回 None 表示"看不出来"，不假装知道。
    """
    home = os.path.expanduser("~")
    bases = [os.path.join(home, ".codebuddy"),
             os.path.join(home, "AppData", "Roaming", "codebuddy"),
             os.path.join(home, "AppData", "Local", "codebuddy")]
    for base in bases:
        if not os.path.isdir(base):
            continue
        try:
            for fn in os.listdir(base):
                if fn.lower().endswith((".json", ".yaml", ".yml", ".db", ".sqlite")):
                    return True
        except OSError:
            continue
    return None


@app.route("/api/answer/status")
def api_answer_status():
    from api import workbuddy_review

    cfg = read_config()
    provider = (cfg["tiku"].get("provider", "") if cfg.has_section("tiku") else "").strip()
    cli = _find_cli()
    lack, current = workbuddy_review.readiness(cli or None)
    requested = any(part.strip().lower() == "workbuddy" for part in provider.split(","))
    return jsonify({
        "found": bool(cli),
        "path": cli or "",
        "enabled": requested and current["free"],
        "provider": provider,
        "logged_in": _looks_logged_in(),
        "ready": current["free"],
        "missing": lack,
        "message": "" if current["free"] else current["reason"],
        "model": current["model"],
        "free": current,
    })


@app.route("/api/answer/save", methods=["POST"])
def api_answer_save():
    from api import workbuddy_review

    body = request.get_json(silent=True)
    if not isinstance(body, dict) or type(body.get("enable")) is not bool:
        return jsonify({"ok": False, "msg": "启用设置格式错误"}), 400
    path = body.get("path", "")
    if not isinstance(path, str):
        return jsonify({"ok": False, "msg": "CLI 路径格式错误"}), 400
    path = path.strip().strip('"')
    enable = body["enable"]
    if enable:
        path = path or _find_cli()
        if not path or not os.path.isfile(path):
            return jsonify({"ok": False, "msg": "找不到有效的 CodeBuddy CLI 文件"})

    lack, current = workbuddy_review.readiness(path or None)
    ready = current["free"]

    cfg = read_config()
    if not cfg.has_section("tiku"):
        cfg.add_section("tiku")
    if enable:
        cfg["tiku"]["workbuddy_cli"] = path
        if ready:
            cfg["tiku"]["provider"] = "TikuLocal,WorkBuddy"
    else:
        cfg["tiku"]["provider"] = "TikuLocal"

    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        cfg.write(fh)

    return jsonify({
        "ok": True,
        "enabled": enable and ready,
        "saved": True,
        "ready": ready,
        "missing": lack,
        "path": path,
        "msg": "路径已保存，通道暂不可用：" + current["reason"] if enable and not ready else "",
    })


@app.route("/api/answer/login", methods=["POST"])
def api_answer_login():
    """弹一个命令行窗口，让用户自己完成 CLI 登录（登录要开浏览器，替不了）。"""
    body = request.get_json(silent=True) or {}
    cli = (body.get("path") or "").strip().strip('"')
    if cli and not os.path.exists(cli):
        return jsonify({"ok": False, "msg": "这个路径不存在：%s" % cli})
    if not cli:
        cli = _find_cli()
    if not cli:
        return jsonify({"ok": False, "msg": "先检测或填写 CLI 路径"})
    try:
        if os.name == "nt":
            subprocess.Popen(
                'start "CodeBuddy 登录" ' + os.environ.get("COMSPEC", "cmd.exe") + ' /k ""' + cli + '" login"',
                shell=True)
        else:
            subprocess.Popen([cli, "login"])
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "msg": str(exc)[:120]})


@app.route("/api/setup/status")
def api_setup_status():
    with LOCK:
        return jsonify(dict(SETUP))



# ---------------- 任务启停 ----------------

PROCS = {"video": None, "quiz": None}
PROC_LOCK = threading.Lock()


def proc_alive(name):
    proc = PROCS.get(name)
    return bool(proc and proc.poll() is None)


def start_task(name):
    """启动刷视频（auto_all）或做测验（main）。两者互不干扰：一个开浏览器，一个只走 HTTP。"""
    if proc_alive(name):
        return True
    script = "auto_all.py" if name == "video" else "main.py"
    cmd = [PY, "-u", os.path.join(HERE, script)]
    if name == "quiz":
        cmd += ["-c", "config.ini"]
    log = open(os.path.join(HERE, "run_%s.log" % name), "a", encoding="utf-8", errors="replace")
    with PROC_LOCK:
        PROCS[name] = subprocess.Popen(cmd, cwd=HERE, stdout=log, stderr=subprocess.STDOUT)
    return True


def stop_task(name):
    proc = PROCS.get(name)
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    PROCS[name] = None
    return True


def quiz_available():
    try:
        from api import workbuddy_review
        providers = str(read_config()["tiku"].get("provider", "")).lower() if read_config().has_section("tiku") else ""
        if "workbuddy" not in providers:
            return True, "已配置其它题库，无需本机 CLI"
        return workbuddy_review.available()
    except Exception as exc:
        return False, str(exc)[:120]


@app.route("/api/run", methods=["POST"])
def api_run():
    body = request.get_json(silent=True) or {}
    name = body.get("kind")
    on = bool(body.get("on"))
    if name not in ("video", "quiz"):
        return jsonify({"ok": False, "msg": "未知任务"})
    if on and name == "quiz":
        ok, reason = quiz_available()
        if not ok:
            return jsonify({"ok": False, "msg": reason})
    start_task(name) if on else stop_task(name)
    return jsonify({"ok": True})



@app.route("/api/health")
def api_health():
    """给自动化用的健康检查：确认服务起来了、有没有配好、任务在不在跑。"""
    version = "unknown"
    try:
        with open(os.path.join(HERE, "VERSION"), encoding="utf-8") as fh:
            version = fh.read().splitlines()[0].strip()
    except OSError:
        pass
    with LOCK:
        return jsonify({
            "ok": True,
            "version": version,
            "runtime": {"pid": os.getpid()},
            "configured": is_configured(),
            "courses_ready": bool(STATE.get("courses")) and not [
                c for c in (STATE.get("courses") or []) if c.get("error")],
            "scanned_at": STATE.get("updated"),
            "course_count": len(STATE.get("courses") or []),
            "run": {"video": proc_alive("video"), "quiz": proc_alive("quiz")},
        })


@app.route("/api/summary")
def api_summary():
    chapter, cur, dur = playing_now()
    with LOCK:
        snapshot = json.loads(json.dumps(STATE))

    courses = snapshot["courses"]
    # 只有每门课都扫成功（有 error 的不算）才认为数据可用。
    # 否则一门课扫描失败时会得到 pending=0，看起来像"全部完成"，会误判。
    failed = [c.get("name", c.get("id", "?")) for c in courses
              if c.get("error") or c.get("pending") is None]
    ready = bool(courses) and not failed

    total_sec = sum(c.get("remain_seconds", 0) for c in courses) if ready else 0
    total_pending = sum(c.get("pending", 0) for c in courses) if ready else None
    eta = None
    if total_sec and ready:
        minutes = total_sec * OVERHEAD / PLAYBACK_RATE / 60.0
        eta = (datetime.now() + timedelta(minutes=minutes)).strftime("%m-%d %H:%M")

    ok, reason = quiz_available()
    snapshot.update({"playing": {"chapter": chapter, "cur": cur, "dur": dur},
                     "sum_seconds": total_sec,
                     "sum_pending": total_pending,
                     "courses_failed": failed,
                     "eta": eta, "now": datetime.now().strftime("%H:%M:%S"),
                     "courses_ready": ready,
                     "run": {"video": proc_alive("video"), "quiz": proc_alive("quiz")},
                     "quiz_ok": ok, "quiz_reason": reason})
    return jsonify(snapshot)


@app.route("/api/reset", methods=["POST"])
def api_reset():
    try:
        if os.path.exists(TOTALS_PATH):
            os.replace(TOTALS_PATH, TOTALS_PATH + ".bak")
    except OSError:
        pass
    with LOCK:
        STATE.update({"courses": [], "updated": None})
    return jsonify({"ok": True})


STYLE = r"""
<style>
:root{--ink:#1f2430;--muted:#6f7280;--line:#e6e2d9;--bg:#f7f5f0;--card:#fffdf9;--navy:#1e3a5f;--gold:#b08d3f}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Songti SC","SimSun","Noto Serif CJK SC",serif;padding:34px 22px 60px}
.wrap{max-width:1080px;margin:0 auto}
header{display:flex;align-items:baseline;justify-content:space-between;border-bottom:2px solid var(--navy);padding-bottom:14px;margin-bottom:26px}
h1{font-size:22px;margin:0;letter-spacing:2px;color:var(--navy);font-weight:600}
.sub{color:var(--muted);font-size:12.5px;letter-spacing:.5px}
.overview{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:26px}
.ov{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--gold);padding:16px 18px}
.ov .k{font-size:12px;color:var(--muted);letter-spacing:1px}
.ov .v{font-size:26px;margin-top:6px;color:var(--navy);font-weight:600;font-family:-apple-system,"Segoe UI",sans-serif}
.ov .u{font-size:13px;color:var(--muted);margin-left:4px;font-weight:400}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:18px}
.card{background:var(--card);border:1px solid var(--line);padding:20px 22px}
.card h2{font-size:16px;margin:0 0 16px;color:var(--navy);letter-spacing:1px;font-weight:600}
.ring{width:96px;height:96px;border-radius:50%;display:grid;place-items:center;background:conic-gradient(var(--navy) calc(var(--p)*1%),#ece8de 0);float:right;margin:-6px 0 0 12px}
.ring i{width:74px;height:74px;border-radius:50%;background:var(--card);display:grid;place-items:center;font-style:normal;font-size:17px;color:var(--navy);font-family:-apple-system,sans-serif;font-weight:600}
.row{display:flex;justify-content:space-between;font-size:13.5px;padding:6px 0;color:var(--muted)}
.row b{color:var(--ink);font-weight:600;font-family:-apple-system,sans-serif}
.chap{font-size:13px;color:var(--ink);line-height:1.6;min-height:42px;margin:10px 0 6px}
.bar{height:5px;background:#ece8de;overflow:hidden;margin:6px 0}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--navy),var(--gold));transition:width .4s}
.tag{display:inline-block;font-size:11px;padding:2px 9px;border:1px solid var(--gold);color:var(--gold);margin-left:8px;letter-spacing:1px}
footer{margin-top:30px;font-size:12px;color:var(--muted);display:flex;justify-content:space-between;border-top:1px solid var(--line);padding-top:12px}
button{font-family:inherit;font-size:13px;letter-spacing:1px;background:none;border:1px solid var(--line);color:var(--muted);padding:7px 16px;cursor:pointer}
button:hover{border-color:var(--navy);color:var(--navy)}
button.primary{background:var(--navy);color:#fff;border-color:var(--navy)}
button.primary:hover{opacity:.9;color:#fff}
input{font-family:inherit;font-size:14px;padding:9px 12px;border:1px solid var(--line);background:#fff;width:100%;color:var(--ink)}
label.f{display:block;font-size:12.5px;color:var(--muted);letter-spacing:1px;margin:14px 0 6px}
.pick{display:flex;align-items:center;gap:10px;padding:11px 14px;border:1px solid var(--line);background:#fff;margin-bottom:8px;cursor:pointer}
.pick:hover{border-color:var(--gold)}
.pick input{width:16px;height:16px;accent-color:var(--navy)}
.hint{font-size:12px;color:var(--muted);line-height:1.7;margin-top:10px}
.err{color:#a33;font-size:12.5px;margin-top:10px}
.center{max-width:560px;margin:50px auto}
.tabs{display:flex;gap:0;margin:0 0 18px;border-bottom:1px solid var(--line)}
.tab{background:none;border:none;border-bottom:2px solid transparent;padding:8px 16px;
  color:var(--muted);cursor:pointer;font-size:13px;letter-spacing:1px;margin-bottom:-1px}
.tab.on{color:var(--navy);border-bottom-color:var(--navy)}
textarea{font-family:ui-monospace,Consolas,monospace;font-size:12.5px;padding:10px 12px;
  border:1px solid var(--line);background:#fff;width:100%;color:var(--ink);resize:vertical}
.ctl{display:flex;align-items:center;gap:12px;margin:-10px 0 22px;flex-wrap:wrap}
.ctl button{display:flex;align-items:center;gap:8px}
.ctl button.on{background:var(--navy);color:#fff;border-color:var(--navy)}
.dot{width:7px;height:7px;border-radius:50%;background:#c9c4b8}
button.on .dot{background:#8fd6a5}
.note{font-size:12px;color:var(--muted)}
</style>"""

DASHBOARD = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>FlowCourse</title>__STYLE__</head><body><div class="wrap">
<header><h1>FlowCourse</h1><div class="sub">每 15 秒刷新 · <span id="now">--:--:--</span>
<button style="margin-left:12px;padding:3px 10px;font-size:12px" onclick="reset()">重新选课</button></div></header>
<div class="ctl">
  <button id="bv" onclick="toggle('video')"><span class="dot"></span><span id="bvt">刷视频</span></button>
  <button id="bq" onclick="toggle('quiz')"><span class="dot"></span><span id="bqt">做测验</span></button>
  <span class="note" id="qhint"></span>
</div>
<div class="overview">
  <div class="ov"><div class="k">待办任务点</div><div class="v"><span id="pending">—</span><span class="u" id="pendingu"></span></div></div>
  <div class="ov"><div class="k">剩余播放时长</div><div class="v"><span id="hours">—</span><span class="u" id="hoursu"></span></div></div>
  <div class="ov"><div class="k">预计完成</div><div class="v" id="eta">—</div></div>
</div>
<div class="grid" id="cards"></div>
<footer><span>数据更新 <span id="upd">—</span> · 接口扫描 · <span id="err"></span></span>
<button onclick="tick()">刷新</button></footer>
</div>
<script>
const fmt = s => { const m=Math.round(s/60);
  return m>=60 ? (Math.floor(m/60)+' 小时 '+(m%60)+' 分') : (m+' 分钟'); };
const isCount = value => Number.isInteger(value) && value >= 0;
const isSeconds = value => Number.isFinite(value) && value >= 0;
const countText = value => isCount(value) ? value : '—';
const escapeText = value => String(value ?? '').replace(/[&<>]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;'})[ch]);

function paintProgress(d){
  const courses = Array.isArray(d.courses) ? d.courses : [];
  const failed = Array.isArray(d.courses_failed) ? d.courses_failed : [];
  const scanFailed = Boolean(d.error) || failed.length > 0 || courses.some(c => c?.error);
  const ready = !scanFailed && d.courses_ready === true && courses.length > 0 &&
    courses.every(c => isCount(c?.pending)) && isCount(d.sum_pending);
  const secondsKnown = ready && isSeconds(d.sum_seconds);
  document.getElementById('now').textContent = d.now || '--:--:--';
  document.getElementById('upd').textContent = d.updated || (scanFailed ? '—' : '扫描中…');
  document.getElementById('err').textContent = d.error ? ('⚠ '+d.error)
    : (failed.length ? '⚠ 扫描失败：'+failed.join('、') : '');
  document.getElementById('pending').textContent = ready ? d.sum_pending : '—';
  document.getElementById('pendingu').textContent = ready ? '项' : '';
  const h = secondsKnown ? d.sum_seconds/3600 : 0;
  document.getElementById('hours').textContent = secondsKnown
    ? (h>=1 ? h.toFixed(1) : (d.sum_seconds/60).toFixed(0)) : '—';
  document.getElementById('hoursu').textContent = secondsKnown ? (h>=1 ? '小时' : '分钟') : '';
  const eta = document.getElementById('eta');
  if(scanFailed) eta.textContent = '扫描失败';
  else if(!ready) eta.textContent = d.courses_ready === true ? '进度待核实' : '正在扫描';
  else eta.textContent = d.sum_pending === 0 ? '已完成' : (d.eta || '计算中');

  document.getElementById('cards').innerHTML = courses.filter(Boolean).map(c=>{
    const name = escapeText(c.name || c.id || '课程');
    if(c.error || d.error || !isCount(c.pending)){
      const msg = c.error ? '扫描失败：'+escapeText(c.error) : '进度待核实';
      return `<div class="card"><h2>${name}</h2><div class="chap">${msg}</div></div>`;
    }
    const p = Number.isFinite(c.pct) ? Math.min(100, Math.max(0, c.pct)) : null;
    const isDone = c.pending === 0;
    const pl = d.playing && d.playing.chapter && isSeconds(d.playing.cur) && isSeconds(d.playing.dur) && d.playing.dur > 0
      ? d.playing : null;
    const chap = isDone ? '<span class="tag">已完成</span>' : (pl ? '正在播：'+escapeText(pl.chapter) : '排队中');
    const percent = pl ? Math.min(100, Math.round(pl.cur*100/pl.dur)) : 0;
    const bar = (!isDone && pl) ? `<div class="bar"><i style="width:${percent}%"></i></div>
      <div class="row"><span>本视频</span><b>${percent}%</b></div>` : '';
    return `<div class="card"><div class="ring" style="--p:${p ?? 0}"><i>${p==null?'—':p+'%'}</i></div>
      <h2>${name}</h2><div class="chap">${chap}</div>${bar}
      <div class="row"><span>任务点</span><b>${countText(c.done)} / ${countText(c.total)}</b></div>
      <div class="row"><span>待办</span><b>${c.pending}</b></div>
      <div class="row"><span>其中视频 / 测验</span><b>${countText(c.pending_video)} / ${countText(c.pending_work)}</b></div>
      <div class="row"><span>剩余时长</span><b>${isSeconds(c.remain_seconds) ? fmt(c.remain_seconds) : '—'}</b></div></div>`;
  }).join('');
}

let latestTick = 0;
async function tick(){
  const current = ++latestTick;
  let d;
  try{
    const response = await fetch('/api/summary');
    if(!response.ok) throw new Error('summary request failed');
    d = await response.json();
    if(!d || typeof d !== 'object' || Array.isArray(d)) throw new Error('invalid summary');
  }catch(e){
    if(current === latestTick) paintProgress({error:'读取课程进度失败，请刷新重试'});
    return;
  }
  if(current !== latestTick) return;
  paintProgress(d);
  paintRun(d);
}
async function reset(){ if(!confirm('清空已选课程，重新登录选课？')) return;
  await fetch('/api/reset',{method:'POST'}); location.reload(); }
function paintRun(d){
  const bv=document.getElementById('bv'), bq=document.getElementById('bq');
  bv.classList.toggle('on', d.run.video);
  document.getElementById('bvt').textContent = d.run.video ? '刷视频：运行中' : '刷视频：已停止';
  const qok = d.quiz_ok;
  bq.classList.toggle('on', d.run.quiz);
  bq.disabled = !qok && !d.run.quiz;
  bq.title = qok ? '' : d.quiz_reason;
  document.getElementById('bqt').textContent = d.run.quiz ? '做测验：运行中'
    : (qok ? '做测验：已停止' : '做测验：不可用');
  document.getElementById('qhint').textContent = qok ? '' : d.quiz_reason;
}
async function toggle(kind){
  const d = await (await fetch('/api/summary')).json();
  const running = d.run[kind];
  const r = await (await fetch('/api/run',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({kind, on:!running})})).json();
  if(!r.ok){ alert(r.msg||'操作失败'); return; }
  setTimeout(tick, 600);
}
tick(); setInterval(tick, 15000);
</script></body></html>"""

SETUP_PAGE = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>FlowCourse · 初始化</title>__STYLE__</head><body>
<div class="wrap">
<header><h1>FlowCourse</h1><div class="sub">Flow for course · 登录学习通并选择课程</div></header>
<div class="center">
<div class="card" id="step1">
  <h2>第一步 · 登录</h2>
  <div class="tabs">
    <button id="tabPwd" class="tab on" onclick="tab('pwd')">账号密码</button>
    <button id="tabCk" class="tab" onclick="tab('ck')">Cookie 登录</button>
  </div>

  <div id="panePwd">
    <label class="f">手机号 / 账号</label>
    <input id="u" autocomplete="username" placeholder="学习通登录手机号">
    <label class="f">密码</label>
    <input id="p" type="password" autocomplete="current-password" placeholder="登录密码">
    <div style="margin-top:18px"><button class="primary" onclick="login()">登录并读取课程</button></div>
    <div class="hint">凭据只写在本机 config.ini，不上传任何服务器。</div>
    <div class="err" id="e1"></div>
  </div>

  <div id="paneCk" style="display:none">
    <div class="hint" style="margin-top:0">
      如果账号登录弹出验证码，用这个方式绕过：<br>
      1. 在浏览器里打开 <b>mooc1.chaoxing.com</b> 并登录<br>
      2. 按 F12 → Network → 点任意一条 chaoxing 请求<br>
      3. 在 Request Headers 里找到 <b>Cookie</b>，整段复制<br>
      4. 粘贴到下面
    </div>
    <label class="f">Cookie</label>
    <textarea id="ck" rows="5" placeholder="粘贴形如 _uid=123; fid=456; uf=... 的整段内容"></textarea>
    <div style="margin-top:16px"><button class="primary" onclick="loginCookie()">用 Cookie 登录</button></div>
    <div class="err" id="e3"></div>
  </div>
</div>

<div class="card" id="step2" style="display:none;margin-top:18px">
  <h2>第二步 · 选课</h2>
  <div id="list"></div>
  <div style="margin-top:16px"><button class="primary" onclick="start()">开始读取任务点</button></div>
  <div class="hint">读取时需要逐个打开课程页，每门约 20–60 秒。</div>
  <div class="err" id="e2"></div>
</div>

<div class="card" id="step3" style="display:none;margin-top:18px">
  <h2>正在读取任务点</h2>
  <div class="chap" id="prog">准备中…</div>
  <div class="bar"><i id="pbar" style="width:0%"></i></div>
</div>
<div class="card" id="stepAns" style="margin-top:18px">
  <h2>答题通道（可选）</h2>
  <div class="hint" style="margin-top:0">
    装了 CodeBuddy CLI 才能自动做章节测验。<b>没有也能只刷视频</b>，不影响主流程。
  </div>
  <div class="hint" style="color:#8a8676">
    限免检查已内置在本项目里（读 CodeBuddy 的本地产品目录），<b>不需要额外组件</b>。
    每次请求前都会确认所选型号当下是否免费；确认不了就不发请求，不会扣积分。
  </div>
  <div id="ansState" class="hint" style="color:#1e3a5f">检测中…</div>
  <label class="f">CLI 路径</label>
  <input id="ansPath" placeholder="留空则自动检测，例如 D:\...\node_modules\...\bin\codebuddy">
  <div style="margin-top:14px;display:flex;gap:10px;flex-wrap:wrap">
    <button onclick="ansDetect()">重新检测</button>
    <button onclick="ansLogin()">打开登录窗口</button>
    <button class="primary" onclick="ansSave(true)">保存并启用</button>
    <button onclick="ansSave(false)">跳过，只刷视频</button>
  </div>
  <div class="err" id="ansMsg"></div>
</div>
</div></div>
<script>
let courses = [];
async function ansStatus(){
  try{
    const s = await (await fetch('/api/answer/status')).json();
    if(s.path) document.getElementById('ansPath').value = s.path;
    let t;
    if(!s.found){
      t = '未检测到 CodeBuddy CLI';
    } else if((s.missing || []).length){
      t = '已检测到 CLI，但答题缺组件：' + s.missing.join('、');
    } else if(!(s.free && s.free.free)){
      t = 'CLI 已就绪，但 ' + ((s.free && s.free.reason) || '限免状态无法确认') + ' —— 不会发请求';
    } else if(s.enabled){
      t = '答题通道可用 · ' + (s.model || '') + ' 限免中 · 已启用';
    } else {
      t = 'CLI 就绪，' + (s.model || '') + ' 限免中，尚未启用';
    }
    if(s.found && s.logged_in === true) t += ' · 有登录凭据';
    if(s.found && s.logged_in === null) t += ' · 登录状态未知';
    const el = document.getElementById('ansState');
    el.textContent = t;
    if(s.ready && s.enabled) el.style.color = '#1f7a4d';        // 绿：可用且已启用
    else if(s.ready) el.style.color = '#1e3a5f';                 // 墨蓝：就绪，未启用
    else el.style.color = '#8a3324';                             // 红：确实有问题
    return s;
  }catch(e){ return null; }
}
async function ansDetect(){
  document.getElementById('ansMsg').textContent = '检测中…';
  const status = await ansStatus();
  document.getElementById('ansMsg').textContent = !status ? '检测失败，请重试'
    : (status.found ? '' : '没找到，请手动填路径');
}
async function ansLogin(){
  const path = document.getElementById('ansPath').value.trim();
  const r = await (await fetch('/api/answer/login',{method:'POST',
    headers:{'Content-Type':'application/json'}, body:JSON.stringify({path:path})})).json();
  document.getElementById('ansMsg').textContent = r.ok
    ? '已弹出命令行窗口，在里面完成登录，然后关掉它，回到这里点「保存并启用」'
    : (r.msg || '打开失败');
}
async function ansSave(enable){
  const path = document.getElementById('ansPath').value.trim();
  const r = await (await fetch('/api/answer/save',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({path:path, enable:enable})})).json();
  const box = document.getElementById('ansMsg');
  if(!r.ok){ box.textContent = r.msg || '保存失败'; }
  else if(enable && r.ready === false){
    box.textContent = r.msg || ('配置已保存，但答题还不可用，缺：' + (r.missing||[]).join('、'));
  }
  else if(enable){ box.textContent = '已启用，可以去做测验了'; }
  else { box.textContent = '已设为只刷视频'; }
  if(r.ok) ansStatus();
}
ansStatus();
function tab(which){
  const pwd = which==='pwd';
  document.getElementById('panePwd').style.display = pwd?'block':'none';
  document.getElementById('paneCk').style.display = pwd?'none':'block';
  document.getElementById('tabPwd').classList.toggle('on', pwd);
  document.getElementById('tabCk').classList.toggle('on', !pwd);
}
async function loginCookie(){
  const ck = document.getElementById('ck').value.trim();
  const e = document.getElementById('e3'); e.textContent='';
  if(!ck){ e.textContent='请先粘贴 Cookie'; return; }
  e.textContent='验证中…';
  const r = await (await fetch('/api/login_cookie',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({cookie:ck})})).json();
  if(!r.ok){ e.textContent = r.msg || 'Cookie 无效'; return; }
  e.textContent='';
  showCourses(r.courses || []);
}
function showCourses(list){
  courses = list;
  document.getElementById('list').innerHTML = courses.length ? courses.map((c,i)=>
    `<label class="pick"><input type="checkbox" data-i="${i}" checked><span>${c.name}</span></label>`).join('')
    : '<div class="hint">这个账号下没有课程</div>';
  document.getElementById('step2').style.display='block';
  document.getElementById('step1').style.opacity=.55;
}
async function login(){
  const u=document.getElementById('u').value.trim(), p=document.getElementById('p').value.trim();
  const e=document.getElementById('e1'); e.textContent='';
  if(!u||!p){ e.textContent='账号和密码都要填'; return; }
  e.textContent='登录中…';
  const r = await (await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:u,password:p})})).json();
  if(!r.ok){
    e.textContent = r.msg || '登录失败';
    if(r.captcha){ tab('ck'); document.getElementById('e3').textContent = '这个账号触发了验证码，请改用 Cookie 登录（见上方说明）'; }
    return;
  }
  e.textContent='';
  showCourses(r.courses || []);
}
async function start(){
  const picked=[...document.querySelectorAll('#list input:checked')].map(x=>courses[+x.dataset.i]);
  const e=document.getElementById('e2'); e.textContent='';
  if(!picked.length){ e.textContent='至少选一门课'; return; }
  const r = await (await fetch('/api/setup',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({courses:picked})})).json();
  if(!r.ok){ e.textContent=r.msg; return; }
  document.getElementById('step2').style.display='none';
  document.getElementById('step3').style.display='block';
  poll();
}
async function poll(){
  const s = await (await fetch('/api/setup/status')).json();
  const pct = s.total ? Math.round(s.done*100/s.total) : 0;
  document.getElementById('prog').textContent = s.finished ? '完成，正在载入看板…'
    : `正在读取：${s.current || '准备中'}（${s.done}/${s.total}）`;
  document.getElementById('pbar').style.width = (s.finished?100:pct)+'%';
  if(s.finished){ setTimeout(()=>location.href='/', 900); return; }
  setTimeout(poll, 1200);
}
</script></body></html>"""


@app.route("/favicon.ico")
def favicon():
    # 没有图标就用空响应，省得每个页面在控制台刷一条 404
    return "", 204


@app.route("/setup")
def setup_page():
    return SETUP_PAGE.replace("__STYLE__", STYLE)


@app.route("/")
def index():
    page = DASHBOARD if is_configured() else SETUP_PAGE
    return page.replace("__STYLE__", STYLE)



def _open_browser_when_ready(port, timeout=40):
    """只在本次控制台的健康接口就绪后打开浏览器。"""
    from http.client import HTTPConnection, HTTPException
    import webbrowser

    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        connection = HTTPConnection("127.0.0.1", port, timeout=0.6)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            if response.status == 200:
                state = json.loads(response.read())
                if state.get("ok") is True and state.get("runtime", {}).get("pid") == os.getpid():
                    break
        except (OSError, HTTPException, ValueError, AttributeError):
            pass
        finally:
            connection.close()
        time.sleep(0.4)
    else:
        print(f"自动打开浏览器超时，可手动访问 {url}")
        return False

    try:
        if webbrowser.open(url):
            return True
    except (OSError, webbrowser.Error):
        pass
    print(f"无法自动打开浏览器，可手动访问 {url}")
    return False


PID_FILE = os.path.join(HERE, "runtime.pid")


def _write_pid():
    """写下真实工作进程的 PID。

    Windows 上 .venv\\Scripts\\python.exe 是启动器桩，会再拉起一个真正的解释器；
    启动脚本记到的 $! 往往是桩的 PID，kill 它服务还活着。
    由服务自己写 PID，停的时候就不会杀错。
    """
    try:
        with open(PID_FILE, "w", encoding="ascii") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass


class DashboardServer(ThreadedWSGIServer):
    def server_bind(self):
        if os.name == "nt":
            # Windows address reuse can let a second listener bind an occupied port.
            self.allow_reuse_address = False
            self.allow_reuse_port = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == "__main__":
    try:
        port = int(os.environ.get("FLOWCOURSE_PORT", "8766"))
        if not 0 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit("FLOWCOURSE_PORT 必须是 0 到 65535 之间的整数。") from None

    try:
        server = DashboardServer("127.0.0.1", port, app)
    except SystemExit:
        print(f"无法监听 127.0.0.1:{port}。请检查端口占用，或设置 FLOWCOURSE_PORT 后重试。")
        raise

    with server:
        _write_pid()
        threading.Thread(target=refresh_loop, daemon=True).start()
        if os.environ.get("FLOWCOURSE_OPEN_BROWSER") == "1":
            threading.Thread(target=_open_browser_when_ready, args=(server.port,), daemon=True).start()
        print("控制台 http://127.0.0.1:%d" % server.port)
        try:
            server.serve_forever()
        finally:
            try:
                with open(PID_FILE, encoding="ascii") as fh:
                    pid = fh.read().strip()
                if pid == str(os.getpid()):
                    os.unlink(PID_FILE)
            except OSError:
                pass
