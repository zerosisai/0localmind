"""LocalMind Engine — FastAPI server, model manager and API routes.

A lightweight local LLM runner that is API-compatible with both:

* **Ollama**  — ``/api/chat``, ``/api/generate``, ``/api/tags``, ``/api/pull``,
  ``/api/delete``, ``/api/ps``, ``/api/version``
* **OpenAI**  — ``/v1/chat/completions``, ``/v1/completions``, ``/v1/models``

Inference is performed in-process with ``llama-cpp-python`` on the CPU. Only ONE
model is ever resident in RAM: requesting a different model unloads (deletes) the
current ``Llama`` instance, runs ``gc.collect()`` and trims the process working set
before the next ``.gguf`` file is loaded.

Run directly::

    python server.py                 # uvicorn server:app on 127.0.0.1:11434
    uvicorn server:app --port 11434
    localmind serve                  # via the CLI
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import hashlib
import io
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

import httpx
import psutil
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from api_keys import ApiKeyStore, KEY_FILE_NAME
from config import (
    APP_NAME,
    APP_VERSION,
    PROJECT_DIR,
    Settings,
    load_settings,
)

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
log = logging.getLogger("localmind")

def _find_static_dir() -> Path:
    """Locate the ``static/`` directory (project dir, bundled exe data, or non-editable install)."""
    candidates = [PROJECT_DIR / "static"]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(Path(bundle_dir) / "static")
    candidates.extend(
        [
            Path(sys.prefix) / "localmind-engine" / "static",
            Path(__file__).resolve().parent / "static",
        ]
    )
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return PROJECT_DIR / "static"


STATIC_DIR = _find_static_dir()
INDEX_HTML = STATIC_DIR / "index.html"

USER_AGENT = f"localmind-engine/{APP_VERSION}"
OLLAMA_COMPAT_VERSION = "0.5.7"  # Ollama API level we implement (used by /api/version)

GGUF_SUFFIX = ".gguf"
META_DIR_NAME = ".localmind"
PARTS_DIR_NAME = ".parts"
INDEX_FILE_NAME = "index.json"

STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

DOWNLOAD_CHUNK_SIZE = 512 * 1024
HASH_CHUNK_SIZE = 1024 * 1024
PROGRESS_INTERVAL = 0.25  # seconds between progress events while downloading
GIB = 1024 ** 3

QUANT_PRIORITY = [
    "q4_k_m", "q4_k_s", "q4_0", "iq4_xs", "q5_k_m", "q5_k_s", "q5_0",
    "q3_k_m", "q3_k_s", "q2_k", "q8_0", "f16", "bf16", "fp16",
]


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class LocalMindError(Exception):
    """Base error with an HTTP status code and a machine-readable code."""

    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, status_code: Optional[int] = None, code: Optional[str] = None):
        super().__init__(message)
        if status_code is not None:
            self.status_code = int(status_code)
        if code is not None:
            self.code = code


class BadRequestError(LocalMindError):
    status_code = 400
    code = "invalid_request"


class ModelNotFoundError(LocalMindError):
    status_code = 404
    code = "model_not_found"


class ModelLoadError(LocalMindError):
    status_code = 500
    code = "model_load_failed"


class ModelBusyError(LocalMindError):
    status_code = 409
    code = "model_busy"


class PullError(LocalMindError):
    status_code = 400
    code = "pull_failed"


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _iso(ts: Optional[float]) -> str:
    """UTC timestamp in the format Ollama uses (``2026-01-01T12:00:00.000Z``)."""
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _iso_now() -> str:
    return _iso(time.time())


def _mb(value: float) -> str:
    return f"{value / (1024 * 1024):.0f} MB"


def human_size(num: Optional[float]) -> str:
    if num is None:
        return "?"
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.2f} {unit}" if size < 100 else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def _unlink_quiet(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _rss_bytes() -> int:
    try:
        return int(psutil.Process().memory_info().rss)
    except Exception:
        return 0


def _release_memory() -> int:
    """Run ``gc.collect()`` and give freed pages back to the OS where possible."""
    collected = gc.collect()
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            import ctypes

            libc = ctypes.CDLL("libc.so.6")
            libc.malloc_trim(0)
        except Exception:
            pass
    elif os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32")
            psapi = ctypes.WinDLL("psapi")
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
            psapi.EmptyWorkingSet.restype = ctypes.c_int
            psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
        except Exception:
            pass
    return collected


# --------------------------------------------------------------------------- #
# Model files in MODELS_DIR
# --------------------------------------------------------------------------- #
@dataclass
class ModelFile:
    name: str        # canonical model id == filename without ".gguf"
    filename: str    # file name on disk
    path: Path
    size: int
    mtime: float

    @property
    def modified_iso(self) -> str:
        return _iso(self.mtime)


def list_model_files(models_dir: Union[str, Path]) -> List[ModelFile]:
    """Return every ``*.gguf`` file directly inside ``models_dir`` (sorted by name)."""
    root = Path(models_dir)
    if not root.is_dir():
        return []
    result: List[ModelFile] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    for entry in entries:
        try:
            if entry.name.startswith(".") or not entry.is_file():
                continue
            if not entry.name.lower().endswith(GGUF_SUFFIX):
                continue
            stat = entry.stat()
        except OSError:
            continue
        if stat.st_size <= 0:
            continue
        result.append(
            ModelFile(
                name=entry.name[: -len(GGUF_SUFFIX)],
                filename=entry.name,
                path=entry,
                size=int(stat.st_size),
                mtime=float(stat.st_mtime),
            )
        )
    result.sort(key=lambda item: item.name.lower())
    return result


def sanitize_model_ref(ref: str) -> str:
    """Normalise a user supplied model reference to a bare model id."""
    text = str(ref or "").strip()
    if text.lower().endswith(GGUF_SUFFIX):
        text = text[: -len(GGUF_SUFFIX)]
    if text.lower().endswith(":latest"):
        text = text[: -len(":latest")]
    if not text:
        raise BadRequestError("Model name must not be empty")
    if "/" in text or "\\" in text or ".." in text or "\x00" in text or ":" in text:
        raise BadRequestError(f"Invalid model name: {ref!r} (use the model name as shown by `localmind list`)")
    return text.strip()


def resolve_model_file(models_dir: Union[str, Path], ref: str) -> ModelFile:
    """Find a model file by name (``foo``, ``foo.gguf``, ``foo:latest``; case-insensitive)."""
    want = sanitize_model_ref(ref)
    files = list_model_files(models_dir)
    for item in files:
        if item.name == want:
            return item
    lowered = want.lower()
    for item in files:
        if item.name.lower() == lowered:
            return item
    available = ", ".join(item.name for item in files[:8]) or "none"
    raise ModelNotFoundError(
        f"Model '{want}' was not found in {models_dir}. "
        f"Run `localmind list` to see local models or pull one with `localmind pull <repo_id> <filename>` "
        f"(available: {available})."
    )


_QUANT_RE = re.compile(r"(iq\d+_[a-z_]+|q\d+_k_[msl]|q\d+_k|q\d+_\d|bf16|f16|fp16)", re.IGNORECASE)
_PARAM_RE = re.compile(r"(?:^|[-_.])(\d+(?:\.\d+)?)([bBmM])(?=[-_.]|$)")


def _model_details(model: ModelFile) -> Dict[str, Any]:
    quant = ""
    match = _QUANT_RE.search(model.name)
    if match:
        quant = match.group(1).upper()
    params = ""
    match = _PARAM_RE.search(model.name)
    if match:
        params = f"{match.group(1)}{match.group(2).upper()}"
    return {
        "parent_model": "",
        "format": "gguf",
        "family": "",
        "families": [],
        "parameter_size": params,
        "quantization_level": quant,
    }


def sha256_file(path: Path, cancel: Optional[threading.Event] = None) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("hashing cancelled")
            block = handle.read(HASH_CHUNK_SIZE)
            if not block:
                break
            hasher.update(block)
    return hasher.hexdigest()


class DigestIndex:
    """Persistent cache of model sha256 digests (``MODELS_DIR/.localmind/index.json``).

    Digests are used for Ollama-style ``digest`` fields. New files are hashed once in a
    background thread; downloads already know their digest and store it immediately.
    """

    def __init__(self, models_dir: Path):
        self.models_dir = Path(models_dir)
        self.path = self.models_dir / META_DIR_NAME / INDEX_FILE_NAME
        self._lock = threading.Lock()
        self._data: Dict[str, Dict[str, Any]] = {}
        self._hashing: set = set()
        self._worker: Optional[threading.Thread] = None
        self._load()

    # -- persistence -------------------------------------------------------- #
    def _load(self) -> None:
        try:
            if self.path.is_file():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        except Exception:
            self._data = {}

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    # -- public API --------------------------------------------------------- #
    def get(self, model: ModelFile) -> Optional[str]:
        with self._lock:
            entry = self._data.get(model.name)
        if not entry:
            return None
        try:
            if int(entry.get("size", -1)) != model.size:
                return None
            if abs(float(entry.get("mtime", -1.0)) - model.mtime) > 1e-3:
                return None
            digest = entry.get("sha256")
            return str(digest) if digest else None
        except (TypeError, ValueError):
            return None

    def set(self, name: str, size: int, mtime: float, digest: str) -> None:
        if not digest:
            return
        with self._lock:
            self._data[name] = {"size": int(size), "mtime": float(mtime), "sha256": digest.lower()}
            self._save_locked()

    def forget(self, name: str) -> None:
        with self._lock:
            if self._data.pop(name, None) is not None:
                self._save_locked()

    def prune(self, files: List[ModelFile]) -> None:
        names = {item.name for item in files}
        with self._lock:
            stale = [key for key in self._data if key not in names]
            for key in stale:
                self._data.pop(key, None)
            if stale:
                self._save_locked()

    def ensure_async(self, files: List[ModelFile]) -> None:
        """Hash any models missing from the index in a single background thread."""
        with self._lock:
            todo = [m for m in files if m.name not in self._hashing and self._cached_missing_locked(m)]
            if not todo:
                return
            if self._worker is not None and self._worker.is_alive():
                # let the running worker pick these up on its next loop
                self._pending_extra = todo  # type: ignore[attr-defined]
                return
            self._hashing.update(m.name for m in todo)
            self._worker = threading.Thread(target=self._hash_worker, args=(todo,), name="localmind-digest", daemon=True)
            self._worker.start()

    def _cached_missing_locked(self, model: ModelFile) -> bool:
        entry = self._data.get(model.name)
        if not entry:
            return True
        try:
            return int(entry.get("size", -1)) != model.size or abs(float(entry.get("mtime", -1.0)) - model.mtime) > 1e-3
        except (TypeError, ValueError):
            return True

    def _hash_worker(self, todo: List[ModelFile]) -> None:
        queue = list(todo)
        while queue:
            model = queue.pop(0)
            try:
                if model.path.is_file() and self.get(model) is None:
                    stat = model.path.stat()
                    digest = sha256_file(model.path)
                    self.set(model.name, int(stat.st_size), float(stat.st_mtime), digest)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._hashing.discard(model.name)
                    extra = getattr(self, "_pending_extra", None)
                    if extra:
                        self._pending_extra = []
                        for item in extra:
                            if item.name not in self._hashing and self._cached_missing_locked(item):
                                self._hashing.add(item.name)
                                queue.append(item)


# --------------------------------------------------------------------------- #
# Model manager — strict single-model residency
# --------------------------------------------------------------------------- #
class ModelManager:
    """Owns the single llama-cpp-python ``Llama`` instance.

    Access is serialised: :meth:`begin` waits until no other generation is running,
    switches models if required (unload → ``gc.collect()`` → trim → load) and marks the
    manager busy until :meth:`finish` is called. Because only one generation runs at a
    time, prompts never fight over the same llama.cpp context and RAM stays bounded.
    """

    REAPER_TICK = 2.0

    def __init__(self, settings: Settings):
        self.settings = settings
        self._cond = threading.Condition(threading.Lock())
        self._busy = False
        self._llm: Any = None
        self._loaded: Optional[ModelFile] = None
        self._loaded_at: Optional[float] = None
        self._last_used: float = 0.0
        self._idle_ttl: Optional[float] = None  # per-load override; None => settings.keep_alive
        self._ctx_size: Optional[int] = None
        self._load_duration: float = 0.0
        self._reaper: Optional[threading.Thread] = None
        self._stop_reaper = threading.Event()

    # -- introspection ------------------------------------------------------ #
    def loaded_name(self) -> Optional[str]:
        with self._cond:
            return self._loaded.name if self._loaded is not None else None

    @property
    def is_busy(self) -> bool:
        with self._cond:
            return self._busy

    def _effective_ttl_locked(self) -> float:
        return self.settings.keep_alive if self._idle_ttl is None else self._idle_ttl

    def status(self) -> Dict[str, Any]:
        with self._cond:
            loaded = self._loaded
            busy = self._busy
            loaded_at = self._loaded_at
            last_used = self._last_used
            ttl = self._effective_ttl_locked() if loaded is not None else self.settings.keep_alive
            ctx = self._ctx_size
            load_dur = self._load_duration
        vm = psutil.virtual_memory()
        try:
            rss = int(psutil.Process().memory_info().rss)
        except Exception:
            rss = 0
        return {
            "loaded_model": loaded.name if loaded is not None else None,
            "loaded_path": str(loaded.path) if loaded is not None else None,
            "loaded_at": _iso(loaded_at) if loaded_at else None,
            "ctx_size": ctx if ctx is not None else self.settings.ctx_size,
            "busy": busy,
            "keep_alive": ttl,
            "idle_seconds": round(max(0.0, time.time() - last_used), 1) if loaded is not None else None,
            "load_duration": round(load_dur, 3),
            "ram": {
                "total": int(vm.total),
                "used": int(vm.total - vm.available),
                "available": int(vm.available),
                "percent": float(vm.percent),
                "process_rss": rss,
            },
        }

    # -- exclusive access --------------------------------------------------- #
    def begin(self, model_ref: str, keep_alive: Optional[float] = None, ctx_override: Optional[int] = None) -> Tuple[str, float]:
        """Acquire the manager, loading/switching models as needed.

        Returns ``(canonical_model_name, load_seconds)`` where ``load_seconds`` is 0.0
        when the requested model was already resident. The caller MUST call
        :meth:`finish` in a ``finally`` block.
        """
        info = resolve_model_file(self.settings.models_dir, model_ref)
        target_ctx = int(ctx_override) if ctx_override else int(self.settings.ctx_size)
        with self._cond:
            while self._busy:
                self._cond.wait()
            self._busy = True
            load_secs = 0.0
            try:
                same = (
                    self._llm is not None
                    and self._loaded is not None
                    and self._loaded.name == info.name
                    and self._ctx_size == target_ctx
                    and info.path.is_file()
                )
                if not same:
                    load_secs = self._load_locked(info, target_ctx)
                self._idle_ttl = keep_alive
                self._last_used = time.time()
            except BaseException:
                self._busy = False
                self._cond.notify_all()
                raise
            return info.name, load_secs

    def current(self) -> Any:
        """The resident ``Llama`` instance (only valid between begin/finish)."""
        return self._llm

    def finish(self) -> None:
        """Release the manager after a generation. Unloads immediately for keep_alive=0."""
        with self._cond:
            self._busy = False
            self._last_used = time.time()
            try:
                if self._llm is not None and self._effective_ttl_locked() == 0:
                    self._unload_locked("keep_alive=0")
            finally:
                self._cond.notify_all()

    def run(self, model_ref: str, fn: Callable[[Any, str, float], Any], keep_alive: Optional[float] = None, ctx_override: Optional[int] = None) -> Any:
        """Convenience wrapper for non-streaming work: ``fn(llm, name, load_seconds)``."""
        name, load_secs = self.begin(model_ref, keep_alive, ctx_override)
        try:
            return fn(self._llm, name, load_secs)
        finally:
            self.finish()

    # -- loading / unloading (lock must be held) ----------------------------- #
    def _load_locked(self, info: ModelFile, ctx_size: int) -> float:
        if self._llm is not None:
            self._unload_locked("switching model")
        try:
            from llama_cpp import Llama
        except Exception as exc:  # pragma: no cover - depends on environment
            raise ModelLoadError(
                f"llama-cpp-python could not be imported ({type(exc).__name__}: {exc}). "
                "Install the requirements first: pip install -r requirements.txt"
            ) from exc
        if not info.path.is_file():
            raise ModelNotFoundError(f"Model file '{info.path}' no longer exists on disk")

        s = self.settings
        threads = s.n_threads
        batch = max(1, min(int(s.n_batch), int(ctx_size)))
        kwargs: Dict[str, Any] = {
            "model_path": str(info.path),
            "n_ctx": int(ctx_size),
            "n_threads": threads,
            "n_threads_batch": threads,
            "n_batch": batch,
            "n_gpu_layers": int(s.n_gpu_layers),
            "use_mmap": bool(s.use_mmap),
            "use_mlock": bool(s.use_mlock),
            "verbose": bool(s.verbose),
        }
        if s.chat_format:
            kwargs["chat_format"] = s.chat_format

        rss_before = _rss_bytes()
        log.info(
            "Loading model '%s' (%s, n_ctx=%d, threads=%d, mmap=%s) — %.0f MB RSS before load",
            info.name, human_size(info.size), ctx_size, threads, s.use_mmap, rss_before / (1024 * 1024),
        )
        started = time.time()
        try:
            if s.verbose:
                llm = Llama(**kwargs)
            else:
                # llama.cpp prints a couple of C-level info lines during load; hide them.
                with contextlib.redirect_stderr(io.StringIO()):
                    llm = Llama(**kwargs)
        except Exception as exc:
            _release_memory()
            raise ModelLoadError(
                f"Failed to load model '{info.name}': {type(exc).__name__}: {exc}. "
                "The file may be corrupt, incomplete, or incompatible with this build of llama-cpp-python."
            ) from exc

        elapsed = time.time() - started
        self._llm = llm
        self._loaded = info
        self._loaded_at = time.time()
        self._ctx_size = int(ctx_size)
        self._load_duration = elapsed
        log.info(
            "Model '%s' loaded in %.2fs (RSS %s -> %s, chat_format=%s)",
            info.name, elapsed, _mb(rss_before), _mb(_rss_bytes()), getattr(llm, "chat_format", "?"),
        )
        return elapsed

    def _unload_locked(self, reason: str = "unloaded") -> bool:
        if self._llm is None:
            return False
        name = self._loaded.name if self._loaded is not None else "?"
        rss_before = _rss_bytes()
        self._llm = None
        self._loaded = None
        self._loaded_at = None
        self._ctx_size = None
        self._idle_ttl = None
        collected = _release_memory()
        log.info(
            "Unloaded model '%s' (%s); gc collected %d object(s); RSS %s -> %s",
            name, reason, collected, _mb(rss_before), _mb(_rss_bytes()),
        )
        return True

    # -- explicit unload ------------------------------------------------------ #
    def unload(self, timeout: float = 30.0) -> bool:
        """Unload the resident model, waiting up to ``timeout`` seconds for busy work."""
        deadline = time.time() + timeout
        with self._cond:
            while self._busy:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise ModelBusyError("The model is busy generating a response; try again when the current request finishes.")
                self._cond.wait(remaining)
            return self._unload_locked("manual unload")

    def unload_if_loaded(self, model_name: str, timeout: float = 30.0) -> bool:
        """Unload only when ``model_name`` is the resident model (used before delete/replace)."""
        deadline = time.time() + timeout
        with self._cond:
            while self._busy:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise ModelBusyError("The model is busy generating a response; try again when the current request finishes.")
                self._cond.wait(remaining)
            if self._llm is not None and self._loaded is not None and self._loaded.name.lower() == str(model_name).lower():
                return self._unload_locked("model is being deleted or replaced")
            return False

    # -- idle reaper ---------------------------------------------------------- #
    def start_reaper(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._stop_reaper.clear()
        self._reaper = threading.Thread(target=self._reap_loop, name="localmind-reaper", daemon=True)
        self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop_reaper.wait(self.REAPER_TICK):
            try:
                with self._cond:
                    if self._busy or self._llm is None:
                        continue
                    ttl = self._effective_ttl_locked()
                    if ttl > 0 and (time.time() - self._last_used) >= ttl:
                        self._unload_locked(f"idle for {ttl:.0f}s (keep_alive)")
            except Exception:  # pragma: no cover - defensive
                log.exception("Idle reaper failed")

    def shutdown(self) -> None:
        self._stop_reaper.set()
        if self._reaper is not None:
            self._reaper.join(timeout=self.REAPER_TICK + 1.0)
        try:
            deadline = time.time() + 10.0
            with self._cond:
                while self._busy:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        break
                    self._cond.wait(remaining)
                self._unload_locked("server shutdown")
        except Exception:  # pragma: no cover - defensive
            pass


# --------------------------------------------------------------------------- #
# Hugging Face model download (pull)
# --------------------------------------------------------------------------- #
@dataclass
class PullTarget:
    repo_id: str
    filename: str
    dest_name: str
    size: Optional[int]
    sha256: Optional[str]
    url: str
    token: Optional[str] = None


def _hf_token() -> Optional[str]:
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    if token:
        return token.strip()
    try:
        from huggingface_hub import get_token

        value = get_token()
        return value.strip() if isinstance(value, str) and value.strip() else None
    except Exception:
        return None


def parse_pull_reference(ref: str) -> Tuple[str, Optional[str], Optional[str]]:
    """Parse ``[hf.co/]owner/repo[:filename-or-quant]`` into ``(repo_id, filename, hint)``."""
    text = str(ref or "").strip()
    lowered = text.lower()
    for prefix in ("https://huggingface.co/", "http://huggingface.co/", "huggingface.co/", "hf.co/", "hf/"):
        if lowered.startswith(prefix):
            text = text[len(prefix):]
            break
    tag: Optional[str] = None
    if ":" in text:
        text, tag = text.rsplit(":", 1)
    parts = [p for p in text.strip("/").split("/") if p]
    if len(parts) < 2:
        raise BadRequestError(
            "Model reference must look like 'owner/repo' or 'owner/repo:filename-or-quant' "
            "(for example 'Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m')"
        )
    repo_id = f"{parts[0]}/{parts[1]}"
    extra = "/".join(parts[2:]) if len(parts) > 2 else None
    filename: Optional[str] = None
    hint: Optional[str] = None
    if extra:
        if extra.lower().endswith(GGUF_SUFFIX):
            filename = extra
        else:
            hint = extra
    if tag:
        tag = tag.strip()
        if tag:
            if tag.lower().endswith(GGUF_SUFFIX) or "/" in tag:
                filename = tag if not extra else f"{extra.rstrip('/')}/{tag}"
            else:
                hint = tag
    return repo_id, filename, hint


def _sibling_attr(sibling: Any, name: str, default: Any = None) -> Any:
    if isinstance(sibling, dict):
        return sibling.get(name, default)
    return getattr(sibling, name, default)


def _pick_gguf(siblings: List[Any], hint: Optional[str] = None) -> Any:
    """Choose a GGUF file: honour ``hint`` (filename fragment/quant) or prefer q4_k_m."""
    def score(sibling: Any) -> Tuple[int, int]:
        name = str(_sibling_attr(sibling, "rfilename", "")).lower()
        size = int(_sibling_attr(sibling, "size", 0) or 0)
        for idx, quant in enumerate(QUANT_PRIORITY):
            if quant in name:
                return (idx, size)
        return (len(QUANT_PRIORITY), size)

    candidates = [
        s for s in siblings
        if not re.search(r"-\d{5}-of-\d{5}\.gguf$", str(_sibling_attr(s, "rfilename", "")), re.IGNORECASE)
        and "mmproj" not in str(_sibling_attr(s, "rfilename", "")).lower()
    ] or list(siblings)
    if hint:
        lowered = hint.lower().strip()
        matches = [s for s in candidates if lowered in str(_sibling_attr(s, "rfilename", "")).lower()]
        if matches:
            return sorted(matches, key=score)[0]
        raise PullError(
            f"No GGUF file matching '{hint}' in this repository. Available files: "
            + ", ".join(str(_sibling_attr(s, "rfilename", "")) for s in candidates[:12]),
            status_code=404,
        )
    return sorted(candidates, key=score)[0]


def _hf_error_message(exc: Exception, repo_id: str) -> Tuple[str, int]:
    name = type(exc).__name__
    text = str(exc)
    if "RepositoryNotFound" in name or "401" in text[:40] or "404" in text[:40]:
        return (
            f"Repository '{repo_id}' was not found on Hugging Face (check the owner/repo spelling; "
            "private repositories need HF_TOKEN).",
            404,
        )
    if "GatedRepo" in name or "Gated" in name:
        return (
            f"Repository '{repo_id}' is gated. Accept its license on huggingface.co and set HF_TOKEN before pulling.",
            403,
        )
    if "RevisionNotFound" in name:
        return (f"Repository '{repo_id}' has no 'main' revision.", 404)
    return (f"Could not query Hugging Face for '{repo_id}': {name}: {text[:300]}", 502)


def resolve_pull_target(repo_id: str, filename: Optional[str] = None, hint: Optional[str] = None) -> PullTarget:
    """Validate the repository/file on Hugging Face and build a :class:`PullTarget`."""
    repo_id = str(repo_id or "").strip().strip("/")
    lowered = repo_id.lower()
    for prefix in ("https://huggingface.co/", "http://huggingface.co/", "huggingface.co/", "hf.co/", "hf/"):
        if lowered.startswith(prefix):
            repo_id = repo_id[len(prefix):]
            break
    parts = [p for p in repo_id.split("/") if p]
    if len(parts) != 2:
        raise BadRequestError("repo_id must look like 'owner/repo' (for example 'Qwen/Qwen2.5-0.5B-Instruct-GGUF')")
    repo_id = f"{parts[0]}/{parts[1]}"

    try:
        from huggingface_hub import HfApi, hf_hub_url
    except Exception as exc:  # pragma: no cover - environment dependent
        raise PullError(f"huggingface_hub is not available ({exc}). Install it with: pip install huggingface_hub", 500) from exc

    token = _hf_token()
    api = HfApi(token=token)
    try:
        info = api.model_info(repo_id=repo_id, files_metadata=True)
    except Exception as exc:
        message, status = _hf_error_message(exc, repo_id)
        raise PullError(message, status_code=status) from exc

    siblings = list(getattr(info, "siblings", None) or [])
    ggufs = [s for s in siblings if str(_sibling_attr(s, "rfilename", "")).lower().endswith(GGUF_SUFFIX)]
    if not ggufs:
        raise PullError(f"Repository '{repo_id}' does not contain any .gguf files.", status_code=404)

    chosen = None
    if filename:
        wanted = str(filename).strip().lstrip("/")
        exact = [s for s in ggufs if str(_sibling_attr(s, "rfilename", "")) == wanted]
        if exact:
            chosen = exact[0]
        else:
            base = [s for s in ggufs if PurePosixPath(str(_sibling_attr(s, "rfilename", ""))).name == wanted]
            if len(base) == 1:
                chosen = base[0]
            elif not wanted.lower().endswith(GGUF_SUFFIX) and hint is None:
                hint = wanted
            else:
                listing = ", ".join(str(_sibling_attr(s, "rfilename", "")) for s in ggufs[:12])
                raise PullError(
                    f"File '{wanted}' was not found in '{repo_id}'. Available GGUF files: {listing}",
                    status_code=404,
                )
    if chosen is None:
        chosen = _pick_gguf(ggufs, hint=hint)

    rfilename = str(_sibling_attr(chosen, "rfilename", ""))
    dest_name = PurePosixPath(rfilename).name
    if not dest_name.lower().endswith(GGUF_SUFFIX):
        raise PullError(f"'{rfilename}' is not a .gguf file.", status_code=400)

    gated = getattr(info, "gated", False)
    if gated in (True, "auto", "manual") and not token:
        raise PullError(
            f"Repository '{repo_id}' is gated. Accept its license on huggingface.co and set HF_TOKEN before pulling.",
            status_code=403,
        )

    sha256: Optional[str] = None
    lfs = _sibling_attr(chosen, "lfs", None)
    if lfs is not None:
        sha256 = _sibling_attr(lfs, "sha256", None) or _sibling_attr(lfs, "oid", None)
        if isinstance(sha256, str) and ":" in sha256:
            sha256 = sha256.split(":", 1)[1]
    size = _sibling_attr(chosen, "size", None)
    if size is None and lfs is not None:
        size = _sibling_attr(lfs, "size", None)

    url = hf_hub_url(repo_id=repo_id, filename=rfilename)
    return PullTarget(
        repo_id=repo_id,
        filename=rfilename,
        dest_name=dest_name,
        size=int(size) if size else None,
        sha256=str(sha256).lower() if sha256 else None,
        url=url,
        token=token,
    )


def _sha256_file_into(path: Path, hasher: "hashlib._Hash") -> int:
    total = 0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(HASH_CHUNK_SIZE)
            if not block:
                break
            hasher.update(block)
            total += len(block)
    return total


def pull_model_events(
    target: PullTarget,
    models_dir: Union[str, Path],
    *,
    before_replace: Optional[Callable[[str], None]] = None,
    cancel: Optional[threading.Event] = None,
) -> Iterator[Dict[str, Any]]:
    """Download ``target`` into ``models_dir`` yielding Ollama-style progress events.

    * Resumes partial downloads from ``MODELS_DIR/.parts/<file>.part`` using HTTP Range.
    * Verifies the SHA-256 digest reported by Hugging Face (LFS) when available.
    * Calls ``before_replace(model_name)`` right before moving the finished file into
      place so a server can unload the model if it is currently resident.
    * Raises :class:`PullError` on failure; the ``.part`` file is kept for resume unless
      the checksum is wrong.
    """
    models_dir = Path(models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = models_dir / PARTS_DIR_NAME
    parts_dir.mkdir(parents=True, exist_ok=True)
    part = parts_dir / (target.dest_name + ".part")
    dest = models_dir / target.dest_name

    expected_sha = target.sha256.lower() if target.sha256 else None
    digest_field: Dict[str, Any] = {"digest": "sha256:" + expected_sha} if expected_sha else {}
    digest_label = "pulling " + (expected_sha[:12] if expected_sha else target.filename)

    def progress(completed: int, total: Optional[int]) -> Dict[str, Any]:
        event: Dict[str, Any] = {"status": digest_label}
        event.update(digest_field)
        event["total"] = total
        event["completed"] = completed
        return event

    yield {"status": "pulling manifest"}

    headers = {"User-Agent": USER_AGENT, "Accept": "application/octet-stream"}
    token = target.token or _hf_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    total: Optional[int] = target.size
    hasher = hashlib.sha256()
    completed = 0
    have_file = False

    existing = part.stat().st_size if part.is_file() else 0
    if existing and total is not None and existing == total:
        # A previous run already finished downloading the bytes — verify, don't re-fetch.
        completed = _sha256_file_into(part, hasher)
        have_file = True
        yield progress(completed, total)

    if not have_file:
        for attempt in (1, 2):
            existing = part.stat().st_size if part.is_file() else 0
            if existing and total is not None and existing > total:
                _unlink_quiet(part)
                existing = 0
            hasher = hashlib.sha256()
            completed = 0
            request_headers = dict(headers)
            if existing:
                completed = _sha256_file_into(part, hasher)
                request_headers["Range"] = f"bytes={existing}-"
            timeout = httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0)
            with httpx.Client(follow_redirects=True, timeout=timeout, headers=request_headers) as client:
                with client.stream("GET", target.url) as response:
                    code = response.status_code
                    if code == 416 and existing and attempt == 1:
                        _unlink_quiet(part)
                        continue
                    if code in (401, 403):
                        raise PullError(
                            f"Hugging Face denied access to '{target.repo_id}' (HTTP {code}). "
                            "If the repository is gated, accept its license on huggingface.co and set HF_TOKEN.",
                            status_code=403,
                        )
                    if code not in (200, 206):
                        raise PullError(
                            f"Hugging Face returned HTTP {code} while downloading '{target.filename}'.",
                            status_code=502,
                        )
                    if code == 200 and existing:
                        # The server ignored our Range header: restart the file from scratch.
                        _unlink_quiet(part)
                        existing = 0
                        completed = 0
                        hasher = hashlib.sha256()
                    content_length = response.headers.get("content-length", "")
                    if content_length.isdigit():
                        total = completed + int(content_length) if code == 206 else int(content_length)
                    mode = "ab" if existing else "wb"
                    last_emit = 0.0
                    yield progress(completed, total)
                    with open(part, mode) as handle:
                        for chunk in response.iter_bytes(chunk_size=DOWNLOAD_CHUNK_SIZE):
                            if cancel is not None and cancel.is_set():
                                handle.flush()
                                return  # keep .part so the next pull resumes
                            if not chunk:
                                continue
                            handle.write(chunk)
                            hasher.update(chunk)
                            completed += len(chunk)
                            now = time.time()
                            if now - last_emit >= PROGRESS_INTERVAL:
                                last_emit = now
                                yield progress(completed, total)
                    yield progress(completed, total)
                    break

    if completed <= 0:
        raise PullError(f"'{target.filename}' downloaded 0 bytes — the file appears to be empty.", status_code=502)
    if total is not None and completed != total:
        raise PullError(
            f"Download incomplete: received {completed} of {total} bytes from '{target.repo_id}'. "
            "Run the pull again to resume where it stopped.",
            status_code=502,
        )

    actual_sha = hasher.hexdigest()
    yield {"status": "verifying sha256 digest"}
    if expected_sha and actual_sha != expected_sha:
        _unlink_quiet(part)
        raise PullError(
            f"Checksum mismatch for '{target.filename}' (expected {expected_sha[:12]}…, got {actual_sha[:12]}…). "
            "The partial file was removed — please pull again.",
            status_code=502,
        )

    model_name = target.dest_name[: -len(GGUF_SUFFIX)]
    if before_replace is not None:
        before_replace(model_name)
    os.replace(part, dest)
    size = dest.stat().st_size
    yield {"status": "writing manifest"}
    yield {
        "status": "success",
        "model": model_name,
        "filename": target.dest_name,
        "path": str(dest),
        "size": int(size),
        "sha256": actual_sha,
        "digest": "sha256:" + actual_sha,
        "total": int(size),
        "completed": int(size),
    }


# --------------------------------------------------------------------------- #
# Request normalisation helpers
# --------------------------------------------------------------------------- #
def _flatten_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                kind = item.get("type")
                if kind in ("text", "input_text") and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif kind in ("image_url", "image", "input_image"):
                    raise BadRequestError("Image inputs are not supported by LocalMind Engine (text-only models).")
                else:
                    raise BadRequestError(f"Unsupported message content part type: {kind!r}")
            else:
                raise BadRequestError("Unsupported message content part")
        return "\n".join(parts)
    if isinstance(content, dict):
        return _flatten_content([content])
    return str(content)


def normalize_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Validate/normalise chat messages for llama-cpp-python."""
    if not messages:
        raise BadRequestError("'messages' must contain at least one message")
    cleaned: List[Dict[str, Any]] = []
    for index, raw in enumerate(messages):
        if not isinstance(raw, dict):
            raise BadRequestError(f"messages[{index}] must be an object")
        role = str(raw.get("role") or "user").strip().lower()
        if role not in ("system", "user", "assistant", "tool"):
            role = "user"
        if raw.get("images"):
            raise BadRequestError("Image inputs are not supported by LocalMind Engine (text-only models).")
        content = _flatten_content(raw.get("content"))
        message: Dict[str, Any] = {"role": role, "content": content}
        if role == "tool":
            if raw.get("tool_call_id"):
                message["tool_call_id"] = str(raw["tool_call_id"])
            if raw.get("name"):
                message["name"] = str(raw["name"])
        elif raw.get("name"):
            message["name"] = str(raw["name"])
        if role == "assistant" and raw.get("tool_calls"):
            message["tool_calls"] = raw["tool_calls"]
        cleaned.append(message)

    if not any(m["role"] in ("user", "tool", "assistant") for m in cleaned):
        raise BadRequestError("'messages' must include at least one user message")

    # Merge consecutive plain-text messages of the same role (some chat templates
    # reject non-alternating roles).
    merged: List[Dict[str, Any]] = []
    for message in cleaned:
        previous = merged[-1] if merged else None
        if (
            previous is not None
            and previous["role"] == message["role"]
            and message["role"] in ("system", "user", "assistant")
            and "tool_calls" not in previous
            and "tool_calls" not in message
            and "tool_call_id" not in message
        ):
            joined = previous["content"]
            addition = message["content"]
            previous["content"] = f"{joined}\n\n{addition}" if joined and addition else (joined or addition)
        else:
            merged.append(message)
    return merged


