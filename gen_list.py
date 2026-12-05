"""生成某门课「仍缺视频」的章节清单，供 browser_runner --only-file 使用。

只依赖接口读任务点，不写任何远端数据。
用法: python gen_list.py <courseId> <输出文件>
退出码: 0=已生成（可能为空），1=出错
"""
import configparser
import sys
import time

sys.path.insert(0, ".")

from api.base import Account, Chaoxing
from api.logger import logger

logger.remove()          # 不在队列里写文件日志，避免和浏览器那一路抢 chaoxing.log
logger.add(sys.stderr, level="ERROR")


def main():
    course_id, out_path = sys.argv[1], sys.argv[2]
    c = configparser.ConfigParser()
    c.read("config.ini", encoding="utf-8")
    common = dict(c["common"])

    cx = Chaoxing(Account(common["username"], common["password"]))
    if not cx.login(login_with_cookies=True).get("status"):
        print("登录失败")
        return 1

    course = next((x for x in cx.get_course_list() if x.get("courseId") == course_id), None)
    if not course:
        print("课程不存在:", course_id)
        return 1

    points = cx.get_course_point(course["courseId"], course["clazzId"], course["cpi"])["points"]
    rows = []
    for p in points:
        jobs, _ = cx.get_job_list(course, p)
        if any(j.get("type") == "video" for j in jobs):
            rows.append(p["title"].strip())
        time.sleep(0.5)

    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(rows))
    print("%s 仍缺视频章节: %d" % (course.get("title"), len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
