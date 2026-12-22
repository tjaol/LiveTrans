"""遮罩窗口：置顶、透明、鼠标穿透、不抢焦点。tkinter 跑在自己的线程里，其他线程通过队列下指令。

每条指令带 gen（第几次按快捷键）；clear(gen) 之后，比它旧的指令一律丢弃，避免松开后旧结果又冒出来。
"""
from __future__ import annotations

import queue
import re
import threading
from dataclasses import dataclass
from statistics import median

from .layout import Box

KEY = "#010203"  # 透明色：画布上这个颜色的地方完全透明
FONT = "Microsoft YaHei UI"
MIN_PX, MAX_PX = 11, 96
_TOKENS = re.compile(r"[A-Za-z0-9_\-.:/@#'’%+=~]+|\s+|.", re.S)
_COMMON = ("的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所"
           "民得经十三之进着等部度家电力里如水化高自二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社"
           "义事平形相全表间样与关各重新线内数正心反你明看原又么利比或但质气第向道命此变条只没结解问意建月公无系军很情者最立代想已通并提"
           "直题党程展五果料象员革位入常文总次品式活设及管特件长求老头基资边流路级少图山统接知较将组见计别她手角期根论运农指几九区强放决"
           "西被干做必战先回则任取据处队南给色光门即保治北造百规热领七海口东导器压志世金增争济阶油思术极交受联什认六共权收证改清己美再采"
           "转更单风切打白教速花带安场身车例真务具万每目至达走积示议声报斗完类八离华名确才科张信马节话米整空元况今集温传土许步群广石记需"
           "段研界拉林律叫且究观越织装影算低持音众书布复容儿须际商非验连断深难近矿千周委素技备半办青省列习响约支般史感劳便团往酸历市克何"
           "除消构府称太准精值号率族维划选标写存候毛亲快效斯院查江型眼王按格养易置派层片始却专状育厂京识适属圆包火住调满县局照参红细引听"
           "该铁价严，。：；、！？（）")


def _warm_list() -> list[tuple[int, str, str]]:
    """最常见的界面字号先来；标题才用的粗体放最后。"""
    sizes = sorted(range(13, 37), key=lambda px: abs(px - 27))
    parts = [_COMMON[i : i + 60] for i in range(0, len(_COMMON), 60)]
    return [(px, weight, t) for weight in ("normal", "bold") for px in sizes for t in parts]


_NO_LINE_START = set("，。、；：！？）」』”’》〉】,.;:!?)")


@dataclass
class Item:
    """一块译文。slots：原文每一行的位置和该行的背景色；译文按这些行位排，排不下才往下延伸。"""
    slots: list[tuple[Box, tuple[int, int, int]]]
    text: str
    fg: tuple[int, int, int]
    bold: bool
    em: float  # 原文字号（像素）


def _hex(c: tuple[int, int, int]) -> str:
    s = "#%02x%02x%02x" % c
    return "#020304" if s == KEY else s


