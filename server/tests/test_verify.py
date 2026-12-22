from livetrans.verify import (
    Line,
    build_user,
    eligible,
    glossary_hits,
    make_batches,
    max_tokens_for,
    parse_fixes,
)

SRCS = [
    "The bank of the river was steep.",
    "Click the button below to continue.",
    "He saw a bat flying at night.",
]
MTS = ["河流的银行很陡。", "点击下面的按钮继续。", "他晚上看到一只球棒在飞。"]


def test_zero_means_all_pass():
    assert parse_fixes("0", SRCS, MTS) == {}
    assert parse_fixes("  0  \n", SRCS, MTS) == {}


def test_empty_output_means_all_pass():
    assert parse_fixes("", SRCS, MTS) == {}


def test_normal_lines():
    out = "1|河岸很陡。\n3|他晚上看到一只蝙蝠在飞。"
    assert parse_fixes(out, SRCS, MTS) == {0: "河岸很陡。", 2: "他晚上看到一只蝙蝠在飞。"}


def test_spaces_and_fullwidth_bar():
    assert parse_fixes("1 | 河岸很陡。\n3｜他晚上看到一只蝙蝠在飞。", SRCS, MTS) == {
        0: "河岸很陡。",
        2: "他晚上看到一只蝙蝠在飞。",
    }


def test_verbose_output_ignored_except_valid_lines():
    out = (
        "好的，以下是我的校对结果：\n"
        "```\n"
        "1|河岸很陡。\n"
        "```\n"
        "第1行中 bank 应译为河岸。\n"
        "希望对你有帮助！"
    )
    assert parse_fixes(out, SRCS, MTS) == {0: "河岸很陡。"}


def test_out_of_range_index():
    assert parse_fixes("0|河岸很陡。\n4|多余\n99|越界", SRCS, MTS) == {}


def test_empty_fix():
    # "1|" 不匹配正则（.+ 至少一个字符）；"1| " 去空白后为空
    assert parse_fixes("1|\n1|   ", SRCS, MTS) == {}


def test_copied_back_unchanged_or_source():
    out = "1|河流的银行很陡。\n2|Click the button below to continue."
    assert parse_fixes(out, SRCS, MTS) == {}


def test_length_bounds():
    long_fix = "河岸" * 30
    out = f"1|{long_fix}\n3|蝠"
    assert parse_fixes(out, SRCS, MTS) == {}


def test_duplicate_index_first_wins():
    assert parse_fixes("1|河岸很陡。\n1|河堤很陡。", SRCS, MTS) == {0: "河岸很陡。"}


def test_build_user_format_and_glossary():
    user = build_user(["a\tb\nc words here", "x"], ["甲", "乙"], "zh-CN", [("words", "词"), ("zzz", "无")])
    lines = user.split("\n")
    assert lines[0] == "目标语言：简体中文"
    assert lines[1] == "1 a b c words here\t甲"
    assert lines[2] == "2 x\t乙"
    assert lines[3] == "术语：words=词"


def test_glossary_word_boundary():
    assert glossary_hits([("API", "接口")], ["Use the API now"]) == [("API", "接口")]
    assert glossary_hits([("API", "接口")], ["RAPID growth"]) == []
    assert glossary_hits([("机器学习", "ML")], ["我爱机器学习"]) == [("机器学习", "ML")]


def test_eligible():
    assert not eligible("Sign in")
    assert not eligible("Read more now")  # 3 词
    assert eligible("This is a full sentence.")
    assert not eligible("短句")
    assert eligible("这是一句足够长的中文句子")


def test_batches_respect_lines_and_blocks():
    lines = [Line(f"sentence {i}", f"句子{i}", block=str(i // 3)) for i in range(9)]
    batches = make_batches(lines, max_lines=4, max_chars=10000)
    # 每块 3 行，4 行上限 → 每批一块，块不被拆开
    assert batches == [[0, 1, 2], [3, 4, 5], [6, 7, 8]]


def test_batches_respect_chars():
    lines = [Line("x" * 300, "y" * 300, block=str(i)) for i in range(6)]
    batches = make_batches(lines, max_lines=20, max_chars=1500)
    assert all(sum(len(lines[i].text) + len(lines[i].mt) for i in b) <= 1500 for b in batches)
    assert sorted(i for b in batches for i in b) == list(range(6))


def test_oversized_block_alone():
    lines = [Line("a", "b", "small"), *[Line(f"s{i}", f"t{i}", "big") for i in range(30)], Line("c", "d", "tail")]
    batches = make_batches(lines, max_lines=10, max_chars=10000)
    assert batches[0] == [0]
    assert batches[1] == list(range(1, 21))  # 两倍上限内整块
    assert batches[2] == list(range(21, 31))
    assert batches[3] == [31]


def test_max_tokens():
    assert max_tokens_for(["短"]) == 64
    assert max_tokens_for(["字" * 100]) == 120
