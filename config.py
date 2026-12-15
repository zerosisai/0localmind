"""LocalMind Engine — configuration loader.

Settings are resolved with the following precedence (highest first):

    1. Environment variables (``LOCALMIND_*`` or the short aliases such as ``MODELS_DIR``)
    2. ``config.json`` (``LOCALMIND_CONFIG`` or ``./config.json`` next to this file)
    3. Built-in defaults

A ``.env`` file (next to this file, or in the current working directory) is loaded
automatically when ``python-dotenv`` is installed. Real environment variables always
win over values from ``.env``.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Dict, Optional

try:  # python-dotenv is listed in requirements.txt, but keep the loader usable without it
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - optional dependency
    load_dotenv = None  # type: ignore[assignment]

if getattr(sys, "frozen", False):
    # Single-file executable (PyInstaller): keep config.json, .env and models/ next to the .exe.
    PROJECT_DIR = Path(sys.executable).resolve().parent
else:
    PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_FILE = PROJECT_DIR / "config.json"
DEFAULT_MODELS_DIR = PROJECT_DIR / "models"

APP_NAME = "LocalMind Engine"
APP_VERSION = "1.0.0"


class ConfigError(ValueError):
    """Raised when a configuration value cannot be parsed."""


def _load_dotenv_files() -> None:
    if load_dotenv is None:
        return
    for candidate in (PROJECT_DIR / ".env", Path.cwd() / ".env"):
        try:
            if candidate.is_file():
                load_dotenv(candidate, override=False)
        except Exception:
            # A broken .env file must never prevent the app from starting.
            pass


_load_dotenv_files()


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #
_TRUE_VALUES = {"1", "true", "yes", "on", "y"}
_FALSE_VALUES = {"0", "false", "no", "off", "n", ""}


def _parse_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ConfigError(f"Invalid boolean for '{name}': {value!r} (use true/false)")


def _parse_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"Invalid integer for '{name}': {value!r}")
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise ConfigError(f"Invalid integer for '{name}': {value!r}") from None


def _parse_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"Invalid number for '{name}': {value!r}")
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        raise ConfigError(f"Invalid number for '{name}': {value!r}") from None


def _parse_str(value: Any, name: str) -> str:
    return str(value).strip()


def resolve_path(value: Any) -> Path:
    """Expand ``~`` / environment variables and make relative paths project-relative."""
    text = os.path.expandvars(str(value).strip())
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path.resolve()


def auto_threads() -> int:
    """Sensible CPU thread count: physical cores (falls back to logical cores)."""
    physical = 0
    try:
        import psutil

        physical = psutil.cpu_count(logical=False) or 0
    except Exception:
        physical = 0
    logical = os.cpu_count() or 4
    return max(1, int(physical or logical))


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 11434
    models_dir: Path = DEFAULT_MODELS_DIR
    threads: int = 0  # 0 = auto (physical CPU cores)
    ctx_size: int = 4096
    n_batch: int = 512
    n_gpu_layers: int = 0
    use_mmap: bool = True
    use_mlock: bool = False
    keep_alive: float = 300.0  # idle seconds before a model is unloaded; 0 = never
    verbose: bool = False
    chat_format: Optional[str] = None
    log_level: str = "info"
    cors_origins: str = "*"
    api_key: str = ""  # static API key; when set, every /api and /v1 request needs a key
    require_api_key: bool = False  # require a key created in the Web UI / `localmind key create`
    config_file: Optional[Path] = None

    def __post_init__(self) -> None:
        self.models_dir = resolve_path(self.models_dir)
        self.host = (self.host or "127.0.0.1").strip() or "127.0.0.1"
        self.port = int(self.port)
        self.threads = int(self.threads)
        self.ctx_size = int(self.ctx_size)
        self.n_batch = int(self.n_batch)
        self.n_gpu_layers = int(self.n_gpu_layers)
        self.use_mmap = bool(self.use_mmap)
        self.use_mlock = bool(self.use_mlock)
        self.keep_alive = float(self.keep_alive)
        self.verbose = bool(self.verbose)
        self.log_level = (self.log_level or "info").strip().lower()
        self.cors_origins = (self.cors_origins or "*").strip() or "*"
        self.api_key = (self.api_key or "").strip()
        self.require_api_key = bool(self.require_api_key)
        if self.chat_format is not None:
            self.chat_format = str(self.chat_format).strip() or None
        if not (1 <= self.port <= 65535):
            raise ConfigError(f"port must be between 1 and 65535 (got {self.port})")
        if self.threads < 0:
            raise ConfigError(f"threads must be >= 0 (0 = auto), got {self.threads}")
        if not (256 <= self.ctx_size <= 131072):
            raise ConfigError(f"ctx_size must be between 256 and 131072 (got {self.ctx_size})")
        if self.n_batch < 1:
            raise ConfigError(f"n_batch must be >= 1 (got {self.n_batch})")
        if self.keep_alive < 0:
            raise ConfigError(f"keep_alive must be >= 0 seconds (got {self.keep_alive})")

    # -- derived values ---------------------------------------------------- #
    @property
    def n_threads(self) -> int:
        """Thread count actually passed to llama.cpp."""
        return self.threads if self.threads > 0 else auto_threads()

    @property
    def cors_origin_list(self) -> list:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()] or ["*"]

    def ensure_models_dir(self) -> Path:
        self.models_dir.mkdir(parents=True, exist_ok=True)
        return self.models_dir

    def public_dict(self) -> Dict[str, Any]:
        """JSON-serialisable view (safe to expose through the API)."""
        return {
            "host": self.host,
            "port": self.port,
            "models_dir": str(self.models_dir),
            "threads": self.n_threads,
            "threads_setting": self.threads,
            "ctx_size": self.ctx_size,
            "n_batch": self.n_batch,
            "n_gpu_layers": self.n_gpu_layers,
            "use_mmap": self.use_mmap,
            "use_mlock": self.use_mlock,
            "keep_alive": self.keep_alive,
            "chat_format": self.chat_format,
            "verbose": self.verbose,
            "require_api_key": bool(self.require_api_key or self.api_key),
            "api_key_set": bool(self.api_key),
        }


# Environment variable lookup table: field name -> (LOCALMIND_ name, short alias names)
_ENV_LOOKUP: Dict[str, tuple] = {
    "host": ("LOCALMIND_HOST", ("HOST",)),
    "port": ("LOCALMIND_PORT", ("PORT",)),
    "models_dir": ("LOCALMIND_MODELS_DIR", ("MODELS_DIR",)),
    "threads": ("LOCALMIND_THREADS", ("THREADS",)),
    "ctx_size": ("LOCALMIND_CTX_SIZE", ("CTX_SIZE", "N_CTX")),
    "n_batch": ("LOCALMIND_N_BATCH", ("N_BATCH",)),
    "n_gpu_layers": ("LOCALMIND_N_GPU_LAYERS", ("N_GPU_LAYERS",)),
    "use_mmap": ("LOCALMIND_USE_MMAP", ("USE_MMAP",)),
    "use_mlock": ("LOCALMIND_USE_MLOCK", ("USE_MLOCK",)),
    "keep_alive": ("LOCALMIND_KEEP_ALIVE", ("KEEP_ALIVE",)),
    "verbose": ("LOCALMIND_VERBOSE", ("VERBOSE",)),
    "chat_format": ("LOCALMIND_CHAT_FORMAT", ("CHAT_FORMAT",)),
    "log_level": ("LOCALMIND_LOG_LEVEL", ("LOG_LEVEL",)),
    "cors_origins": ("LOCALMIND_CORS_ORIGINS", ("CORS_ORIGINS",)),
    "api_key": ("LOCALMIND_API_KEY", ("API_KEY",)),
    "require_api_key": ("LOCALMIND_REQUIRE_API_KEY", ("REQUIRE_API_KEY",)),
}

# config.json accepts the field names above plus these friendly aliases
_FILE_ALIASES: Dict[str, tuple] = {
    "n_ctx": "ctx_size",
    "ctx": "ctx_size",
    "context_size": "ctx_size",
    "num_threads": "threads",
    "gpu_layers": "n_gpu_layers",
    "models_path": "models_dir",
    "models": "models_dir",
    "require_auth": "require_api_key",
}

_PARSERS = {
    "host": _parse_str,
    "port": _parse_int,
    "models_dir": _parse_str,
    "threads": _parse_int,
    "ctx_size": _parse_int,
    "n_batch": _parse_int,
    "n_gpu_layers": _parse_int,
    "use_mmap": _parse_bool,
    "use_mlock": _parse_bool,
    "keep_alive": _parse_float,
    "verbose": _parse_bool,
    "chat_format": _parse_str,
    "log_level": _parse_str,
    "cors_origins": _parse_str,
    "api_key": _parse_str,
    "require_api_key": _parse_bool,
}


def _env_value(field_name: str) -> Optional[str]:
    primary, aliases = _ENV_LOOKUP.get(field_name, (None, ()))
    names = ([primary] if primary else []) + list(aliases)
    for name in names:
        raw = os.environ.get(name)
        if raw is not None and str(raw).strip() != "":
            return str(raw)
    return None


def _read_config_file(path: Optional[Path]) -> Dict[str, Any]:
    candidates = []
    env_cfg = os.environ.get("LOCALMIND_CONFIG", "").strip()
    if path is not None:
        candidates.append(Path(path))
    elif env_cfg:
        candidates.append(resolve_path(env_cfg))
    else:
        candidates.append(DEFAULT_CONFIG_FILE)
    for candidate in candidates:
        try:
            if candidate.is_file():
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data["__path__"] = str(candidate.resolve())
                    return data
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Could not parse {candidate}: {exc}") from None
        except OSError:
            continue
    return {}


def load_settings(config_file: Optional[Path] = None) -> Settings:
    """Build :class:`Settings` from environment variables, config.json and defaults."""
    file_cfg = _read_config_file(config_file)
    used_path = file_cfg.get("__path__")
    normalised: Dict[str, Any] = {}
    valid_fields = {f.name for f in fields(Settings)} - {"config_file"}
    for key, value in file_cfg.items():
        if key.startswith("__"):
            continue
        name = _FILE_ALIASES.get(key, key)
        if name in valid_fields and value is not None:
            normalised[name] = value

    values: Dict[str, Any] = {}
    for name in valid_fields:
        env_raw = _env_value(name)
        parser = _PARSERS[name]
        if env_raw is not None:
            values[name] = parser(env_raw, name)
        elif name in normalised:
            values[name] = parser(normalised[name], f"{name} (config.json)")
    settings = Settings(**values)
    settings.config_file = Path(used_path) if used_path else None
    return settings


__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "ConfigError",
    "DEFAULT_CONFIG_FILE",
    "DEFAULT_MODELS_DIR",
    "PROJECT_DIR",
    "Settings",
    "auto_threads",
    "load_settings",
    "resolve_path",
]
