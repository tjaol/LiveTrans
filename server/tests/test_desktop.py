import sys

import pytest

if sys.platform != "win32":  # 桌面遮罩目前只有 Windows 版（依赖 Win32 API、Windows OCR、Pillow）
    pytest.skip("桌面遮罩只支持 Windows", allow_module_level=True)

from livetrans.desktop.hotkey import should_grab
from livetrans.desktop.layout import (
    Box, Line, Word, border_color, english_lines, group_blocks, looks_english, split_line, text_color,
)



def line(text: str, x: float, y: float, h: float = 14, gap: float = 5, cw: float = 7) -> Line:
    """按字符宽度摆出一行词。"""
    words, cx = [], x
    for t in text.split():
        words.append(Word(t, Box(cx, y, cx + len(t) * cw, y + h)))
        cx += len(t) * cw + gap
    return Line(words)


# ---------- 版面 ----------

def test_paragraph_lines_join_and_menu_items_stay_separate():
    lines = [
        line("Because the template has changed, this validation", 100, 100),
        line("confirms whether the new resources can be added", 100, 120),
        line("safely.", 100, 140),
        line("Copy", 600, 100),  # 竖排菜单：短行，不往下拼
        line("Paste", 600, 120),
        line("Delete", 600, 140),
    ]
    blocks = group_blocks(lines)
    texts = sorted(b.text for b in blocks)
    assert texts == sorted([
        "Because the template has changed, this validation confirms whether the new resources can be added safely.",
        "Copy", "Paste", "Delete",
    ])


def test_hyphenated_line_break_is_rejoined():
    b = group_blocks([line("the deployment will run the valida-", 0, 0), line("tion step again", 0, 20)])
    assert [x.text for x in b] == ["the deployment will run the validation step again"]


def test_far_apart_lines_and_different_sizes_do_not_join():
    a = line("This is the first paragraph of text here", 0, 0)
    far = line("This one starts much further down the page", 0, 80)
    big = line("A Much Bigger Heading Right Below It", 0, 18, h=30)
    assert len(group_blocks([a, far])) == 2
    assert len(group_blocks([a, big])) == 2


def test_wide_gap_splits_columns():
    ln = Line([Word("Left", Box(0, 0, 30, 14)), Word("column", Box(35, 0, 80, 14)),
               Word("Right", Box(300, 0, 340, 14)), Word("side", Box(345, 0, 375, 14))])
    assert [x.text for x in split_line(ln.words)] == ["Left column", "Right side"]


def test_chinese_areas_and_garbage_are_dropped():
    en = [line("Accept the suggested changes", 0, 0), line("%-gAj", 0, 30), line("i*fi az deployment", 0, 60)]
    zh = [line("所以你可以看到", 0, 30, cw=14),  # 汉字宽度约等于字号
          Line([Word("运行", Box(0, 60, 28, 74)), Word("az", Box(33, 60, 47, 74)), Word("命令", Box(130, 60, 158, 74))])]
    assert [x.text for x in english_lines(en, zh)] == ["Accept the suggested changes"]


def test_looks_english():
    assert looks_english("Settings saved. Restart required.")
    assert looks_english("OK")
    assert not looks_english("12:45 PM 3/4")
    assert not looks_english("%-gAj #$@")
    assert not looks_english("设置 Settings")


def test_colors():
    px = lambda x, y: (30, 30, 30) if 10 <= x <= 20 and 10 <= y <= 20 else (250, 250, 250)  # noqa: E731
    bg = border_color(px, (100, 100), Box(10, 10, 20, 20))
    assert bg == (250, 250, 250)
    assert text_color(bg) == (24, 24, 27)
    assert text_color((20, 20, 30)) == (244, 244, 245)


# ---------- 快捷键 ----------

def test_hotkey_only_grabbed_outside_browsers():
    assert should_grab(True, "claude.exe")
    assert should_grab(True, "weixin.exe")
    assert should_grab(True, "")  # 桌面、取不到进程名时也翻译
    assert not should_grab(True, "chrome.exe")  # 留给扩展切换整页翻译
    assert not should_grab(True, "msedge.exe")
    assert not should_grab(False, "claude.exe")  # 设置里关掉了


