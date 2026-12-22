"""生成扩展图标：蓝紫渐变圆角方块 + 白色“译” + 绿色校对徽标（16px 不画徽标）。

用法：python tools/make_icons.py    （需要 Pillow，仅开发时用）
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "extension" / "icons"
FONT = "C:/Windows/Fonts/msyhbd.ttc"
SS = 8  # 超采样倍数，缩小时抗锯齿


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def make(size: int) -> Image.Image:
    S = size * SS
    # 渐变底（左上 → 右下）
    top, bottom = (59, 107, 214), (124, 77, 255)
    grad = Image.new("RGBA", (S, S))
    px = grad.load()
    for y in range(S):
        for x in range(S):
            px[x, y] = (*lerp(top, bottom, (x + y) / (2 * S - 2)), 255)
    # 圆角遮罩；16px 留更小边距
    pad = round(S * (0.04 if size <= 16 else 0.06))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, S - pad, S - pad], radius=round(S * 0.24), fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    badge = size >= 32
    # “译”字：有徽标时稍微偏左上
    font = ImageFont.truetype(FONT, round(S * (0.66 if size <= 16 else 0.58)))
    cx, cy = (S * 0.46, S * 0.47) if badge else (S * 0.5, S * 0.5)
    d.text((cx, cy), "译", font=font, fill="white", anchor="mm")

    if badge:
        r = S * 0.17
        bx, by = S * 0.76, S * 0.76
        ring = S * 0.035
        d.ellipse([bx - r - ring, by - r - ring, bx + r + ring, by + r + ring], fill="white")
        d.ellipse([bx - r, by - r, bx + r, by + r], fill=(22, 163, 74))
        w = max(1, round(S * 0.045))
        d.line(
            [(bx - r * 0.5, by + r * 0.02), (bx - r * 0.12, by + r * 0.42), (bx + r * 0.52, by - r * 0.38)],
            fill="white",
            width=w,
            joint="curve",
        )
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for s in (16, 32, 48, 128):
        make(s).save(OUT / f"icon{s}.png")
    # 预览图：各尺寸放大并排
    prev = Image.new("RGBA", (128 * 4 + 50, 148), (245, 246, 248, 255))
    for i, s in enumerate((16, 32, 48, 128)):
        prev.paste(make(s).resize((128, 128), Image.NEAREST if s < 48 else Image.LANCZOS), (10 + i * 138, 10))
    prev.save(OUT.parent.parent / "tools" / "icon_preview.png")
    print("written to", OUT)