_KEEP_ALIVE_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(ns|us|µs|ms|s|m|h)?\s*$", re.IGNORECASE)
_KEEP_ALIVE_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_keep_alive(value: Any) -> Optional[float]:
    """Parse Ollama-style ``keep_alive``: seconds or a duration like ``"5m"``.

    ``None`` -> use the server default; ``0`` -> unload right after the request;
    negative -> never unload automatically.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise BadRequestError("Invalid keep_alive value")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return None
        match = _KEEP_ALIVE_RE.match(text)
        if not match:
            raise BadRequestError(f"Invalid keep_alive value: {value!r} (use seconds or a duration like '5m', '1h')")
        return float(match.group(1)) * _KEEP_ALIVE_UNITS[(match.group(2) or "s").lower()]
    raise BadRequestError("Invalid keep_alive value")


def _validate_sampling(params: Dict[str, Any]) -> None:
    temperature = params.get("temperature")
    if temperature is not None and not (0.0 <= float(temperature) <= 5.0):
        raise BadRequestError("temperature must be between 0 and 5")
    top_p = params.get("top_p")
    if top_p is not None and not (0.0 < float(top_p) <= 1.0):
        raise BadRequestError("top_p must be greater than 0 and at most 1")
    top_k = params.get("top_k")
    if top_k is not None and int(top_k) < 0:
        raise BadRequestError("top_k must be 0 or greater")
    max_tokens = params.get("max_tokens")
    if max_tokens is not None and int(max_tokens) < 1:
        raise BadRequestError("max_tokens / num_predict must be a positive integer (or -1 for unlimited)")


def _validate_ctx(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        ctx = int(value)
    except (TypeError, ValueError):
        raise BadRequestError("num_ctx must be an integer") from None
    if ctx < 256:
        raise BadRequestError("num_ctx must be at least 256")
    if ctx > 131072:
        raise BadRequestError("num_ctx is too large (maximum 131072)")
    return ctx


def _grammar_from_schema(schema: Any) -> Any:
    try:
        from llama_cpp import LlamaGrammar
    except Exception as exc:  # pragma: no cover
        raise ModelLoadError(f"llama-cpp-python is not available ({exc})") from exc
    text = schema if isinstance(schema, str) else json.dumps(schema, ensure_ascii=False)
    try:
        return LlamaGrammar.from_json_schema(text, verbose=False)
    except Exception as exc:
        raise BadRequestError(f"Invalid JSON schema: {exc}") from exc


def _ollama_format_to_grammar(fmt: Any) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """Ollama ``format`` -> (``grammar``, ``response_format``) for llama-cpp-python."""
    if fmt is None:
        return None, None
    if isinstance(fmt, str):
        value = fmt.strip().lower()
        if value == "":
            return None, None
        if value == "json":
            return None, {"type": "json_object"}
        raise BadRequestError("Unsupported format value: use 'json' or a JSON schema object")
    if isinstance(fmt, dict):
        if not fmt:
            return None, None
        return _grammar_from_schema(fmt), None
    raise BadRequestError("Unsupported format value: use 'json' or a JSON schema object")


def _openai_response_format(rf: Any) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """OpenAI ``response_format`` -> (``grammar``, ``response_format``)."""
    if not isinstance(rf, dict):
        return None, None
    kind = rf.get("type")
    if kind in (None, "text"):
        return None, None
    if kind == "json_object":
        return None, {"type": "json_object"}
    if kind == "json_schema":
        spec = rf.get("json_schema")
        schema = spec.get("schema") if isinstance(spec, dict) else None
        if schema is None:
            raise BadRequestError("response_format.json_schema.schema is required")
        return _grammar_from_schema(schema), None
    raise BadRequestError(f"Unsupported response_format type: {kind!r}")


def _pick_float(value: Optional[float], default: float) -> float:
    try:
        return float(default if value is None else value)
    except (TypeError, ValueError):
        raise BadRequestError(f"Expected a number, got {value!r}") from None


def _normalize_stops(stop: Any) -> Optional[List[str]]:
    if stop is None:
        return None
    if isinstance(stop, str):
        return [stop] if stop else None
    if isinstance(stop, list):
        stops = [str(item) for item in stop if isinstance(item, str) and item]
        return stops or None
    raise BadRequestError("stop must be a string or a list of strings")


# --------------------------------------------------------------------------- #
# Pydantic request models
# --------------------------------------------------------------------------- #
class OllamaOptions(BaseModel):
    """Subset of Ollama ``options`` mapped onto llama.cpp sampling parameters."""

    model_config = ConfigDict(extra="ignore")

    temperature: Optional[float] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    typical_p: Optional[float] = None
    tfs_z: Optional[float] = None
    repeat_penalty: Optional[float] = None
    presence_penalty: Optional[float] = None
    frequency_penalty: Optional[float] = None
    seed: Optional[int] = None
    num_predict: Optional[int] = None
    num_ctx: Optional[int] = None
    stop: Optional[Union[str, List[str]]] = None
    mirostat: Optional[int] = None
    mirostat_tau: Optional[float] = None
    mirostat_eta: Optional[float] = None


class OllamaChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: Optional[str] = None
    messages: List[Dict[str, Any]] = []
    stream: bool = True
    options: Optional[OllamaOptions] = None
    format: Optional[Any] = None
    keep_alive: Optional[Union[str, int, float]] = None
    tools: Optional[List[Dict[str, Any]]] = None
    think: Optional[Any] = None  # accepted for compatibility; not used by llama-cpp-python 0.3.x


class OllamaGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: Optional[str] = None
    prompt: str = ""
    system: Optional[str] = None
    stream: bool = True
    raw: bool = False
    options: Optional[OllamaOptions] = None
    format: Optional[Any] = None
    keep_alive: Optional[Union[str, int, float]] = None
    images: Optional[List[Any]] = None
    context: Optional[List[int]] = None  # accepted and ignored (no stateful context)


class OllamaPullRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repo_id: Optional[str] = None
    filename: Optional[str] = None
    model: Optional[str] = None
    name: Optional[str] = None
    stream: bool = True


class DeleteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: Optional[str] = None
    name: Optional[str] = None


class CreateKeyRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = None


class RequireKeyRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = True


class OpenAIChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: Optional[str] = None
    messages: List[Dict[str, Any]]
    stream: bool = False
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    typical_p: Optional[float] = None
    tfs_z: Optional[float] = None
    max_tokens: Optional[int] = None
    max_completion_tokens: Optional[int] = None
    stop: Optional[Union[str, List[str]]] = None
    presence_penalty: Optional[float] = None
    frequency_penalty: Optional[float] = None
    repeat_penalty: Optional[float] = None
    seed: Optional[int] = None
    stream_options: Optional[Dict[str, Any]] = None  # accepted; usage is always included
    response_format: Optional[Dict[str, Any]] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None
    keep_alive: Optional[Union[str, int, float]] = None
    num_ctx: Optional[int] = None
    mirostat: Optional[int] = None


class OpenAICompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: Optional[str] = None
    prompt: Union[str, List[str]] = ""
    stream: bool = False
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    typical_p: Optional[float] = None
    tfs_z: Optional[float] = None
    stop: Optional[Union[str, List[str]]] = None
    presence_penalty: Optional[float] = None
    frequency_penalty: Optional[float] = None
    repeat_penalty: Optional[float] = None
    seed: Optional[int] = None
    keep_alive: Optional[Union[str, int, float]] = None
    num_ctx: Optional[int] = None


# --------------------------------------------------------------------------- #
# Sampling parameter builders
# --------------------------------------------------------------------------- #
def _chat_params_from_ollama(options: Optional[OllamaOptions]) -> Tuple[Dict[str, Any], Optional[int]]:
    o = options or OllamaOptions()
    params: Dict[str, Any] = {
        "temperature": _pick_float(o.temperature, 0.7),
        "top_p": _pick_float(o.top_p, 0.95),
        "top_k": int(_pick_float(o.top_k, 40)),
        "min_p": _pick_float(o.min_p, 0.05),
        "typical_p": _pick_float(o.typical_p, 1.0),
        "tfs_z": _pick_float(o.tfs_z, 1.0),
        "repeat_penalty": _pick_float(o.repeat_penalty, 1.1),
        "presence_penalty": _pick_float(o.presence_penalty, 0.0),
        "frequency_penalty": _pick_float(o.frequency_penalty, 0.0),
        "seed": int(o.seed) if o.seed is not None else None,
    }
    stops = _normalize_stops(o.stop)
    if stops:
        params["stop"] = stops
    if o.num_predict is not None and int(o.num_predict) > 0:
        params["max_tokens"] = int(o.num_predict)
    if o.mirostat is not None and int(o.mirostat) > 0:
        params["mirostat_mode"] = int(o.mirostat)
        params["mirostat_tau"] = _pick_float(o.mirostat_tau, 5.0)
        params["mirostat_eta"] = _pick_float(o.mirostat_eta, 0.1)
    _validate_sampling(params)
    ctx = _validate_ctx(o.num_ctx)
    return params, ctx


def _chat_params_from_openai(body: Any) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "temperature": _pick_float(body.temperature, 0.7),
        "top_p": _pick_float(body.top_p, 0.95),
        "top_k": int(_pick_float(body.top_k, 40)),
        "min_p": _pick_float(body.min_p, 0.05),
        "typical_p": _pick_float(body.typical_p, 1.0),
        "tfs_z": _pick_float(body.tfs_z, 1.0),
        "repeat_penalty": _pick_float(body.repeat_penalty, 1.1),
        "presence_penalty": _pick_float(body.presence_penalty, 0.0),
        "frequency_penalty": _pick_float(body.frequency_penalty, 0.0),
        "seed": int(body.seed) if body.seed is not None else None,
    }
    max_tokens = body.max_tokens if getattr(body, "max_tokens", None) is not None else getattr(body, "max_completion_tokens", None)
    if max_tokens is not None and int(max_tokens) > 0:
        params["max_tokens"] = int(max_tokens)
    stops = _normalize_stops(body.stop)
    if stops:
        params["stop"] = stops
    mirostat = getattr(body, "mirostat", None)
    if mirostat is not None and int(mirostat) > 0:
        params["mirostat_mode"] = int(mirostat)
    _validate_sampling(params)
    return params


# --------------------------------------------------------------------------- #
# Ollama statistics + streaming producers (run inside worker threads)
# --------------------------------------------------------------------------- #
def _ollama_stats(
    *,
    started: float,
    load_secs: float,
    first_token_at: Optional[float],
    finished: float,
    prompt_tokens: int,
    completion_tokens: int,
    done_reason: str = "stop",
) -> Dict[str, Any]:
    total = max(0.0, finished - started)
    load_d = max(0.0, min(load_secs, total))
    if first_token_at is not None:
        prompt_d = max(0.0, first_token_at - started - load_d)
        eval_d = max(0.0, finished - first_token_at)
    else:
        prompt_d = max(0.0, total - load_d)
        eval_d = 0.0

    def ns(value: float) -> int:
        return int(value * 1_000_000_000)

    return {
        "done_reason": done_reason if done_reason in ("stop", "length") else "stop",
        "total_duration": ns(total),
        "load_duration": ns(load_d),
        "prompt_eval_count": int(max(0, prompt_tokens)),
        "prompt_eval_duration": ns(prompt_d),
        "eval_count": int(max(0, completion_tokens)),
        "eval_duration": ns(eval_d),
    }


def _merge_tool_calls(acc: List[Dict[str, Any]], deltas: Any) -> None:
    if not isinstance(deltas, list):
        return
    for delta in deltas:
        if not isinstance(delta, dict):
            continue
        index = delta.get("index")
        if not isinstance(index, int) or index < 0:
            index = len(acc)
        while len(acc) <= index:
            acc.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        slot = acc[index]
        if delta.get("id"):
            slot["id"] = str(delta["id"])
        if delta.get("type"):
            slot["type"] = str(delta["type"])
        function = delta.get("function") or {}
        if function.get("name") and not slot["function"]["name"]:
            slot["function"]["name"] = str(function["name"])
        if function.get("arguments"):
            slot["function"]["arguments"] += str(function["arguments"])
    for position, slot in enumerate(acc):
        if not slot.get("id"):
            slot["id"] = f"call_{position}"


def _to_ollama_tool_calls(acc: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert accumulated OpenAI-style tool calls to Ollama's shape."""
    result: List[Dict[str, Any]] = []
    for call in acc or []:
        function = call.get("function") or {}
        arguments = function.get("arguments", "")
        if isinstance(arguments, str):
            try:
                parsed: Any = json.loads(arguments) if arguments.strip() else {}
            except Exception:
                parsed = {"raw": arguments}
        else:
            parsed = arguments
        result.append({"function": {"name": str(function.get("name", "")), "arguments": parsed}})
    return result


