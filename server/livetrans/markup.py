"""段落标记格式（扩展 ↔ 服务 ↔ 缓存 ↔ Google HTML 模式 共用）。

一段 = 一个块级元素里的整句行内内容，已做 HTML 转义，行内元素用占位标签表示：
  <a i=N>…</a>   可翻译的行内元素（链接、加粗、span…），译文里必须保留，扩展据此把译文分回各文本节点
  <x i=N>…</x>   不翻译的行内元素（code、kbd、图片…），内容仅作上下文
服务端另用 <span translate="no">…</span> 保护术语 / 不翻译词，机翻后去掉。
"""
from __future__ import annotations

import html
import re
from collections import Counter

_SEG_TAG = re.compile(r"<(/?)(a|x)\b([^>]*)>", re.I)
_ID = re.compile(r"\bi\s*=\s*[\"']?(\d+)")
_ANY_TAG = re.compile(r"<[^>]+>")
_SPAN = re.compile(r"</?span\b[^>]*>", re.I)


def tag_signature(s: str) -> Counter:
    """段落标签的多重集合（不含 span），用于校验机翻 / LLM 修正有没有弄丢标签。"""
    sig: Counter = Counter()
    for m in _SEG_TAG.finditer(s):
        closing, name, attrs = m.group(1), m.group(2).lower(), m.group(3)
        if closing:
            sig["/" + name] += 1
        else:
            idm = _ID.search(attrs)
            sig[f"{name}{idm.group(1) if idm else '?'}"] += 1
    return sig


def has_tags(s: str) -> bool:
    return bool(_SEG_TAG.search(s))


def plain(s: str) -> str:
    """去掉所有标签并反转义，得到纯文本（用于分词计数、语言判断、浮层显示）。"""
    return html.unescape(_ANY_TAG.sub("", s))


def strip_spans(s: str) -> str:
    return _SPAN.sub("", s)


