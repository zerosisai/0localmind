"""LocalMind Engine — single-file app entry point (used for the packaged ``LocalMind.exe``).

Starts the LocalMind API server + Web UI on ``http://127.0.0.1:11434/`` and opens the
default browser as soon as the server answers. If a LocalMind server is already running
on the configured port, the browser is simply opened and the program exits.

Usage::

    LocalMind.exe                 # start server (if needed) and open the Web UI
    LocalMind.exe --no-browser    # start server only (no browser window)
    LocalMind.exe --port 8080     # use another port for this run

Configuration is read from the same places as the CLI (environment variables,
``config.json`` and ``.env`` next to the executable, then built-in defaults).
"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser


def _set_console_title(title: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass


def _display_host(host: str) -> str:
    host = (host or "").strip()
    if host in ("", "0.0.0.0"):
        return "127.0.0.1"
    if host in ("::", "::0"):
        return "[::1]"
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _base_url(host: str, port: int) -> str:
    return f"http://{_display_host(host)}:{port}"


def _probe(url: str, timeout: float = 1.5) -> str:
    """Return the response body for ``url`` or an empty string when unreachable."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - local URL
            if getattr(resp, "status", 200) != 200:
                return ""
            return resp.read(512).decode("utf-8", "replace")
    except Exception:
        return ""


def _localmind_healthy(base: str) -> bool:
    body = _probe(base + "/health")
    return '"status"' in body and '"localmind"' in body


def _open_when_ready(base: str, timeout: float = 120.0) -> None:
    """Background thread: wait until the server answers, then open the Web UI."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _localmind_healthy(base):
            try:
                webbrowser.open(base + "/")
            except Exception:
                pass
            return
        time.sleep(0.25)


def _pause_if_interactive() -> None:
    """Keep a double-clicked console window open after an error so the message is readable."""
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to exit...")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="LocalMind",
        description="LocalMind Engine - local LLM server + Web UI in one executable.",
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open the Web UI in the default browser")
    parser.add_argument("--host", default=None, help="bind address (default: from config, 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default: from config, 11434)")
    parser.add_argument("--api-key", default=None, help="require this API key for /api and /v1 (sent as 'Authorization: Bearer <key>')")
    parser.add_argument("--require-api-key", action="store_true", help="require API keys created in the Web UI (API Keys) or with `localmind key create`")
    args = parser.parse_args(argv)

    _set_console_title("LocalMind Engine")
    if getattr(sys, "frozen", False):
        try:
            sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
            sys.stderr.reconfigure(errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass

    try:
        from config import APP_NAME, APP_VERSION, ConfigError, load_settings
    except Exception as exc:  # pragma: no cover - broken bundle
        print(f"[LocalMind] Failed to load the application: {exc}", file=sys.stderr)
        _pause_if_interactive()
        return 1

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"[LocalMind] Configuration error: {exc}", file=sys.stderr)
        _pause_if_interactive()
        return 1

    if args.host:
        settings.host = args.host.strip() or settings.host
    if args.port is not None:
        if not (1 <= args.port <= 65535):
            print(f"[LocalMind] Invalid port: {args.port} (must be 1-65535)", file=sys.stderr)
            _pause_if_interactive()
            return 1
        settings.port = args.port
    if args.api_key is not None:
        key = args.api_key.strip()
        if len(key) < 8:
            print("[LocalMind] Invalid --api-key: must be at least 8 characters long.", file=sys.stderr)
            _pause_if_interactive()
            return 1
        settings.api_key = key
    if args.require_api_key:
        settings.require_api_key = True

    base = _base_url(settings.host, settings.port)

    # Already running (e.g. the user double-clicked the exe twice)? Just open the Web UI.
    if _localmind_healthy(base):
        print(f"[LocalMind] {APP_NAME} is already running at {base} - opening the Web UI...")
        if not args.no_browser:
            try:
                webbrowser.open(base + "/")
            except Exception:
                pass
        return 0

    settings.ensure_models_dir()

    import uvicorn

    from server import _configure_logging, _port_available, create_app, list_model_files

    _configure_logging(settings.log_level)
    problem = _port_available(settings.host, settings.port)
    if problem is not None:
        print(f"[LocalMind] Port {settings.port} on {settings.host} is not available ({problem}).", file=sys.stderr)
        print(
            "[LocalMind] Stop the program using it, or choose another port: LocalMind.exe --port 8080 "
            "(or set LOCALMIND_PORT / config.json).",
            file=sys.stderr,
        )
        _pause_if_interactive()
        return 1

    models = list_model_files(settings.models_dir)
    print()
    print(f"  {APP_NAME} v{APP_VERSION}")
    print("  " + "-" * 62)
    print(f"  Web UI              {base}/")
    print(f"  Ollama API          {base}/api")
    print(f"  OpenAI-compatible   {base}/v1")
    print(f"  API docs            {base}/docs")
    print(f"  Models folder       {settings.models_dir}  ({len(models)} model(s))")
    auth_on = bool(settings.require_api_key or settings.api_key)
    print(f"  API key             {'required (Authorization: Bearer <key> / x-api-key)' if auth_on else 'off - manage in Web UI: API Keys'}")
    print(
        f"  Settings            threads={settings.n_threads}"
        + (" (auto)" if settings.threads == 0 else "")
        + f"  ctx={settings.ctx_size}  batch={settings.n_batch}"
        + f"  mmap={'on' if settings.use_mmap else 'off'}  keep_alive={settings.keep_alive:g}s"
    )
    print("  Stop                close this window or press Ctrl+C")
    print("  " + "-" * 62)
    if not models:
        print("  No .gguf models found yet - use Model Manager in the Web UI or `localmind pull`.")
    print()

    if not args.no_browser:
        threading.Thread(target=_open_when_ready, args=(base,), daemon=True, name="open-browser").start()

    application = create_app(settings)
    log_level = settings.log_level if settings.log_level in {"critical", "error", "warning", "info", "debug", "trace"} else "info"
    try:
        uvicorn.run(application, host=settings.host, port=settings.port, log_level=log_level)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        pass
    except OSError as exc:
        print(f"[LocalMind] Server could not start: {exc}", file=sys.stderr)
        _pause_if_interactive()
        return 1
    print(f"[LocalMind] {APP_NAME} stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
