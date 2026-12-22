"""SQLite 缓存。键 = hash(目标语言 + 原文)，值 = {mt, fixed, verified, model, ts}。"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path


def cache_key(text: str, target: str) -> str:
    return hashlib.sha1(f"{target}\x00{text}".encode("utf-8")).hexdigest()


@dataclass
class Entry:
    mt: str
    fixed: str | None
    verified: bool
    model: str


class Cache:
    EVICT_EVERY = 500  # 每写入多少条检查一次容量

    def __init__(self, path: Path, max_entries: int = 50000):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._writes = 0
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS cache ("
            " key TEXT PRIMARY KEY, mt TEXT NOT NULL, fixed TEXT,"
            " verified INTEGER NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '', ts REAL NOT NULL)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS cache_ts ON cache(ts)")
        # 旧版本可能缓存过空译文（来源异常时返回 200 + 空内容），清掉让它们重新翻译
        self.db.execute("DELETE FROM cache WHERE trim(mt) = ''")
        # 按天累计用量（服务重启不丢），用于看到底省了多少 token
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS usage ("
            " day TEXT PRIMARY KEY, mt_texts INTEGER NOT NULL DEFAULT 0, mt_cache_hits INTEGER NOT NULL DEFAULT 0,"
            " llm_requests INTEGER NOT NULL DEFAULT 0, llm_lines INTEGER NOT NULL DEFAULT 0,"
            " llm_fixed INTEGER NOT NULL DEFAULT 0, verify_cache_hits INTEGER NOT NULL DEFAULT 0,"
            " input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0)"
        )
        self.db.commit()

    USAGE_FIELDS = (
        "mt_texts", "mt_cache_hits", "llm_requests", "llm_lines",
        "llm_fixed", "verify_cache_hits", "input_tokens", "output_tokens",
    )

    def add_usage(self, **deltas: int) -> None:
        deltas = {k: v for k, v in deltas.items() if k in self.USAGE_FIELDS and v}
        if not deltas:
            return
        day = time.strftime("%Y-%m-%d")
        cols = ", ".join(deltas)
        sets = ", ".join(f"{k} = {k} + excluded.{k}" for k in deltas)
        with self._lock:
            self.db.execute(
                f"INSERT INTO usage(day, {cols}) VALUES (?, {', '.join('?' * len(deltas))})"
                f" ON CONFLICT(day) DO UPDATE SET {sets}",
                (day, *deltas.values()),
            )
            self.db.commit()

    def usage(self, days: int = 30) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                f"SELECT day, {', '.join(self.USAGE_FIELDS)} FROM usage ORDER BY day DESC LIMIT ?", (days,)
            ).fetchall()
        return [dict(zip(("day", *self.USAGE_FIELDS), r)) for r in rows]

    def get_many(self, keys: list[str]) -> dict[str, Entry]:
        out: dict[str, Entry] = {}
        uniq = list(dict.fromkeys(keys))
        with self._lock:
            for i in range(0, len(uniq), 500):
                chunk = uniq[i : i + 500]
                q = f"SELECT key, mt, fixed, verified, model FROM cache WHERE key IN ({','.join('?' * len(chunk))})"
                for key, mt, fixed, verified, model in self.db.execute(q, chunk):
                    out[key] = Entry(mt, fixed, bool(verified), model)
            if out:
                # 命中即刷新时间：淘汰时按“最久没用到”删，常用句子不会被挤掉
                now = time.time()
                self.db.executemany("UPDATE cache SET ts = ? WHERE key = ?", [(now, k) for k in out])
                self.db.commit()
        return out

    def put_mt(self, items: list[tuple[str, str]]) -> None:
        now = time.time()
        with self._lock:
            self.db.executemany(
                "INSERT OR IGNORE INTO cache(key, mt, fixed, verified, model, ts) VALUES (?, ?, NULL, 0, '', ?)",
                [(k, mt, now) for k, mt in items],
            )
            self.db.commit()
            self._after_write(len(items))

    def put_verified(self, items: list[tuple[str, str, str | None]], model: str) -> None:
        now = time.time()
        with self._lock:
            self.db.executemany(
                "INSERT INTO cache(key, mt, fixed, verified, model, ts) VALUES (?, ?, ?, 1, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET mt=excluded.mt, fixed=excluded.fixed,"
                " verified=1, model=excluded.model, ts=excluded.ts",
                [(k, mt, fixed, model, now) for k, mt, fixed in items],
            )
            self.db.commit()
            self._after_write(len(items))

    def _after_write(self, n: int) -> None:
        self._writes += n
        if self._writes < self.EVICT_EVERY:
            return
        self._writes = 0
        self._evict()

    def _evict(self) -> None:
        (count,) = self.db.execute("SELECT COUNT(*) FROM cache").fetchone()
        if count <= self.max_entries:
            return
        # 删到上限的 90%，避免每次写入都触发
        drop = count - int(self.max_entries * 0.9)
        self.db.execute(
            "DELETE FROM cache WHERE key IN (SELECT key FROM cache ORDER BY ts ASC LIMIT ?)", (drop,)
        )
        self.db.commit()

    def evict_now(self) -> None:
        with self._lock:
            self._evict()

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM cache").fetchone()[0]

    def clear(self) -> None:
        with self._lock:
            self.db.execute("DELETE FROM cache")
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()