def _split_tags(s: str) -> list[tuple[bool, str]]:
    """切成 [(是否标签, 片段)]。"""
    out, pos = [], 0
    for m in _ANY_TAG.finditer(s):
        if m.start() > pos:
            out.append((False, s[pos : m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(s):
        out.append((False, s[pos:]))
    return out


def _term_pattern(srcs: list[str]) -> re.Pattern:
    """ASCII 术语按整词、忽略大小写匹配；长的优先（LLMs 先于 LLM）。匹配的是转义后的文本。"""
    parts = []
    for src in sorted(srcs, key=len, reverse=True):
        esc = re.escape(html.escape(src, quote=False))
        parts.append(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])" if src.isascii() else esc)
    return re.compile("|".join(parts), re.I)


def _sub_text(markup: str, pattern: re.Pattern, repl) -> str:
    """只替换文本部分；标签内部和 <x> 内容不处理。"""
    out = []
    in_x = 0
    for is_tag, piece in _split_tags(markup):
        if is_tag:
            low = piece.lower()
            if low.startswith("<x"):
                in_x += 1
            elif low.startswith("</x"):
                in_x = max(0, in_x - 1)
            out.append(piece)
        else:
            out.append(piece if in_x else pattern.sub(repl, piece))
    return "".join(out)


# 一看就是代码 / 命令 / 文件名的词，机翻时原样保留（"main.bicep" 不能变成"主二头肌"）。
# 页面用 <code> 或等宽字体标出来的，扩展已经当作不翻译处理；这里兜底没有标记的。
_EXT = (
    "bicep|tf|tfvars|hcl|ya?ml|json|jsonc|toml|ini|cfg|conf|env|xml|csv|tsv|sql|md|rst|txt|log|lock|"
    "py|ipynb|js|mjs|cjs|jsx|ts|tsx|vue|svelte|java|kt|go|rs|rb|php|cs|csproj|sln|cpp|cc|hpp|h|c|swift|"
    "sh|bash|zsh|ps1|psm1|bat|cmd|html?|css|scss|less|dockerfile|gradle|pom|exe|dll|so|jar|whl|zip|tar|gz"
)
_NB = r"(?![A-Za-z0-9_-])"  # 后面不能还连着标识符字符
CODE_TOKEN = re.compile(
    "|".join(
        [
            r"(?<![\w.])[A-Za-z_][\w.]*\(\)",  # listKeys()、foo.bar()（放最前：整个调用一起保留）
            rf"(?<![\w./\\-])[\w-]+(?:[./\\][\w-]+)*\.(?:{_EXT}){_NB}",  # main.bicep、infra/bicep/main.bicep、README.md
            rf"(?<![\w.-])[a-z_][a-z0-9_]+(?:\.[A-Za-z_][A-Za-z0-9_]+)+{_NB}",  # os.path.join、process.env
            rf"(?<![\w-])[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*{_NB}",  # listKeys、useState
            rf"(?<![\w-])[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+{_NB}",  # snake_case、MAX_RETRIES
            rf"(?<![\w-])--?[a-z][a-z0-9]*(?:-[a-z0-9]+)*{_NB}",  # --resource-group、-f
        ]
    )
)

PLACEHOLDER = "ZQX"
_PLACEHOLDER = re.compile(rf"([ \t]*)(?<![A-Za-z0-9]){PLACEHOLDER}(\d+)(?![A-Za-z0-9])([ \t]*)", re.I)


def _glossary(terms: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """术语表条目（译名和原词不同的）；下标就是占位符编号。不翻译词不在其中。"""
    return [(s, d) for s, d in terms if s.lower() != d.lower()]


def protect_terms(markup: str, terms: list[tuple[str, str]]) -> str:
    """机翻前保护术语。terms: [(原文, 译名)]。
    - 不翻译词 → <span translate="no">原词</span>（保留页面原本大小写）
    - 术语表词 → <span translate="no">ZQX编号</span>，机翻后由 restore_terms 换成译名

    不能直接把中文译名塞进去：短句里会让 Google 把源语言识别成中文、整句原样返回
    （"Fine-Tuning 大语言模型"）。也不能送原词：它照样会按上下文误读
    （"Fine-Tuning LLMs" → "微调法学LLMs"）。无意义的占位符两种问题都没有。
    """
    index = {s.lower(): i for i, (s, _) in enumerate(_glossary(terms))}
    pattern = CODE_TOKEN
    if terms:  # 术语排在前面：同一位置两者都能匹配时按术语表处理
        # 只有术语忽略大小写；代码规则（camelCase 等）靠大小写判断，不能整体加 re.I
        pattern = re.compile(f"(?i:{_term_pattern([s for s, _ in terms]).pattern})|{CODE_TOKEN.pattern}")

    def repl(m: re.Match) -> str:
        i = index.get(html.unescape(m.group(0)).lower())
        return f'<span translate="no">{m.group(0) if i is None else f"{PLACEHOLDER}{i}"}</span>'

    return _sub_text(markup, pattern, repl)


def restore_terms(out: str, terms: list[tuple[str, str]]) -> str:
    """机翻之后：去掉保护用的 span，把占位符换回术语表译名。"""
    out = strip_spans(out)
    gl = _glossary(terms)
    if not gl:
        return out

    def repl(m: re.Match) -> str:
        i = int(m.group(2))
        if i >= len(gl):
            return m.group(0)
        dst = gl[i][1]
        # Google 会在占位符两边补空格（"（ ZQX0 ）"）；译名和相邻字符都不是 ASCII（中日文）时去掉
        s, e = m.string, m.end()
        left = "" if dst[0] > "\x7f" and m.start() > 0 and s[m.start() - 1] > "\x7f" else m.group(1)
        right = "" if dst[-1] > "\x7f" and e < len(s) and s[e] > "\x7f" else m.group(3)
        return left + html.escape(dst, quote=False) + right

    return _sub_text(out, _PLACEHOLDER, repl)