def _ollama_chat_produce_stream(
    llm: Any,
    name: str,
    kwargs: Dict[str, Any],
    emit: Callable[[Dict[str, Any]], None],
    cancel: threading.Event,
    started: float,
    load_secs: float,
) -> None:
    """Run one streaming chat completion and emit ``delta`` / ``done`` events."""
    first_at: Optional[float] = None
    completion_tokens = 0
    done_reason: Optional[str] = None
    tool_calls: List[Dict[str, Any]] = []

    stream = llm.create_chat_completion(stream=True, model=name, **kwargs)
    try:
        for chunk in stream:
            if cancel.is_set():
                break
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}
            piece = delta.get("content")
            tool_delta = delta.get("tool_calls")
            if piece or tool_delta:
                if first_at is None:
                    first_at = time.time()
                completion_tokens += 1
            if piece:
                emit({"type": "delta", "content": piece})
            if tool_delta:
                _merge_tool_calls(tool_calls, tool_delta)
            finish_reason = choice.get("finish_reason")
            if finish_reason:
                done_reason = finish_reason
    finally:
        with contextlib.suppress(Exception):
            stream.close()

    finished = time.time()
    n_tokens = int(getattr(llm, "n_tokens", 0) or 0)
    prompt_tokens = max(0, n_tokens - completion_tokens)
    stats = _ollama_stats(
        started=started,
        load_secs=load_secs,
        first_token_at=first_at,
        finished=finished,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        done_reason=_normalize_done_reason(done_reason),
    )
    done_event: Dict[str, Any] = {"type": "done", "stats": stats}
    if tool_calls:
        done_event["tool_calls"] = _to_ollama_tool_calls(tool_calls)
    emit(done_event)


