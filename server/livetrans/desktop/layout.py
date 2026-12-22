"""OCR 结果 → 要翻译的块。纯逻辑，不依赖 Windows，便于测试。

- 一行里隔得很远的词（两栏、工具栏两端）拆成两段
- 落在中文区域里的英文识别结果丢掉（英文识别器会把汉字认成 "%-gAj" 这种乱码）
- 上下挨着、行高相近、左对齐（或居中对齐）的行拼成一段整体翻译；短行（菜单项、按钮）各自成块
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from statistics import median


@dataclass
class Box:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    def union(self, o: "Box") -> "Box":
        return Box(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    def overlap_area(self, o: "Box") -> float:
        w = min(self.x1, o.x1) - max(self.x0, o.x0)
        h = min(self.y1, o.y1) - max(self.y0, o.y0)
        return w * h if w > 0 and h > 0 else 0.0


@dataclass
class Word:
    text: str
    box: Box


@dataclass
class Line:
    """一行词。建好之后不再改动 words（下面这些量只算一次）。"""
    words: list[Word]

    @cached_property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @cached_property
    def box(self) -> Box:
        b = self.words[0].box
        for w in self.words[1:]:
            b = b.union(w.box)
        return b

    @cached_property
    def height(self) -> float:
        return max(w.box.h for w in self.words)

    @cached_property
    def em(self) -> float:
        """估计字号（像素）。OCR 给的是每个词的墨迹高度，取决于有没有上伸 / 下伸字母：
        "Paste" 没有下伸部分，比同字号的 "Help" 矮三分之一。按字母构成换算回字号再取中位数。"""
        ests = []
        for w in self.words:
            t = w.text.strip(".,:;!?()[]{}\"'“”‘’")
            if not t:
                continue
            asc = any(c in _ASC or c.isupper() or c.isdigit() for c in t)
            desc = any(c in _DESC for c in t)
            ests.append(w.box.h / (0.95 if asc and desc else 0.72 if asc or desc else 0.52))
        return median(ests) if ests else self.height

    @cached_property
    def char_width(self) -> float:
        """平均字宽：区分标题和正文（行高接近时字宽差得多）。"""
        return sum(w.box.w for w in self.words) / max(1, sum(len(w.text) for w in self.words))


@dataclass
class Block:
    lines: list[Line] = field(default_factory=list)

    @property
    def box(self) -> Box:
        b = self.lines[0].box
        for ln in self.lines[1:]:
            b = b.union(ln.box)
        return b

    @property
    def em(self) -> float:
        return median(ln.em for ln in self.lines)

    @property
    def text(self) -> str:
        out = self.lines[0].text
        for ln in self.lines[1:]:
            nxt = ln.text
            # 行尾连字符断词：valida- / tion → validation
            if re.search(r"[A-Za-z]{2}-$", out) and nxt[:1].islower():
                out = out[:-1] + nxt
            else:
                out += " " + nxt
        return out


_ASC = set("bdfhklt")
_DESC = set("gjpqy")
GAP_SPLIT = 0.6  # 词间距超过行高的这么多倍就拆开（句中空格最多约 0.45 倍；菜单项之间约 0.7 倍以上）
CJK_NEAR = 0.6  # 同一行里离汉字不到这么多倍字号，才算夹在中文句子里（句中空格约 0.3 倍）
CJK_OVERLAP = 0.4  # 英文行有这么大比例的面积落在中文区域里就丢掉
_CJK = re.compile(r"[㐀-鿿豈-﫿぀-ヿ가-힯　-〿＀-￯]")
_WORDISH = re.compile(r"^[(\[\"'“‘]*[A-Za-z][A-Za-z'’\-]*[)\]\"'”’.,:;!?…]*$")


def _trim(words: list[Word]) -> list[Word]:
    """去掉行首行尾没有字母数字的词：图标、项目符号常被认成 "-"、"•"。"""
    alnum = [i for i, w in enumerate(words) if any(c.isalnum() for c in w.text)]
    return words[alnum[0] : alnum[-1] + 1] if alnum else []


def _mono_pitch(words: list[Word]) -> float:
    """等宽字体（终端、代码编辑器）返回每个字符的宽度，否则返回 0。

    等宽字体的空格和字母一样宽，词间距看起来像菜单项之间的空隙，要另算。"""
    pitch = [(b.box.x0 - a.box.x0) / (len(a.text) + 1) for a, b in zip(words, words[1:])]
    widths = [w.box.w / len(w.text) for w in words if len(w.text) >= 3]
    if len(pitch) < 3 or not widths:
        return 0.0
    m = median(pitch)
    steady = sum(abs(p - m) <= 0.1 * m for p in pitch) >= 0.7 * len(pitch)
    return m if steady and median(widths) >= 0.9 * m else 0.0


def _short_mono_pitch(words: list[Word], known: list[float]) -> float:
    """两三个词的短行自己看不出是不是等宽字体：和同屏已知的等宽字宽（known）对得上就算。"""
    pitch = [(b.box.x0 - a.box.x0) / (len(a.text) + 1) for a, b in zip(words, words[1:])]
    if not pitch:
        return 0.0
    return next((m for m in known if all(abs(p - m) <= 0.1 * m for p in pitch)), 0.0)


def split_line(words: list[Word], known_mono: list[float] = []) -> list[Line]:  # noqa: B006 只读
    words = _trim(words)
    if not words:
        return []
    mono = _mono_pitch(words) or _short_mono_pitch(words, known_mono)
    limit = max(GAP_SPLIT * max(w.box.h for w in words), 1.8 * mono)
    out, cur = [], [words[0]]
    for prev, w in zip(words, words[1:]):
        if w.box.x0 - prev.box.x1 > limit:
            out.append(Line(cur))
            cur = []
        cur.append(w)
    out.append(Line(cur))
    return [Line(t) for t in (_trim(ln.words) for ln in out) if t]


def merge_lines(*passes: list[Line]) -> list[Line]:
    """合并几遍识别的结果（都先按大空隙拆开）。前面的优先；后面的只用来：

    - 补上前面完全没认出来的片段
    - 换掉前面只认出一部分的片段（"selected" → "3 items selected"）
    """
    row = 40  # 按高度分桶，只和附近的行比较
    mono = [m for lines in passes for ln in lines if (m := _mono_pitch(ln.words))]
    buckets: dict[int, list[int]] = {}
    out: list[Line | None] = []
    for lines in passes:
        for raw in lines:
            parts = split_line(raw.words, mono)
            if len(parts) == 1 and parts[0].words == raw.words:
                parts = [raw]  # 不用拆就保留原对象：调用方靠它认出"这一行处理过了"
            for ln in parts:
                b = ln.box
                rows = range(int(b.y0 // row), int(b.y1 // row) + 1)
                hits = []
                for i in {i for k in rows for i in buckets.get(k, ())}:
                    o = out[i]
                    if o and b.overlap_area(o.box) > 0.15 * min(b.w * b.h, o.box.w * o.box.h):
                        hits.append(o)
                if hits:
                    covered = all(b.overlap_area(o.box) > 0.7 * o.box.w * o.box.h for o in hits)
                    if not covered or len(ln.text) < 1.25 * sum(len(o.text) for o in hits) or not looks_english(ln.text):
                        continue
                    out = [None if any(o is h for h in hits) else o for o in out]
                for k in rows:
                    buckets.setdefault(k, []).append(len(out))
                out.append(ln)
    return [ln for ln in out if ln]


def looks_english(text: str) -> bool:
    if _CJK.search(text):
        return False
    tokens = text.split()
    if not tokens or sum(c.isascii() and c.isalpha() for c in text) < 2:
        return False
    wordish = sum(1 for t in tokens if _WORDISH.match(t))
    return wordish / len(tokens) >= 0.5 and any(sum(c.isalpha() for c in t) >= 2 for t in tokens)


# 中文识别器常把英文的 l、- 认成这些"汉字"，不能据此判断那一行是中文
_FAKE_CJK = set("丨一丶亅乚丿")


def cjk_boxes(zh_lines: list[Line]) -> list[Box]:
    """中文识别结果里真正的中文行（至少两个汉字）里，汉字的位置。"""
    out = []
    for ln in zh_lines:
        real = [w for w in ln.words if _CJK.search(w.text) and not set(w.text) <= _FAKE_CJK]
        if sum(len(_CJK.findall(w.text)) for w in real) >= 2:
            out += [w.box for w in real]
    return out


def _in_chinese(ln: Line, zh: list[Box]) -> bool:
    """这段英文压在汉字上，或者同一行左右紧挨着汉字（英文识别器常常直接跳过汉字，只留下中间的英文）。

    只看紧挨着的：隔开一些的是界面上另一个中文标签，这段英文仍然要翻译。"""
    b, d = ln.box, CJK_NEAR * ln.em
    near = Box(b.x0 - d, b.y0, b.x1 + d, b.y1)
    for z in zh:
        if any(w.box.overlap_area(z) / max(w.box.w * w.box.h, 1.0) >= CJK_OVERLAP for w in ln.words):
            return True
        v = min(b.y1, z.y1) - max(b.y0, z.y0)  # 竖直方向重叠：同一行
        if v >= 0.5 * min(b.h, z.h) and near.overlap_area(z) > 0:
            return True
    return False


def english_lines(lines: list[Line], zh_lines: list[Line]) -> list[Line]:
    """留下要翻译的行：去掉不像英文的，以及压在汉字上、夹在中文句子里的。lines 是 merge_lines 拆好的行。

    后者包括英文识别器把汉字认成的乱码，也包括中文句子里夹的英文关键字
    （"运行 az deployment 命令"）：那一行本来就是中文，不需要翻译。
    """
    zh = cjk_boxes(zh_lines)
    return [ln for ln in lines if looks_english(ln.text) and not _in_chinese(ln, zh)]


def _continues(prev: Line, line: Line) -> bool:
    """line 能不能接在 prev 后面组成同一段。"""
    h = max(prev.height, line.height)
    gap = line.box.y0 - prev.box.y1
    if not -0.3 * h <= gap <= 1.0 * h:
        return False
    if len(prev.words) < 4:  # 短行（菜单项、按钮、标题）不往下拼
        return False
    if re.search(r"[.!?:。！？：]['\"”’)]*$", prev.text):  # 上一行已经是完整的句子
        return False
    if min(prev.height, line.height) / h < 0.7:
        return False
    cw = (prev.char_width, line.char_width)
    if min(cw) / max(cw) < 0.8:  # 字号不同：标题和正文
        return False
    pb, lb = prev.box, line.box
    left = abs(lb.x0 - pb.x0) <= 1.5 * h
    center = abs((lb.x0 + lb.x1) / 2 - (pb.x0 + pb.x1) / 2) <= 1.5 * h
    return left or center


def group_blocks(lines: list[Line]) -> list[Block]:
    blocks: list[Block] = []
    for line in sorted(lines, key=lambda ln: (ln.box.y0, ln.box.x0)):
        best, best_gap = None, None
        for b in blocks:
            last = b.lines[-1]
            if _continues(last, line):
                gap = line.box.y0 - last.box.y1
                if best_gap is None or gap < best_gap:
                    best, best_gap = b, gap
        if best:
            best.lines.append(line)
        else:
            blocks.append(Block([line]))
    return blocks


def border_color(pixels, size: tuple[int, int], box: Box, pad: int = 3) -> tuple[int, int, int]:
    """取框外一圈像素的中位色作为背景色。pixels(x, y) -> (r, g, b)。"""
    w, h = size
    x0, y0 = max(int(box.x0) - pad, 0), max(int(box.y0) - pad, 0)
    x1, y1 = min(int(box.x1) + pad, w - 1), min(int(box.y1) + pad, h - 1)
    pts = []
    step = max(1, (x1 - x0) // 24)
    for x in range(x0, x1 + 1, step):
        pts += (pixels(x, y0), pixels(x, y1))
    step = max(1, (y1 - y0) // 8)
    for y in range(y0, y1 + 1, step):
        pts += (pixels(x0, y), pixels(x1, y))
    if not pts:
        return (255, 255, 255)
    mid = len(pts) // 2
    r, g, b = zip(*pts)
    return (sorted(r)[mid], sorted(g)[mid], sorted(b)[mid])


_INK_MIN = 80  # 和背景差这么多才算墨迹
_INK = bytes(1 if d > _INK_MIN else 0 for d in range(256))


def text_color(bg: tuple[int, int, int]) -> tuple[int, int, int]:
    lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    return (24, 24, 27) if lum > 140 else (244, 244, 245)


def ink_stats(img, box: Box, bg: tuple[int, int, int]) -> tuple[tuple[int, int, int], float]:
    """原文的文字颜色，以及笔画粗细（横向连续墨迹的中位长度，用来判断粗体）。img 是 RGB 的 PIL 图。"""
    from PIL import Image, ImageChops

    # 看中间二十来个字母就够了，长行不用全扫（取中间：开头常有 "Error:" 这类彩色前缀）；竖直方向约取 12 行
    x0, y0 = max(0, int(box.x0), int((box.x0 + box.x1) / 2 - 6 * box.h)), max(0, int(box.y0))
    x1, y1 = min(img.width, int(box.x1), x0 + int(12 * box.h)), min(img.height, int(box.y1))
    if x1 <= x0 or y1 <= y0:
        return text_color(bg), 0.0
    crop = img.crop((x0, y0, x1, y1))
    r, g, b = ImageChops.difference(crop, Image.new("RGB", crop.size, bg)).split()
    dist = ImageChops.lighter(ImageChops.lighter(r, g), b).tobytes()  # 每个像素离背景多远
    pix = crop.tobytes()
    w, ystep = crop.width, max(1, int(box.h / 12))
    runs, ink = [], []
    for y in range(0, crop.height, ystep):
        row = dist[y * w : (y + 1) * w]
        runs += [len(run) for run in row.translate(_INK).split(b"\0") if run]
        ink += [(d, y * w + x) for x, d in enumerate(row) if d > _INK_MIN]
    if not ink:
        return text_color(bg), 0.0
    ink = ink[:: len(ink) // 400 + 1]  # 几百个点足够
    ink.sort(reverse=True)
    core = [i * 3 for _, i in ink[: len(ink) // 2 + 1]]  # 离背景最远的一半：笔画中心，不是抗锯齿边缘
    fg = tuple(sorted(pix[i + c] for i in core)[len(core) // 2] for c in range(3))
    return fg, float(median(runs))  # type: ignore[return-value]


def bold_flags(strokes: list[tuple[float, float]], ref: list[tuple[float, float]] | None = None) -> list[bool]:
    """strokes: 每行 (笔画粗细, 字号)。笔画相对字号明显比这一屏（ref）的典型文字粗，才算粗体（标题）。"""
    valid = [(s, e) for s, e in (ref or strokes) if s > 0 and e > 0]
    if len(valid) < 3:
        return [False] * len(strokes)
    med_s = median(s for s, _ in valid)
    med_r = median(s / e for s, e in valid)
    return [s > 0 and e > 0 and s >= 1.5 * med_s and s / e >= 1.4 * med_r for s, e in strokes]


_JUNK_CHARS = set("*|±§¶¤")


def _junk(token: str) -> bool:
    """英文识别器把汉字认成的乱码：带非 ASCII 字母（Å、ö、ä…）或怪符号。"""
    return any(ord(c) > 127 or c in _JUNK_CHARS for c in token)


def suspicious_lines(en_lines: list[Line], pixels, size: tuple[int, int]) -> list[Line]:
    """需要用中文识别器复查的行：可能是中文、或中文句子里夹的英文。

    - 行里有乱码词（汉字被认成 "FFDÅfiöJ"、"i*fi"）
    - 行的左右紧挨着有墨迹（旁边可能是被跳过的汉字："运行 az deployment 命令"）

    本来就不像英文、不会翻译的行不用查。
    """
    w, h_img = size
    out = []
    for ln in en_lines:
        if not looks_english(ln.text):
            continue
        b, h = ln.box, ln.height
        sus = any(_junk(wd.text) for wd in ln.words)
        if not sus:
            bg = border_color(pixels, size, b)
            y0, y1 = int(b.y0 + 0.2 * h), int(b.y1 - 0.2 * h)
            for xa, xb in ((b.x0 - 1.5 * h, b.x0 - 0.25 * h), (b.x1 + 0.25 * h, b.x1 + 1.5 * h)):
                xa, xb = max(0, int(xa)), min(w - 1, int(xb))
                ink = total = 0
                for y in range(max(0, y0), min(h_img - 1, y1) + 1, 2):
                    for x in range(xa, xb + 1, 2):
                        p = pixels(x, y)
                        total += 1
                        if max(abs(p[0] - bg[0]), abs(p[1] - bg[1]), abs(p[2] - bg[2])) > 80:
                            ink += 1
                if total and ink / total > 0.04:
                    sus = True
                    break
        if sus:
            out.append(ln)
    return out


def _recheck_box(ln: Line) -> Box:
    """复查一行时要看的区域：左右多看 4 倍行高，把旁边的汉字也包进来。"""
    b, h = ln.box, ln.height
    return Box(b.x0 - 4 * h, b.y0 - 0.3 * h, b.x1 + 4 * h, b.y1 + 0.3 * h)


def recheck_boxes(suspects: list[Line], lines: list[Line]) -> list[Box]:
    """可疑行要复查的区域。同一行上挨着的其他片段（lines）一起裁进来：

    只裁一小段的话，中文识别器看不到整句，常把夹在中文句子里的英文放过去。"""
    near = [(o.box, _recheck_box(o), o.height) for o in lines]
    out: list[Box] = []
    for ln in sorted(suspects, key=lambda t: -t.box.w):
        own = ln.box
        if any(b.overlap_area(own) >= 0.9 * own.w * own.h and b.h <= 3.2 * ln.height for b in out):
            continue  # 已经包在前面的区域里
        # 只并字号相近的：和旁边的大标题裁在一起，会按大字缩小，小字就认不出来了
        row = [r for b, r, h in near
               if h <= 2 * ln.height and min(b.y1, own.y1) - max(b.y0, own.y0) >= 0.5 * min(b.h, own.h)]
        box, grown = _recheck_box(ln), True
        while grown:
            grown = False
            for r in row:
                if r.x0 <= box.x1 and r.x1 >= box.x0 and (r.x0 < box.x0 or r.x1 > box.x1):
                    box, grown = box.union(r), True
        out.append(box)
    return out
