"""全自动单路刷课：按课程顺序跑，一个浏览器、一个会话，挂了自动续。

关键约束（今天实测出来的）：
1. 学习通一个账号只允许一个活跃播放会话，双路会互相顶下线 → 只能单路
2. 播放器会把倍速强制改回 1 → 不要试图加速
3. 视频必须从开始连续播到结束，中断过的位置满了也不判完成 → 尽量少重启、少跳转

状态写在 auto_status.md，日志在 auto_all.log。
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
PID = os.path.join(HERE, "auto_all.pid")
STATUS = os.path.join(HERE, "auto_status.md")
LOG = os.path.join(HERE, "auto_all.log")

# 课程来自 totals.json（脚手架文件，不入库）
def load_courses():
    import json
    try:
        with open(os.path.join(HERE, "totals.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        print("缺少 totals.json，请按 README 填写课程 ID 与任务点总数")
        raise SystemExit(1)
    return [(cid, meta.get("name", cid)) for cid, meta in data.items()]


COURSES = []


def alive(pid):
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid],
                             capture_output=True, text=True, timeout=15).stdout
        return str(pid) in out
    except Exception:
        return False


def write_status(text):
    try:
        with open(STATUS, "w", encoding="utf-8") as fh:
            fh.write("# 自动刷课状态\n\n更新时间：%s\n\n%s\n" %
                     (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def take_lock():
    if os.path.exists(PID):
        try:
            old = int(open(PID).read().strip() or 0)
        except (OSError, ValueError):
            old = 0
        if old and old != os.getpid() and alive(old):
            log("已有自动刷课在跑 (PID %d)，退出" % old)
            return False
    with open(PID, "w") as fh:
        fh.write(str(os.getpid()))
    return True


def run_course(cid, name):
    for attempt in range(1, 4):
        log("开始课程 %s（第 %d 次）" % (name, attempt))
        write_status("当前课程：%s\n\n第 %d 次尝试" % (name, attempt))
        proc = subprocess.Popen(
            [PY, "-u", os.path.join(HERE, "run_queue.py"), cid, name, "6"],
            cwd=HERE, stdout=open(LOG, "a", encoding="utf-8", errors="replace"),
            stderr=subprocess.STDOUT)
        code = proc.wait()
        log("课程 %s 结束，返回码 %s" % (name, code))
        if code == 0:
            return True
        time.sleep(30)
    return False


def main():
    global COURSES
    COURSES = [x for x in load_courses() if x]
    if not take_lock():
        return 0
    try:
        while True:
            for cid, name in COURSES:
                run_course(cid, name)
            write_status("全部课程已跑完一轮\n\n%s" % time.strftime("%H:%M:%S"))
            log("两门课跑完一轮，5 分钟后重新核对是否还有剩余")
            time.sleep(300)
    finally:
        try:
            os.remove(PID)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