def test_title_sentence_end_and_menu_bar():
    title = line("Deploying the Container App", 0, 0, h=17, cw=11)  # 字更宽：标题
    body = line("After accepting the suggested changes, run", 0, 21, h=15, cw=7)
    assert len(group_blocks([title, body])) == 2
    done = line("Settings saved. Restart required.", 0, 100)
    assert len(group_blocks([done, line("Copy", 0, 120)])) == 2  # 上一行已经是完整句子
    menu = line("File Edit View Selection", 0, 0, gap=14)  # 菜单项之间的间距明显比空格宽
    assert [x.text for x in split_line(menu.words)] == ["File", "Edit", "View", "Selection"]


def test_english_inside_chinese_sentence_is_left_alone():
    # 英文识别器跳过了汉字，只剩中间的 "az deployment"；左右紧挨着汉字，说明是中文句子里的关键字
    en = [Line([Word("az", Box(40, 0, 54, 14)), Word("deployment", Box(59, 0, 129, 14))]),
          line("Copy this file", 600, 0)]
    zh = [Line([Word("运行", Box(0, 0, 28, 14)), Word("命令", Box(140, 0, 168, 14))])]
    assert [x.text for x in english_lines(en, zh)] == ["Copy this file"]


def test_suspicious_lines_get_chinese_recheck():
    from livetrans.desktop.layout import suspicious_lines
    ink = Box(0, 100, 40, 114)  # 只有这块有墨迹：英文识别器没认出来的汉字
    px = lambda x, y: (20, 20, 20) if ink.x0 <= x <= ink.x1 and ink.y0 <= y <= ink.y1 else (255, 255, 255)  # noqa: E731
    clean = line("Settings saved and restart required", 300, 0)
    junk = line("FFDÅfiöJ az", 300, 40)
    garbage = line("%-5 #3", 300, 70)  # 不像英文、本来就不会翻译：不用查
    beside = line("az deployment", 45, 100)  # 左边紧挨着没认出来的墨迹
    assert suspicious_lines([clean, junk, garbage, beside], px, (1000, 200)) == [junk, beside]  # 干净的英文行不复查


def test_merge_lines_only_adds_missing_text():
    from livetrans.desktop.layout import merge_lines
    base = [line("Settings", 100, 0)]
    same, missed = line("Settlngs", 101, 1), line("Preferences", 100, 60)
    assert [ln.text for ln in merge_lines(base, [same, missed])] == ["Settings", "Preferences"]


def test_label_beside_separate_chinese_label_is_kept():
    def zh_at(x):
        return Line([Word(c, Box(x + i * 20, 0, x + i * 20 + 18, 18)) for i, c in enumerate("中文说明")])
    en = line("Export settings", 0, 0)
    end, em = en.box.x1, en.em
    assert english_lines([en], [zh_at(end + 1.2 * em)]) == [en]  # 隔开的另一个标签
    assert english_lines([en], [zh_at(end + 0.3 * em)]) == []  # 中文句子里夹的英文


def _controller(monkeypatch, ocr_seconds=0.3):
    """假截图、假 OCR、假遮罩的控制器：不碰真实屏幕和键盘。"""
    import sys
    import time
    from types import SimpleNamespace

    import pytest
    if sys.platform != "win32":
        pytest.skip("仅 Windows")
    from PIL import Image, ImageGrab

    from livetrans.desktop import Desktop
    monkeypatch.setattr(ImageGrab, "grab", lambda **k: Image.new("RGB", (400, 100), "white"))
    
    def translate(ts, on_part):
        on_part(list(range(len(ts))), ["译文"] * len(ts))
        return ""
    d = Desktop(lambda: True, translate)
    shown = []
    d.overlay = SimpleNamespace(show=lambda g, r, items, add=False, done=None: (shown.append(items), done and done()),
                                clear=lambda g: None, ensure_clear=lambda g: None,
                                status=lambda *a: shown.append("status"))
    d.hook = SimpleNamespace(watch_mouse=lambda on: None)
    d._ocr = SimpleNamespace(english=lambda img, n: time.sleep(ocr_seconds) or [line("Save all changes", 10, 10)],
                             chinese_in=lambda *a: [])
    return d, shown


def _wait(cond, seconds=5.0):
    import time
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    return cond()


def test_second_press_while_waiting_does_not_cancel(monkeypatch):
    d, shown = _controller(monkeypatch)
    for e in ("press", "release", "press", "release"):  # 等急了又按一次
        d.on_event(e)
    assert _wait(lambda: d.results_shown) and d.visible and len(shown) == 1
    d.on_event("press")  # 译文刚好这时出来：还是等急了的那一下，不关
    d.on_event("release")
    assert d.visible
    assert _wait(lambda: d.first_done)  # 第一遍的内容都出来之前再按，仍然算"在等"
    d.shown_time -= 1
    d.on_event("press")  # 看了一会儿再按：关闭
    d.on_event("release")
    assert not d.visible
    assert _wait(lambda: d.busy_gen == 0)
    d.on_event("press")  # 还能再次翻译
    assert _wait(lambda: len(shown) == 2)