def _ollama_generate_produce_stream(
    llm: Any,
    name: str,
    prompt: str,
    messages: Optional[List[Dict[str, Any]]],
    params: Dict[str, Any],
    raw: bool,
    emit: Callable[[Dict[str, Any]], None],
    cancel: threading.Event,
    started: float,
    load_secs: float,
) -> None:
    """Run ``/api/generate`` and emit ``delta`` / ``done`` events."""
    if not raw:
        # Non-raw generate uses the model's chat template (system + user prompt).
        _ollama_chat_produce_stream(llm, name, {**params, "messages": messages or []}, emit, cancel, started, load_secs)
        return

    first_at: Optional[float] = None
    completion_tokens = 0
    done_reason: Optional[str] = None
    stream = llm.create_completion(prompt=prompt, stream=True, model=name, **params)
    try:
        for chunk in stream:
            if cancel.is_set():
                break
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            text = choice.get("text") or ""
            finish_reason = choice.get("finish_reason")
            if text:
                if first_at is None:
                    first_at = time.time()
                if not finish_reason:
                    completion_tokens += 1
                emit({"type": "delta", "content": text})
            if finish_reason:
                done_reason = finish_reason
    finally:
        with contextlib.suppress(Exception):
            stream.close()

    finished = time.time()
    n_tokens = int(getattr(llm, "n_tokens", 0) or 0)
    prompt_tokens = max(0, n_tokens - completion_tokens)
    stats = _ollama_stats(
        started=started,
        load_secs=load_secs,
        first_token_at=first_at,
        finished=finished,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        done_reason=_normalize_done_reason(done_reason),
    )
    emit({"type": "done", "stats": stats})


