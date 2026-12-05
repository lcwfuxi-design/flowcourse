"""只登录并列出课程 ID，不执行任何学习任务。

用途：拿到 courseId 填进 config.ini，避免填错导致刷全部课程。
用法：.venv\\Scripts\\python.exe 列出课程.py
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

WANT_JSON = "--json" in sys.argv
extra = [a for a in sys.argv[1:] if a != "--json"]
sys.argv = ["list-courses"] + (extra or ["-c", "config.ini"])

import main as m

common, _tiku, _notif, cfg_path = m.init_config()
cx = m.init_chaoxing(common, {}, cfg_path)

state = cx.login(login_with_cookies=common.get("use_cookies", False))
if not state["status"]:
    print("登录失败：%s" % state.get("msg"), file=sys.stderr)
    sys.exit(1)

courses = cx.get_course_list()

if WANT_JSON:
    print(json.dumps(
        [{"courseId": c["courseId"], "clazzId": c["clazzId"], "title": c["title"]} for c in courses],
        ensure_ascii=False))
    sys.exit(0)

print("\n共 %d 门课程：\n" % len(courses))
print("%-14s %-14s %s" % ("课程ID", "班级ID", "课程名"))
print("-" * 70)
for c in courses:
    print("%-14s %-14s %s" % (c["courseId"], c["clazzId"], c["title"]))
print("-" * 70)
print("\n把要刷的课程ID填进 config.ini 的 course_list，多个用英文逗号分隔。")
print("注意：填错或填了不存在的 ID，程序会退化成「学习全部课程」。")
