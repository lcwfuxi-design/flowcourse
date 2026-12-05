"""无人值守队列：按课程顺序反复「生成清单 → 浏览器播放」，直到没有未完成视频。

为什么需要它：单次 browser_runner 跑完清单就退出，实测有些视频播完服务端仍不记完成，
夜里没人看着就会空转几小时。这里每轮结束都重新用接口核对一遍，只留真正还没过的章节。

用法: python run_queue.py <courseId> <courseName> [最多轮数=3]
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable

MAX_ROUNDS = int(sys.argv[3]) if len(sys.argv) > 3 else 3
COURSE_ID = sys.argv[1]
COURSE_NAME = sys.argv[2]


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def main():
    for rnd in range(1, MAX_ROUNDS + 1):
        list_file = os.path.join(HERE, "list_%s.txt" % COURSE_ID)

        log("=== %s 第 %d 轮：核对未完成章节 ===" % (COURSE_NAME, rnd))
        gen = subprocess.run([PY, "-u", os.path.join(HERE, "gen_list.py"), COURSE_ID, list_file],
                             cwd=HERE, capture_output=True, text=True, encoding="utf-8",
                             errors="replace",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        print(gen.stdout.strip() or gen.stderr.strip()[-300:], flush=True)
        if gen.returncode != 0:
            log("清单生成失败，5 分钟后重试")
            time.sleep(300)
            continue

        try:
            pending = [x for x in open(list_file, encoding="utf-8").read().split("\n") if x.strip()]
        except OSError:
            pending = []

        if not pending:
            log("%s 全部视频已完成 ✓" % COURSE_NAME)
            return 0

        log("待播 %d 个章节，开始播放" % len(pending))
        rate = os.environ.get("PLAY_RATE", "1.0")
        log("播放倍速: %sx" % rate)
        run = subprocess.run([PY, "-u", os.path.join(HERE, "browser_runner.py"),
                              "--course", COURSE_NAME, "--only-file", list_file,
                              "--rate", rate],
                             cwd=HERE, text=True, encoding="utf-8", errors="replace")
        log("本轮播放结束（返回码 %s）" % run.returncode)
        time.sleep(20)

    log("%s 达到最大轮数 %d，仍有章节未完成，留待人工" % (COURSE_NAME, MAX_ROUNDS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