def _normalize_done_reason(reason: Optional[str]) -> str:
    return "length" if reason == "length" else "stop"


def _collect_text(run: Callable[[Callable[[Dict[str, Any]], None]], None]) -> Tuple[str, Dict[str, Any]]:
    """Run a produce function with a collecting sink -> (text, done_event)."""
    parts: List[str] = []
    done: Dict[str, Any] = {}

    def sink(event: Dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "delta":
            parts.append(event.get("content") or "")
        elif kind == "done":
            done.update(event)

    run(sink)
    return "".join(parts), done


# --------------------------------------------------------------------------- #
# Streaming workers (thread side)
# --------------------------------------------------------------------------- #
def _work_openai_chat(manager: ModelManager, model_ref: str, kwargs: Dict[str, Any], keep_alive: Optional[float], ctx_override: Optional[int]):
    def work(emit: Callable[[Dict[str, Any]], None], cancel: threading.Event) -> None:
        started = time.time()
        name, _load_secs = manager.begin(model_ref, keep_alive, ctx_override)
        try:
            def produce() -> None:
                llm = manager.current()
                completion_tokens = 0
                last_chunk: Optional[Dict[str, Any]] = None
                stream = llm.create_chat_completion(stream=True, model=name, **kwargs)
                try:
                    for chunk in stream:
                        if cancel.is_set():
                            break
                        if not isinstance(chunk, dict):
                            chunk = dict(chunk)
                        chunk["model"] = name
                        choices = chunk.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            if delta.get("content") or delta.get("tool_calls"):
                                completion_tokens += 1
                        last_chunk = chunk
                        emit({"data": chunk})
                finally:
                    with contextlib.suppress(Exception):
                        stream.close()
                if cancel.is_set():
                    return
                # Final usage-only chunk (OpenAI stream_options.include_usage shape).
                n_tokens = int(getattr(llm, "n_tokens", 0) or 0)
                prompt_tokens = max(0, n_tokens - completion_tokens)
                usage_chunk = {
                    "id": (last_chunk or {}).get("id") or f"chatcmpl-{uuid.uuid4()}",
                    "object": "chat.completion.chunk",
                    "created": int((last_chunk or {}).get("created") or time.time()),
                    "model": name,
                    "choices": [],
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": prompt_tokens + completion_tokens,
                    },
                }
                emit({"data": usage_chunk})

            produce()
        finally:
            manager.finish()

    return work


