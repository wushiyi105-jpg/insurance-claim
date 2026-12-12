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
        base_url, model, sealed, updated = self._row()
        try:
            key = unseal(sealed) if sealed else ""
        except ValueError:
            key = ""
        source = "database" if base_url or model or sealed else "environment"
        if source == "environment":
            base_url = os.getenv("LLM_BASE_URL", "").strip()
            model = os.getenv("LLM_MODEL", "").strip()
            key = os.getenv("LLM_API_KEY", "").strip()
        return {
            "base_url": base_url,
            "model": model,
            "key_masked": mask_key(key),
            "has_key": bool(key),
            "updated_at": updated,
            "source": source,
        }


def save_settings(base_url: str, model: str, api_key: str | None = None) -> dict[str, Any]:
    if not base_url.strip() or not model.strip():
        raise ValueError("base_url 与 model 均不能为空")
    return SettingsStore().save(base_url, model, api_key)


def clear_key() -> dict[str, Any]:
    return SettingsStore().clear_key()


def settings_view() -> dict[str, Any]:
    return SettingsStore().view()


def _overlay_env(view: dict[str, Any]) -> dict[str, str | None]:
    sealed = SettingsStore()._row()[2]
    saved: dict[str, str | None] = {}
    for name, value in (
        ("LLM_BASE_URL", view["base_url"]),
        ("LLM_MODEL", view["model"]),
        ("LLM_API_KEY", unseal(sealed) if sealed else ""),
    ):
        if value:
            saved[name] = os.environ.get(name)
            os.environ[name] = value
    return saved


def probe_saved() -> dict[str, Any]:
    view = settings_view()
    if not view["base_url"]:
        raise ModelConfigError("尚未保存模型地址")
    previous = _overlay_env(view)
    try:
        result = probe_model()
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    if result.get("status") == "failed":
        raise ModelCallError(str(result.get("detail", "probe failed")))
    return result


def apply_env() -> None:
    try:
        _overlay_env(settings_view())
    except (sqlite3.Error, OSError):
        return


