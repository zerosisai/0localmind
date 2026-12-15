#!/usr/bin/env python3
"""LocalMind Engine — command line interface.

Commands
--------
    localmind serve   [--host H] [--port P] [--models-dir DIR] [--threads N] [--ctx-size N] ...
    localmind pull    <repo_id> [filename]
    localmind list
    localmind run     <model_name> [--system TEXT] [--temperature 0.7] [--ctx N]
    localmind rm      <model_name>

The heavy modules (``server`` → ``llama_cpp``) are imported lazily inside each
command so that ``localmind --help`` and ``localmind list`` start instantly.
"""

import os
import sys
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Table

# Make sure Unicode (model names, progress bars, box characters) never crashes on
# legacy Windows code pages when output is piped to a file or another process.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

from config import (  # noqa: E402  (lightweight, no third-party heavy imports)
    APP_NAME,
    APP_VERSION,
    ConfigError,
    load_settings,
    resolve_path,
)

console = Console()
err_console = Console(stderr=True)

app = typer.Typer(
    name="localmind",
    help=f"[bold]{APP_NAME}[/bold] — lightweight local LLM runner & server (Ollama / OpenAI compatible).",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode="rich",
    pretty_exceptions_show_locals=False,
)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _fail(message: str, code: int = 1) -> "typer.Exit":
    err_console.print(f"[bold red]Error:[/] {escape(message)}")
    return typer.Exit(code=code)


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"{APP_NAME} {APP_VERSION}")
        raise typer.Exit()


def _format_ttl(seconds: float) -> str:
    if seconds <= 0:
        return "0 s (model is unloaded right after each request)"
    if seconds < 60:
        return f"{seconds:.0f} s"
    if seconds < 3600:
        return f"{seconds / 60:.1f} min ({seconds:.0f} s)"
    return f"{seconds / 3600:.1f} h ({seconds:.0f} s)"


def _format_modified(mtime: float) -> str:
    try:
        return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "-"


def _display_host(host: str) -> str:
    if host in ("0.0.0.0", "::", ""):
        return "127.0.0.1"
    return host


def _remote_unload_if_loaded(host: str, port: int, model_name: str) -> None:
    """Best effort: ask a running LocalMind server on host:port to unload ``model_name``.

    Used right before a pulled file replaces an existing one, because Windows cannot
    replace a memory-mapped model file that a server still holds open.
    """
    base = f"http://{_display_host(host)}:{port}"
    try:
        import httpx

        with httpx.Client(timeout=httpx.Timeout(connect=0.5, read=8.0, write=2.0, pool=1.0)) as client:
            info = client.get(base + "/api/ps")
            if info.status_code != 200:
                return
            loaded = [m.get("name") for m in (info.json().get("models") or []) if isinstance(m, dict)]
            if not any(str(n).lower() == model_name.lower() for n in loaded):
                return
            client.post(base + "/api/unload")
            console.print(f"[dim]Asked the running server on {base} to unload '{escape(model_name)}' before replacing it.[/]")
    except Exception:
        # No server running, or it is unreachable — nothing to do.
        return