def _work_openai_completion(manager: ModelManager, model_ref: str, kwargs: Dict[str, Any], keep_alive: Optional[float], ctx_override: Optional[int]):
    def work(emit: Callable[[Dict[str, Any]], None], cancel: threading.Event) -> None:
        name, _load_secs = manager.begin(model_ref, keep_alive, ctx_override)
        try:
            def produce() -> None:
                llm = manager.current()
                stream = llm.create_completion(stream=True, model=name, **kwargs)
                try:
                    for chunk in stream:
                        if cancel.is_set():
                            break
                        if isinstance(chunk, dict):
                            chunk["model"] = name
                        emit({"data": chunk})
                finally:
                    with contextlib.suppress(Exception):
                        stream.close()

            produce()
        finally:
            manager.finish()

    return work


def _work_ollama_chat(manager: ModelManager, model_ref: str, kwargs: Dict[str, Any], keep_alive: Optional[float], ctx_override: Optional[int]):
    def work(emit: Callable[[Dict[str, Any]], None], cancel: threading.Event) -> None:
        started = time.time()
        name, load_secs = manager.begin(model_ref, keep_alive, ctx_override)
        try:
            def produce() -> None:
                llm = manager.current()
                _ollama_chat_produce_stream(llm, name, kwargs, emit, cancel, started, load_secs)

            produce()
        finally:
            manager.finish()

    return work


def _work_ollama_generate(manager: ModelManager, model_ref: str, prompt: str, messages: Optional[List[Dict[str, Any]]], params: Dict[str, Any], raw: bool, keep_alive: Optional[float], ctx_override: Optional[int]):
    def work(emit: Callable[[Dict[str, Any]], None], cancel: threading.Event) -> None:
        started = time.time()
        name, load_secs = manager.begin(model_ref, keep_alive, ctx_override)
        try:
            def produce() -> None:
                llm = manager.current()
                _ollama_generate_produce_stream(llm, name, prompt, messages, params, raw, emit, cancel, started, load_secs)

            produce()
        finally:
            manager.finish()

    return work


async def _stream_events(work: Callable[[Callable[[Dict[str, Any]], None], threading.Event], None]):
    """Run ``work(emit, cancel)`` in a thread and expose emitted events as an async iterator.

    Closing the async iterator (client disconnect) sets ``cancel`` so the worker stops at
    the next token and releases its model lease.
    """
    loop = asyncio.get_running_loop()
    queue: "asyncio.Queue[Optional[Dict[str, Any]]]" = asyncio.Queue()
    cancel = threading.Event()

    def emit(event: Dict[str, Any]) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:
            pass

    def runner() -> None:
        try:
            work(emit, cancel)
        except LocalMindError as exc:
            emit({"__error__": str(exc), "__code__": exc.code})
        except Exception as exc:  # noqa: BLE001 - surface any engine failure to the client
            log.exception("Streaming worker failed")
            emit({"__error__": f"{type(exc).__name__}: {exc}", "__code__": "internal_error"})
        finally:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass

    threading.Thread(target=runner, daemon=True, name="localmind-stream").start()
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            yield item
    finally:
        cancel.set()


# --------------------------------------------------------------------------- #
# Stream formatters (async side)
# --------------------------------------------------------------------------- #
def _openai_error_payload(message: str, code: Optional[str] = None) -> Dict[str, Any]:
    return {"error": {"message": message, "type": "server_error", "param": None, "code": code or "engine_error"}}


async def _sse_from_chunks(events) -> Any:
    async for event in events:
        if "__error__" in event:
            yield "data: " + json.dumps(_openai_error_payload(event["__error__"], event.get("__code")), ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
            return
        yield "data: " + json.dumps(event["data"], ensure_ascii=False) + "\n\n"
    yield "data: [DONE]\n\n"


async def _ndjson_from_events(events, format_event: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]) -> Any:
    async for event in events:
        if "__error__" in event:
            yield json.dumps({"error": event["__error__"]}, ensure_ascii=False) + "\n"
            return
        line = format_event(event)
        if line is not None:
            yield json.dumps(line, ensure_ascii=False) + "\n"


def _ollama_chat_line(event: Dict[str, Any], model_name: str) -> Optional[Dict[str, Any]]:
    kind = event.get("type")
    if kind == "delta":
        return {
            "model": model_name,
            "created_at": _iso_now(),
            "message": {"role": "assistant", "content": event.get("content") or ""},
            "done": False,
        }
    if kind == "done":
        message: Dict[str, Any] = {"role": "assistant", "content": ""}
        if event.get("tool_calls"):
            message["tool_calls"] = event["tool_calls"]
        line: Dict[str, Any] = {
            "model": model_name,
            "created_at": _iso_now(),
            "message": message,
            "done": True,
        }
        line.update(event.get("stats") or {})
        return line
    return None


def _ollama_generate_line(event: Dict[str, Any], model_name: str) -> Optional[Dict[str, Any]]:
    kind = event.get("type")
    if kind == "delta":
        return {
            "model": model_name,
            "created_at": _iso_now(),
            "response": event.get("content") or "",
            "done": False,
        }
    if kind == "done":
        line: Dict[str, Any] = {
            "model": model_name,
            "created_at": _iso_now(),
            "response": "",
            "done": True,
        }
        line.update(event.get("stats") or {})
        return line
    return None


def _tag_entry(model: ModelFile, digest_index: DigestIndex) -> Dict[str, Any]:
    digest = digest_index.get(model)
    return {
        "name": model.name,
        "model": model.name,
        "modified_at": model.modified_iso,
        "size": model.size,
        "digest": ("sha256:" + digest) if digest else "",
        "details": _model_details(model),
    }


_LLAMA_VERSION: Optional[str] = None


def _llama_version() -> str:
    global _LLAMA_VERSION
    if _LLAMA_VERSION is None:
        try:
            import llama_cpp

            _LLAMA_VERSION = str(getattr(llama_cpp, "__version__", "unknown"))
        except Exception as exc:  # pragma: no cover
            _LLAMA_VERSION = f"unavailable ({type(exc).__name__}: {exc})"
    return _LLAMA_VERSION


def _is_openai_path(path: str) -> bool:
    return path.startswith("/v1/")


