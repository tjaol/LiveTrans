"""Windows 自带 OCR（Windows.Media.Ocr），本地离线。

单个识别器只用一个核，4K 整屏要 1～2 秒。所以把屏幕切成几条横带、用多个识别器实例并行识别，快好几倍。

- 英文识别分两遍：原图一遍（快，先拿去翻译、显示），放大 1.25 倍再一遍补漏。两遍漏掉的字不一样，
  合起来连 12px 的小字也很少漏。（不能缩小：缩到一半时 20px 以下的字整片认不出来。）
- 横带之间留重叠，每行只归中心所在的那一带，切口处的半行字不会混进来。
- 中文识别器很慢，只用来复查"可疑"的行：把这些行裁下来拼成几张小图，也是并行。
- 同一个实例同时只能跑一个识别。两遍英文各用各的实例，可以和中文复查同时跑；同一遍不能重入（Desktop 里有锁）。
"""
from __future__ import annotations

import asyncio
import math
import os

from .layout import Box, Line, Word

PASSES = (1.0, 1.25)  # 英文识别的两遍：原图、放大
MANY_CORES = (os.cpu_count() or 4) >= 16
STRIPS = 8 if MANY_CORES else 4  # 每遍切成几条横带
STRIP_MIN = 270 if MANY_CORES else 400  # 横带至少这么高（像素），小屏幕少切几条
MARGIN = 80  # 横带上下多留的重叠（原图像素），要大于最大字号的一半
ZH_SHEETS = 8 if MANY_CORES else 4  # 中文复查并行几张


class OcrUnavailable(Exception):
    pass


def zh_scale(h: float) -> float:
    """中文复查时的缩放。h：行高（像素）。汉字笔画密，小字要放大才认得出来；很大的字缩小一点省时间。"""
    return 1.5 if h < 24 else 1.0 if h < 40 else 30 / h