# --------------------------------------------------------------------------- #
# localmind serve
# --------------------------------------------------------------------------- #
@app.command()
def serve(
    host: Optional[str] = typer.Option(None, "--host", "-H", help="Bind address (default: from config, 127.0.0.1). Use 0.0.0.0 to expose on your LAN."),
    port: Optional[int] = typer.Option(None, "--port", "-p", help="Port to listen on (default: from config, 11434)."),
    models_dir: Optional[str] = typer.Option(None, "--models-dir", "-m", help="Directory containing .gguf files (default: from config / MODELS_DIR)."),
    threads: Optional[int] = typer.Option(None, "--threads", "-t", help="CPU threads for inference (default: auto = physical cores)."),
    ctx_size: Optional[int] = typer.Option(None, "--ctx-size", "-c", help="Context window in tokens (default: 4096)."),
    keep_alive: Optional[float] = typer.Option(None, "--keep-alive", "-k", help="Seconds an idle model stays in RAM before it is unloaded (0 = unload right after each request)."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show llama.cpp load/generation logs."),
    api_key: Optional[str] = typer.Option(None, "--api-key", help="Static API key that clients must send as 'Authorization: Bearer <key>' (or x-api-key). Enables API key auth."),
    require_api_key: bool = typer.Option(False, "--require-api-key", help="Require API keys created with `localmind key create` (or in the Web UI)."),
) -> None:
    """Start the LocalMind Engine API server and web UI.

    \b
    Examples:
      localmind serve
      localmind serve --port 8080 --models-dir D:\\AI_Models
      localmind serve --host 0.0.0.0 --keep-alive 600
    """
    try:
        settings = load_settings()
        if host is not None:
            settings.host = host.strip() or settings.host
        if port is not None:
            if not (1 <= int(port) <= 65535):
                raise _fail(f"port must be between 1 and 65535 (got {port})")
            settings.port = int(port)
        if models_dir is not None:
            settings.models_dir = resolve_path(models_dir)
        if threads is not None:
            if int(threads) < 0:
                raise _fail(f"threads must be >= 0 (0 = auto), got {threads}")
            settings.threads = int(threads)
        if ctx_size is not None:
            if not (256 <= int(ctx_size) <= 131072):
                raise _fail(f"ctx-size must be between 256 and 131072 (got {ctx_size})")
            settings.ctx_size = int(ctx_size)
        if keep_alive is not None:
            if float(keep_alive) < 0:
                raise _fail(f"keep-alive must be >= 0 (got {keep_alive})")
            settings.keep_alive = float(keep_alive)
        if verbose:
            settings.verbose = True
        if api_key is not None:
            key = api_key.strip()
            if len(key) < 8:
                raise _fail("--api-key must be at least 8 characters long")
            settings.api_key = key
        if require_api_key:
            settings.require_api_key = True
        settings.ensure_models_dir()
    except ConfigError as exc:
        raise _fail(f"Configuration error: {exc}")

    import uvicorn

    from server import _configure_logging, _port_available, create_app, list_model_files

    _configure_logging(settings.log_level)
    problem = _port_available(settings.host, settings.port)
    if problem is not None:
        raise _fail(
            f"Port {settings.port} on {settings.host} is not available ({problem}). "
            f"Stop the program using it or choose another port, e.g. `localmind serve --port 8080`."
        )

    models = list_model_files(settings.models_dir)
    base = f"http://{_display_host(settings.host)}:{settings.port}"
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", no_wrap=True)
    grid.add_column(overflow="fold")
    grid.add_row("API", base)
    grid.add_row("OpenAI-compatible", f"{base}/v1  (base URL for Open WebUI / Continue.dev / AnythingLLM)")
    grid.add_row("Ollama-compatible", f"{base}/api")
    grid.add_row("Web UI", f"{base}/")
    grid.add_row("Models dir", f"{escape(str(settings.models_dir))}  ({len(models)} model(s))")
    grid.add_row("Threads", f"{settings.n_threads}" + (" (auto)" if settings.threads == 0 else ""))
    grid.add_row("Context", f"{settings.ctx_size} tokens  ·  batch {settings.n_batch}  ·  mmap={'on' if settings.use_mmap else 'off'}")
    grid.add_row("Keep-alive", _format_ttl(settings.keep_alive))
    auth_on = bool(settings.require_api_key or settings.api_key)
    if auth_on:
        from api_keys import KEY_FILE_NAME as _KEY_FILE_NAME, ApiKeyStore as _ApiKeyStore

        _store = _ApiKeyStore(settings.models_dir / ".localmind" / _KEY_FILE_NAME)
        auth_text = "ON (Bearer token / x-api-key)"
        if settings.api_key:
            auth_text += " · static key from CLI/env"
        auth_text += f" · {_store.key_count()} stored key(s)"
    else:
        auth_text = "off — enable in Web UI → API Keys, or run `localmind key create`"
    grid.add_row("API key", auth_text)
    if settings.config_file:
        grid.add_row("Config file", escape(str(settings.config_file)))
    grid.add_row("Stop", "Ctrl+C")
    console.print()
    console.print(
        Panel(
            grid,
            title=f"[bold]{APP_NAME}[/bold] [dim]v{APP_VERSION}[/dim]",
            subtitle="[dim]one model in RAM at a time · CPU optimised[/dim]",
            border_style="cyan",
            expand=False,
        )
    )
    console.print("[dim]Tip: press Ctrl+C once to stop the server cleanly.[/]")
    console.print()

    log_level = settings.log_level if settings.log_level in {"critical", "error", "warning", "info", "debug", "trace"} else "info"
    application = create_app(settings)
    try:
        uvicorn.run(application, host=settings.host, port=settings.port, log_level=log_level)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        pass
    except OSError as exc:
        raise _fail(f"Server could not start: {exc}")
    console.print("[dim]LocalMind Engine stopped.[/]")


# --------------------------------------------------------------------------- #
# localmind pull
# --------------------------------------------------------------------------- #
@app.command()
def pull(
    repo_id: str = typer.Argument(..., metavar="REPO_ID", help="Hugging Face repo, e.g. Qwen/Qwen2.5-0.5B-Instruct-GGUF (or owner/repo:quant to auto-pick a quant)."),
    filename: Optional[str] = typer.Argument(None, metavar="[FILENAME]", help="Exact .gguf filename inside the repo. Omit it to auto-select the best quant (prefers q4_k_m)."),
) -> None:
    """Download a GGUF model from Hugging Face into the models directory.

    \b
    Examples:
      localmind pull Qwen/Qwen2.5-0.5B-Instruct-GGUF qwen2.5-0.5b-instruct-q4_k_m.gguf
      localmind pull Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m
      localmind pull ggml-org/tiny-llamas stories260K.gguf

    Downloads go to <models_dir>/.parts first, are resumed with HTTP Range if
    interrupted, verified against the SHA-256 reported by Hugging Face, and only
    then moved into the models directory.
    """
    try:
        settings = load_settings()
        settings.ensure_models_dir()
    except ConfigError as exc:
        raise _fail(f"Configuration error: {exc}")

    import httpx

    from server import (
        BadRequestError,
        LocalMindError,
        human_size,
        parse_pull_reference,
        pull_model_events,
        resolve_pull_target,
    )

    try:
        parsed_repo, parsed_file, parsed_hint = parse_pull_reference(repo_id)
        if filename:
            want_repo, want_file, want_hint = parsed_repo, filename.strip(), None
        else:
            want_repo, want_file, want_hint = parsed_repo, parsed_file, parsed_hint
    except LocalMindError as exc:
        raise _fail(str(exc))

    # Validate the repository / file on Hugging Face first (fast, gives clear errors).
    try:
        with console.status(f"[cyan]Resolving {escape(want_repo)} on Hugging Face...[/]", spinner="dots"):
            target = resolve_pull_target(want_repo, want_file, want_hint)
    except LocalMindError as exc:
        raise _fail(str(exc))
    except Exception as exc:  # network / unexpected huggingface_hub error
        raise _fail(f"Could not resolve '{want_repo}': {type(exc).__name__}: {exc}")

    info = Table.grid(padding=(0, 2))
    info.add_column(style="bold cyan", no_wrap=True)
    info.add_column(overflow="fold")
    info.add_row("Repository", escape(target.repo_id))
    info.add_row("File", escape(target.filename))
    info.add_row("Size", human_size(target.size) if target.size else "unknown")
    info.add_row("SHA-256", escape(target.sha256) if target.sha256 else "not published by Hugging Face")
    info.add_row("Destination", escape(str(settings.models_dir / target.dest_name)))
    console.print(info)

    def _before_replace(model_name: str) -> None:
        _remote_unload_if_loaded(settings.host, settings.port, model_name)

    cancel = threading.Event()
    final: Dict[str, Any] = {}
    interrupted = False
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}", justify="right"),
        BarColumn(bar_width=None),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=False,
    )
    task_id = progress.add_task(f"Preparing {target.dest_name}", total=target.size)
    generator = pull_model_events(target, settings.models_dir, before_replace=_before_replace, cancel=cancel)
    try:
        with progress:
            for event in generator:
                status = str(event.get("status") or "")
                total = event.get("total")
                completed = event.get("completed")
                if total is not None:
                    progress.update(task_id, total=int(total))
                if completed is not None:
                    progress.update(task_id, completed=int(completed))
                if status == "pulling manifest":
                    progress.update(task_id, description="Fetching manifest")
                elif status.startswith("pulling "):
                    progress.update(task_id, description=f"Downloading {target.dest_name}")
                elif status.startswith("verifying"):
                    progress.update(task_id, description=f"Verifying SHA-256 of {target.dest_name}")
                elif status.startswith("writing"):
                    progress.update(task_id, description="Finalising")
                elif status == "success":
                    final = event
                    progress.update(
                        task_id,
                        description=f"Downloaded {target.dest_name}",
                        total=int(event.get("total") or completed or 0),
                        completed=int(event.get("completed") or event.get("total") or 0),
                    )
    except KeyboardInterrupt:
        interrupted = True
        cancel.set()
        console.print()
        console.print(
            "[yellow]Download interrupted.[/] The partial file was kept — run the same pull command again to resume where it stopped."
        )
        raise typer.Exit(code=130)
    except LocalMindError as exc:
        console.print()
        raise _fail(str(exc))
    except httpx.HTTPError as exc:
        console.print()
        raise _fail(
            f"Network error while downloading '{target.filename}': {type(exc).__name__}: {exc}. "
            "Check your connection and run the same command again to resume."
        )
    except PermissionError as exc:
        console.print()
        raise _fail(
            f"Could not move '{target.dest_name}' into place because the file is in use ({exc}). "
            "Unload the model in the running server (web UI → Unload, or POST /api/unload) or stop the server, "
            "then run the pull again — the download is kept and will resume."
        )
    except OSError as exc:
        console.print()
        raise _fail(f"Filesystem error while pulling '{target.filename}': {exc}")
    finally:
        try:
            generator.close()
        except Exception:
            pass

    if not final:
        raise _fail("The download ended unexpectedly before the file was completed.")

    console.print()
    console.print(
        Panel(
            f"[bold green]Model ready:[/] {escape(str(final.get('model', target.dest_name)))}  "
            f"[dim]({escape(human_size(final.get('size')))} · {escape(str(final.get('path', '')))})[/]\n"
            f"SHA-256: [dim]{escape(str(final.get('sha256', '')))}[/]\n\n"
            f"Start the server and open the web UI:  [bold]localmind serve[/bold]\n"
            f"Or chat in the terminal:               [bold]localmind run {escape(str(final.get('model', '')))}[/bold]",
            title="[bold green]Pull complete[/]",
            border_style="green",
            expand=False,
        )
    )


