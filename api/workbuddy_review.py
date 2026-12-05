"""CodeBuddy CLI integration for questions entered in the local review panel."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import uuid

from api.logger import logger
import time


MODEL = "hy4flash-free"  # 默认值；_setting 定义后会按配置覆盖
MODEL_IDS = {MODEL}
if MODEL == "hy4flash-free":
    MODEL_IDS |= {"hy4-flash-free", "hy4-flash"}
CREDIT_FIELDS = {"credit", "credits", "creditCost", "creditsCost"}
MODEL_FIELDS = {"requestModelId", "responseModelId", "model"}
def _setting(key, default=""):
    """从 config.ini 的 [tiku] 读路径配置；读不到就用默认值。

    开源后不同人机器上 CLI 位置不一样，写死必然跑不通，
    所以统一走配置 + 环境变量，缺了就让调用方优雅跳过。
    """
    try:
        import configparser
        root = Path(__file__).resolve().parent.parent
        cfg = configparser.ConfigParser()
        cfg.read(root / "config.ini", encoding="utf-8")
        if cfg.has_section("tiku"):
            val = (cfg["tiku"].get(key) or "").strip()
            if val:
                return val
    except Exception:
        pass
    return os.environ.get(key.upper(), default).strip()


MODEL = _setting("workbuddy_model") or MODEL


NODE = Path(_setting("node_path") or str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe"))
_cli_path = _setting("workbuddy_cli")
if not _cli_path:
    import shutil
    _cli_path = shutil.which("codebuddy") or ""
CLI = Path(_cli_path) if _cli_path else None
_worker_path = _setting("workbuddy_worker")
WORKER = Path(_worker_path) if _worker_path else None
_py_path = _setting("workbuddy_python")
PYTHON = Path(_py_path) if _py_path else None


def refresh():
    """重读配置里的四个路径。用户在页面上改完不用重启进程。"""
    global CLI, WORKER, PYTHON, NODE
    cli = _setting("workbuddy_cli")
    if not cli:
        import shutil
        cli = shutil.which("codebuddy") or ""
    CLI = Path(cli) if cli else None
    node = _setting("node_path") or str(
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe")
    NODE = Path(node)
    worker = _setting("workbuddy_worker")
    WORKER = Path(worker) if worker else None
    py = _setting("workbuddy_python")
    PYTHON = Path(py) if py else None


def missing_parts():
    """返回还缺哪些组件，供页面显示真实状态。"""
    refresh()
    lack = []
    if not CLI or not CLI.exists():
        lack.append("workbuddy_cli（codebuddy 可执行文件）")
    if CLI and CLI.suffix.lower() not in (".exe",) and not NODE.exists():
        lack.append("node.exe（当前 CLI 是脚本形式，需要 Node 运行）")
    return lack


def available():
    """答题后端可用性。不可用时主流程跳过测验，不要崩。"""
    lack = missing_parts()
    if lack:
        return False, "WorkBuddy 答题通道缺组件：" + "、".join(lack) + "，已跳过测验"
    return True, ""
LOCK = threading.Lock()
# 并发实测不稳定：两题同时起 CLI 时偶发回执丢失（同一账号并发被拒）。
# 改为串行，靠「失败立即重试一次」保证成功率；2 个 worker 答题时排队，每题约 6 秒。
MAX_CONCURRENT = 1
LOCK = threading.Semaphore(MAX_CONCURRENT)

# 计费封锁改为「带过期时间」，避免一次偶发失败把整轮任务废掉。
#  - 检出真实扣费：停 24 小时（必须人工确认）
#  - 回执缺失 / CLI 异常：只停 5 分钟，之后自动重试
_BILL_LOCK = threading.Lock()
_block_until = 0.0
_block_reason = ""


def _block(reason, minutes):
    global _block_until, _block_reason
    with _BILL_LOCK:
        until = time.time() + minutes * 60
        if until >= _block_until:
            _block_until = until
            _block_reason = reason


def _block_message():
    with _BILL_LOCK:
        if time.time() < _block_until:
            left = int(_block_until - time.time())
            return "WorkBuddy 问答已暂停：%s（约 %d 分钟后自动重试）" % (_block_reason, max(1, left // 60))
    return ""


def _check_free(model=None):
    """确认所选型号当下是否限免。

    以前靠外部 worker 脚本（还写死了别人的机器路径），现在用项目自带的
    api/free_check.py，读本机 CodeBuddy 的产品目录缓存即可，零额外依赖。
    传 model 进来，保证"预检的型号"和"实际请求的型号"是同一个。
    """
    from api import free_check
    ok, _reason = free_check.check(model or MODEL)
    return ok


def free_state(model=None):
    from api import free_check
    return free_check.snapshot(model or MODEL)


ENV_NAMES = {
    "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "PATH", "PATHEXT", "TEMP",
    "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "USERNAME", "USERDOMAIN",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
}


class ReviewError(Exception):
    pass


def receipt_fields(value, keys):
    if isinstance(value, dict):
        for name, item in value.items():
            if name in keys:
                yield item
            if isinstance(item, (dict, list)):
                yield from receipt_fields(item, keys)
    elif isinstance(value, list):
        for item in value:
            yield from receipt_fields(item, keys)


class StopReview(ReviewError):
    """A new request cannot resolve this failure within the current call."""


def _unverified(reason):
    _block(reason, 5)
    return StopReview(reason)


def _stream_info(stream):
    # Exception text can contain credentials or course content. Log only known signatures.
    if isinstance(stream, bytes):
        stream = stream.decode("utf-8", "replace")
    stream = stream or ""
    lower = stream.lower()
    markers = ("windows no-orphans", "cannot find module", "authentication required",
               "/login", "rate limit", "429", "max_turns", "max turns", "out of memory",
               "eacces", "eperm", "enoent", "quota")
    hits = [word for word in markers if word in lower]
    return f"{len(stream)} chars, tags={','.join(hits) or '-'}"


def read_receipt(stdout):
    try:
        records = json.loads(stdout.lstrip("\ufeff").strip())
    except json.JSONDecodeError as exc:
        raise _unverified(f"积分回执无法解析：{exc.msg}，字符位置 {exc.pos}") from exc
    if not isinstance(records, list):
        records = [records]
    result = next((r for r in reversed(records) if isinstance(r, dict) and r.get("type") == "result"), None)
    turn_limit = result is not None and result.get("subtype") == "error_max_turns"
    credits = list(receipt_fields(records, CREDIT_FIELDS))
    model_ids = list(receipt_fields(records, MODEL_FIELDS))
    if any(type(a) in (int, float) and a != 0 for a in credits):
        _block("检测到非零积分", 1440)
        raise StopReview("回执显示非零积分，已暂停 24 小时，请人工确认。")
    if not credits or any(type(a) not in (int, float) or a != 0 for a in credits):
        raise _unverified(("CLI 达到最大轮数；" if turn_limit else "") + "缺少可核对的数值零积分")
    if not model_ids or any(not isinstance(m, str) or m not in MODEL_IDS for m in model_ids):
        raise _unverified("WorkBuddy 型号无法确认")
    if result is None:
        raise ReviewError("缺少 CLI 最终 result 事件")
    if turn_limit:
        # 单题撞上限只算这一题失败，不能锁死整条通道。
        # 之前用 StopReview，一条失败就把后续所有题都判成「已暂停」，整轮测验全废。
        raise ReviewError("CLI 达到最大轮数")
    answer = result.get("result")
    if result.get("is_error") is not False or not isinstance(answer, str) or not answer.strip():
        raise ReviewError("WorkBuddy 没有返回有效回答。")
    return {"answer": answer.strip(), "model": MODEL, "credits": 0}


def ask_workbuddy(question, system_prompt=None, enable_search=True):
    if not LOCK.acquire(timeout=300):
        raise ReviewError("上一条 WorkBuddy 问答尚未结束，等待超时。")
    try:
        request_id = uuid.uuid4().hex[:12]
        first = None
        for attempt in range(1, 6):
            try:
                return _ask_workbuddy(question, system_prompt, enable_search)
            except ReviewError as exc:
                logger.warning("WorkBuddy request={} attempt={}/5 search={} failure={}",
                               request_id, attempt, enable_search, exc)
                if first is None:
                    first = exc
                if isinstance(exc, StopReview) or attempt == 5:
                    if first is exc:
                        raise
                    raise ReviewError(f"request={request_id} 首次失败：{first}；末次失败：{exc}") from exc
                if "最大轮数" in str(exc) and enable_search:
                    # 联网检索把轮数吃光了：关掉搜索直接让模型作答，通常一轮就出结果
                    logger.info("WorkBuddy 撞轮数上限，改为不联网重试")
                    enable_search = False
                    continue
                time.sleep(2)
    finally:
        LOCK.release()


def _ask_workbuddy(question, system_prompt=None, enable_search=True):
    blocked = _block_message()
    if blocked:
        raise StopReview(blocked)
    if not CLI or not CLI.is_file():
        raise StopReview("找不到本机 CodeBuddy CLI，请先安装并登录。")
    env = {key: value for key, value in os.environ.items() if key.upper() in ENV_NAMES}
    env.update(CODEBUDDY_SKIP_GIT_BASH_CHECK="1", CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS="1",
               CODEBUDDY_DISABLE_CRON="1")
    try:
        if not _check_free(MODEL):
            raise StopReview(f"{MODEL} 的限免状态无法确认，未发送请求。")
        with tempfile.TemporaryDirectory(prefix="chaoxing-workbuddy-") as directory:
            config = Path(directory) / "mcp.json"
            config.write_text('{"mcpServers":{}}', encoding="utf-8")
            # 按文件类型决定怎么起：exe 直接跑；cmd/bat 交给命令行解释器；
            # 其余（.js/.mjs 等脚本）才用 node。用 node 去跑 .cmd 会直接失败。
            suffix = CLI.suffix.lower()
            if suffix == ".exe":
                head = [str(CLI)]
            elif suffix in (".cmd", ".bat"):
                head = [os.environ.get("COMSPEC", "cmd.exe"), "/c", str(CLI)]
            else:
                head = [str(NODE), str(CLI)]
            args = head + [
                "-p", "--model", MODEL,
                # 开启 WebSearch 后模型会自行判断要不要搜：确定的题目直接答，不确定的才联网。
                # 实测两种情况下回执 rawUsage.credit 都是 0，限免减免原价，不产生费用。
                "--tools", "WebSearch" if enable_search else "",
                "--strict-mcp-config", "--mcp-config", str(config), "--output-format", "json",
                "--no-session-persistence",
                # 4 轮在需要联网检索时会撞上限（日志里「CLI 达到最大轮数」直接判失败），
                # 放到 6 轮：检索 1-2 次 + 组织答案足够，仍不至于无限搜。
                "--max-turns", "8" if enable_search else "1",
                "--effort", "minimal",
                "--settings", '{"disableAllHooks":true}', "--permission-mode", "dontAsk",
                "--system-prompt", system_prompt or "用简体中文解释用户输入的复习问题。只回答这条问题。",
            ]
            run = subprocess.run(args, input=question, cwd=directory, env=env, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=90)
    except subprocess.TimeoutExpired as exc:
        detail = f"超时 {exc.timeout}s，stdout={_stream_info(exc.stdout)} stderr={_stream_info(exc.stderr)}"
        raise _unverified(detail) from exc
    except OSError as exc:
        raise StopReview(f"本机 CLI 或限免预检组件异常：{type(exc).__name__} errno={exc.errno}") from exc

    stdout = run.stdout.strip().lstrip("\ufeff").strip()
    try:
        if stdout.startswith(("{", "[")):
            receipt = read_receipt(stdout)
            if run.returncode:
                raise StopReview("CLI 返回非零退出码")
            return receipt
        diagnostics = (stdout + "\n" + run.stderr).lower()
        if "maxturnsexceedederror" in diagnostics or "max turns" in diagnostics:
            raise _unverified("CLI 达到最大轮数，缺少完整积分回执")
        if "authentication required" in diagnostics or "/login" in diagnostics:
            raise StopReview("CodeBuddy CLI 需要登录")
        if "rate limit" in diagnostics or "额度" in diagnostics or "429" in diagnostics:
            raise StopReview("WorkBuddy 免费额度暂不可用")
        raise _unverified("标准输出为空" if not stdout else "标准输出不是 JSON 回执")
    except ReviewError as exc:
        detail = f"rc={run.returncode} stdout={_stream_info(run.stdout)} stderr={_stream_info(run.stderr)}"
        raise type(exc)(f"{exc} ({detail})") from exc
