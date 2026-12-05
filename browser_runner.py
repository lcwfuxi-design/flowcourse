# -*- coding: utf-8 -*-
"""浏览器自动化刷课（真 Chrome 驱动）。

为什么走这条路：
    学习通 2026-11-30 23:00 改版后，任务点数据不再内嵌 HTML，接口方案全线失效；
    且新版 URL 需要服务端生成的 enc 签名，逆向成本高。
    浏览器方案直接让页面自己跑（心跳上报、进度计算、完成标记都由页面负责），
    我们只负责「点开、播放、等它播完」。

用法：
    python browser_runner.py --course 新中国史 --limit 1
    python browser_runner.py --dry            # 只列章节，不播放
"""
import argparse
import os

HERE = os.path.dirname(os.path.abspath(__file__))
import pathlib
import re
import sys
import time

from playwright.sync_api import sync_playwright

COOKIE_FILE = pathlib.Path(__file__).with_name("cookies.txt")
ENTRY = "https://mooc1.chaoxing.com/visit/interaction"


def load_cookies():
    raw = COOKIE_FILE.read_text(encoding="utf-8").strip()
    out = []
    for part in raw.split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            out.append({"name": k.strip(), "value": v.strip(),
                        "domain": ".chaoxing.com", "path": "/"})
    return out


def open_course(page, name):
    """从课程列表点进指定课程（必须点击，URL 里的 enc 由页面生成）。"""
    page.goto(ENTRY, timeout=45000)
    page.wait_for_timeout(1500)
    link = page.locator("a", has_text=name).first
    href = link.get_attribute("href")
    if not href:
        raise RuntimeError(f"找不到课程：{name}")
    page.goto(href, timeout=45000)
    page.wait_for_timeout(3000)


def goto_chapters(page):
    """切到「章节」标签，返回章节列表所在的 frame。"""
    page.get_by_text("章节", exact=True).first.click()
    page.wait_for_timeout(3000)
    for f in page.frames:
        try:
            if f.locator(".chapter_item").count() > 0:
                return f
        except Exception:
            continue
    raise RuntimeError("找不到章节列表")


def read_overall_progress(frame):
    """读页面上的「已完成任务点: 47/104」。"""
    try:
        txt = frame.locator("body").inner_text(timeout=3000)
        m = re.search(r"已完成任务点[:：]\s*(\d+)\s*/\s*(\d+)", txt)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None, None


def get_chapter_frame(page):
    """每次都重新找章节列表所在的 frame。

    章节点开后主页面会重载，之前缓存的 frame 句柄会 detached，
    再点就会报「Frame was detached」。
    """
    for f in page.frames:
        try:
            if f.locator(".chapter_item").count() > 0:
                return f
        except Exception:
            continue
    return None


def ensure_chapter_frame(page, course):
    """确保当前在章节列表页。

    点开章节后页面会跳到 studentstudy 播放页，原来的章节列表 frame 消失，
    必须重新从课程列表进来（URL 里的 enc 需要页面重新生成）。
    """
    frame = get_chapter_frame(page)
    if frame:
        return frame
    print("  章节列表已离开，重新进入课程…")
    try:
        open_course(page, course)
        return goto_chapters(page)
    except Exception as exc:
        print(f"  重新进入失败：{str(exc)[:60]}")
        return None



def _norm_title(t):
    """去掉标题前面的一到多段编号。

    接口返回的章节名带外层序号（如 "3.1 2.1 社会主义建设…"），
    浏览器里的元素文字只有内层（"2.1 社会主义建设…"），直接比较对不上。
    """
    return re.sub(r"^(\d+(\.\d+)*\s+)+", "", (t or "")).strip()


def _safe_eval(page, vf, js, arg=None):
    """在播放器 frame 上执行 JS；页面重载导致 frame 失效时重新定位。

    播放结束或切到下一节时整个 frame 会被销毁，直接 evaluate 会抛
    "Frame was detached" 把整轮跑挂（实测 A 路跑到 3.4 就崩了）。
    返回 (结果, 新的 vf)，vf 为 None 表示播放器已经没了。
    """
    try:
        return (vf.evaluate(js, arg) if arg is not None else vf.evaluate(js)), vf
    except Exception:
        new_vf = next((f for f in page.frames if "modules/video" in f.url), None)
        if new_vf is None:
            return None, None
        try:
            return (new_vf.evaluate(js, arg) if arg is not None else new_vf.evaluate(js)), new_vf
        except Exception:
            return None, None


