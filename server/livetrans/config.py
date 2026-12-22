"""设置读写：JSON 文件存于数据目录（见 default_home，可用 LIVETRANS_HOME 指定）。"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any


def default_home() -> Path:
    """Windows：%APPDATA%\\LiveTrans；macOS：~/Library/Application Support/LiveTrans；其他：~/.livetrans。"""
    env = os.environ.get("LIVETRANS_HOME")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return Path(base) / "LiveTrans" if base else Path.home() / ".livetrans"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "LiveTrans"
    return Path.home() / ".livetrans"


DEFAULTS: dict[str, Any] = {
    "target_lang": "zh-CN",
    "auto_translate": False,  # 默认不翻译；按快捷键后本标签页才开始翻译
    "site_mode": "blacklist",  # blacklist | whitelist
    "sites": [],
    "mark_fixed": True,
    "llm_enabled": True,
    "llm_backend": "openai",  # openai（含 Ollama）| chatgpt
    "base_url": "http://localhost:11434/v1",
    "model": "qwen2.5:3b",
    "api_key": "",
    "chatgpt_model": "gpt-6-luna",
    "chatgpt_effort": "low",
    "batch_lines": 15,
    "batch_chars": 1500,
    "timeout": 30,
    "llm_concurrency": 2,
    "glossary": "",
    # 不翻译的词（品牌名、产品名等），机翻和校对都保持原文
    "no_translate": ["Hugging Face", "GitHub", "ChatGPT", "OpenAI", "YouTube"],
    "reverify_on_model_change": False,  # 换模型后是否重新校对已校对过的句子（耗 token）
    "cache_max": 200000,
    "desktop_overlay": True,  # 浏览器不在前台时按住 Ctrl+Shift+Space：在屏幕上盖一层译文（仅 Windows）
    "extension_id": "",  # 内部：首次连接时绑定的扩展 ID
    "settings_version": 3,  # 内部：设置格式版本，用于迁移
}

ENUMS = {
    "site_mode": {"blacklist", "whitelist"},
    "llm_backend": {"openai", "chatgpt"},
    "chatgpt_effort": {"low", "medium", "high"},
}
RANGES = {
    "batch_lines": (1, 50),
    "batch_chars": (200, 8000),
    "timeout": (5, 300),
    "llm_concurrency": (1, 8),
    "cache_max": (1000, 1_000_000),
}
OBSOLETE_CHATGPT_MODELS = {"gpt-5.1-codex-mini"}
SECRET_KEYS = {"api_key"}
INTERNAL_KEYS = {"extension_id", "settings_version"}
CONTENT_KEYS = ("target_lang", "auto_translate", "site_mode", "sites", "mark_fixed", "llm_enabled")


def _valid(key: str, value: Any) -> bool:
    default = DEFAULTS[key]
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
        if ok and key in RANGES:
            lo, hi = RANGES[key]
            ok = lo <= value <= hi
    elif isinstance(default, list):
        ok = isinstance(value, list) and all(isinstance(x, str) for x in value)
    else:
        ok = isinstance(value, str)
    if ok and key in ENUMS:
        ok = value in ENUMS[key]
    return ok


class Settings:
    def __init__(self, home: Path):
        self.path = home / "settings.json"
        self._lock = threading.Lock()
        self._data: dict[str, Any] = dict(DEFAULTS)
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError):
                stored = {}
            for k, v in stored.items():
                if k in DEFAULTS and _valid(k, v):
                    self._data[k] = v
            # 旧版默认模型已下线，迁移到新默认值
            if self._data["chatgpt_model"] in OBSOLETE_CHATGPT_MODELS:
                self._data["chatgpt_model"] = DEFAULTS["chatgpt_model"]
            version = stored.get("settings_version", 1)
            # v1 → v2：自动翻译改为默认关闭（v1 的 True 只是旧默认值）
            if version < 2:
                self._data["auto_translate"] = False
            # v2 → v3：缓存上限 5 万 → 20 万（5 万是旧默认值）
            if version < 3 and self._data["cache_max"] == 50000:
                self._data["cache_max"] = DEFAULTS["cache_max"]
            if version < DEFAULTS["settings_version"]:
                self._data["settings_version"] = DEFAULTS["settings_version"]
                self._save()

    def get(self, key: str) -> Any:
        return self._data[key]

    def public(self) -> dict[str, Any]:
        """给设置页看的视图：不含密钥原文。"""
        d = {k: v for k, v in self._data.items() if k not in SECRET_KEYS | INTERNAL_KEYS}
        d["api_key_set"] = bool(self._data["api_key"])
        return d

    def content_view(self) -> dict[str, Any]:
        return {k: self._data[k] for k in CONTENT_KEYS}

    def update(self, patch: dict[str, Any]) -> list[str]:
        """应用用户修改，返回被拒绝的键。"""
        rejected = []
        with self._lock:
            for k, v in patch.items():
                if k not in DEFAULTS or k in INTERNAL_KEYS or not _valid(k, v):
                    rejected.append(k)
                    continue
                self._data[k] = v
            self._save()
        return rejected

    def set_internal(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.path)


def protected_terms(settings: "Settings") -> list[tuple[str, str]]:
    """机翻前要保护的词：术语表（换成译名）+ 不翻译词（保持原样）。"""
    terms = parse_glossary(settings.get("glossary"))
    seen = {s.lower() for s, _ in terms}
    for w in settings.get("no_translate"):
        w = w.strip()
        if w and w.lower() not in seen:
            terms.append((w, w))
            seen.add(w.lower())
    return terms


def parse_glossary(text: str) -> list[tuple[str, str]]:
    """"原文=译文"，每行一条或用分号分隔。"""
    pairs = []
    for part in text.replace(";", "\n").replace("；", "\n").splitlines():
        if "=" not in part:
            continue
        src, dst = part.split("=", 1)
        src, dst = src.strip(), dst.strip()
        if src and dst:
            pairs.append((src, dst))
    return pairs