def test_press_after_error_retries(monkeypatch):
    d, shown = _controller(monkeypatch, 0)
    good, d._ocr.english = d._ocr.english, lambda img, n: 1 / 0
    d.on_event("press")
    d.on_event("release")
    assert _wait(lambda: shown == ["status"] and d.busy_gen == 0)
    d._ocr.english = good
    d.on_event("press")
    assert _wait(lambda: d.results_shown)


def test_merge_lines_replaces_partial_text():
    from livetrans.desktop.layout import merge_lines
    partial, whole = line("selected", 24, 0), line("3 items selected", 0, 0)
    partial.words[0].box = Box(whole.words[2].box.x0, 0, whole.words[2].box.x1, 14)
    assert [ln.text for ln in merge_lines([partial], [whole])] == ["3 items selected"]
    assert [ln.text for ln in merge_lines([whole], [partial])] == ["3 items selected"]


def test_merge_lines_drops_duplicates_within_one_pass():
    from livetrans.desktop.layout import merge_lines
    assert len(merge_lines([line("Settings", 0, 100), line("Settings", 1, 102)])) == 1  # 两条横带的重叠处


def test_strips_cover_the_whole_screen():
    from livetrans.desktop.ocr import MARGIN, strip_spans
    for h in (2160, 1440, 1080, 768, 300, 1):
        spans = strip_spans(h)
        assert spans[0][2] == 0 and spans[-1][3] == h
        assert all(a[3] == b[2] for a, b in zip(spans, spans[1:]))
        assert all(top == max(0, a - MARGIN) and bottom == min(h, b + MARGIN) for top, bottom, a, b in spans)


def test_translations_appear_batch_by_batch(monkeypatch):
    import threading
    d, shown = _controller(monkeypatch, 0)
    d._ocr.english = lambda img, n: [line("Save all changes", 10, 10), line("Open recent project", 10, 60)]
    go = threading.Event()

    def translate(ts, on_part):
        on_part([1], ["第二块"])
        go.wait(5)
        on_part([0], [None])
        return "超时"
    d.translate = translate
    d.on_event("press")
    d.on_event("release")
    assert _wait(lambda: len(shown) == 1) and shown[0][0].text == "第二块"  # 不等最慢的一批
    go.set()
    assert _wait(lambda: d.busy_gen == 0)
    assert "status" not in shown and d.visible  # 已有译文：个别失败不弹提示


def test_hold_then_release_hides(monkeypatch):
    d, shown = _controller(monkeypatch, 0)
    d.on_event("press")
    assert _wait(lambda: d.results_shown)
    d.press_time -= 1
    d.shown_time -= 1
    d.on_event("release")
    assert not d.visible


def test_second_pass_adds_missing_text_without_redraw(monkeypatch):
    d, shown = _controller(monkeypatch, 0)
    a, b = line("Save all changes", 10, 10), line("Open recent project", 10, 60)
    d._ocr.english = lambda img, n: [a] if n == 0 else [a, b]
    d.on_event("press")
    assert _wait(lambda: d.busy_gen == 0)
    assert [len(x) for x in shown] == [1, 1]  # 新认出的直接补上，原来的不重画
    assert d.results_shown


def test_ink_color_and_stroke():
    from PIL import Image, ImageDraw

    from livetrans.desktop.layout import ink_stats
    img = Image.new("RGB", (200, 40), (30, 30, 30))
    dr = ImageDraw.Draw(img)
    for x in range(10, 150, 12):
        dr.rectangle((x, 8, x + 3, 30), fill=(240, 80, 70))  # 4 像素宽的竖笔画
    fg, stroke = ink_stats(img, Box(5, 5, 160, 34), (30, 30, 30))
    assert fg == (240, 80, 70) and stroke == 4
    assert ink_stats(img, Box(160, 5, 195, 34), (30, 30, 30))[1] == 0  # 没有墨迹