def open_video_tab(page):
    """切到「视频」标签页。

    新版章节页默认停在学习目标（iframe 标题就是「学习目标」），视频在第二个标签里。
    不点过去就找不到播放器，章节被当成「没有视频任务点」跳过（实测影视鉴赏有 10 章如此）。
    """
    for f in page.frames:
        try:
            tab = f.get_by_text(re.compile(r"^\s*\d*\s*视频\s*$")).first
            if tab.count():
                tab.click(timeout=3000)
                print("  切换视频标签")
                return True
        except Exception:
            continue
    return False


def launch_browser(p, headless):
    """按 Chrome → Edge → Playwright 内置 Chromium 的顺序启动。

    原来写死 channel="chrome"，机器上没装 Chrome 就直接崩，
    而 Windows 10/11 一定自带 Edge，用它兜底比让人下载 150MB 靠谱。
    """
    args = ["--autoplay-policy=no-user-gesture-required", "--mute-audio",
            "--disable-gpu", "--window-size=1024,700"]
    last_error = None
    for channel, label in (("chrome", "本机 Chrome"), ("msedge", "本机 Edge"),
                           (None, "Playwright 内置 Chromium")):
        try:
            kwargs = {"headless": headless, "args": args}
            if channel:
                kwargs["channel"] = channel
            browser = p.chromium.launch(**kwargs)
            print(f"浏览器：{label}")
            return browser
        except Exception as exc:
            last_error = exc
            print(f"  {label} 不可用：{str(exc)[:70]}")
    raise RuntimeError(
        "没有可用浏览器。请安装 Chrome，或执行："
        "python -m playwright install chromium（原始错误：%s）" % last_error)


