#!/usr/bin/env python3
"""End-to-end smoke test for a built LocalMind executable.

The GitHub Actions workflow runs this script on the freshly built binary on
every platform (Windows, Linux, macOS), and it can be run by hand after a
local build:

    python smoke_test.py LocalMind.exe
    python smoke_test.py ./LocalMind --model-url https://huggingface.co/.../model.gguf

What it does (standard library only, no third-party packages needed):

  1. Creates a temporary folder, downloads a tiny test model (default: SmolLM2
     135M Instruct Q4_K_M, ~100 MB) into its ``models`` folder.
  2. Starts the binary with ``--no-browser --host 127.0.0.1 --port <free>`` and
     waits for ``GET /health``.
  3. Checks ``GET /`` (Web UI), ``GET /api/version`` (version fields agree with
     ``/health``), ``GET /v1/models`` and ``GET /api/tags``.
  4. Creates an API key (loopback management API), turns "require API key" ON,
     verifies 401 without a key and 200 with ``Authorization: Bearer``, then
     turns it back OFF and revokes the key.
  5. Runs one OpenAI-style (``POST /v1/chat/completions``) and one Ollama-style
     (``POST /api/chat``, non-streaming) request against the test model.
  6. Stops the server, removes the temporary folder and prints a summary.

Exit code 0 means every check passed; on failure the server log is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DEFAULT_MODEL_URL = (
    "https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/resolve/main/"
    "SmolLM2-135M-Instruct-Q4_K_M.gguf"
)

# Environment variables that config.py honours — cleared so a developer's own
# shell configuration can never leak into the test server.
CONFIG_ENV_VARS = (
    "LOCALMIND_HOST", "LOCALMIND_PORT", "LOCALMIND_MODELS_DIR", "LOCALMIND_THREADS",
    "LOCALMIND_CTX_SIZE", "LOCALMIND_N_BATCH", "LOCALMIND_N_GPU_LAYERS", "LOCALMIND_USE_MMAP",
    "LOCALMIND_USE_MLOCK", "LOCALMIND_KEEP_ALIVE", "LOCALMIND_VERBOSE", "LOCALMIND_CHAT_FORMAT",
    "LOCALMIND_LOG_LEVEL", "LOCALMIND_CORS_ORIGINS", "LOCALMIND_API_KEY",
    "LOCALMIND_REQUIRE_API_KEY", "LOCALMIND_CONFIG",
    "HOST", "PORT", "MODELS_DIR", "THREADS", "CTX_SIZE", "N_CTX", "N_BATCH", "N_GPU_LAYERS",
    "USE_MMAP", "USE_MLOCK", "KEEP_ALIVE", "VERBOSE", "CHAT_FORMAT", "LOG_LEVEL",
    "CORS_ORIGINS", "API_KEY", "REQUIRE_API_KEY",
)


class SmokeFailure(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[smoke] {message}", flush=True)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_request(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
) -> Tuple[int, bytes]:
    """Perform an HTTP request and return (status, body) even for 4xx/5xx."""
    data = None
    request_headers = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def http_json(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
) -> Tuple[int, Any]:
    status, body = http_request(url, method, payload, headers, timeout)
    try:
        parsed = json.loads(body.decode("utf-8"))
    except ValueError:
        parsed = body.decode("utf-8", "replace")
    return status, parsed


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)
    log(f"ok   {message}")


def download(url: str, destination: Path) -> None:
    log(f"downloading test model {url}")
    started = time.time()
    request = urllib.request.Request(url, headers={"User-Agent": "localmind-smoke-test/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response, open(destination, "wb") as handle:
        shutil.copyfileobj(response, handle, 1024 * 1024)
    size = destination.stat().st_size
    if size < 1_000_000:
        raise SmokeFailure(f"downloaded model is suspiciously small ({size} bytes)")
    log(f"downloaded {size / (1024 * 1024):.1f} MB in {time.time() - started:.1f}s -> {destination.name}")


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def wait_for_health(base: str, proc: subprocess.Popen, log_path: Path, timeout: float) -> Dict[str, Any]:
    deadline = time.time() + timeout
    last_error = "no response yet"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SmokeFailure(f"server exited early with code {proc.returncode}")
        try:
            status, body = http_json(base + "/health", timeout=5)
            if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
                return body
            last_error = f"HTTP {status}: {body!r}"
        except Exception as exc:  # connection refused while the bundle unpacks / starts
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(1.0)
    raise SmokeFailure(f"server did not become healthy within {timeout:.0f}s ({last_error})")


def run_checks(base: str, model_id: Optional[str]) -> None:
    # --- Web UI ----------------------------------------------------------
    status, body = http_request(base + "/", timeout=15)
    html = body.decode("utf-8", "replace")
    expect(status == 200 and "LocalMind" in html and "<html" in html.lower(), "Web UI served at /")

    # --- Version consistency --------------------------------------------
    status, health = http_json(base + "/health")
    status_v, version = http_json(base + "/api/version")
    expect(status_v == 200 and isinstance(version, dict), "/api/version responds")
    expect(
        version.get("localmind_version") == health.get("version"),
        f"/api/version localmind_version ({version.get('localmind_version')}) == /health version ({health.get('version')})",
    )
    expect(bool(str(version.get("version") or "")), f"/api/version keeps Ollama-compatible 'version' ({version.get('version')})")

    # --- Public auth status ---------------------------------------------
    status, auth = http_json(base + "/api/auth/status")
    expect(status == 200 and auth.get("require_api_key") is False, "auth is off by default")

    # --- Models ---------------------------------------------------------
    status, listing = http_json(base + "/v1/models")
    ids = [m.get("id") for m in (listing.get("data") or [])] if isinstance(listing, dict) else []
    expect(status == 200 and len(ids) >= 1, f"/v1/models lists {len(ids)} model(s): {ids}")
    status, tags = http_json(base + "/api/tags")
    tag_names = [m.get("name") for m in (tags.get("models") or [])] if isinstance(tags, dict) else []
    expect(status == 200 and len(tag_names) >= 1, f"/api/tags lists {len(tag_names)} model(s)")
    if model_id is None:
        model_id = ids[0]
    expect(model_id in ids, f"test model '{model_id}' is visible to the API")

    # --- API keys: create, enforce, verify, revoke ------------------------
    status, created = http_json(base + "/api/keys", method="POST", payload={"name": "smoke-test"})
    expect(status == 201 and str(created.get("key", "")).startswith("lm-"), "API key created (lm-...)")
    key_id, key = created["id"], created["key"]
    try:
        status, _ = http_json(base + "/api/keys/require", method="POST", payload={"enabled": True})
        expect(status == 200, "require-API-key switched ON")
        status, denied = http_json(base + "/v1/models")
        expect(status == 401, "request without a key is rejected with 401")
        status, allowed = http_json(base + "/v1/models", headers={"Authorization": f"Bearer {key}"})
        allowed_ids = [m.get("id") for m in (allowed.get("data") or [])] if isinstance(allowed, dict) else []
        expect(status == 200 and model_id in allowed_ids, "request with Authorization: Bearer <key> succeeds")
        status, _ = http_json(base + "/api/keys/require", method="POST", payload={"enabled": False})
        expect(status == 200, "require-API-key switched OFF again")
    finally:
        http_json(base + f"/api/keys/{key_id}", method="DELETE")
    status, listed = http_json(base + "/api/keys")
    expect(status == 200 and not any(k.get("id") == key_id for k in listed.get("keys", [])), "API key revoked")

    # --- Inference: OpenAI-compatible -------------------------------------
    status, completion = http_json(
        base + "/v1/chat/completions",
        method="POST",
        payload={
            "model": model_id,
            "messages": [{"role": "user", "content": "Reply with the single word: hello"}],
            "max_tokens": 16,
            "temperature": 0,
        },
        timeout=180,
    )
    text = ""
    if status == 200 and isinstance(completion, dict):
        choices = completion.get("choices") or []
        if choices:
            text = str((choices[0].get("message") or {}).get("content") or "").strip()
    expect(status == 200 and len(text) > 0, f"OpenAI /v1/chat/completions answered: {text[:60]!r}")

    # --- Inference: Ollama-compatible (non-streaming) ---------------------
    status, reply = http_json(
        base + "/api/chat",
        method="POST",
        payload={
            "model": model_id,
            "messages": [{"role": "user", "content": "Reply with the single word: hello"}],
            "stream": False,
            "options": {"num_predict": 16, "temperature": 0},
        },
        timeout=180,
    )
    ollama_text = ""
    if status == 200 and isinstance(reply, dict):
        ollama_text = str((reply.get("message") or {}).get("content") or "").strip()
    expect(status == 200 and reply.get("done") is True and len(ollama_text) > 0, f"Ollama /api/chat answered: {ollama_text[:60]!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test a built LocalMind executable.")
    parser.add_argument("binary", help="path to LocalMind.exe / LocalMind")
    parser.add_argument("--model-url", default=DEFAULT_MODEL_URL, help="GGUF URL for the test model ('' to skip downloads)")
    parser.add_argument("--timeout", type=float, default=240.0, help="seconds to wait for /health (default 240)")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory for debugging")
    args = parser.parse_args()

    binary = Path(args.binary).resolve()
    if not binary.is_file():
        print(f"[smoke] binary not found: {binary}", file=sys.stderr)
        return 2
    if os.name != "nt" and not os.access(binary, os.X_OK):
        print(f"[smoke] binary is not executable: {binary}", file=sys.stderr)
        return 2

    workdir = Path(tempfile.mkdtemp(prefix="localmind-smoke-"))
    models_dir = workdir / "models"
    models_dir.mkdir()
    server_log = workdir / "server.log"
    proc: Optional[subprocess.Popen] = None
    ok = False
    try:
        model_id: Optional[str] = None
        if args.model_url:
            # Keep the original file name so the model id is predictable
            model_path = models_dir / Path(args.model_url.split("?")[0]).name
            download(args.model_url, model_path)
            model_id = model_path.stem

        port = free_port()
        base = f"http://127.0.0.1:{port}"
        env = {k: v for k, v in os.environ.items() if k not in CONFIG_ENV_VARS}
        env["MODELS_DIR"] = str(models_dir)
        env["PYTHONUNBUFFERED"] = "1"
        command = [str(binary), "--no-browser", "--host", "127.0.0.1", "--port", str(port)]
        log(f"starting {binary.name} --no-browser --host 127.0.0.1 --port {port} (MODELS_DIR={models_dir})")
        started = time.time()
        with open(server_log, "wb") as log_handle:
            kwargs: Dict[str, Any] = {"cwd": str(workdir), "env": env, "stdout": log_handle, "stderr": subprocess.STDOUT}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            proc = subprocess.Popen(command, **kwargs)

        health = wait_for_health(base, proc, server_log, args.timeout)
        log(f"server healthy after {time.time() - started:.1f}s: {health}")
        run_checks(base, model_id)
        log("ALL CHECKS PASSED")
        ok = True
        return 0
    except SmokeFailure as exc:
        print(f"[smoke] FAILED: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # unexpected error — still show the server log
        print(f"[smoke] FAILED with {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if proc is not None:
            stop_server(proc)
        if not ok and server_log.exists():
            tail = server_log.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            if tail:
                print("[smoke] ---- server log (last lines) ----")
                for line in tail:
                    print("    " + line)
        if args.keep:
            print(f"[smoke] kept temporary directory: {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