# --------------------------------------------------------------------------- #
# localmind list
# --------------------------------------------------------------------------- #
@app.command(name="list")
def list_models() -> None:
    """List downloaded GGUF models with their size and modification date."""
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise _fail(f"Configuration error: {exc}")

    from server import _model_details, human_size, list_model_files

    files = list_model_files(settings.models_dir)
    if not files:
        console.print(f"[yellow]No models found in[/] {escape(str(settings.models_dir))}")
        console.print()
        console.print("Download one from Hugging Face, for example:")
        console.print("  [bold]localmind pull Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m[/]")
        console.print("  [bold]localmind pull ggml-org/tiny-llamas stories260K.gguf[/]")
        console.print("Or set a different directory with [bold]MODELS_DIR[/] in .env / config.json, or [bold]--models-dir[/].")
        return

    table = Table(box=box.SIMPLE_HEAVY, header_style="bold", pad_edge=False)
    table.add_column("Model", style="bold cyan", no_wrap=True, overflow="fold")
    table.add_column("Size", justify="right", style="green", no_wrap=True)
    table.add_column("Params", justify="right", style="magenta", no_wrap=True)
    table.add_column("Quant", justify="left", style="yellow", no_wrap=True)
    table.add_column("Modified", justify="left", style="dim", no_wrap=True)

    total = 0
    for item in files:
        details = _model_details(item)
        total += item.size
        table.add_row(
            escape(item.name),
            human_size(item.size),
            escape(details.get("parameter_size") or "-"),
            escape(details.get("quantization_level") or "-"),
            _format_modified(item.mtime),
        )
    console.print()
    console.print(f"[bold cyan]Local models[/]  [dim]in {escape(str(settings.models_dir))}[/]")
    console.print()
    console.print(table)
    console.print(f"[dim]{len(files)} model(s), {escape(human_size(total))} total[/]")
    console.print("[dim]Chat with one:[/] localmind run <model>   [dim]·[/]   [dim]Remove:[/] localmind rm <model>")