def play_chapter_video(page, course, index, title, timeout_sec=3000, rate=1.0):
    """点开第 index 个章节，播放其中的视频，等到结束。"""
    frame = ensure_chapter_frame(page, course)
    if not frame:
        print(f"  [{title}] 找不到章节列表")
        return "no_frame"
    try:
        frame.locator(".chapter_item").nth(index).click()
    except Exception as exc:
        print(f"  [{title}] 点击章节失败：{str(exc)[:60]}")
        return "click_failed"
    page.wait_for_timeout(5000)

    # 等待播放器加载：新版页面里 video 元素是异步创建的，5 秒常常还没就绪。
    # 直接放弃会把这个章节当成「没有视频任务点」跳过（无人值守时等于白丢一章）。
    vf = None
    state = None
    for attempt in range(5):
        vf = next((f for f in page.frames if "modules/video" in f.url), None)
        if vf:
            try:
                state = vf.evaluate("""() => {
                    const v = document.querySelector('video');
                    if (!v) return null;
                    return {duration: v.duration, paused: v.paused, ended: v.ended,
                            currentTime: v.currentTime};
                }""")
            except Exception:
                state = None
            if state is not None:
                break
        if attempt < 4:
            page.wait_for_timeout(4000)

    if not vf:
        if open_video_tab(page):
            page.wait_for_timeout(5000)
            for attempt in range(4):
                vf = next((f for f in page.frames if "modules/video" in f.url), None)
                if vf:
                    try:
                        state = vf.evaluate("""() => {
                            const v = document.querySelector('video');
                            return v ? {duration: v.duration, paused: v.paused, ended: v.ended,
                                        currentTime: v.currentTime} : null;
                        }""")
                    except Exception:
                        state = None
                    if state is not None:
                        break
                page.wait_for_timeout(4000)

    if not vf:
        print(f"  [{title}] 没有视频任务点，跳过")
        return "no_video"
    if state is None:
        print(f"  [{title}] 等待播放器加载超时，跳过")
        return "no_element"

    dur = state.get("duration") or 0
    cur = state.get("currentTime") or 0
    # 章节标题末尾的数字只标记「部分」未完成任务，不能当作完成判据。
    # 真正的判据是视频本身：已经播到结尾就跳过，没播完就接着播。
    if dur and dur == dur and dur > 0 and (state.get("ended") or cur >= dur - 3):
        # 位置已到结尾但章节仍未记完成（实测 2.3 停在 553/553、3.x 也都是满位置却不过）。
        # 服务端不认可「跳到最后」的位置，必须是连续观看的时长。
        # 所以这里退回 0 重新连续播一遍，而不是只补尾部。
        print(f"  [{title}] 位置已在结尾（{cur:.0f}/{dur:.0f}s）但未记完成，从 0 连续重播")
        vf.evaluate("""(rate) => {
            const v = document.querySelector('video');
            v.currentTime = 0; v.muted = true; v.playbackRate = rate; v.play();
        }""", rate)
        t0 = time.time()
        last_report = 0
        while time.time() - t0 < (dur + 300):
            page.wait_for_timeout(5000)
            st, vf = _safe_eval(page, vf, """() => { const v=document.querySelector('video');
                return v ? {t: v.currentTime, ended: v.ended, paused: v.paused} : null; }""")
            if st is None:
                print(f"  [{title}] 播放器已关闭（页面跳转），视为结束")
                return "frame_lost"
            t = st.get("t") or 0
            if t - last_report >= 60:
                print(f"  [{title}] 重播进度 {t:.0f}s / {dur:.0f}s")
                last_report = t
            # 反挂机：页面连续一段时间检测不到鼠标活动会重载播放器
            #（影视鉴赏实测每 ~90 秒断一次，63 次开始只有 5 次播完）。
            # 这里每轮挪一下鼠标并间歇把窗口提到前台，模拟真人守着。
            try:
                page.mouse.move(320 + (int(time.time()) % 9) * 12, 420)
            except Exception:
                pass
            if int(time.time()) % 20 < 6:
                try:
                    page.bring_to_front()
                except Exception:
                    pass

            if st.get("ended"):
                print(f"  [{title}] 重播结束")
                page.wait_for_timeout(25000)
                return "ended"
            if st.get("paused"):
                vf.evaluate("document.querySelector('video').play()")
        return "tail_timeout"

    if dur and dur == dur and dur > 0:
        print(f"  [{title}] 时长 {dur:.0f}s，从 {cur:.0f}s 开始播放")
    else:
        print(f"  [{title}] 时长未知，开始播放")

    vf.evaluate("""(rate) => {
        const v = document.querySelector('video');
        v.muted = true;
        v.playbackRate = rate;
        v.play();
    }""", rate)

    page.wait_for_timeout(4000)
    try:
        real_rate = vf.evaluate("() => document.querySelector('video').playbackRate")
        print(f"  [{title}] 实际倍速: {real_rate}")
    except Exception:
        pass

    t0 = time.time()
    last_report = 0
    while time.time() - t0 < timeout_sec:
        page.wait_for_timeout(5000)
        st, vf = _safe_eval(page, vf, """() => {
            const v = document.querySelector('video');
            return v ? {t: v.currentTime, d: v.duration, ended: v.ended, paused: v.paused} : null;
        }""")
        if st is None:
            print(f"  [{title}] 播放器已关闭（页面跳转），视为结束")
            return "frame_lost"
        t = st.get("t") or 0
        if t - last_report >= 30:
            print(f"  [{title}] 进度 {t:.0f}s / {st.get('d') or 0:.0f}s")
            last_report = t
            # 反挂机：页面连续一段时间检测不到鼠标活动会重载播放器
            #（影视鉴赏实测每 ~90 秒断一次，63 次开始只有 5 次播完）。
            # 这里每轮挪一下鼠标并间歇把窗口提到前台，模拟真人守着。
            try:
                page.mouse.move(320 + (int(time.time()) % 9) * 12, 420)
            except Exception:
                pass
            if int(time.time()) % 20 < 6:
                try:
                    page.bring_to_front()
                except Exception:
                    pass

        if st.get("ended"):
            print(f"  [{title}] 播放结束")
            # 关键：不要立刻跳走。页面在结束时才发最后一条心跳（playingTime=duration），
            # 这条请求落地服务端才会把任务点标记完成。
            # 实测 2.2 立刻跳走也成，2.3 播到 553/553 却没过——就是最后一条没来得及发。
            page.wait_for_timeout(25000)
            return "ended"
        # 播放器被暂停（切屏/弹窗）则重新拉起
        if st.get("paused"):
            vf.evaluate("document.querySelector('video').play()")
    print(f"  [{title}] 超时未播完")
    return "timeout"