def strip_spans(height: int) -> list[tuple[int, int, int, int]]:
    """横带切法：[(裁剪上边, 裁剪下边, 归属上边, 归属下边)]。"""
    n = max(1, min(STRIPS, height // STRIP_MIN))
    cuts = [round(k * height / n) for k in range(n + 1)]
    return [(max(0, a - MARGIN), min(height, b + MARGIN), a, b) for a, b in zip(cuts, cuts[1:])]


class Ocr:
    def __init__(self) -> None:
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine
        except ImportError as e:
            raise OcrUnavailable(f"缺少 OCR 组件（{e.name}），请在 server 目录运行：.venv\\Scripts\\python -m pip install -r requirements.txt") from e
        tags = [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
        en = next((t for t in tags if t.lower().startswith("en")), None)
        zh = next((t for t in tags if t.lower().startswith("zh")), None)

        def engines(tag: str | None, n: int) -> list:
            made = [OcrEngine.try_create_from_language(Language(tag)) for _ in range(n)] if tag else []
            return [e for e in made if e]

        self.en = engines(en or zh, STRIPS * len(PASSES))  # 没有英文识别器时用中文的代替
        self.zh = engines(zh, ZH_SHEETS) if en else []
        if not self.en:
            raise OcrUnavailable("系统没有安装英文 OCR：设置 → 时间和语言 → 语言 → 添加英语（含光学字符识别）")
        self.languages = [t for t in (en, zh) if t]

    def warm_up(self) -> None:
        """每个实例先跑一次：首次识别要加载模型，别让第一次按快捷键来等。"""
        from PIL import Image

        blank = Image.new("L", (200, 60), 255)
        self._recognize_all(self.en, [blank] * len(self.en))
        self._recognize_all(self.zh, [blank] * len(self.zh))

    @staticmethod
    def _bitmap(img):
        """识别只看明暗：用灰度图，数据量是彩色的四分之一。"""
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import Buffer

        data = img.convert("L").tobytes()
        buf = Buffer(len(data))
        buf.length = len(data)
        memoryview(buf)[:] = data
        return SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.GRAY8, img.width, img.height)

    def _recognize_all(self, engines: list, imgs: list) -> list:
        """并行识别多张图，一张用一个实例（图比实例多时分几轮）。"""
        async def one(engine, bitmap):
            return await engine.recognize_async(bitmap)

        async def batch(part):
            # 一张失败也要等其余的跑完再报错：否则实例还在忙，下一次识别会报 "already running"
            return await asyncio.gather(*(one(e, b) for e, b in zip(engines, part)), return_exceptions=True)

        out = []
        for i in range(0, len(imgs), len(engines) or 1):
            for r in asyncio.run(batch([self._bitmap(im) for im in imgs[i : i + len(engines)]])):
                if isinstance(r, BaseException):
                    raise r
                out.append(r)
        return out

    @staticmethod
    def _to_lines(res, size: tuple[int, int], scale: float = 1.0, dx: float = 0, dy: float = 0) -> list[Line]:
        """识别结果的坐标除以 scale 再加上 (dx, dy)，换回原截图坐标。size 是送去识别的那张图的大小。

        图里字少时识别器会误以为画面是斜的，返回"转正之后"的坐标；按它报告的角度转回来，否则译文会画歪。"""
        a = math.radians(getattr(res, "text_angle", None) or 0.0)
        cos, sin, mx, my = math.cos(a), math.sin(a), size[0] / 2, size[1] / 2
        out = []
        for line in res.lines:
            words = []
            for w in line.words:
                r = w.bounding_rect
                x, y = r.x, r.y
                if a:
                    ox, oy = r.x + r.width / 2 - mx, r.y + r.height / 2 - my
                    x = mx + ox * cos - oy * sin - r.width / 2
                    y = my + ox * sin + oy * cos - r.height / 2
                words.append(Word(w.text, Box(x / scale + dx, y / scale + dy,
                                              (x + r.width) / scale + dx, (y + r.height) / scale + dy)))
            if words:
                out.append(Line(words))
        return out

    def english(self, img, which: int) -> list[Line]:
        """整屏英文识别的第 which 遍（PASSES 的下标）。两遍的结果用 merge_lines 合并。"""
        from PIL import Image

        s = PASSES[which]
        gray = img.convert("L")
        spans = strip_spans(img.height)
        crops = []
        for top, bottom, _, _ in spans:
            c = gray.crop((0, top, gray.width, bottom))
            crops.append(c if s == 1 else c.resize((round(c.width * s), round(c.height * s)), Image.BICUBIC))
        # 识别器实例平分给各遍（实例创建失败时数量可能不足，至少留一个）
        engines = self.en[which :: len(PASSES)] or self.en[:1]
        out = []
        for res, c, (top, _, a, b) in zip(self._recognize_all(engines, crops), crops, spans):
            for ln in self._to_lines(res, c.size, s, 0, top):
                # 归属边界放宽几像素（两带识别出的位置略有出入），重复的由 merge_lines 去掉
                if a - 3 <= (ln.box.y0 + ln.box.y1) / 2 <= b + 3:
                    out.append(ln)
        return out

    def chinese_in(self, img, boxes: list[Box]) -> list[Line]:
        """只在这些区域里跑中文识别：裁下来竖着拼成几张图并行识别，再把坐标换回去。"""
        if not self.zh or not boxes:
            return []
        from PIL import Image, ImageOps, ImageStat

        gap = 12
        crops = []
        for b in boxes:
            x0, y0 = max(0, int(b.x0)), max(0, int(b.y0))
            x1, y1 = min(img.width, int(b.x1) + 1), min(img.height, int(b.y1) + 1)
            if x1 > x0 and y1 > y0:
                c = img.crop((x0, y0, x1, y1)).convert("L")
                # 统一成浅底深字、拉满对比：深色背景上的灰字，中文识别器经常认不出来
                if ImageStat.Stat(c).median[0] < 128:
                    c = ImageOps.invert(c)
                c = ImageOps.autocontrast(c, cutoff=0.5)
                s = zh_scale(b.h / 1.6)  # 复查框上下各多留了 0.3 倍行高
                if s != 1:
                    c = c.resize((max(1, round(c.width * s)), max(1, round(c.height * s))), Image.BICUBIC)
                crops.append((c, x0, y0, s))
        if not crops:
            return []
        n = min(len(self.zh), max(1, len(crops) // 4))  # 行少就不必分摊
        crops.sort(key=lambda c: -c[0].width)  # 宽度相近的拼在一起，图更紧凑
        sheets, layouts = [], []
        for k in range(n):
            part = crops[k * len(crops) // n : (k + 1) * len(crops) // n]
            sheet = Image.new("L", (max(c[0].width for c in part), sum(c[0].height + gap for c in part)), 255)
            spans, y = [], 0
            for c, x0, y0, s in part:
                sheet.paste(c, (0, y))
                spans.append((y, y + c.height, x0, y0, s))
                y += c.height + gap
            sheets.append(sheet)
            layouts.append(spans)
        out = []
        for res, sheet, spans in zip(self._recognize_all(self.zh, sheets), sheets, layouts):
            for ln in self._to_lines(res, sheet.size):
                cy = (ln.box.y0 + ln.box.y1) / 2
                span = next((sp for sp in spans if sp[0] - gap / 2 <= cy <= sp[1] + gap / 2), None)
                if span is None:
                    continue
                top, _, x0, y0, s = span
                out.append(Line([Word(w.text, Box(w.box.x0 / s + x0, (w.box.y0 - top) / s + y0,
                                                  w.box.x1 / s + x0, (w.box.y1 - top) / s + y0)) for w in ln.words]))
        return out