# --------------------------------------------------------------------------- #
# localmind rm
# --------------------------------------------------------------------------- #
@app.command()
def rm(
    model_name: str = typer.Argument(..., metavar="MODEL_NAME", help="Model name as shown by `localmind list` (with or without .gguf)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Delete a model file from the models directory."""
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise _fail(f"Configuration error: {exc}")

    from server import DigestIndex, LocalMindError, human_size, resolve_model_file

    try:
        info = resolve_model_file(settings.models_dir, model_name)
    except LocalMindError as exc:
        raise _fail(str(exc))

    if not yes and sys.stdin.isatty() and sys.stdout.isatty():
        confirmed = typer.confirm(f"Delete '{info.name}' ({human_size(info.size)}) from {settings.models_dir}?", default=False)
        if not confirmed:
            console.print("[dim]Cancelled.[/]")
            return

    try:
        info.path.unlink()
    except PermissionError:
        raise _fail(
            f"'{info.name}' is currently in use — most likely it is loaded in a running LocalMind server. "
            "Unload it first (web UI → Unload, or POST /api/unload), or stop the server, then run `localmind rm` again."
        )
    except FileNotFoundError:
        raise _fail(f"'{info.name}' was already removed.")
    except OSError as exc:
        raise _fail(f"Could not delete '{info.path}': {exc}")

    try:
        DigestIndex(settings.models_dir).forget(info.name)
    except Exception:
        pass

    console.print(f"[green]Removed[/] model '{escape(info.name)}' ([dim]{escape(human_size(info.size))} freed[/])")


# --------------------------------------------------------------------------- #
# localmind run — interactive streaming chat
# --------------------------------------------------------------------------- #
def _token_count(llm: Any, text: str) -> int:
    """Token count of ``text`` for context budgeting (falls back to a rough estimate)."""
    try:
        return len(llm.tokenize(text.encode("utf-8"), add_bos=False))
    except Exception:
        pass
    try:
        return len(llm.tokenize(text.encode("utf-8")))
    except Exception:
        return max(1, len(text) // 4)


def _truncate_to_tokens(llm: Any, text: str, max_tokens: int) -> str:
    """Keep the last ``max_tokens`` tokens of ``text``."""
    if max_tokens <= 0:
        return ""
    try:
        tokens = llm.tokenize(text.encode("utf-8"), add_bos=False)
        if len(tokens) <= max_tokens:
            return text
        piece = llm.detokenize(tokens[-max_tokens:])
        if isinstance(piece, bytes):
            piece = piece.decode("utf-8", errors="ignore")
        return str(piece)
    except Exception:
        return text[-(max_tokens * 4):]


def fit_history(llm: Any, history: List[Dict[str, str]], reserve: int = 1024) -> List[Dict[str, str]]:
    """Trim the conversation so prompt + ``reserve`` generated tokens fit in ``n_ctx``.

    The leading system message and the newest messages are always kept; older
    turns are dropped first. A single oversized message is truncated from the front.
    """
    if not history:
        return []
    n_ctx = int(llm.n_ctx())
    reserve = max(64, min(int(reserve), max(64, n_ctx // 2)))
    budget = max(128, n_ctx - reserve)
    overhead = 8  # rough per-message template tokens

    def cost(message: Dict[str, str]) -> int:
        return overhead + _token_count(llm, str(message.get("content") or ""))

    system: Optional[Dict[str, str]] = None
    rest = history
    if history[0].get("role") == "system":
        system, rest = dict(history[0]), history[1:]
        budget_left = budget
        sc = cost(system)
        if sc > budget_left // 2:
            keep_tokens = max(16, budget_left // 2 - overhead)
            system["content"] = _truncate_to_tokens(llm, str(system.get("content") or ""), keep_tokens)
            sc = cost(system)
        budget_left -= sc
    else:
        budget_left = budget

    kept: List[Dict[str, str]] = []
    for message in reversed(rest):
        c = cost(message)
        if c > budget_left:
            if not kept:
                # The newest message alone does not fit: truncate it from the front.
                trimmed = dict(message)
                trimmed["content"] = _truncate_to_tokens(llm, str(message.get("content") or ""), max(16, budget_left - overhead))
                kept.append(trimmed)
            break
        kept.append(dict(message))
        budget_left -= c
    kept.reverse()
    return ([system] if system is not None else []) + kept


def _print_run_banner(llm: Any, name: str, load_secs: float, temperature: float, max_new: int, system_prompt: Optional[str]) -> None:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", no_wrap=True)
    grid.add_column(overflow="fold")
    grid.add_row("Model", escape(name) + (f"  [dim](loaded in {load_secs:.1f}s)[/]" if load_secs > 0 else "  [dim](already in memory)[/]"))
    grid.add_row("Context", f"{int(llm.n_ctx())} tokens  ·  up to {max_new} new tokens per reply")
    grid.add_row("Sampling", f"temperature={temperature:g}, top_p=0.95, top_k=40, repeat_penalty=1.1")
    if system_prompt:
        grid.add_row("System", escape(system_prompt))
    grid.add_row("Commands", "[bold]/help[/]  [bold]/clear[/]  [bold]/system <text>[/]  [bold]/exit[/]")
    grid.add_row("Stop reply", "Ctrl+C (cancels the current answer, keeps the chat open)")
    console.print()
    console.print(Panel(grid, title=f"[bold]{APP_NAME}[/bold] [dim]v{APP_VERSION}[/dim] · interactive chat", border_style="magenta", expand=False))
    console.print()


def _repl(llm: Any, name: str, temperature: float, max_new: int, system_prompt: Optional[str]) -> None:
    history: List[Dict[str, str]] = []
    if system_prompt:
        history.append({"role": "system", "content": system_prompt})
    system_text: Optional[str] = system_prompt

    help_table = Table.grid(padding=(0, 2))
    help_table.add_column(style="bold cyan", no_wrap=True)
    help_table.add_column()
    help_table.add_row("/help", "Show this help")
    help_table.add_row("/clear", "Forget the conversation (keeps the system prompt)")
    help_table.add_row("/system <text>", "Set or replace the system prompt ('/system' alone clears it)")
    help_table.add_row("/exit, /quit", "Leave the chat (also Ctrl+C at the prompt, or Ctrl+D)")

    while True:
        try:
            raw = console.input("[bold cyan]you>[/] ")
        except EOFError:
            console.print()
            break
        except KeyboardInterrupt:
            console.print()
            break

        text = raw.strip()
        if not text:
            continue

        if text.startswith("/"):
            parts = text.split(None, 1)
            command = parts[0].lower()
            argument = parts[1].strip() if len(parts) > 1 else ""
            if command in ("/exit", "/quit", "/bye"):
                break
            if command in ("/help", "/?"):
                console.print(help_table)
                continue
            if command == "/clear":
                history = [{"role": "system", "content": system_text}] if system_text else []
                console.print("[dim]Conversation cleared.[/]")
                continue
            if command == "/system":
                system_text = argument or None
                if history and history[0].get("role") == "system":
                    history = history[1:]
                if system_text:
                    history.insert(0, {"role": "system", "content": system_text})
                    console.print(f"[dim]System prompt set:[/] {escape(system_text)}")
                else:
                    console.print("[dim]System prompt cleared.[/]")
                continue
            console.print(f"[yellow]Unknown command '{escape(command)}'.[/] Type [bold]/help[/] to see the available commands.")
            continue

        history.append({"role": "user", "content": text})
        prompt_messages = fit_history(llm, history, reserve=max(64, max_new))

        parts_out: List[str] = []
        completion_tokens = 0
        started = time.time()
        first_token_at: Optional[float] = None
        interrupted = False

        try:
            console.print("[bold magenta]assistant>[/] ", end="")
            stream = llm.create_chat_completion(
                messages=prompt_messages,
                stream=True,
                temperature=float(temperature),
                top_p=0.95,
                top_k=40,
                repeat_penalty=1.1,
                max_tokens=int(max_new),
            )
            for chunk in stream:
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    if first_token_at is None:
                        first_token_at = time.time()
                    parts_out.append(piece)
                    completion_tokens += 1
                    console.print(piece, end="", markup=False, highlight=False, soft_wrap=True)
            console.print()
        except KeyboardInterrupt:
            interrupted = True
            console.print()
            console.print("[yellow]Generation interrupted.[/]")
        except Exception as exc:
            console.print()
            if history and history[-1].get("role") == "user":
                history.pop()
            err_console.print(f"[bold red]Generation failed:[/] {escape(type(exc).__name__)}: {escape(str(exc))}")
            if "chat" in str(exc).lower() or "template" in str(exc).lower():
                err_console.print(
                    "[dim]Hint: this model may not embed a chat template. Set CHAT_FORMAT (e.g. chatml or gemma) in config.json / .env.[/]"
                )
            continue

        answer = "".join(parts_out)
        if not answer.strip():
            console.print("[yellow](the model returned an empty response)[/]")
            if interrupted:
                # Nothing useful was generated — drop the unanswered user turn.
                if history and history[-1].get("role") == "user":
                    history.pop()
            continue

        history.append({"role": "assistant", "content": answer})

        elapsed = time.time() - started
        gen_elapsed = max(1e-6, (time.time() - (first_token_at or started)))
        rate = completion_tokens / gen_elapsed if completion_tokens else 0.0
        try:
            used_ctx = int(llm.n_tokens)
            ctx_total = int(llm.n_ctx())
            ctx_text = f"ctx {used_ctx}/{ctx_total}"
        except Exception:
            ctx_text = ""
        stats_line = f"  {completion_tokens} tokens · {rate:.1f} tok/s · {elapsed:.1f}s"
        if ctx_text:
            stats_line += f" · {ctx_text}"
        console.print(f"[dim]{stats_line}[/]" + (" [dim](partial)[/]" if interrupted else ""))
        console.print()


@app.command()
def run(
    model_name: str = typer.Argument(..., metavar="MODEL_NAME", help="Model to chat with (as shown by `localmind list`)."),
    system: Optional[str] = typer.Option(None, "--system", "-s", help="Optional system prompt."),
    temperature: float = typer.Option(0.7, "--temperature", "-T", min=0.0, max=5.0, help="Sampling temperature."),
    ctx: Optional[int] = typer.Option(None, "--ctx", "-c", help="Context window override in tokens (default: from config, 4096)."),
    max_tokens: int = typer.Option(1024, "--max-tokens", "-n", min=16, help="Maximum number of tokens to generate per reply."),
) -> None:
    """Chat with a local model right in the terminal (real-time streaming).

    \b
    Inside the chat:
      /help            show commands
      /clear           forget the conversation
      /system <text>   set or replace the system prompt
      /exit            quit (also Ctrl+C at the prompt, or Ctrl+D)
    Press Ctrl+C while the model is answering to stop the current reply.
    """
    try:
        settings = load_settings()
        settings.ensure_models_dir()
    except ConfigError as exc:
        raise _fail(f"Configuration error: {exc}")

    from server import LocalMindError, ModelManager, human_size, list_model_files, resolve_model_file

    try:
        info = resolve_model_file(settings.models_dir, model_name)
    except LocalMindError as exc:
        raise _fail(str(exc))

    if ctx is not None and not (256 <= int(ctx) <= 131072):
        raise _fail(f"--ctx must be between 256 and 131072 (got {ctx})")

    files = list_model_files(settings.models_dir)
    if not files:
        raise _fail(f"No models found in {settings.models_dir}. Pull one first: localmind pull <repo_id> <filename>")

    manager = ModelManager(settings)
    llm: Any = None
    load_secs = 0.0
    try:
        with console.status(
            f"[cyan]Loading '{escape(info.name)}' ({escape(human_size(info.size))})... "
            f"this can take a few seconds on CPU[/]",
            spinner="dots",
        ):
            # keep_alive=-1: the model stays resident for the whole chat session.
            _name, load_secs = manager.begin(info.name, keep_alive=-1, ctx_override=ctx)
            llm = manager.current()
    except LocalMindError as exc:
        try:
            manager.finish()
        except Exception:
            pass
        raise _fail(str(exc))
    except KeyboardInterrupt:
        raise typer.Exit(code=130)
    except Exception as exc:
        try:
            manager.finish()
        except Exception:
            pass
        raise _fail(f"Could not load '{info.name}': {type(exc).__name__}: {exc}")

    try:
        _print_run_banner(llm, info.name, load_secs, float(temperature), int(max_tokens), system)
        _repl(llm, info.name, float(temperature), int(max_tokens), system)
    finally:
        try:
            llm = None
        except Exception:
            pass
        manager.finish()
        try:
            manager.shutdown()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# localmind key create | list | delete
# --------------------------------------------------------------------------- #
key_app = typer.Typer(
    help="Create, list and revoke API keys (OpenAI / Ollama compatible Bearer tokens).",
    no_args_is_help=True,
)
app.add_typer(key_app, name="key")


def _open_key_store():
    from api_keys import KEY_FILE_NAME, ApiKeyStore

    try:
        settings = load_settings()
        settings.ensure_models_dir()
    except ConfigError as exc:
        raise _fail(f"Configuration error: {exc}")
    return settings, ApiKeyStore(settings.models_dir / ".localmind" / KEY_FILE_NAME)


@key_app.command("create")
def key_create(
    name: str = typer.Argument("API key", help="A label to recognise the key later."),
    no_enable: bool = typer.Option(False, "--no-enable", help="Create the key without switching API key enforcement on."),
) -> None:
    """Create a new API key. The key is shown once, so copy it right away."""
    settings, store = _open_key_store()
    try:
        created = store.create(name)
    except ValueError as exc:
        raise _fail(str(exc))
    if not no_enable:
        store.set_require(True)
    key = created["key"]
    console.print()
    console.print(
        Panel(
            f"[bold]{escape(key)}[/bold]",
            title=f"[bold green]API key created[/bold green] [dim]{escape(created['name'])} · {escape(created['id'])}[/dim]",
            subtitle="[dim]store it now — it is hashed on disk and cannot be shown again[/]",
            border_style="green",
            expand=False,
        )
    )
    console.print("[dim]Use it with any OpenAI-compatible client:[/]")
    console.print(f"  base_url = http://{_display_host(settings.host)}:{settings.port}/v1")
    console.print(f"  api_key  = {escape(key)}")
    console.print(f"  curl http://{_display_host(settings.host)}:{settings.port}/v1/models -H \"Authorization: Bearer {escape(key)}\"")
    console.print(f"  curl http://{_display_host(settings.host)}:{settings.port}/api/tags -H \"x-api-key: {escape(key)}\"")
    if store.require_api_key:
        console.print("[green]API key enforcement is ON[/green] — requests without a valid key get HTTP 401.")
    else:
        console.print("[yellow]API key enforcement is OFF[/yellow] — run `localmind key enable` or toggle it in the Web UI.")


@key_app.command("list")
def key_list() -> None:
    """List stored API keys (prefixes only — the secret is never shown again)."""
    settings, store = _open_key_store()
    keys = store.list_public()
    console.print(
        f"API key requirement: {'[bold green]ON[/bold green]' if store.require_api_key else '[dim]off[/dim]'}"
        f"  ·  {len(keys)} key(s) in {escape(str(store.path))}"
    )
    if not keys:
        console.print("[dim]No keys yet — create one with `localmind key create \"my app\"`.[/]")
        return
    table = Table(box=box.SIMPLE_HEAVY, header_style="bold cyan")
    table.add_column("ID", no_wrap=True)
    table.add_column("Name")
    table.add_column("Prefix", no_wrap=True)
    table.add_column("Created", no_wrap=True)
    table.add_column("Last used", no_wrap=True)
    for k in keys:
        table.add_row(
            str(k.get("id") or ""),
            escape(str(k.get("name") or "")),
            escape(str(k.get("prefix") or "")) + "…",
            escape(str(k.get("created_at") or ""))[:19].replace("T", " "),
            escape(str(k.get("last_used_at") or "never"))[:19].replace("T", " "),
        )
    console.print(table)


@key_app.command("delete")
def key_delete(key_id: str = typer.Argument(..., metavar="KEY_ID", help="Key ID shown by `localmind key list`.")) -> None:
    """Revoke (delete) an API key."""
    _settings, store = _open_key_store()
    if not store.delete(key_id):
        raise _fail(f"No API key with id '{key_id}'")
    console.print(f"[green]Revoked API key {escape(key_id)}.[/]")


@key_app.command("enable")
def key_enable() -> None:
    """Require a valid API key for every /api and /v1 request."""
    settings, store = _open_key_store()
    store.set_require(True)
    n = store.key_count()
    console.print(f"[green]API key enforcement is ON[/green] ({n} stored key(s)).")
    if n == 0 and not settings.api_key:
        console.print("[yellow]Warning:[/yellow] no keys exist yet — create one with `localmind key create`, otherwise every request will be rejected (except the local Web UI's key manager).")


@key_app.command("disable")
def key_disable() -> None:
    """Turn off the API key requirement (requests are accepted without a key)."""
    settings, store = _open_key_store()
    if settings.require_api_key or settings.api_key:
        raise _fail("API key enforcement is locked ON by configuration (LOCALMIND_API_KEY / LOCALMIND_REQUIRE_API_KEY / config.json).")
    store.set_require(False)
    console.print("[green]API key enforcement is OFF.[/green]")


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the LocalMind Engine version and exit.",
    ),
) -> None:
    """[bold]LocalMind Engine[/bold] — run GGUF models locally with one model in RAM at a time."""


def main() -> None:
    """Console-script entry point (``localmind``)."""
    try:
        app()
    except ConfigError as exc:
        err_console.print(f"[bold red]Error:[/] configuration problem: {escape(str(exc))}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
