"""桌面遮罩翻译（仅 Windows）。

浏览器不在前台时按住 Ctrl+Shift+Space：截下鼠标所在的显示器 → 本地 OCR → 机翻（走服务里同一套缓存、
术语表、不翻译词）→ 在原文位置盖上译文。松开就消失。
为了尽快看到译文，分三步出结果（见 _run）：第一遍识别出的普通行马上翻译显示（机翻分批，哪批先好先显示
哪批）→ 可疑的行用中文识别复查后补上 → 第二遍识别补漏。
快速按一下（或在译文出来之前就松开）会保持显示，直到再按一次、按 Esc、点鼠标或滚轮。
只用机翻，不送 LLM：要快，也不为屏幕上大量界面文字花 token。
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from typing import Callable

TAP_SECONDS = 0.3
# 译文刚出来的这段时间里，"再按一次"多半是等急了的那一下、"松开"多半是正好放弃：都不当成关闭
JUST_SHOWN = 0.5
PARTIAL_GRACE = 5.0  # 只出来一部分译文时再按，也算"还在等"；但最多这么久，免得个别请求卡住时关不掉

OnPart = Callable[[list[int], list[str | None]], None]  # (下标, 译文)：None = 失败，"" = 和原文相同
Translate = Callable[[list[str], OnPart], str]  # 返回失败原因，全部成功为 ""


def log(msg: str) -> None:
    """只记时间、数量和原因，不记屏幕上的内容。"""
    print(f"[desktop] {time.strftime('%m-%d %H:%M:%S')} {msg}")


class Desktop:
    def __init__(self, enabled: Callable[[], bool], translate: Translate, warm: Callable[[], None] = lambda: None):
        from . import winapi
        from .hotkey import HotkeyThread
        from .overlay import Overlay

        self.w = winapi
        self.enabled, self.translate, self.warm = enabled, translate, warm
        self.lock = threading.Lock()
        self.gen = 0
        self.held = False
        self.latched = False
        self.visible = False  # 遮罩（含状态提示）是否在屏幕上
        self.results_shown = False
        self.busy_gen = 0  # 正在识别 / 翻译的那一次；0 = 空闲
        self.press_time = 0.0
        self.shown_time = 0.0  # 第一批译文真正画到屏幕上的时刻；已经送去画、还没画完时是 inf
        self.first_done = False  # 第一遍识别出的内容是否都显示了
        self.consumed = False  # 这次按键只用来关闭遮罩
        self._ocr = None
        self._ocr_lock = threading.Lock()
        self._ocr_error: str | None = None
        self.overlay = Overlay()
        self.hook = HotkeyThread(enabled, self.on_event)

    def start(self) -> None:
        self.w.set_dpi_aware()
        self.overlay.start()
        self.overlay.ready.wait(5)
        if self.overlay.error:
            raise RuntimeError(self.overlay.error)
        self.hook.start()
        threading.Thread(target=self._load_ocr, name="livetrans-ocr-init", daemon=True).start()

    def stop(self) -> None:
        self.hook.stop()
        self.overlay.stop()

    def _load_ocr(self) -> None:
        from .ocr import Ocr, OcrUnavailable

        try:
            ocr = Ocr()
            with self._ocr_lock:
                self._ocr = ocr  # 预热期间按了快捷键就排队等它
                ocr.warm_up()
        except OcrUnavailable as e:
            self._ocr_error = str(e)
        except Exception as e:  # noqa: BLE001
            self._ocr_error = f"OCR 初始化失败：{e}"

    # ---- 快捷键线程回调：要很快返回 ----
    def on_event(self, e: str) -> None:
        with self.lock:
            now = time.monotonic()
            if e == "press":
                waiting = self.visible and self.busy_gen == self.gen and (
                    not self.results_shown or (not self.first_done and now - self.shown_time < PARTIAL_GRACE))
                just_shown = self.visible and self.results_shown and now - self.shown_time < JUST_SHOWN
                if waiting or just_shown:
                    # 译文还没出来（或刚好这时出来）又按了一次：是等急了，不是要关掉
                    log("等译文时又按了一次，继续" if waiting else "译文刚出来时又按了一次，保持显示")
                    self.held, self.latched, self.press_time = True, False, now
                    return
                if self.visible and self.results_shown:  # 译文开着：这次按键用来关掉它
                    self.consumed = True
                    self._hide()
                    return
                log("收到快捷键")
                self.gen += 1
                self.held, self.latched, self.results_shown, self.visible = True, False, False, True
                self.first_done = self.consumed = False
                self.press_time = now
                gen = self.busy_gen = self.gen
                threading.Thread(target=self._run, args=(gen,), name="livetrans-desktop", daemon=True).start()
            elif e == "release":
                if self.consumed:
                    self.consumed = False
                    return
                self.held = False
                quick = now - self.press_time < TAP_SECONDS
                if quick or not self.results_shown or now - self.shown_time < JUST_SHOWN:
                    self.latched = True  # 按一下就保持显示
                else:
                    self._hide()
            elif e == "escape" or (e == "mouse" and not self.held):  # 按住快捷键期间点鼠标不关，只在"保持显示"时关
                if self.visible:
                    if not self.results_shown:
                        log(f"译文出来之前被取消（{'Esc' if e == 'escape' else '点击或滚动鼠标'}）")
                    self._hide()

    def _hide(self) -> None:
        self.gen += 1
        self.held = self.latched = self.visible = False
        self.overlay.clear(self.gen)
        self.hook.watch_mouse(False)

    def _current(self, gen: int) -> bool:
        return gen == self.gen

    def _quiet_hide(self, gen: int) -> None:
        with self.lock:
            if self._current(gen):
                self._hide()

    def _arm(self, gen: int) -> bool:
        """开始监听 Esc / 鼠标（用来关闭）。已经取消了就返回 False。"""
        with self.lock:
            if self._current(gen):
                self.hook.watch_mouse(True)
            return self._current(gen)

    def _error(self, job: "_Job", msg: str) -> None:
        if job.rect and self._arm(job.gen) and not self.results_shown:  # 已经有译文就别用错误提示打扰
            self.overlay.status(job.gen, job.rect, job.pos, msg)

    # ---- 工作线程 ----
    def _run(self, gen: int) -> None:
        """一次按键：截图 → 第一遍识别 → 显示不可疑的 → 中文复查 → 显示其余的 → 第二遍识别补漏 → 补上 / 更正。"""
        from concurrent.futures import ThreadPoolExecutor

        from PIL import ImageGrab

        from .layout import english_lines, group_blocks, merge_lines, recheck_boxes, suspicious_lines

        job = _Job(self, gen)
        try:
            self.warm()  # 识别文字的同时先把机翻的网络连接建好
            x, y = self.w.cursor_pos()
            rect = self.w.monitor_rect_at(x, y)
            job.rect, job.pos = rect, (x, y)
            self.overlay.ensure_clear(gen - 1)  # 上一次的译文或错误提示可能还没撤下来
            job.img = img = ImageGrab.grab(bbox=rect, include_layered_windows=True, all_screens=True).convert("RGB")
            job.mark("截图")
            if not self._arm(gen):
                return
            for _ in range(50):  # OCR 组件首次加载要一两秒
                if self._ocr or self._ocr_error:
                    break
                time.sleep(0.1)
            if not self._ocr:
                log(self._ocr_error or "OCR 还没准备好")
                self._error(job, self._ocr_error or "OCR 还没准备好")
                return
            px = img.load()

            def suspicious(lines):
                return suspicious_lines(lines, lambda i, j: px[i, j], img.size)

            def recheck(suspects, lines):
                return self._ocr.chinese_in(img, recheck_boxes(suspects, lines))

            with ThreadPoolExecutor(4) as pool:  # 翻译、取颜色在这里跑，同时本线程继续识别
                # 同一个识别器不能同时跑两个识别；排队期间若已松开 / 又按了一次就放弃
                with self._ocr_lock, self.w.priority_boost():
                    if not self._current(gen):
                        return
                    raw = self._ocr.english(img, 0)
                    en = merge_lines(raw)
                    job.mark("第一遍识别")
                    if not self._current(gen):
                        return
                    candidates = english_lines(en, [])
                    job.ref = candidates
                    pool.submit(job.prepare_styles)
                    sus = suspicious(en)
                    bad = {id(ln) for ln in sus}
                    # 含可疑行的整块都先等等，免得一段话只显示一半
                    ready = [b for b in group_blocks(candidates) if not any(id(ln) in bad for ln in b.lines)]
                    early = [pool.submit(job.show, ready, job.register(ready))]
                    zh = recheck(sus, en + raw)
                    job.mark("中文复查")
                    done = {id(ln) for b in ready for ln in b.lines}
                    rest = [ln for ln in english_lines(en, zh) if id(ln) not in done]
                    rest = group_blocks(rest)
                    early.append(pool.submit(job.show, rest, job.register(rest)))
                    pool.submit(self._first_pass_done, gen, early)
                    # 第二遍放在第一遍全部做完之后：一起跑会抢 CPU，反而推迟第一批译文
                    if not self._current(gen):
                        return
                    raw2 = self._ocr.english(img, 1)
                    if not self._current(gen):
                        return
                    merged = merge_lines(en, raw2)
                    old = {id(ln) for ln in en}
                    sus = suspicious([ln for ln in merged if id(ln) not in old])
                    zh = zh + recheck(sus, merged + raw + raw2)
                job.mark("第二遍识别")
                final = group_blocks(english_lines(merged, zh))
                job.finish(final, early)
            if not self._current(gen):
                return
            if not final:  # 没有英文：什么都不显示
                log(f"没有可翻译的英文（识别出 {len(merged)} 行，其中 {len(zh)} 行复查为中文）")
                self._quiet_hide(gen)
                return
            log(job.summary(final))
            if not self.results_shown:
                if job.err:
                    self._error(job, f"机翻失败：{job.err}")
                else:
                    self._quiet_hide(gen)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            log(f"出错了：{type(e).__name__}: {e}")
            self._error(job, f"出错了：{e or type(e).__name__}")
        finally:
            with self.lock:
                if self.busy_gen == gen:
                    self.busy_gen = 0

    def _first_pass_done(self, gen: int, tasks: list) -> None:
        from concurrent.futures import wait

        wait(tasks)
        with self.lock:
            if self._current(gen):
                self.first_done = True


class _Job:
    """一次按键里的翻译和显示。"""

    def __init__(self, desktop: Desktop, gen: int):
        self.d, self.gen = desktop, gen
        self.t0 = time.perf_counter()
        self.img = self.rect = self.pos = None
        self.ref: list = []  # 第一遍识别出的全部英文行：判断粗体时拿来比较的"这一屏的典型文字"
        self.err = ""
        self.marks: list[str] = []
        self.outs: dict[str, str] = {}  # 原文 → 译文（"" = 和原文相同）；失败的不记
        self.early: list = []  # 第一遍显示过的 (块, Item 或 None)
        self._cache: dict = {}  # 每行的 (背景色, 文字颜色, 笔画粗细)，各组共用
        self._style_lock = threading.Lock()

    def mark(self, name: str) -> None:
        self.marks.append(f"{name} {int((time.perf_counter() - self.t0) * 1000)}")

    def summary(self, blocks) -> str:
        outs = [self.outs.get(b.text) for b in blocks]
        failed = sum(o is None for o in outs)
        return (f"{len(blocks)} 块：显示 {sum(bool(o) for o in outs)}，与原文相同 {outs.count('')}，失败 {failed}"
                f"{'（' + self.err + '）' if failed and self.err else ''}；从按下算起(ms)：{'  '.join(self.marks)}")

    # ---- 样式：都从截图里取，让译文看起来就是原文变了 ----
    def _line_style(self, ln) -> tuple:
        from .layout import border_color, ink_stats

        got = self._cache.get(id(ln))
        if got is None:
            px = self.img.load()
            bg = border_color(lambda i, j: px[i, j], self.img.size, ln.box)
            got = self._cache[id(ln)] = (bg, *ink_stats(self.img, ln.box, bg))
        return got

    def prepare_styles(self) -> None:
        """等译文的时候先把颜色取好。"""
        with self._style_lock:
            for ln in self.ref:
                if not self.d._current(self.gen):
                    return
                self._line_style(ln)

    def styles(self, blocks) -> list[tuple]:
        """每块的 (行位和背景色, 文字颜色, 是否粗体)。"""
        from statistics import median

        from .layout import bold_flags

        with self._style_lock:
            ref = [(self._line_style(ln)[2], ln.em) for ln in self.ref]
            out = []
            for b in blocks:
                st = [self._line_style(ln) for ln in b.lines]
                fg = tuple(int(median(s[1][i] for s in st)) for i in range(3))
                # 各组都和同一批行比较：先显示的和后补上的，粗细判断才一致
                bold = bold_flags([(s[2], ln.em) for s, ln in zip(st, b.lines)], ref)
                out.append(([(ln.box, s[0]) for ln, s in zip(b.lines, st)], fg, sum(bold) * 2 > len(bold)))
        return out

    def _items(self, blocks) -> list:
        """每块一个 Item；没有译文、或译文和原文相同的是 None。"""
        from .overlay import Item

        items = []
        for b, (slots, fg, bold) in zip(blocks, self.styles(blocks)):
            out = self.outs.get(b.text)
            items.append(Item(slots, out, fg, bold, b.em) if out else None)
        return items

    # ---- 翻译和显示 ----
    def register(self, blocks) -> list:
        """记下第一遍要显示的块，供 finish 比较。"""
        mine = [[b, None] for b in blocks]
        self.early += mine
        return mine

    def show(self, blocks, mine: list | None = None) -> None:
        """翻译这些块，哪批先好先显示哪批（追加）。mine：register 的返回值，显示出来的 Item 记在里面。"""
        if not blocks or not self.d._current(self.gen):
            return

        def on_part(idx: list[int], outs: list[str | None]) -> None:
            if not self.d._current(self.gen):
                return
            part = [blocks[i] for i in idx]
            for b, out in zip(part, outs):
                if out is not None:
                    out = out.strip()
                    self.outs[b.text] = "" if out == b.text.strip() else out
            items = self._items(part)
            if mine:
                for i, it in zip(idx, items):
                    mine[i][1] = it
            self._put([it for it in items if it], replace=False)

        err = self.d.translate([b.text for b in blocks], on_part)
        self.err = self.err or err

    def finish(self, final, early_tasks: list) -> None:
        """第二遍识别之后。新认出的块直接补上，不用等第一遍里还没回来的。
        只有第一遍显示的块被更正了（合并、换了读法、复查为中文），才整体重画一次。"""
        key = lambda b: (b.text, round(b.box.x0), round(b.box.y0))  # noqa: E731
        before = {key(b) for b, _ in self.early}
        shown_lines = [ln.box for b, _ in self.early for ln in b.lines]
        fresh = [b for b in final if key(b) not in before]
        # 和第一遍的块重叠的（更正）要等最后一起换，不能叠着画
        clash = [b for b in fresh if any(ln.box.overlap_area(o) > 0 for ln in b.lines for o in shown_lines)]
        clashed = {id(b) for b in clash}
        self.show([b for b in fresh if id(b) not in clashed])
        if clash:
            def keep(idx, outs):
                for i, out in zip(idx, outs):
                    if out is not None:
                        out = out.strip()
                        self.outs[clash[i].text] = "" if out == clash[i].text.strip() else out

            err = self.d.translate([b.text for b in clash], keep)  # 前面有别的句子失败过也照样要翻
            self.err = self.err or err
        for f in early_tasks:
            f.result()
        if not clash and before <= {key(b) for b in final}:
            return  # 第一遍显示的都没变：不重画，画面不闪
        items = self._items(final)
        result = [it for it in items if it]
        for b in final:
            if b.text not in self.outs:  # 更正后的这块没翻成：保留第一遍已经显示的译文
                result += [it for eb, it in self.early if it and any(
                    ln.box.overlap_area(o.box) > 0 for ln in eb.lines for o in b.lines)]
        if not result:  # 更正之后没有要显示的了：整个撤掉，别留一个看不见的遮罩吃掉下一次按键
            if self.d.results_shown:
                self.d._quiet_hide(self.gen)
            return
        self._put(result, replace=True)
        self.mark("更正")

    def _put(self, items: list, replace: bool) -> None:
        d = self.d
        if not items:
            return
        with d.lock:
            if not d._current(self.gen):
                return
            first = not d.results_shown
            if first:
                d.results_shown, d.shown_time = True, float("inf")  # 画完才开始计时，见 painted
            d.overlay.show(self.gen, self.rect, items, add=not first and not replace,
                           done=self._painted if first else None)

    def _painted(self) -> None:
        # 在遮罩线程里调用；不拿 d.lock，免得互相等
        if self.d._current(self.gen):
            self.d.shown_time = time.monotonic()
        self.mark("首批译文上屏")


def start(enabled: Callable[[], bool], translate: Translate, warm: Callable[[], None] = lambda: None) -> Desktop | None:
    """Windows 上启动桌面遮罩；其他系统或依赖缺失时返回 None（不影响浏览器翻译）。"""
    if sys.platform != "win32":
        return None
    try:
        d = Desktop(enabled, translate, warm)
        d.start()
        log("桌面遮罩已就绪：浏览器不在前台时按住 Ctrl+Shift+Space")
        return d
    except Exception as e:  # noqa: BLE001
        log(f"桌面遮罩没有启动：{e}")
        return None
