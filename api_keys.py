"""LocalMind Engine — API key store and verification helpers.

Keys are stored **hashed** (SHA-256) in ``<models_dir>/.localmind/keys.json``.
The plaintext key is shown exactly once, when it is created.

Key format: ``lm-`` followed by 43 URL-safe characters (256 bits of entropy), so it
works everywhere a bearer token is accepted (OpenAI SDKs, Ollama clients, curl).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

KEY_PREFIX = "lm-"
KEY_VISIBLE_CHARS = 11  # e.g. "lm-AbCdEfGh" shown in lists so a key can be recognised
KEY_FILE_NAME = "keys.json"
MAX_KEYS = 100
MAX_NAME_LEN = 60


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def generate_key() -> str:
    """Create a new random API key (``lm-`` + 256 bits, URL-safe)."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _prefix_of(key: str) -> str:
    return key[:KEY_VISIBLE_CHARS]


class ApiKeyStore:
    """Thread-safe JSON-backed store for API keys and the "require key" switch."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._require = False
        self._keys: List[Dict[str, Any]] = []
        self._last_touch_save = 0.0
        self.load()

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #
    def load(self) -> None:
        with self._lock:
            self._require = False
            self._keys = []
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if not isinstance(data, dict):
                return
            self._require = bool(data.get("require_api_key", False))
            raw_keys = data.get("keys")
            if isinstance(raw_keys, list):
                for item in raw_keys:
                    if not isinstance(item, dict):
                        continue
                    key_id = str(item.get("id") or "").strip()
                    digest = str(item.get("hash") or "").strip()
                    if not key_id or not digest:
                        continue
                    self._keys.append(
                        {
                            "id": key_id,
                            "name": str(item.get("name") or "API key")[:MAX_NAME_LEN],
                            "prefix": str(item.get("prefix") or (KEY_PREFIX + "...")),
                            "hash": digest,
                            "created_at": str(item.get("created_at") or iso_now()),
                            "last_used_at": item.get("last_used_at"),
                        }
                    )

    def _save(self) -> None:
        payload = {"version": 1, "require_api_key": self._require, "keys": self._keys}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except OSError:
            # A read-only disk must never crash an API request.
            pass

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #
    @property
    def require_api_key(self) -> bool:
        with self._lock:
            return self._require

    def key_count(self) -> int:
        with self._lock:
            return len(self._keys)

    def set_require(self, enabled: bool) -> bool:
        with self._lock:
            self._require = bool(enabled)
            self._save()
            return self._require

    # ------------------------------------------------------------------ #
    # CRUD
    # ------------------------------------------------------------------ #
    @staticmethod
    def public_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": entry.get("id"),
            "name": entry.get("name"),
            "prefix": entry.get("prefix"),
            "created_at": entry.get("created_at"),
            "last_used_at": entry.get("last_used_at"),
        }

    def list_public(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self.public_entry(k) for k in self._keys]

    def create(self, name: Optional[str] = None) -> Dict[str, Any]:
        label = (str(name).strip() if name else "")[:MAX_NAME_LEN] or "API key"
        with self._lock:
            if len(self._keys) >= MAX_KEYS:
                raise ValueError(f"Too many API keys (limit {MAX_KEYS}). Revoke one first.")
            key = generate_key()
            entry = {
                "id": secrets.token_hex(4),
                "name": label,
                "prefix": _prefix_of(key),
                "hash": hash_key(key),
                "created_at": iso_now(),
                "last_used_at": None,
            }
            self._keys.append(entry)
            self._save()
            created = self.public_entry(entry)
            created["key"] = key  # plaintext returned exactly once
            return created

    def delete(self, key_id: str) -> bool:
        wanted = (key_id or "").strip()
        if not wanted:
            return False
        with self._lock:
            before = len(self._keys)
            self._keys = [k for k in self._keys if k["id"] != wanted]
            if len(self._keys) == before:
                return False
            self._save()
            return True

    # ------------------------------------------------------------------ #
    # Verification
    # ------------------------------------------------------------------ #
    def verify(self, token: str, static_key: str = "") -> bool:
        """Return True when ``token`` matches the static key or a stored key."""
        candidate = (token or "").strip()
        if not candidate:
            return False
        if static_key and hmac.compare_digest(candidate, static_key):
            return True
        digest = hash_key(candidate)
        with self._lock:
            matched: Optional[Dict[str, Any]] = None
            for entry in self._keys:
                if hmac.compare_digest(digest, entry["hash"]):
                    matched = entry
                    break
            if matched is None:
                return False
            matched["last_used_at"] = iso_now()
            now = time.time()
            if now - self._last_touch_save >= 30.0:
                self._last_touch_save = now
                self._save()
            return True


__all__ = [
    "ApiKeyStore",
    "KEY_FILE_NAME",
    "KEY_PREFIX",
    "MAX_KEYS",
    "MAX_NAME_LEN",
    "generate_key",
    "hash_key",
    "iso_now",
]