# --------------------------------------------------------------------------- #
# Application factory
# --------------------------------------------------------------------------- #
def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or load_settings()
    settings.ensure_models_dir()
    manager = ModelManager(settings)
    digest_index = DigestIndex(settings.models_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        files = list_model_files(settings.models_dir)
        digest_index.prune(files)
        digest_index.ensure_async(files)
        manager.start_reaper()
        log.info(
            "%s %s ready — http://%s:%d  |  models dir: %s (%d model(s))  |  ctx=%d threads=%d keep_alive=%ss  |  api key: %s",
            APP_NAME, APP_VERSION, settings.host, settings.port, settings.models_dir, len(files),
            settings.ctx_size, settings.n_threads, settings.keep_alive,
            "required" if _auth_enabled() else "not required",
        )
        try:
            yield
        finally:
            manager.shutdown()
            log.info("Server stopped; model unloaded")

    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description=(
            "Lightweight local LLM runner with Ollama- and OpenAI-compatible APIs. "
            "Runs GGUF models on the CPU through llama-cpp-python with strict single-model memory management."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.manager = manager
    app.state.digest_index = digest_index
    app.state.started_at = time.time()

    # ------------------------------------------------------------------ #
    # API key authentication (OpenAI / Ollama compatible)
    # ------------------------------------------------------------------ #
    key_store = ApiKeyStore(settings.models_dir / META_DIR_NAME / KEY_FILE_NAME)
    app.state.key_store = key_store

    # Paths that never require a key (Web UI shell, health checks, auth discovery).
    auth_public_paths = {"/", "/favicon.ico", "/health", "/api/version", "/api/auth/status"}
    auth_public_prefixes = ("/static/",)

    def _auth_locked_by_config() -> bool:
        """True when the environment / config.json forces API keys on."""
        return bool(settings.require_api_key or settings.api_key)

    def _auth_enabled() -> bool:
        return bool(_auth_locked_by_config() or key_store.require_api_key)

    def _is_loopback(request: Request) -> bool:
        host = request.client.host if request.client else ""
        return host in {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "testclient"}

    def _is_key_management(path: str) -> bool:
        return path == "/api/keys" or path.startswith("/api/keys/")

    def _extract_api_key(request: Request) -> str:
        """Accept 'Authorization: Bearer <key>', 'x-api-key', 'api-key' or 'x-localmind-key'."""
        auth = (request.headers.get("authorization") or "").strip()
        if auth:
            parts = auth.split(None, 1)
            if len(parts) == 2 and parts[0].lower() in {"bearer", "token"}:
                return parts[1].strip()
            if len(parts) == 1:
                return parts[0].strip()
        for header in ("x-api-key", "api-key", "x-localmind-key"):
            value = (request.headers.get(header) or "").strip()
            if value:
                return value
        return ""

    def _auth_ok(request: Request) -> bool:
        return key_store.verify(_extract_api_key(request), settings.api_key)

    @app.middleware("http")
    async def _api_key_middleware(request: Request, call_next):
        path = request.url.path
        if request.method == "OPTIONS" or not _auth_enabled():
            return await call_next(request)
        if path in auth_public_paths or path.startswith(auth_public_prefixes):
            return await call_next(request)
        # Key management stays reachable from the local machine so the first key can be created.
        if _is_key_management(path) and _is_loopback(request):
            return await call_next(request)
        if _auth_ok(request):
            return await call_next(request)
        message = (
            "Unauthorized: a valid API key is required. Send it as "
            "'Authorization: Bearer <key>' or 'x-api-key: <key>'."
        )
        if _is_openai_path(path):
            payload: Dict[str, Any] = {
                "error": {
                    "message": message,
                    "type": "invalid_request_error",
                    "param": None,
                    "code": "invalid_api_key",
                }
            }
        else:
            payload = {"error": message}
        return JSONResponse(status_code=401, content=payload, headers={"WWW-Authenticate": "Bearer"})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------ #
    # Exception handlers
    # ------------------------------------------------------------------ #
    @app.exception_handler(LocalMindError)
    async def _localmind_error_handler(request: Request, exc: LocalMindError):
        if _is_openai_path(request.url.path):
            kind = "invalid_request_error" if exc.status_code < 500 else "server_error"
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": {"message": str(exc), "type": kind, "param": None, "code": exc.code}},
            )
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError):
        errors = exc.errors() or []
        first = errors[0] if errors else {}
        location = ".".join(str(part) for part in first.get("loc", []) if part != "body")
        detail = str(first.get("msg", "Invalid request"))
        message = f"{location}: {detail}" if location else detail
        if _is_openai_path(request.url.path):
            return JSONResponse(
                status_code=400,
                content={"error": {"message": message, "type": "invalid_request_error", "param": location or None, "code": "invalid_request"}},
            )
        return JSONResponse(status_code=400, content={"error": message})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(request: Request, exc: StarletteHTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        if exc.status_code == 404 and detail == "Not Found":
            detail = f"Not found: {request.method} {request.url.path}"
        if _is_openai_path(request.url.path):
            return JSONResponse(
                status_code=exc.status_code,
                content={
                    "error": {
                        "message": detail,
                        "type": "invalid_request_error" if exc.status_code < 500 else "server_error",
                        "param": None,
                        "code": exc.status_code,
                    }
                },
            )
        return JSONResponse(status_code=exc.status_code, content={"error": detail})

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(request: Request, exc: Exception):
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        message = f"Internal server error: {type(exc).__name__}: {exc}"
        if _is_openai_path(request.url.path):
            return JSONResponse(status_code=500, content=_openai_error_payload(message, "internal_error"))
        return JSONResponse(status_code=500, content={"error": message})

    # ------------------------------------------------------------------ #
    # Web UI + health
    # ------------------------------------------------------------------ #
    @app.get("/", include_in_schema=False)
    async def web_ui():
        if not INDEX_HTML.is_file():
            return JSONResponse({"error": "Web UI not found: static/index.html is missing"}, status_code=404)
        return FileResponse(INDEX_HTML, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return Response(status_code=204)

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "localmind", "version": APP_VERSION}

    # ------------------------------------------------------------------ #
    # API keys (OpenAI / Ollama compatible bearer tokens)
    # ------------------------------------------------------------------ #
    @app.get("/api/auth/status")
    async def auth_status(request: Request):
        """Public: lets clients/UI discover whether an API key is required."""
        return {
            "enabled": _auth_enabled(),
            "require_api_key": key_store.require_api_key,
            "enforced_by_config": _auth_locked_by_config(),
            "env_key_set": bool(settings.api_key),
            "key_count": key_store.key_count(),
            "loopback": _is_loopback(request),
        }

    @app.get("/api/keys")
    async def list_api_keys():
        return {
            "enabled": _auth_enabled(),
            "require_api_key": key_store.require_api_key,
            "enforced_by_config": _auth_locked_by_config(),
            "env_key_set": bool(settings.api_key),
            "keys": key_store.list_public(),
        }

    @app.post("/api/keys", status_code=201)
    async def create_api_key(body: CreateKeyRequest):
        try:
            created = key_store.create(body.name)
        except ValueError as exc:
            raise BadRequestError(str(exc)) from None
        log.info("Created API key '%s' (%s...)", created["name"], created["prefix"])
        return created

    @app.delete("/api/keys/{key_id}")
    async def delete_api_key(key_id: str):
        if not key_store.delete(key_id):
            raise StarletteHTTPException(status_code=404, detail="API key not found")
        log.info("Revoked API key %s", key_id)
        return {"status": "success", "id": key_id}

    @app.post("/api/keys/require")
    async def set_api_key_required(body: RequireKeyRequest):
        if _auth_locked_by_config():
            raise BadRequestError(
                "API key requirement is locked ON by configuration "
                "(LOCALMIND_API_KEY / LOCALMIND_REQUIRE_API_KEY / config.json)."
            )
        required = key_store.set_require(body.enabled)
        log.info("API key requirement %s", "enabled" if required else "disabled")
        return {
            "require_api_key": required,
            "enabled": _auth_enabled(),
            "key_count": key_store.key_count(),
        }

    @app.get("/api/status")
    async def api_status():
        status = manager.status()
        public = settings.public_dict()
        status.update(
            {
                "status": "ok",
                "service": "localmind",
                "version": APP_VERSION,
                "uptime": round(time.time() - app.state.started_at, 1),
                "config": {key: public[key] for key in ("models_dir", "ctx_size", "threads", "keep_alive", "host", "port")},
                "engine": {"name": "llama-cpp-python", "version": _llama_version()},
                "model_count": len(list_model_files(settings.models_dir)),
            }
        )
        return status

    @app.post("/api/unload")
    async def api_unload():
        previous = manager.loaded_name()
        unloaded = await run_in_threadpool(manager.unload, 30.0)
        return {"status": "success", "unloaded": bool(unloaded), "model": previous}

    # ------------------------------------------------------------------ #
    # Ollama-compatible routes
    # ------------------------------------------------------------------ #
    @app.get("/api/version")
    async def ollama_version():
        # Ollama clients probe this route and expect an Ollama version string in
        # "version" (the Ollama API level we emulate). "localmind_version" carries
        # the real LocalMind Engine version (same value as /health and /api/status).
        return {"version": OLLAMA_COMPAT_VERSION, "localmind_version": APP_VERSION}

    @app.get("/api/tags")
    async def ollama_tags():
        files = list_model_files(settings.models_dir)
        digest_index.ensure_async(files)
        return {"models": [_tag_entry(model, digest_index) for model in files]}

    @app.get("/api/ps")
    async def ollama_ps():
        status = manager.status()
        loaded_name = status.get("loaded_model")
        models: List[Dict[str, Any]] = []
        if loaded_name:
            info = next((m for m in list_model_files(settings.models_dir) if m.name == loaded_name), None)
            digest = digest_index.get(info) if info is not None else None
            ttl = float(status.get("keep_alive") or 0.0)
            expires = time.time() + (ttl if ttl > 0 else 10 * 365 * 86400)
            models.append(
                {
                    "name": loaded_name,
                    "model": loaded_name,
                    "size": info.size if info is not None else 0,
                    "digest": ("sha256:" + digest) if digest else "",
                    "details": _model_details(info) if info is not None else {},
                    "expires_at": _iso(expires),
                    "size_vram": 0,
                }
            )
        return {"models": models}

    @app.post("/api/chat")
    async def ollama_chat(body: OllamaChatRequest):
        if not body.model:
            raise BadRequestError("'model' is required")
        info = resolve_model_file(settings.models_dir, body.model)
        messages = normalize_messages(body.messages)
        params, ctx_override = _chat_params_from_ollama(body.options)
        grammar, response_format = _ollama_format_to_grammar(body.format)
        if grammar is not None:
            params["grammar"] = grammar
        elif response_format is not None:
            params["response_format"] = response_format
        if body.tools:
            params["tools"] = body.tools
        keep_alive = parse_keep_alive(body.keep_alive)
        params["messages"] = messages

        if body.stream:
            work = _work_ollama_chat(manager, body.model, params, keep_alive, ctx_override)
            lines = _ndjson_from_events(_stream_events(work), lambda ev: _ollama_chat_line(ev, info.name))
            return StreamingResponse(lines, media_type="application/x-ndjson", headers=STREAM_HEADERS)

        def call(llm: Any, name: str, load_secs: float) -> Dict[str, Any]:
            started = time.time() - load_secs

            def run(sink: Callable[[Dict[str, Any]], None]) -> None:
                _ollama_chat_produce_stream(llm, name, params, sink, threading.Event(), started, load_secs)

            text, done = _collect_text(run)
            message: Dict[str, Any] = {"role": "assistant", "content": text}
            if done.get("tool_calls"):
                message["tool_calls"] = done["tool_calls"]
            payload: Dict[str, Any] = {"model": name, "created_at": _iso_now(), "message": message, "done": True}
            payload.update(done.get("stats") or {})
            return payload

        result = await run_in_threadpool(manager.run, body.model, call, keep_alive, ctx_override)
        return JSONResponse(result)

    @app.post("/api/generate")
    async def ollama_generate(body: OllamaGenerateRequest):
        if not body.model:
            raise BadRequestError("'model' is required")
        if body.images:
            raise BadRequestError("Image inputs are not supported by LocalMind Engine (text-only models).")
        info = resolve_model_file(settings.models_dir, body.model)
        params, ctx_override = _chat_params_from_ollama(body.options)
        grammar, response_format = _ollama_format_to_grammar(body.format)
        if grammar is not None:
            params["grammar"] = grammar
        elif response_format is not None:
            params["response_format"] = response_format
        keep_alive = parse_keep_alive(body.keep_alive)
        prompt = body.prompt or ""
        raw = bool(body.raw)
        messages: Optional[List[Dict[str, Any]]] = None
        if not raw:
            messages = []
            if body.system:
                messages.append({"role": "system", "content": body.system})
            messages.append({"role": "user", "content": prompt})

        if body.stream:
            work = _work_ollama_generate(manager, body.model, prompt, messages, params, raw, keep_alive, ctx_override)
            lines = _ndjson_from_events(_stream_events(work), lambda ev: _ollama_generate_line(ev, info.name))
            return StreamingResponse(lines, media_type="application/x-ndjson", headers=STREAM_HEADERS)

        def call(llm: Any, name: str, load_secs: float) -> Dict[str, Any]:
            started = time.time() - load_secs

            def run(sink: Callable[[Dict[str, Any]], None]) -> None:
                _ollama_generate_produce_stream(llm, name, prompt, messages, params, raw, sink, threading.Event(), started, load_secs)

            text, done = _collect_text(run)
            payload: Dict[str, Any] = {"model": name, "created_at": _iso_now(), "response": text, "done": True}
            payload.update(done.get("stats") or {})
            return payload

        result = await run_in_threadpool(manager.run, body.model, call, keep_alive, ctx_override)
        return JSONResponse(result)

    @app.post("/api/pull")
    async def ollama_pull(body: OllamaPullRequest):
        filename: Optional[str] = None
        hint: Optional[str] = None
        if body.repo_id:
            repo_id = body.repo_id.strip()
            filename = body.filename.strip() if body.filename else None
        else:
            ref = (body.model or body.name or "").strip()
            if not ref:
                raise BadRequestError("Provide 'repo_id' (and optionally 'filename'), or 'model' as 'owner/repo[:file-or-quant]'")
            repo_id, ref_filename, hint = parse_pull_reference(ref)
            if ref_filename:
                filename = ref_filename

        target = await run_in_threadpool(resolve_pull_target, repo_id, filename, hint)

        def download(emit: Callable[[Dict[str, Any]], None], cancel: threading.Event) -> None:
            final: Optional[Dict[str, Any]] = None
            try:
                for event in pull_model_events(target, settings.models_dir, before_replace=manager.unload_if_loaded, cancel=cancel):
                    if event.get("status") == "success":
                        final = event
                        continue  # recorded below once the generator finishes
                    emit({"progress": event})
            except LocalMindError as exc:
                emit({"error": str(exc)})
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("Pull failed for %s/%s", target.repo_id, target.filename)
                emit({"error": f"Download failed: {type(exc).__name__}: {exc}"})
                return
            if final is not None:
                try:
                    dest = Path(final["path"])
                    digest_index.set(final["model"], int(final["size"]), float(dest.stat().st_mtime), str(final["sha256"]))
                except OSError:
                    pass
                log.info("Model '%s' ready (%s) from %s", final.get("model"), human_size(final.get("size")), target.repo_id)
                emit({"progress": final})

        if not body.stream:

            def collect() -> Dict[str, Any]:
                result: Dict[str, Any] = {"status": "success"}
                for event in pull_model_events(target, settings.models_dir, before_replace=manager.unload_if_loaded):
                    result = event
                dest = Path(result["path"])
                digest_index.set(result["model"], int(result["size"]), float(dest.stat().st_mtime), str(result["sha256"]))
                log.info("Model '%s' ready (%s) from %s", result.get("model"), human_size(result.get("size")), target.repo_id)
                return result

            result = await run_in_threadpool(collect)
            return JSONResponse(result)

        async def lines():
            async for event in _stream_events(download):
                if "__error__" in event:
                    yield json.dumps({"error": event["__error__"]}, ensure_ascii=False) + "\n"
                    return
                if "error" in event:
                    yield json.dumps({"error": event["error"]}, ensure_ascii=False) + "\n"
                    return
                if "progress" in event:
                    yield json.dumps(event["progress"], ensure_ascii=False) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson", headers=STREAM_HEADERS)

    @app.delete("/api/delete")
    async def ollama_delete(body: DeleteRequest):
        ref = (body.model or body.name or "").strip()
        if not ref:
            raise BadRequestError("'model' is required")
        info = resolve_model_file(settings.models_dir, ref)
        await run_in_threadpool(manager.unload_if_loaded, info.name)

        def remove() -> None:
            try:
                info.path.unlink()
            except FileNotFoundError:
                raise ModelNotFoundError(f"Model '{info.name}' was not found on disk") from None
            except PermissionError:
                raise ModelBusyError(
                    f"Could not delete '{info.name}': the file is in use by another process. "
                    "Stop the process using it (or unload the model) and try again."
                ) from None
            _unlink_quiet(settings.models_dir / PARTS_DIR_NAME / (info.filename + ".part"))

        await run_in_threadpool(remove)
        digest_index.forget(info.name)
        log.info("Deleted model '%s' (%s)", info.name, human_size(info.size))
        return {"status": "success", "model": info.name}

    # ------------------------------------------------------------------ #
    # OpenAI-compatible routes
    # ------------------------------------------------------------------ #
    @app.get("/v1/models")
    async def openai_models():
        files = list_model_files(settings.models_dir)
        return {
            "object": "list",
            "data": [
                {"id": model.name, "object": "model", "created": int(model.mtime), "owned_by": "localmind", "size": model.size}
                for model in files
            ],
        }

    @app.get("/v1/models/{model_id}")
    async def openai_model(model_id: str):
        try:
            info = resolve_model_file(settings.models_dir, model_id)
        except ModelNotFoundError:
            raise ModelNotFoundError(f"The model '{model_id}' does not exist", status_code=404, code="model_not_found") from None
        return {"id": info.name, "object": "model", "created": int(info.mtime), "owned_by": "localmind", "size": info.size}

    @app.post("/v1/chat/completions")
    async def openai_chat_completions(body: OpenAIChatRequest):
        if not body.model:
            raise BadRequestError("'model' is required")
        resolve_model_file(settings.models_dir, body.model)
        messages = normalize_messages(body.messages)
        params = _chat_params_from_openai(body)
        grammar, response_format = _openai_response_format(body.response_format)
        if grammar is not None:
            params["grammar"] = grammar
        elif response_format is not None:
            params["response_format"] = response_format
        if body.tools:
            params["tools"] = body.tools
        if body.tool_choice is not None:
            params["tool_choice"] = body.tool_choice
        params["messages"] = messages
        keep_alive = parse_keep_alive(body.keep_alive)
        ctx_override = _validate_ctx(body.num_ctx)

        if body.stream:
            work = _work_openai_chat(manager, body.model, params, keep_alive, ctx_override)
            return StreamingResponse(_sse_from_chunks(_stream_events(work)), media_type="text/event-stream", headers=STREAM_HEADERS)

        def call(llm: Any, name: str, load_secs: float) -> Dict[str, Any]:
            kwargs = dict(params)
            kwargs.pop("messages", None)
            return llm.create_chat_completion(messages=messages, stream=False, model=name, **kwargs)

        result = await run_in_threadpool(manager.run, body.model, call, keep_alive, ctx_override)
        return JSONResponse(result)

    @app.post("/v1/completions")
    async def openai_completions(body: OpenAICompletionRequest):
        if not body.model:
            raise BadRequestError("'model' is required")
        resolve_model_file(settings.models_dir, body.model)
        if isinstance(body.prompt, list):
            prompt = "\n".join(str(p) for p in body.prompt)
        else:
            prompt = str(body.prompt or "")
        if not prompt:
            raise BadRequestError("'prompt' is required")
        params = _chat_params_from_openai(body)
        keep_alive = parse_keep_alive(body.keep_alive)
        ctx_override = _validate_ctx(body.num_ctx)

        if body.stream:
            kwargs = dict(params)
            kwargs["prompt"] = prompt
            work = _work_openai_completion(manager, body.model, kwargs, keep_alive, ctx_override)
            return StreamingResponse(_sse_from_chunks(_stream_events(work)), media_type="text/event-stream", headers=STREAM_HEADERS)

        def call(llm: Any, name: str, load_secs: float) -> Dict[str, Any]:
            return llm.create_completion(prompt=prompt, stream=False, model=name, **params)

        result = await run_in_threadpool(manager.run, body.model, call, keep_alive, ctx_override)
        return JSONResponse(result)

    return app


# --------------------------------------------------------------------------- #
# Module level app (for `uvicorn server:app` / `python server.py`)
# --------------------------------------------------------------------------- #
def _configure_logging(level: str) -> None:
    logger = logging.getLogger("localmind")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)
        logger.propagate = False
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logging.getLogger("llama-cpp-python").setLevel(logging.CRITICAL)
    logging.getLogger("httpx").setLevel(logging.WARNING)