class Overlay(threading.Thread):
    def __init__(self) -> None:
        super().__init__(name="livetrans-overlay", daemon=True)
        self.q: queue.Queue = queue.Queue()
        self.min_gen = 0  # 这个编号及更早的指令作废
        self.rect = None  # 现在盖在屏幕上的位置；None = 藏着
        self.ready = threading.Event()
        self.error: str | None = None

    # ---- 其他线程调用 ----
    def status(self, gen: int, rect, pos, text: str) -> None:
        self.q.put(("status", gen, rect, pos, text))

    def show(self, gen: int, rect, items: list[Item], add: bool = False, done=None) -> None:
        """add=True：在已有译文上追加（机翻分批返回）。done：真正画到屏幕上之后调用（统计耗时用）。"""
        self.q.put(("show", gen, rect, items, add, done))

    def clear(self, gen: int, wait: bool = False) -> None:
        self.min_gen = max(self.min_gen, gen)  # 立刻生效：正在画的也会中途停下
        done = threading.Event() if wait else None
        self.q.put(("clear", gen, done))
        if done:
            done.wait(1)

    def ensure_clear(self, gen: int) -> None:
        """截图之前调用：确认上一次的译文 / 提示已经从屏幕上消失，免得截到自己。不要在快捷键线程里调用。"""
        if self.rect is None and self.q.empty():
            return
        self.clear(gen, wait=True)
        self.w.flush_screen()

    def stop(self) -> None:
        self.q.put(("quit",))

    # ---- Tk 线程 ----
    def run(self) -> None:
        try:
            import tkinter as tk

            from . import winapi as w

            self.root = root = tk.Tk()
            root.withdraw()
            root.overrideredirect(True)
            root.configure(bg=KEY)
            root.attributes("-topmost", True)
            root.attributes("-transparentcolor", KEY)
            self.canvas = tk.Canvas(root, bg=KEY, highlightthickness=0, bd=0)
            self.canvas.pack(fill="both", expand=True)
            root.geometry("1x1+-32000+-32000")
            before = w.GetForegroundWindow()
            root.deiconify()
            root.update()
            self.hwnd = w.GetParent(root.winfo_id()) or root.winfo_id()
            w.make_overlay_window(self.hwnd)
            w.give_back_focus(self.hwnd, before)
            self.w = w
            self._fonts: dict = {}
            self._widths: dict = {}
            self._warm_up()
        except Exception as e:  # noqa: BLE001
            self.error = f"遮罩窗口创建失败：{e}"
            self.ready.set()
            return
        self.ready.set()
        root.after(15, self._poll)
        root.after(500, self._warm_glyphs, _warm_list())
        root.mainloop()

    def _poll(self) -> None:
        try:
            while True:
                cmd = self.q.get_nowait()
                if cmd[0] == "quit":
                    self.root.destroy()
                    return
                try:
                    self._do(cmd)
                except Exception:  # noqa: BLE001 一条指令出错不能让遮罩线程停摆
                    import traceback

                    traceback.print_exc()
        except queue.Empty:
            pass
        self.root.after(15, self._poll)

    def _do(self, cmd) -> None:
        kind, gen = cmd[0], cmd[1]
        if kind == "clear":
            self.min_gen = max(self.min_gen, gen)
            self.canvas.delete("all")
            self._place(None)
            if cmd[2]:
                self.root.update_idletasks()
                cmd[2].set()
            return
        if gen <= self.min_gen:
            return  # 已经松开 / 取消了
        if kind == "status":
            _, _, rect, pos, text = cmd
            self._place(rect)
            self._status(rect, pos, text)
        elif kind == "show":
            _, _, rect, items, add, done = cmd
            self._place(rect)
            try:
                if not add:
                    self.canvas.delete("all")
                for it in items:
                    if gen <= self.min_gen:
                        return  # 画到一半被取消
                    self._draw(it, rect)
                # 用 update 而不是 update_idletasks：后者只改窗口大小、不画内容，整块屏幕会先黑一下
                self.root.update()
            finally:
                if done:
                    done()

    def _place(self, rect) -> None:
        if rect == self.rect:
            if rect is not None:  # 前台程序被激活时可能盖到我们上面：每次显示都重新置顶
                l, t, r, b = rect
                self.w.place_topmost(self.hwnd, l, t, r - l, b - t)
            return
        self.rect = rect
        if rect is None:
            self.w.place_topmost(self.hwnd, -32000, -32000, 1, 1)
        else:
            l, t, r, b = rect
            self.w.place_topmost(self.hwnd, l, t, r - l, b - t)
            self.canvas.configure(width=r - l, height=b - t)

    def _status(self, rect, pos, text: str) -> None:
        self.canvas.delete("status")
        l, t, r, b = rect
        x, y = pos[0] - l + 18, pos[1] - t + 20
        tid = self.canvas.create_text(x + 10, y + 6, anchor="nw", text=f"LiveTrans · {text}",
                                      font=(FONT, -14), fill="#f4f4f5", tags="status")
        x0, y0, x1, y1 = self.canvas.bbox(tid)
        # 别超出屏幕
        dx = min(0, (r - l) - (x1 + 10)) if x1 + 10 > r - l else 0
        dy = min(0, (b - t) - (y1 + 6)) if y1 + 6 > b - t else 0
        self.canvas.move(tid, dx, dy)
        rid = self.canvas.create_rectangle(x0 - 10 + dx, y0 - 6 + dy, x1 + 10 + dx, y1 + 6 + dy,
                                           fill="#27272a", outline="#3b6fe0", width=1, tags="status")
        self.canvas.tag_lower(rid, tid)

    def _font(self, px: int, weight: str) -> tuple:
        """(字体, 行高)，建一次就留着。"""
        import tkinter.font as tkfont

        key = (px, weight)
        if key not in self._fonts:
            font = tkfont.Font(root=self.root, family=FONT, size=-px, weight=weight)
            self._fonts[key] = (font, font.metrics("linespace"))
        return self._fonts[key]

    def _measure(self, text: str, px: int, weight: str) -> int:
        """文字宽度。一屏要量几千次，每次都要进 Tk，所以记下量过的。"""
        if len(text) == 1 and "一" <= text <= "龥":
            return px  # 汉字都是方的，不用问 Tk
        key = (text, px, weight)
        w = self._widths.get(key)
        if w is None:
            if len(self._widths) > 20000:
                self._widths.clear()
            w = self._widths[key] = self._font(px, weight)[0].measure(text)
        return w

    def _warm_up(self) -> None:
        """第一次用某个字体要从磁盘加载（约 1 秒），启动时先画一次，别让第一次按快捷键来等。"""
        for weight in ("normal", "bold"):
            self.canvas.create_text(0, 0, anchor="nw", text="预热 Aa", font=self._font(32, weight)[0])
        self._place((-20000, -20000, -16160, -17840))  # 屏幕外撑到 4K 大小：第一次分配这么大的窗口也要半秒多
        self.root.update()
        self.canvas.delete("all")
        self._place(None)

    def _warm_glyphs(self, todo: list[tuple[int, str, str]]) -> None:
        """闲着的时候把常用字的字形分小段载入（每段约几十毫秒），不耽误显示译文。"""
        if todo:
            if self.rect is None and self.q.empty():
                px, weight, text = todo.pop(0)
                self._font(px, weight)[0].measure(text)
            self.root.after(40, self._warm_glyphs, todo)

    def _wrap(self, text: str, px: int, width: float, weight: str = "normal") -> list[str]:
        """自己折行：Tk 只在空格处换行，整句中文会被当成一个词挤到下一行。
        英文单词、数字、路径不拆开；句末标点不放在行首。"""
        lines, cur, cur_w = [], "", 0
        for tok in _TOKENS.findall(text):
            tw = self._measure(tok, px, weight)
            if cur and cur_w + tw > width and not tok.isspace() and tok not in _NO_LINE_START:
                lines.append(cur.rstrip())
                cur, cur_w = ("", 0) if tok.isspace() else (tok, tw)
                continue
            if not cur and tok.isspace():
                continue
            cur, cur_w = cur + tok, cur_w + tw
        if cur:
            lines.append(cur.rstrip())
        return lines

    def _draw(self, it: Item, rect) -> None:
        """看起来像原文直接变成了中文：底板用原背景色、不描边、只盖原文那几行；
        文字用原文的颜色和粗细，一行对一行排在原来的行位上，行距和原文相同。"""
        c = self.canvas
        boxes = [b for b, _ in it.slots]
        x0 = min(b.x0 for b in boxes)
        width = max(b.x1 for b in boxes) - x0
        centers = [(b.y0 + b.y1) / 2 for b in boxes]
        pitch = median(b - a for a, b in zip(centers, centers[1:])) if len(centers) > 1 else it.em * 1.4
        weight = "bold" if it.bold else "normal"
        start = int(max(MIN_PX, min(MAX_PX, round(it.em * 0.95))))  # 和原文同字号
        floor = max(MIN_PX, int(start * 0.8))
        px = start
        while True:  # 行数超过原文时先稍微缩小字号，还不行就往下多占几行
            rows = self._wrap(it.text, px, width, weight)
            if len(boxes) == 1 and len(rows) > 1:
                # 单行的标签（菜单、按钮）：宁可往右多占一点也不折成两行（"File" → "文件" 会略宽）
                one = self._measure(it.text, px, weight)
                if one <= width * 2.5:
                    rows = [it.text]
            if len(rows) <= len(boxes) or px <= floor:
                break
            px -= 1
        font, text_h = self._font(px, weight)
        fg = _hex(it.fg)
        pad = 3
        for i in range(max(len(rows), len(boxes))):
            if i < len(boxes):
                box, bg = it.slots[i]
                cy = centers[i]
            else:
                box, bg = None, it.slots[-1][1]
                cy = centers[-1] + pitch * (i - len(boxes) + 1)
            row = rows[i] if i < len(rows) else ""
            tw = self._measure(row, px, weight) if row else 0
            px0, px1 = x0, x0 + tw
            py0, py1 = cy - text_h / 2, cy + text_h / 2
            if box is not None:
                px0, px1 = min(px0, box.x0), max(px1, box.x1)
                py0, py1 = min(py0, box.y0), max(py1, box.y1)
            c.create_rectangle(px0 - pad, py0 - pad / 2, px1 + pad, py1 + pad / 2, fill=_hex(bg), width=0)
        # 文字最后画，避免被下一行的底板盖住
        for i, row in enumerate(rows):
            cy = centers[i] if i < len(centers) else centers[-1] + pitch * (i - len(boxes) + 1)
            c.create_text(x0, cy, anchor="w", text=row, font=font, fill=fg)
