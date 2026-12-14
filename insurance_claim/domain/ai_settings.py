"""BYOK runtime model settings for insurance_claim (single-row SQLite)."""

from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from insurance_claim.domain.model import ModelCallError, ModelConfigError, probe_model
from insurance_claim.domain.store import db_path

ENV_FIELDS = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_TIMEOUT")


def _secret() -> bytes:
    salt = os.getenv("INSURANCE_CLAIM_SETTINGS_SECRET", "insurance-claim-local-settings")
    return hashlib.sha256(salt.encode("utf-8")).digest()


def _xor(data: bytes) -> bytes:
    key = _secret()
    return bytes(byte ^ key[index % len(key)] for index, byte in enumerate(data))


def seal(value: str) -> str:
    nonce = uuid.uuid4().bytes
    return "v1:" + base64.urlsafe_b64encode(nonce + _xor(value.encode("utf-8"))).decode("ascii")


def unseal(token: str) -> str:
    if not token.startswith("v1:"):
        raise ValueError("unsupported sealed key format")
    raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
    if len(raw) < 17:
        raise ValueError("sealed key is truncated")
    return _xor(raw[16:]).decode("utf-8")


def mask_key(value: str) -> str:
    if not value:
        return ""
    return "••••" + (value[-4:] if len(value) >= 4 else value)


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or db_path()
        if self.path.parent != Path("."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    base_url TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    key_sealed TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute("INSERT OR IGNORE INTO ai_settings (id, updated_at) VALUES (1, '')")
            conn.commit()

    def _row(self) -> tuple[str, str, str, str]:
        with sqlite3.connect(self.path) as conn:
            row = conn.execute(
                "SELECT base_url, model, key_sealed, updated_at FROM ai_settings WHERE id = 1"
            ).fetchone()
        return row or ("", "", "", "")

    def _saved_values(self) -> dict[str, str]:
        base_url, model, sealed, updated = self._row()
        try:
            key = unseal(sealed) if sealed else ""
        except ValueError:
            key = ""
        return {
            "base_url": base_url,
            "model": model,
            "key": key,
            "updated_at": updated,
        }

    def save(self, base_url: str, model: str, api_key: str | None) -> dict[str, Any]:
        sealed = self._row()[2]
        if api_key is not None and api_key.strip():
            sealed = seal(api_key.strip())
        stamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "UPDATE ai_settings SET base_url = ?, model = ?, key_sealed = ?, updated_at = ? "
                "WHERE id = 1",
                (base_url.strip(), model.strip(), sealed, stamp),
            )
            conn.commit()
        return self.view()

    def clear_key(self) -> dict[str, Any]:
        stamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "UPDATE ai_settings SET key_sealed = '', updated_at = ? WHERE id = 1", (stamp,)
            )
            conn.commit()
        return self.view()

    def view(self) -> dict[str, Any]:
        saved = self._saved_values()
        resolved = _resolved()
        source = _source_label(resolved["sources"])
        return {
            "base_url": resolved["base_url"],
            "model": resolved["model"],
            "key_masked": mask_key(resolved["key"]),
            "has_key": bool(resolved["key"]),
            "updated_at": saved["updated_at"],
            "source": source,
            "effective_base_url": resolved["base_url"],
            "effective_model": resolved["model"],
            "effective_key_masked": mask_key(resolved["key"]),
            "effective_timeout": resolved["timeout"],
            "effective_source": source,
            "saved_base_url": saved["base_url"],
            "saved_model": saved["model"],
            "saved_key_masked": mask_key(saved["key"]),
            "saved_updated_at": saved["updated_at"],
            "sources": resolved["sources"],
            "env_fields": resolved["env_fields"],
        }


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def _resolved() -> dict[str, Any]:
    saved = SettingsStore()._saved_values()
    values = {
        "base_url": saved["base_url"].strip(),
        "model": saved["model"].strip(),
        "key": saved["key"].strip(),
        "timeout": "60",
    }
    sources: dict[str, str] = {}
    env_fields: list[str] = []
    pairs = (
        ("base_url", "LLM_BASE_URL"),
        ("model", "LLM_MODEL"),
        ("key", "LLM_API_KEY"),
        ("timeout", "LLM_TIMEOUT"),
    )
    for field, env_name in pairs:
        env_value = _env(env_name)
        if env_value:
            values[field] = env_value
            sources[field] = "env"
            env_fields.append(env_name)
        elif values[field]:
            sources[field] = "app"
        else:
            sources[field] = "none"
    return {**values, "sources": sources, "env_fields": env_fields}


def _source_label(sources: dict[str, str]) -> str:
    values = {sources.get("base_url"), sources.get("model"), sources.get("key")}
    if "env" in values and "app" in values:
        return "mixed"
    if "env" in values:
        return "environment"
    if "app" in values:
        return "database"
    return "none"


def effective_config() -> dict[str, Any]:
    resolved = _resolved()
    base_url = resolved["base_url"].rstrip("/")
    if not base_url or not resolved["model"] or not resolved["key"]:
        raise ModelConfigError("未配置运行时模型：LLM_BASE_URL、LLM_MODEL 与 LLM_API_KEY 必填")
    if not base_url.startswith(("http://", "https://")):
        raise ModelConfigError("LLM_BASE_URL 必须以 http:// 或 https:// 开头")
    try:
        timeout = float(resolved["timeout"])
    except ValueError as exc:
        raise ModelConfigError("LLM_TIMEOUT 必须是数字") from exc
    if timeout <= 0:
        raise ModelConfigError("LLM_TIMEOUT 必须大于 0")
    return {
        "base_url": base_url,
        "model": resolved["model"],
        "api_key": resolved["key"],
        "timeout": str(timeout),
        "sources": resolved["sources"],
        "env_fields": resolved["env_fields"],
    }


def save_settings(base_url: str, model: str, api_key: str | None = None) -> dict[str, Any]:
    if not base_url.strip() or not model.strip():
        raise ValueError("base_url 与 model 均不能为空")
    return SettingsStore().save(base_url, model, api_key)


def clear_key() -> dict[str, Any]:
    return SettingsStore().clear_key()


def settings_view() -> dict[str, Any]:
    return SettingsStore().view()


def probe_saved() -> dict[str, Any]:
    config = effective_config()
    result = probe_model(config=config)
    if result.get("status") == "failed":
        raise ModelCallError(str(result.get("detail", "probe failed")))
    return result


def apply_env() -> None:
    """Compatibility shim: runtime config is resolved at every call, never cached."""
    return None
