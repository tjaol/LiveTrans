"""LLM 校验：组批、构造按行文本请求、防御性解析。"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .llm import LLMBackend, LLMResult

from .markup import plain, tag_signature

# 固定不变，便于前缀缓存
SYSTEM_PROMPT = "校对译文。仅输出有错的行，格式：编号|修正译文。无错输出0。不要解释。保留原有<>标签。"

LANG_NAMES = {
    "zh-CN": "简体中文",
    "zh-TW": "繁体中文",
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "ru": "俄语",
    "pt": "葡萄牙语",
    "it": "意大利语",
}

_LINE_RE = re.compile(r"^(\d+)\s*[|｜]\s*(.+)$")
_WS_RE = re.compile(r"[\r\n\t]+")
_WORD_RE = re.compile(r"[A-Za-zÀ-ɏͰ-ϿЀ-ӿ]+(?:['’-][A-Za-zÀ-ɏ]+)*")
_CJK_RE = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def clean(s: str) -> str:
    return _WS_RE.sub(" ", s).strip()


def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, code)


def eligible(text: str) -> bool:
    """是否值得送 LLM：少于 8 个字符，或空格分词语言少于 4 个词，只机翻。"""
    t = plain(text).strip()
    if len(t) < 8:
        return False
    if len(_CJK_RE.findall(t)) >= len(t) * 0.3:
        return True  # 中日韩原文按字符数判断
    return len(_WORD_RE.findall(t)) >= 4


@dataclass
class Line:
    text: str
    mt: str
    block: str


def make_batches(lines: list[Line], max_lines: int, max_chars: int) -> list[list[int]]:
    """每批不超过 max_lines 行或 max_chars 字符；同一块的行不拆开（单块超大时才硬切）。"""
    groups: list[list[int]] = []
    for i, ln in enumerate(lines):
        if groups and lines[groups[-1][-1]].block == ln.block:
            groups[-1].append(i)
        else:
            groups.append([i])

    def size(idxs: list[int]) -> int:
        return sum(len(lines[i].text) + len(lines[i].mt) for i in idxs)

    batches: list[list[int]] = []
    cur: list[int] = []
    for g in groups:
        if len(g) > max_lines or size(g) > max_chars:
            if cur:
                batches.append(cur)
                cur = []
            # 单块本身超限：尽量整块，超过两倍上限才切
            for j in range(0, len(g), max_lines * 2):
                batches.append(g[j : j + max_lines * 2])
            continue
        if cur and (len(cur) + len(g) > max_lines or size(cur) + size(g) > max_chars):
            batches.append(cur)
            cur = []
        cur.extend(g)
    if cur:
        batches.append(cur)
    return batches


def glossary_hits(glossary: list[tuple[str, str]], texts: list[str]) -> list[tuple[str, str]]:
    joined = "\n".join(texts)
    hits = []
    for src, dst in glossary:
        if src.isascii():
            pattern = r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])"
            if re.search(pattern, joined, re.IGNORECASE):
                hits.append((src, dst))
        elif src in joined:
            hits.append((src, dst))
    return hits


def build_user(srcs: list[str], mts: list[str], target: str, glossary: list[tuple[str, str]]) -> str:
    rows = [f"目标语言：{lang_name(target)}"]
    rows += [f"{i} {clean(s)}\t{clean(m)}" for i, (s, m) in enumerate(zip(srcs, mts), 1)]
    hits = glossary_hits(glossary, [plain(s) for s in srcs])
    if hits:
        rows.append("术语：" + "; ".join(f"{a}={b}" for a, b in hits))
    return "\n".join(rows)


def max_tokens_for(mts: list[str]) -> int:
    return max(64, int(sum(len(m) for m in mts) * 1.2))


def parse_fixes(output: str, srcs: list[str], mts: list[str]) -> dict[int, str]:
    """解析 "编号|修正译文"。返回 {0 基下标: 修正}；任何可疑行都丢弃。"""
    fixes: dict[int, str] = {}
    for raw in output.splitlines():
        m = _LINE_RE.match(raw.strip())
        if not m:
            continue
        idx = int(m.group(1)) - 1
        fix = m.group(2).strip()
        if not 0 <= idx < len(mts) or idx in fixes:
            continue
        mt = clean(mts[idx])
        if not fix or fix == mt or fix == clean(srcs[idx]):
            continue
        if len(fix) > len(mt) * 3 or len(fix) * 3 < len(mt):
            continue
        if tag_signature(fix) != tag_signature(mt):
            continue  # 弄丢或改乱了行内标签：扩展无法把修正分回各节点
        fixes[idx] = fix
    return fixes


class VerifyFailed(Exception):
    pass


async def verify_batch(
    llm: "LLMBackend",
    srcs: list[str],
    mts: list[str],
    target: str,
    glossary: list[tuple[str, str]],
    timeout: float,
) -> tuple[dict[int, str], "LLMResult"]:
    """失败最多重试 1 次；仍失败抛 VerifyFailed，调用方保留机翻。"""
    user = build_user(srcs, mts, target, glossary)
    last: Exception | None = None
    for _ in range(2):
        try:
            async with asyncio.timeout(timeout):
                res = await llm.complete(SYSTEM_PROMPT, user, max_tokens_for(mts), timeout)
            return parse_fixes(res.text, srcs, mts), res
        except Exception as e:  # LLMError、超时、httpx 网络错误、响应格式异常
            last = e
    raise VerifyFailed(f"{type(last).__name__}: {last}")