def test_suspicious_lines_wait_for_chinese_check(monkeypatch):
    """可疑的行要等中文复查：先显示普通的；复查是中文的始终不显示。"""
    import threading
    d, shown = _controller(monkeypatch, 0)
    plain, junk = line("Save all changes", 10, 10), line("FFD\u00c5fi az deployment", 10, 60)
    d._ocr.english = lambda img, n: [plain, junk]
    go = threading.Event()
    chinese = Line([Word("\u8fd0\u884c", junk.words[0].box)])
    d._ocr.chinese_in = lambda img, boxes: go.wait(5) and [chinese] if boxes else []
    d.on_event("press")
    assert _wait(lambda: len(shown) == 1) and len(shown[0]) == 1
    go.set()
    assert _wait(lambda: d.busy_gen == 0)
    assert sum(len(x) for x in shown) == 1


def test_english_lines_keeps_line_identity():
    ln = line("Save all changes", 0, 0)
    assert english_lines([ln], [])[0] is ln


def test_press_with_partial_results_does_not_close(monkeypatch):
    import threading
    d, shown = _controller(monkeypatch, 0)
    d._ocr.english = lambda img, n: [line("Save all changes", 10, 10), line("Open recent project", 10, 60)]
    go = threading.Event()

    def translate(ts, on_part):
        on_part([0], ["甲"])
        go.wait(5)
        on_part([1], ["乙"])
        return ""
    d.translate = translate
    d.on_event("press")
    d.on_event("release")
    assert _wait(lambda: d.results_shown)
    d.shown_time -= 1
    d.on_event("press")  # 还有一半没出来：是在等，不是要关
    d.on_event("release")
    assert d.visible
    go.set()
    assert _wait(lambda: d.busy_gen == 0) and len(shown) == 2
    d.shown_time -= 1
    d.on_event("press")
    assert not d.visible


def test_press_before_first_paint_keeps_translation(monkeypatch):
    """已经送去画、还没画到屏幕上时再按：用户什么都没看到，不能当成关闭。"""
    d, shown = _controller(monkeypatch, 0)
    paint = []
    d.overlay.show = lambda g, r, items, add=False, done=None: (shown.append(items), done and paint.append(done))
    d.on_event("press")
    d.on_event("release")
    assert _wait(lambda: d.busy_gen == 0 and paint)
    d.on_event("press")
    d.on_event("release")
    assert d.visible
    paint[0]()
    d.shown_time -= 1
    d.on_event("press")
    assert not d.visible


def test_fast_close_and_reopen_does_not_lose_release(monkeypatch):
    d, shown = _controller(monkeypatch, 0)
    d.on_event("press")
    d.on_event("release")
    assert _wait(lambda: d.results_shown and d.busy_gen == 0)
    d.shown_time -= 1
    for e in ("press", "press", "release"):  # 两次按得太快，中间那次松开没被发现
        d.on_event(e)
    assert not d.held
    d.on_event("mouse")
    assert not d.visible


def test_corrected_block_replaces_and_failure_keeps_old(monkeypatch):
    d, shown = _controller(monkeypatch, 0)
    partial, whole, other = line("items selected", 24, 10), line("Three items selected", 0, 10), line("Save file", 10, 60)
    partial.words[0].box, partial.words[1].box = whole.words[1].box, whole.words[2].box
    d._ocr.english = lambda img, n: [[partial, other], [whole, other]][n]
    table = {"items selected": "已选项", "Save file": "保存", "Three items selected": "已选三项"}

    def translate(ts, on_part):
        on_part(list(range(len(ts))), [table.get(t) for t in ts])
        return ""
    d.translate = translate

    def once():
        shown.clear()
        d.on_event("press")
        assert _wait(lambda: d.busy_gen == 0)
        d.on_event("escape")
        return sorted(it.text for it in shown[-1])
    assert once() == ["保存", "已选三项"]
    table["Three items selected"] = None
    assert once() == ["保存", "已选项"]  # 更正的那块没翻成：已经显示的译文不能消失


def test_early_bold_is_judged_against_whole_screen():
    from livetrans.desktop.layout import bold_flags
    body = [(2.0, 20.0)] * 6
    assert bold_flags([(5.0, 30.0)]) == [False]  # 单独一行没法比较
    assert bold_flags([(5.0, 30.0)], body + [(5.0, 30.0)]) == [True]