def pending_count(title):
    """章节标题末尾的数字 = 该章节未完成的任务点数。

    没有数字时返回 None（未知），绝不能用 0 冒充「已完成」：
    平台少显示一个数字，整章就会被当成做完跳过，这是漏章的直接来源。
    """
    m = re.search(r"(\d+)\s*$", title)
    return int(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", default="新中国史")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几个章节，0 表示全部")
    ap.add_argument("--dry", action="store_true", help="只列章节不播放")
    ap.add_argument("--headful", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--probe", type=int, default=0, help="只播 N 秒就停，用于验证上报")
    ap.add_argument("--prefix", default="", help="只跑指定外层章号，逗号分隔，如 3,4,5,6,7")
    ap.add_argument("--stride", type=int, default=1, help="并行分片：每 N 个章节取一个")
    ap.add_argument("--offset", type=int, default=0, help="分片偏移 0..stride-1")
    ap.add_argument("--only-file", default="", help="只跑清单文件里的章节（每行一个标题片段）")
    ap.add_argument("--rate", type=float, default=1.0, help="播放倍速（1.0 最稳，1.5 需实测是否被认可）")
    args = ap.parse_args()

    only_list = []
    if args.only_file:
        only_list = [ln.strip() for ln in open(args.only_file, encoding="utf-8") if ln.strip()]
        print(f"清单模式：{len(only_list)} 个章节")

    cookies = load_cookies()
    print(f"cookie {len(cookies)} 条")

    with sync_playwright() as p:
        browser = launch_browser(p, headless=not args.headful)
        ctx = browser.new_context(viewport={"width": 1024, "height": 700})
        ctx.add_cookies(cookies)
        page = ctx.new_page()

        # 监听进度上报请求，确认页面确实在向服务端记账
        heartbeats = []
        page.on("request", lambda req: heartbeats.append(req.url)
                if "multimedia/log" in req.url else None)

        open_course(page, args.course)
        frame = goto_chapters(page)
        done, total = read_overall_progress(frame)
        print(f"课程[{args.course}] 已完成任务点: {done}/{total}")

        items = frame.locator(".chapter_item")
        n = items.count()
        titles = [(items.nth(i).inner_text() or "").replace("\n", " ").strip()[:40]
                  for i in range(n)]
        print(f"章节元素 {n} 个")

        if args.dry:
            for i, t in enumerate(titles[:40]):
                print(f"  [{i}] {t}")
            browser.close()
            return

        count = 0
        # 未完成的章节优先（标题末尾数字 = 未完成任务点数）
        order = sorted(range(n), key=lambda i: -(pending_count(titles[i]) or 0))
        skipped = []
        slot = 0
        prefixes = [x.strip() for x in (args.prefix or "").split(",") if x.strip()]
        for i in order:
            if args.limit and count >= args.limit:
                break
            title = titles[i]
            # 跳过纯章标题（形如「第X章 ...」）
            if re.match(r"^第[一二三四五六七八九十]+章", title):
                continue
            # 只跑指定外层章号（如 3 表示「3.x 第二章第x节」）
            if only_list:
                if not any(_norm_title(title).startswith(_norm_title(x)[:8]) for x in only_list):
                    continue
            if prefixes:
                m = re.match(r"^(\d+)\.", title)
                if not m or m.group(1) not in prefixes:
                    continue
            if args.stride > 1 and (slot % args.stride) != args.offset:
                slot += 1
                continue
            slot += 1
            pend = pending_count(title)
            # 标题末尾没有「未完成 N 项」标记的，说明该章节任务点已清空（学习通完成后不再返回清单），
            # 直接跳过，避免把已完成的章节从头再播一遍（页面每次都会从 0 开始播）。
            if pend == 0 and not args.probe and not only_list:
                skipped.append(title)
                continue
            pend_text = "未标注，按未完成处理" if pend is None else f"未完成 {pend} 项"
            print(f"\n[{i}] {title}（{pend_text}）")
            timeout = args.probe if args.probe else 3000
            result = play_chapter_video(page, args.course, i, title, timeout_sec=timeout, rate=args.rate)
            # 多视频章节：第一个播完页面会自动切到第二个视频，播放器 frame 随之销毁，
            # 我们拿到 frame_lost 就往下走了，第二个视频就漏了。
            # 这里对 frame_lost 重进同一章再播，最多 2 次，把剩下的任务点吃掉。
            for _retry in range(2):
                if result != "frame_lost":
                    break
                print(f"  [{title}] 页面切走了，重进本章继续播剩余任务点（第 {_retry + 1} 次）")
                result = play_chapter_video(page, args.course, i, title,
                                            timeout_sec=timeout, rate=args.rate)
            count += 1
            print(f"  结果: {result}  上报请求 {len(heartbeats)} 次")

        if skipped:
            print("\n跳过（已完成）%d 个：%s" % (len(skipped), "、".join(x[:14] for x in skipped[:12])))

        last_frame = get_chapter_frame(page)
        done2, total2 = read_overall_progress(last_frame) if last_frame else (None, None)
        print(f"\n结束：已完成任务点 {done2}/{total2}")
        browser.close()


if __name__ == "__main__":
    main()
