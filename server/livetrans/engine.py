"""编排：缓存 → 机翻 → LLM 校验，并记录会话统计和按天用量。"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from typing import Callable

from .cache import Cache, cache_key
from .config import Settings, parse_glossary, protected_terms
from .llm import LLMBackend
from .markup import plain, protect_terms, restore_terms, strip_spans, tag_signature
from .mt import FallbackMT, MTError, MTProvider
from .verify import Line, VerifyFailed, clean, eligible, make_batches, verify_batch


@dataclass
class Stats:
    mt_texts: int = 0  # 实际送机翻的句数
    mt_cache_hits: int = 0
    mt_failures: int = 0
    llm_requests: int = 0
    llm_lines: int = 0  # 校验句数
    llm_fixed: int = 0  # 修正句数
    llm_failures: int = 0
    verify_cache_hits: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    mt_last_error: str = ""  # 最近一次机翻失败原因；成功后清空

    def to_dict(self) -> dict:
        d = asdict(self)
        d["fix_rate"] = round(self.llm_fixed / self.llm_lines, 3) if self.llm_lines else 0.0
        return d


def _tags_ok(src: str, out: str) -> bool:
    return tag_signature(strip_spans(out)) == tag_signature(src)


class Engine:
    def __init__(
        self,
        settings: Settings,
        cache: Cache,
        mt: MTProvider,
        llm_factory: Callable[[], LLMBackend],
        model_label: Callable[[], str] = lambda: "",
    ):
        self.settings = settings
        self.cache = cache
        self.mt_provider = mt
        self.llm_factory = llm_factory
        self.model_label = model_label  # 当前校对模型的标识，用于“换模型后重新校对”
        self.stats = Stats()
        self._inflight: dict[str, asyncio.Future] = {}
        self._llm_sem: asyncio.Semaphore | None = None
        self._llm_sem_size = 0

    def _sem(self) -> asyncio.Semaphore:
        n = self.settings.get("llm_concurrency")
        if self._llm_sem is None or n != self._llm_sem_size:
            self._llm_sem, self._llm_sem_size = asyncio.Semaphore(n), n
        return self._llm_sem

    def _count(self, **deltas: int) -> None:
        for k, v in deltas.items():
            setattr(self.stats, k, getattr(self.stats, k) + v)
        self.cache.add_usage(**deltas)

    async def _machine_translate(self, own: dict[str, str], target: str) -> dict[str, str | None]:
        """机翻 own 里的句子（键 → 原文标记），返回键 → 译文；无效译文为 None。"""
        terms = protected_terms(self.settings)
        srcs = list(own.values())
        sent = [protect_terms(s, terms) for s in srcs]
        if isinstance(self.mt_provider, FallbackMT):  # 标签不全 / 空译文的交给下一个来源
            outs = await self.mt_provider.translate(sent, target, valid=lambda s, o: _tags_ok(strip_spans(s), o))
        else:
            outs = await self.mt_provider.translate(sent, target)
        if len(outs) != len(srcs):
            raise MTError(f"机翻返回 {len(outs)} 条，期望 {len(srcs)} 条")
        result: dict[str, str | None] = {}
        bad = 0
        for k, src, out in zip(own, srcs, outs):
            out = restore_terms(out, terms).strip()
            if not out or not _tags_ok(src, out):
                result[k] = None  # 空译文 / 弄丢标签：视为失败，不缓存，下次重试
                bad += 1
            else:
                result[k] = out
        self._count(mt_texts=len(own))
        self.stats.mt_last_error = f"{bad} 句机翻结果无效（空译文或丢失标签）" if bad else ""
        if bad:
            self.stats.mt_failures += 1
        self.cache.put_mt([(k, o) for k, o in result.items() if o is not None])
        return result

    def cached_mt(self, texts: list[str], target: str) -> list[bool]:
        """每条是否已有机翻缓存（不用联网就能返回）。"""
        keys = [cache_key(clean(t), target) for t in texts]
        have = {k for k, e in self.cache.get_many(keys).items() if e.mt}
        return [k in have for k in keys]

    async def translate(self, items: list[tuple[str, bool]], target: str) -> list[dict]:
        """items: [(原文标记, 是否允许送 LLM)]。返回每条 {mt, fixed, same, verify}；机翻失败时 mt 为 None。"""
        texts = [clean(t) for t, _ in items]
        keys = [cache_key(t, target) for t in texts]
        cached = {k: e for k, e in self.cache.get_many(keys).items() if e.mt}
        llm_on = self.settings.get("llm_enabled")
        reverify = self.settings.get("reverify_on_model_change")
        label = self.model_label() if (llm_on and reverify) else ""

        need: dict[str, str] = {k: t for k, t in zip(keys, texts) if k not in cached}
        hits = len(keys) - sum(1 for k in keys if k in need)
        if hits:
            self._count(mt_cache_hits=hits)

        # 同一句若已有其他请求在机翻，等它的结果而不是重复请求
        own = {k: t for k, t in need.items() if k not in self._inflight}
        waits = {k: self._inflight[k] for k in need if k not in own}
        loop = asyncio.get_running_loop()
        futs = {k: loop.create_future() for k in own}
        self._inflight.update(futs)
        fetched: dict[str, str | None] = {}
        errors: dict[str, str] = {}  # 这次调用里各句失败的原因（stats.mt_last_error 是全局的，会被并行的请求覆盖）
        if own:
            try:
                fetched.update(await self._machine_translate(own, target))
                for k in own:
                    futs[k].set_result(fetched[k])
            except Exception as e:  # MTError 或意外错误：保留原文，不阻塞
                self.stats.mt_failures += 1
                err = e if isinstance(e, MTError) else MTError(str(e))
                self.stats.mt_last_error = str(err)
                errors.update(dict.fromkeys(own, str(err)))
                for f in futs.values():
                    f.set_exception(err)
                    f.exception()  # 标记已读取，避免无人等待时告警
            finally:
                for k in own:
                    self._inflight.pop(k, None)
        if waits:
            done = await asyncio.gather(*waits.values(), return_exceptions=True)
            for k, r in zip(waits, done):
                fetched[k] = None if isinstance(r, BaseException) else r
                if isinstance(r, BaseException):
                    errors[k] = str(r)

        results = []
        for (_, allow), src, key in zip(items, texts, keys):
            e = cached.get(key)
            if e is not None:
                mt, fixed, verified = e.mt, e.fixed, e.verified
                if verified and reverify and label and e.model != label:
                    verified = False  # 用户选择了换模型后重新校对
            else:
                mt, fixed, verified = fetched.get(key), None, False
            if mt is None:
                results.append({"mt": None, "fixed": None, "same": False, "verify": False,
                                "error": errors.get(key) or "译文无效（空译文或丢失标签）"})
                continue
            same = plain(mt).strip().casefold() == plain(src).strip().casefold()
            verify = bool(llm_on and allow and not verified and not same and eligible(src))
            results.append({"mt": mt, "fixed": fixed, "same": same, "verify": verify})
        return results

    async def verify(self, lines: list[Line], target: str) -> dict:
        """返回 {fixes: [{i, fixed}], failed: 失败批次数}。"""
        lines = [Line(clean(ln.text), clean(ln.mt), ln.block) for ln in lines]
        keys = [cache_key(ln.text, target) for ln in lines]
        cached = self.cache.get_many(keys)
        reverify = self.settings.get("reverify_on_model_change")
        label = self.model_label() if reverify else ""
        fixes: dict[str, str] = {}

        todo: list[Line] = []
        todo_keys: list[str] = []
        seen: set[str] = set()
        for ln, k in zip(lines, keys):
            if not ln.mt:
                continue  # 没有机翻结果的不送校验
            e = cached.get(k)
            if e is not None and e.verified and e.mt and not (reverify and label and e.model != label):
                self._count(verify_cache_hits=1)
                if e.fixed:
                    fixes[k] = e.fixed
                continue
            if k in seen:
                continue
            seen.add(k)
            todo.append(ln)
            todo_keys.append(k)

        failed = 0
        if todo:
            llm = self.llm_factory()
            glossary = parse_glossary(self.settings.get("glossary"))
            timeout = self.settings.get("timeout")
            batches = make_batches(todo, self.settings.get("batch_lines"), self.settings.get("batch_chars"))
            sem = self._sem()

            async def run(idxs: list[int]):
                async with sem:
                    return await verify_batch(
                        llm,
                        [todo[i].text for i in idxs],
                        [todo[i].mt for i in idxs],
                        target,
                        glossary,
                        timeout,
                    )

            outcomes = await asyncio.gather(*(run(b) for b in batches), return_exceptions=True)
            for idxs, out in zip(batches, outcomes):
                if isinstance(out, BaseException):
                    if not isinstance(out, VerifyFailed):
                        raise out
                    failed += 1
                    self.stats.llm_failures += 1
                    continue
                batch_fixes, res = out
                self._count(
                    llm_requests=1,
                    llm_lines=len(idxs),
                    llm_fixed=len(batch_fixes),
                    input_tokens=res.input_tokens,
                    output_tokens=res.output_tokens,
                )
                rows = []
                for j, i in enumerate(idxs):
                    fixed = batch_fixes.get(j)
                    rows.append((todo_keys[i], todo[i].mt, fixed))
                    if fixed:
                        fixes[todo_keys[i]] = fixed
                self.cache.put_verified(rows, getattr(llm, "label", "") or res.model)

        return {
            "fixes": [{"i": i, "fixed": fixes[k]} for i, k in enumerate(keys) if k in fixes],
            "failed": failed,
        }