def test_monospace_line_is_not_split_into_words():
    def mono(text, pitch=8):
        x, words = 0, []
        for t in text.split(" "):
            if t:
                words.append(Word(t, Box(x, 0, x + len(t) * pitch, 11)))
            x += (len(t) + 1) * pitch
        return words
    assert len(split_line(mono("Failed to connect to the remote server"))) == 1
    assert len(split_line(mono("NAME      READY     STATUS    RESTARTS"))) == 4  # 表格的列照样拆开


def test_recheck_box_covers_whole_row():
    from livetrans.desktop.layout import recheck_boxes
    a, b, far = line("deployment", 100, 10), line("main.bicep", 200, 10), line("other row", 100, 80)
    boxes = recheck_boxes([a, b], [a, b, far])
    assert len(boxes) == 1 and boxes[0].x0 < 100 and boxes[0].x1 > b.box.x1 and boxes[0].y1 < 80


def test_skewed_ocr_coordinates_are_rotated_back():
    import math
    from types import SimpleNamespace as NS

    from livetrans.desktop.ocr import Ocr
    ang, size, real = 3.0, (1000, 400), (900.0, 50.0)  # 画面上的真实中心
    a = math.radians(ang)
    ox, oy = real[0] - 500, real[1] - 200
    cx, cy = 500 + ox * math.cos(a) + oy * math.sin(a), 200 - ox * math.sin(a) + oy * math.cos(a)  # 转正后的坐标
    word = NS(text="Hi", bounding_rect=NS(x=cx - 10, y=cy - 5, width=20, height=10))
    b = Ocr._to_lines(NS(text_angle=ang, lines=[NS(words=[word])]), size)[0].box
    assert abs((b.x0 + b.x1) / 2 - real[0]) < 0.01 and abs((b.y0 + b.y1) / 2 - real[1]) < 0.01


def test_chinese_recheck_enlarges_small_text():
    from livetrans.desktop.ocr import zh_scale
    assert zh_scale(14) == 1.5 and zh_scale(30) == 1.0
    assert 28 <= 60 * zh_scale(60) <= 32  # 大字缩到够认就行


def _run_passes(monkeypatch, first, second, table):
    """跑一次按键，返回 (控制器, 每次画的内容)。table：原文 → 译文，None = 失败。"""
    d, shown = _controller(monkeypatch, 0)
    d._ocr.english = lambda img, n: [first, second][n]

    def translate(ts, on_part):
        outs = [table.get(t) for t in ts]
        on_part(list(range(len(ts))), outs)
        return "被限流" if None in outs else ""
    d.translate = translate
    d.on_event("press")
    assert _wait(lambda: d.busy_gen == 0)
    return d, [[it.text for it in x] for x in shown if x != "status"]


def test_correction_is_translated_even_after_another_failure(monkeypatch):
    short, full, net = line("delete selected items", 100, 10), line("Do not delete selected items", 47, 10), line("Network settings", 10, 60)
    _, shown = _run_passes(monkeypatch, [short, net], [full, net],
                           {"delete selected items": "删除所选项目", "Do not delete selected items": "不要删除所选项目"})
    assert shown[-1] == ["不要删除所选项目"]


def test_new_line_slightly_touching_old_one_is_shown(monkeypatch):
    a, b = line("Save all changes", 10, 10), line("Open recent project", 10, 23.4)
    _, shown = _run_passes(monkeypatch, [a], [a, b], {"Save all changes": "保存", "Open recent project": "打开"})
    assert sorted(shown[-1]) == ["保存", "打开"]


def test_overlay_closes_when_correction_leaves_nothing(monkeypatch):
    d, shown = _run_passes(monkeypatch, [line("App Service", 52, 10)], [line("Azure App Service Plan", 12, 10)],
                           {"App Service": "应用服务", "Azure App Service Plan": ""})
    assert shown == [["应用服务"]] and not d.visible


def test_short_monospace_line_uses_pitch_of_longer_ones():
    from livetrans.desktop.layout import merge_lines

    def mono(text, y, pitch=8):
        x, words = 0, []
        for t in text.split():
            words.append(Word(t, Box(x, y, x + len(t) * pitch, y + 11)))
            x += (len(t) + 1) * pitch
        return Line(words)
    out = merge_lines([mono("Failed to connect to the remote server", 0), mono("Access is denied", 30)])
    assert [ln.text for ln in out][1] == "Access is denied"


def test_recheck_box_ignores_big_heading_on_same_row():
    from livetrans.desktop.layout import recheck_boxes
    big, small = line("98%", 0, 0, h=60, cw=40), line("az deployment", 140, 25)
    assert recheck_boxes([small], [big, small])[0].h < 30