_configure_logging(os.environ.get("LOCALMIND_LOG_LEVEL", os.environ.get("LOG_LEVEL", "info")))

app = create_app()


def _port_available(host: str, port: int) -> Optional[str]:
    """Return ``None`` when the port can be bound, otherwise the OS error text."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    if os.name == "nt":
        # On Windows SO_REUSEADDR lets a socket bind even while another process is
        # listening (uvicorn always sets it), so rule out a live server first with a
        # connect test; afterwards a plain bind probe still catches other conflicts.
        probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else ("::1" if host == "::" else host)
        tcp = socket.socket(family, socket.SOCK_STREAM)
        try:
            tcp.settimeout(0.5)
            if tcp.connect_ex((probe_host, port)) == 0:
                return f"port {port} is already in use by another process"
        except OSError:
            pass
        finally:
            tcp.close()
    probe = socket.socket(family, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
        return None
    except OSError as exc:
        return str(exc)
    finally:
        probe.close()


def main() -> None:
    """``python server.py`` — start the API server with the configured settings."""
    import uvicorn

    settings = load_settings()
    _configure_logging(settings.log_level)
    problem = _port_available(settings.host, settings.port)
    if problem is not None:
        print(
            f"Port {settings.port} on {settings.host} is not available ({problem}).\n"
            f"Start on another port instead, e.g.:  python server.py --port 8080  or  localmind serve --port 8080",
            file=sys.stderr,
        )
        raise SystemExit(1)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level=settings.log_level)


if __name__ == "__main__":
    # Minimal argument support for direct execution: `python server.py [--host H] [--port P]`
    import argparse

    parser = argparse.ArgumentParser(description=f"{APP_NAME} — API server")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--models-dir", default=None)
    args = parser.parse_args()
    _base = load_settings()
    if args.host:
        _base.host = args.host
    if args.port:
        _base.port = args.port
    if args.models_dir:
        from config import resolve_path

        _base.models_dir = resolve_path(args.models_dir)
    _base.ensure_models_dir()
    _configure_logging(_base.log_level)
    _problem = _port_available(_base.host, _base.port)
    if _problem is not None:
        print(f"Port {_base.port} on {_base.host} is not available ({_problem}). Try --port 8080.", file=sys.stderr)
        raise SystemExit(1)

    import uvicorn as _uvicorn

    _uvicorn.run(create_app(_base), host=_base.host, port=_base.port, log_level=_base.log_level)
