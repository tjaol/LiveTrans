from livetrans.markup import has_tags, plain, protect_terms, restore_terms, strip_spans, tag_signature
from livetrans.verify import parse_fixes


def test_signature_ignores_order_text_and_spans():
    a = 'Click <a i=0>Get</a> and <x i=1></x>'
    b = '<x i="1"></x>点击<span translate="no">X</span><a i=0>获取</a>'
    assert tag_signature(a) == tag_signature(b)
    assert tag_signature(a) != tag_signature("Click Get")
    assert has_tags(a) and not has_tags("plain &amp; text")


def test_plain():
    assert plain("Terms &amp; <a i=0>Conditions</a> &lt;x&gt;") == "Terms & Conditions <x>"


def test_protect_terms():
    terms = [("Hugging Face", "Hugging Face"), ("bank", "河岸"), ("API", "API")]
    m = 'Visit hugging face, the bank <a i=0 href="bank">API docs</a> <x i=1>bank API</x> RAPID'
    out = protect_terms(m, terms)
    assert '<span translate="no">hugging face</span>' in out  # 保留页面原本大小写
    assert '<span translate="no">ZQX0</span>' in out  # 术语表词换成占位符，机翻后再换译名
    assert "河岸" not in out
    assert '<span translate="no">API</span> docs' in out
    assert '<x i=1>bank API</x>' in out  # <x> 内容不处理
    assert 'href="bank"' in out  # 标签属性不处理
    assert "RAPID" in out and "R<span" not in out  # 整词匹配
    assert strip_spans(out).count("span") == 0


def test_protect_escaped_terms():
    out = protect_terms("Read AT&amp;T news", [("AT&T", "AT&T")])
    assert out == 'Read <span translate="no">AT&amp;T</span> news'


def test_glossary_placeholders():
    # 中文译名塞进短句会让 Google 误判源语言；原词又会被按上下文误读（LLMs → 法学）。所以送占位符
    terms = [("LLM", "大语言模型"), ("LLMs", "大语言模型"), ("GitHub", "GitHub")]
    sent = protect_terms("Fine-Tuning LLMs, an llm on GitHub", terms)
    assert sent == ('Fine-Tuning <span translate="no">ZQX1</span>, an <span translate="no">ZQX0</span>'
                    ' on <span translate="no">GitHub</span>')
    # 机翻保留了 span / 丢了 span 都能换回
    assert restore_terms('在<span translate="no">GitHub</span>上微调<span translate="no">ZQX1</span>', terms) == "在GitHub上微调大语言模型"
    assert restore_terms("微调 zqx1 和 ZQX0", terms) == "微调大语言模型和大语言模型"
    # 标签属性、<x> 内容、越界编号、粘连的字母数字不动；译名里的 & 会转义
    out = restore_terms('<a i=0 title="ZQX0">ZQX0</a><x i=1>ZQX0</x> ZQX0A ZQX9', [("LLM", "A&B")])
    assert out == '<a i=0 title="ZQX0">A&amp;B</a><x i=1>ZQX0</x> ZQX0A ZQX9'
    # 中文之间多出的空格去掉；挨着英文的空格保留
    assert restore_terms("大型语言模型（ ZQX1 ）是", terms) == "大型语言模型（大语言模型）是"
    assert restore_terms("Use ZQX0 now", terms) == "Use 大语言模型 now"
    # 只有不翻译词时原样去掉 span
    assert restore_terms('用<span translate="no">GitHub</span>', [("GitHub", "GitHub")]) == "用GitHub"


def test_code_tokens_kept():
    no = lambda t: f'<span translate="no">{t}</span>'
    m = ("Run the what-if command against main.bicep and infra/bicep/main.bicep, call listKeys() "
         "or listKeys, set MAX_RETRIES and node_env, pass --resource-group or -f to os.path.join.")
    out = protect_terms(m, [])
    for t in ["main.bicep", "infra/bicep/main.bicep", "listKeys()", "listKeys", "MAX_RETRIES", "node_env",
              "--resource-group", "-f", "os.path.join"]:
        assert no(t) in out, t
    assert no("what-if") not in out and "command" in out and no("command") not in out
    # 普通英文不受影响：缩写、版本号、连字符词、句末句号、大写开头的普通词
    plain_en = "e.g. i.e. version 1.2, a well-known re-run of Hello World at 3-5 p.m. It ends here. Next."
    assert protect_terms(plain_en, []) == plain_en
    # 有术语时代码规则仍然区分大小写
    assert protect_terms("hello world", [("LLM", "大语言模型")]) == "hello world"
    # 标签属性和 <x> 里面不处理
    assert protect_terms('<a i=0 href="main.py">see</a> <x i=1>main.py</x>', []) == '<a i=0 href="main.py">see</a> <x i=1>main.py</x>'


def test_parse_fixes_rejects_tag_loss():
    srcs = ["Click <a i=0>here</a> to see the bank of the river."]
    mts = ["点击<a i=0>此处</a>查看河流的银行。"]
    assert parse_fixes("1|点击<a i=0>此处</a>查看河岸。", srcs, mts) == {0: "点击<a i=0>此处</a>查看河岸。"}
    assert parse_fixes("1|点击此处查看河岸，标签没了。", srcs, mts) == {}
