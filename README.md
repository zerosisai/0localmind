# LocalMind Engine

A lightweight, production-ready local LLM runner and server — a full alternative to Ollama for CPU-only machines.

LocalMind Engine loads `.gguf` models with [`llama-cpp-python`](https://github.com/abetlen/llama-cpp-python), downloads them straight from Hugging Face, exposes **Ollama-compatible** and **OpenAI-compatible** REST APIs, ships a rich CLI (`localmind`), and serves a single-file dark-mode Web UI at `http://127.0.0.1:11434/`.

Built and tuned for modest hardware such as an **Intel Core i5 (7th gen), 16 GB RAM, no GPU**.

---

## Features

- **One model in RAM at a time.** Switching models explicitly unloads the previous instance, runs `gc.collect()` and returns freed memory to the OS before loading the next `.gguf`.
- **Ollama-compatible API** — `/api/chat`, `/api/generate`, `/api/tags`, `/api/pull`, `/api/delete`, `/api/ps`, `/api/unload`, `/api/status`, `/api/version`.
- **OpenAI-compatible API** — `/v1/chat/completions` (stream + non-stream), `/v1/completions`, `/v1/models` — works with Open WebUI, AnythingLLM, Continue.dev and most OpenAI clients.
- **Built-in API keys (OpenAI / Ollama compatible)** — create/revoke keys in the Web UI (**API Keys**) or from the CLI (`localmind key create`), or set a static key with `LOCALMIND_API_KEY`. Keys work as `Authorization: Bearer <key>` (all OpenAI SDKs) and `x-api-key: <key>` (Ollama-style clients); the server stores only SHA-256 hashes.
- **Windows, macOS and Linux** — one-file Windows executable (`LocalMind.exe`), PyInstaller build script for Linux/macOS (`build_unix.sh`), plus a GitHub Actions workflow that builds all platforms. Runs the same from source with Python on any of them.
- **Streaming everywhere** — NDJSON for Ollama routes, Server-Sent Events (`data: ...` / `data: [DONE]`) for OpenAI routes.
- **Hugging Face downloads** via `huggingface_hub` with resume support, SHA-256 verification and live progress (CLI progress bars or NDJSON progress events over HTTP).
- **CLI** — `localmind serve | pull | list | run | rm` built with Typer + Rich.
- **Web UI** — single self-contained HTML file (no build tools, no external CDN): model dropdown, real-time streaming chat with Markdown and syntax-styled code blocks, Model Manager (pull from Hugging Face / delete installed models), system RAM and loaded-model indicators, generation settings.
- **Automatic idle unload** — a configurable `keep_alive` timer frees RAM when the model is not in use.
- **Serialized inference** — concurrent requests wait in line instead of over-committing memory; canceling/disconnecting a stream stops generation at the next token.

---

## Requirements

- **Python 3.10 – 3.12** (3.12 recommended and tested) — **not needed with `LocalMind.exe`**, which bundles Python and every dependency
- ~2 GB free disk for Python packages plus space for your models
- Windows 10/11, macOS 12+ (Intel or Apple Silicon) or Linux (x86_64, aarch64) — **not needed with `LocalMind.exe`**, which bundles Python and every dependency on Windows
- ~2 GB free disk for Python packages plus space for your models
- No GPU required (CPU inference)

> **Important for older CPUs (e.g. Intel i5-7500):** newer `llama-cpp-python` builds (0.3.26+) may crash with `0xc000001d` (illegal instruction) on CPUs without AVX2-era extensions. LocalMind Engine pins **`llama-cpp-python==0.3.21`** and pulls it from the prebuilt CPU wheel index, which works on these machines. Do not remove the `--extra-index-url` line in `requirements.txt`.

---

## Standalone executables (no Python required)

The release folder contains **`LocalMind.exe`** for Windows — the complete software (server, API and Web UI) in one file:

1. Double-click **`LocalMind.exe`**.
2. A console window titled *LocalMind Engine* shows the startup log; the Web UI opens automatically at `http://127.0.0.1:11434/` (usually within 10–20 seconds on first launch, while the bundle unpacks into `%TEMP%`).
3. Put your `.gguf` files in the **`models`** folder next to the exe (or use **Model Manager** in the UI to pull them from Hugging Face).
4. Close the console window (or press `Ctrl+C`) to stop the server.

`LocalMind.exe` accepts `--no-browser` (start the server only), `--port 8080`, `--host 0.0.0.0`, `--api-key <key>` and `--require-api-key`. It reads `config.json` / `.env` from its own folder, so the `models` directory is always `LocalMind.exe`'s folder unless you override `MODELS_DIR`.

> Windows SmartScreen may show "Windows protected your PC" for an unsigned exe — click **More info → Run anyway**, or sign the exe with a trusted certificate (see [Code signing](#code-signing--removing-smartscreen--gatekeeper-warnings)).

**macOS and Linux** — the same one-file executable is built from the same source with `./build_unix.sh` (output: `LocalMind` next to the script). PyInstaller cannot cross-compile, so each executable must be built on its own OS:
- **Linux**: run `./build_unix.sh` on your Linux machine → `./LocalMind` (x86_64 or aarch64, matching the build machine).
- **macOS**: run `./build_unix.sh` on your Mac → `./LocalMind` (Intel or Apple Silicon, matching the build machine). If macOS blocks the downloaded file, right-click → **Open**, or run `xattr -dr com.apple.quarantine LocalMind`.
- **All platforms automatically**: push the `localmind-engine` folder to GitHub and run the included **GitHub Actions** workflow `.github/workflows/build-release.yml` (Actions → *Build LocalMind Engine binaries* → *Run workflow*, or push a tag like `v1.0.0`). On a manual run you can build every platform or just one of them (*platform* / *macOS arm64 runner label* inputs). It builds `LocalMind-windows-x64.exe`, `LocalMind-linux-x64` (built on Ubuntu 22.04, needs glibc 2.35+ / Ubuntu 22.04+, Debian 12+, Fedora 36+), `LocalMind-macos-x64` and `LocalMind-macos-arm64` and attaches them to the run — or to a GitHub Release for tags.

**Ready-made downloads** — the project's **Releases** page publishes the binaries built by CI: `LocalMind-windows-x64.exe`, `LocalMind-linux-x64`, `LocalMind-macos-x64` and `LocalMind-macos-arm64`. On Linux/macOS make the downloaded file executable first (`chmod +x LocalMind-linux-x64` or `chmod +x LocalMind-macos-x64`), and on macOS unblock the unsigned binary with right-click → **Open** (or `xattr -dr com.apple.quarantine LocalMind-macos-x64`). Models are not bundled in these downloads: put `.gguf` files into a `models` folder next to the binary, or pull them from Hugging Face with **Model Manager**.

No prebuilt macOS/Linux binaries are shipped in this Windows package because they have to be compiled on macOS/Linux. Until you build one, run from source on those systems with `./start.sh` (or `localmind serve`) — it uses the same code, API, Web UI and API keys.

### Models bundled with this package

The `models` folder next to `LocalMind.exe` ships with five ready-to-use GGUF models (no download needed), all verified on CPU:

| File in `models/` | Size | Best for |
|---|---|---|
| `qwen2.5-0.5b-instruct-q4_k_m.gguf` | 491 MB | Fastest chat, quick tests, low-RAM machines (~10–20 tok/s on an i5-7500) |
| `qwen2.5-coder-1.5b-instruct-q4_k_m.gguf` | 1.1 GB | Coding help, code explanation and generation |
| `qwen2.5-1.5b-instruct-q4_k_m.gguf` | 1.1 GB | General chat, reasoning, multilingual (incl. Bengali) |
| `Llama-3.2-1B-Instruct-Q4_K_M.gguf` | 0.8 GB | Lightweight general chat, summarising, rewriting |
| `gemma-3-270m-it-q8_0.gguf` | 292 MB | Tiny/fastest fallback model, short answers |

Every model is loaded lazily and only one stays in RAM at a time — pick one in the sidebar dropdown. You can delete any of them with `localmind rm <name>` or **Model Manager → Delete**, and pull others from Hugging Face at any time.

---

## Installation

### Windows

1. Install **Python 3.12** from [python.org](https://www.python.org/downloads/windows/) (tick *"Add python.exe to PATH"*). During setup you can safely disable the optional *tcl/tk* and *test suite* features.
2. Open **Command Prompt** or **PowerShell** in the `localmind-engine` folder:

```bat
cd C:\path\to\localmind-engine
py -3.12 -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

3. Optional — install the `localmind` command (so you can type `localmind serve` from anywhere in the activated venv):

```bat
pip install -e . --no-deps
```

4. Optional — keep the config and models next to the project:

```bat
copy .env.example .env
```

### Linux

1. Install Python 3.10–3.12 and the venv module. On Debian/Ubuntu:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip
# python3.12 on newer distros; if your distro ships an older python3, install python3.12 explicitly.
```

2. Create a virtual environment and install dependencies:

```bash
cd /path/to/localmind-engine
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

`requirements.txt` pulls prebuilt wheels (`llama-cpp-python==0.3.21` from the CPU wheel index), so no compiler is normally needed. If pip ever falls back to building from source, install `build-essential cmake` (Debian/Ubuntu) or `gcc gcc-c++ cmake` (Fedora) first.

3. Optional — install the `localmind` command and create a `.env`:

```bash
pip install -e . --no-deps
cp .env.example .env
```

> Debian/Ubuntu with PEP 668 ("externally-managed-environment"): always use the virtual environment above; do not `pip install` into the system Python.

### macOS

1. Install Python 3.12 (Apple Silicon or Intel). With [Homebrew](https://brew.sh/): `brew install python@3.12`. Or download the installer from [python.org](https://www.python.org/downloads/macos/).
2. Create a virtual environment and install dependencies:

```bash
cd /path/to/localmind-engine
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

3. Optional — install the `localmind` command and create a `.env`:

```bash
pip install -e . --no-deps
cp .env.example .env
```

`./start.sh` works on macOS too (it creates/uses `.venv` if present). Prebuilt `llama-cpp-python==0.3.21` wheels from the CPU wheel index cover macOS arm64; on Intel Macs pip may compile from source — install Xcode command-line tools (`xcode-select --install`) and `brew install cmake` first if that happens.

---

## Quick start

**Windows, no Python installed** — double-click **`LocalMind.exe`**. It starts the server and opens the Web UI by itself; the `models` folder sits next to the exe.

**Windows with Python** — double-click **`LocalMind.bat`** (easiest): it starts the server in a minimised *LocalMind Server* window, waits until it is healthy and opens `http://127.0.0.1:11434/` in your default browser. If the server is already running it just opens the browser. Prefer seeing the log? Double-click `start.bat` instead — it runs the server in the console window (it finds a suitable Python and installs dependencies on first run). Close the console / *LocalMind Server* window to stop the server.

**Linux / macOS** — run `./start.sh` (it installs dependencies on first run and starts the same server). With a built standalone binary, run `./LocalMind` instead.

**Or manually:**

```bash
localmind serve                 # or: python cli.py serve
```

Then open **http://127.0.0.1:11434/** in your browser. The Web UI is served by the same FastAPI process — no separate frontend server.

First steps in the Web UI:

1. Click **Model Manager** (top right) → enter a Hugging Face repo such as `Qwen/Qwen2.5-0.5B-Instruct-GGUF` and a filename such as `qwen2.5-0.5b-instruct-q4_k_m.gguf` (or just the repo and leave the filename empty to auto-pick the best quant) → **Pull**. (The Windows package already ships with five models, so this step is optional.)
2. Close the modal, pick the model in the sidebar dropdown, and type a message.
3. Optional — click **API Keys** (top right) to create an API key or require authentication (see [API keys](#api-keys-openai--ollama-compatible)).

Or from the CLI:

```bash
localmind pull Qwen/Qwen2.5-0.5B-Instruct-GGUF qwen2.5-0.5b-instruct-q4_k_m.gguf
localmind run qwen2.5-0.5b-instruct-q4_k_m
```

---

## Configuration

Settings are resolved in this order (highest priority first):

1. **Environment variables** (`LOCALMIND_*` or the short aliases below)
2. **`config.json`** in the project folder (or the path in `LOCALMIND_CONFIG`)
3. **Built-in defaults**

A `.env` file in the project folder (or current working directory) is loaded automatically; real environment variables and `config.json` still win over `.env` values, and environment variables win over everything. Copy `.env.example` to `.env` or `config.example.json` to `config.json` to get started.

| Setting | Env var (alias) | `config.json` key | Default | Description |
|---|---|---|---|---|
| Host | `LOCALMIND_HOST` (`HOST`) | `host` | `127.0.0.1` | Bind address. Use `0.0.0.0` to allow LAN access. |
| Port | `LOCALMIND_PORT` (`PORT`) | `port` | `11434` | HTTP port (same default as Ollama). |
| Models folder | `LOCALMIND_MODELS_DIR` (`MODELS_DIR`) | `models_dir` (aliases: `models_path`, `models`) | `<project>/models` | Where `.gguf` files live. May be on another drive, e.g. `D:\AI_Models` or `/mnt/external/models`. |
| Threads | `LOCALMIND_THREADS` (`THREADS`) | `threads` (alias `num_threads`) | `0` (auto = physical cores) | CPU threads used for inference. |
| Context size | `LOCALMIND_CTX_SIZE` (`CTX_SIZE`, `N_CTX`) | `ctx_size` (aliases: `n_ctx`, `ctx`, `context_size`) | `4096` | Context window in tokens (256–131072). |
| Batch size | `LOCALMIND_N_BATCH` (`N_BATCH`) | `n_batch` | `512` | Prompt processing batch size. |
| GPU layers | `LOCALMIND_N_GPU_LAYERS` (`N_GPU_LAYERS`) | `n_gpu_layers` (alias `gpu_layers`) | `0` | Layers offloaded to GPU (0 = pure CPU). |
| Memory-map | `LOCALMIND_USE_MMAP` (`USE_MMAP`) | `use_mmap` | `true` | Map the model file instead of copying it into RAM. |
| Lock memory | `LOCALMIND_USE_MLOCK` (`USE_MLOCK`) | `use_mlock` | `false` | Pin model pages in RAM (usually keep off on 16 GB machines). |
| Idle unload | `LOCALMIND_KEEP_ALIVE` (`KEEP_ALIVE`) | `keep_alive` | `300` | Seconds an idle model stays loaded (0 = unload right after each request). |
| Chat template | `LOCALMIND_CHAT_FORMAT` (`CHAT_FORMAT`) | `chat_format` | auto | Force a `llama-cpp-python` chat format when a model has no embedded template. |
| Log level | `LOCALMIND_LOG_LEVEL` (`LOG_LEVEL`) | `log_level` | `info` | `debug`, `info`, `warning`, `error`. |
| CORS | `LOCALMIND_CORS_ORIGINS` (`CORS_ORIGINS`) | `cors_origins` | `*` | Comma-separated allowed origins. |
| Verbose engine | `LOCALMIND_VERBOSE` (`VERBOSE`) | `verbose` | `false` | Print llama.cpp load/generation logs. |
| API key (static) | `LOCALMIND_API_KEY` (`API_KEY`) | `api_key` | — | Fixed API key (min. 8 chars). Setting it turns authentication on for every API call. |
| Require API key | `LOCALMIND_REQUIRE_API_KEY` (`REQUIRE_API_KEY`) | `require_api_key` (alias `require_auth`) | `false` | Always require an API key (keys created in the Web UI / CLI are accepted). Locked ON when `api_key` is set. |
| HF token | `HF_TOKEN` | — | — | Needed only for gated Hugging Face repositories. |

`config.json` example:

```json
{
  "host": "127.0.0.1",
  "port": 11434,
  "models_dir": "D:\\AI_Models",
  "threads": 4,
  "ctx_size": 4096,
  "use_mmap": true,
  "keep_alive": 300
}
```

Command-line flags on `localmind serve` (`--host`, `--port`, `--models-dir`, `--threads`, `--ctx-size`, `--keep-alive`, `--verbose`, `--api-key`, `--require-api-key`) override all of the above for that run.

---

## API keys (OpenAI / Ollama compatible)

LocalMind Engine has built-in API-key authentication that works with **every OpenAI client** (`Authorization: Bearer <key>`) and **Ollama-style clients** (`Authorization: Bearer <key>` or `x-api-key: <key>`). It is **off by default** so the server stays open on `127.0.0.1` out of the box.

### Enable and create keys

**Web UI (easiest):** click **API Keys** in the top bar.
- Toggle **Require API key** on/off.
- **Create a new key** — give it a name (e.g. `open-webui`, `my-laptop`) and the full key (starts with `lm-`) is shown **once**; copy it right away. Only a SHA-256 hash is stored on disk in `MODELS_DIR/.localmind/keys.json`.
- **This browser** — paste a key to save it in this browser only (`localStorage`); the Web UI then sends it automatically with every request. **Clear** removes it.
- **Existing keys** — list of keys with name, masked prefix, created / last-used time and a **Revoke** button.
- **Connect an app** — copy-ready OpenAI Python SDK / `curl` snippet with the right base URL and key.

**CLI:**

```bash
localmind key create "open-webui"     # creates a key AND switches "require API key" ON
localmind key create "test" --no-enable   # create a key without turning enforcement on yet
localmind key list                    # table with ID, name, prefix, created, last used
localmind key delete <key-id>         # revoke a key
localmind key enable                  # require a key for all API calls
localmind key disable                 # open access again
```

**Static key (env / config):**

```bash
localmind serve --api-key "my-secret-key-123"     # or --require-api-key
# .env / environment:
LOCALMIND_API_KEY=my-secret-key-123
LOCALMIND_REQUIRE_API_KEY=true
```

When a static `api_key` is configured, authentication is locked ON — the Web UI toggle and `localmind key disable` cannot turn it off (stored keys are still accepted alongside the static key).

### How clients send the key

| Header | Example | Works with |
|---|---|---|
| `Authorization: Bearer <key>` | `Authorization: Bearer lm-xxxx` | OpenAI SDKs (Python, Node, Go…), curl, Open WebUI, Continue.dev, AnythingLLM |
| `x-api-key: <key>` | `x-api-key: lm-xxxx` | Anthropic/Ollama-style clients and proxies |
| `api-key` / `x-localmind-key` | `api-key: lm-xxxx` | Azure-style and custom clients |

```python
# OpenAI Python SDK — just point base_url at LocalMind and use your key
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:11434/v1", api_key="lm-your-key-here")
reply = client.chat.completions.create(
    model="qwen2.5-1.5b-instruct-q4_k_m",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(reply.choices[0].message.content)
```

```bash
# OpenAI-compatible endpoint
curl http://127.0.0.1:11434/v1/chat/completions \
  -H "Authorization: Bearer lm-your-key-here" -H "Content-Type: application/json" \
  -d '{"model":"qwen2.5-1.5b-instruct-q4_k_m","messages":[{"role":"user","content":"Hi"}]}'

# Ollama-compatible endpoint (ndjson stream by default; add "stream": false for one JSON)
curl http://127.0.0.1:11434/api/chat \
  -H "Authorization: Bearer lm-your-key-here" -H "Content-Type: application/json" \
  -d '{"model":"qwen2.5-1.5b-instruct-q4_k_m","messages":[{"role":"user","content":"Hi"}],"stream":false}'

# Ollama Python client
#   from ollama import Client
#   client = Client(host="http://127.0.0.1:11434",
#                   headers={"Authorization": "Bearer lm-your-key-here"})
```

### Behaviour details

- **When auth is active** (`require_api_key`, `api_key`, or the UI/CLI toggle), every route except `GET /`, `/favicon.ico`, `/health`, `/api/version`, `/api/auth/status` and `/static/*` requires a valid key. That includes the Web UI's own API calls — the browser must hold a key (the UI asks for one and pops up the API Keys dialog on the first `401`).
- **Missing/invalid key:** HTTP `401` with `WWW-Authenticate: Bearer`. OpenAI routes return `{"error": {"message": "Invalid or missing API key...", "type": "invalid_request_error", "code": "invalid_api_key"}}` (the format OpenAI SDKs expect); other routes return `{"error": "..."}`.
- **Key management endpoints** (`GET/POST /api/keys`, `DELETE /api/keys/{id}`, `POST /api/keys/require`) are allowed **from loopback (`127.0.0.1` / `::1`) without a key** so you can always recover: create a key or switch enforcement off even if the browser has no key. If you bind to `0.0.0.0`, remote machines still need a valid key for these endpoints.
- **Bootstrap on a LAN:** set `LOCALMIND_REQUIRE_API_KEY=true` and create a key once on the machine itself (`localmind key create "laptop"`), then use that key from other devices.
- Keys look like `lm-` + 43 random URL-safe characters (~256 bits). The plaintext is never stored server-side (SHA-256 only, compared in constant time); `last_used_at` is updated at most every 30 seconds. Up to 100 keys.
- Key state and auth status are logged at startup: `api key: required` or `api key: not required`.
- Check status programmatically: `GET /api/auth/status` → `{"enabled": bool, "require_api_key": bool, "enforced_by_config": bool, "env_key_set": bool, "key_count": n}`.

If you forget the key: on the same machine open `http://127.0.0.1:11434/` and click **API Keys** (no key needed from loopback), or run `localmind key create "new"` / `localmind key disable` in a terminal.

---

---

## CLI reference

```
localmind [--version] <command>
```

### `localmind serve`

Start the API server and Web UI.

```bash
localmind serve
localmind serve --port 8080 --models-dir "D:\AI_Models" --threads 4 --ctx-size 4096 --keep-alive 300
```

| Option | Description |
|---|---|
| `-H, --host` | Bind address (default `127.0.0.1`). |
| `-p, --port` | Port (default `11434`). |
| `-m, --models-dir` | Directory containing `.gguf` files. |
| `-t, --threads` | CPU threads (0 = auto). |
| `-c, --ctx-size` | Context window in tokens. |
| `-k, --keep-alive` | Idle seconds before unloading (0 = unload after each request). |
| `-v, --verbose` | Show llama.cpp logs. |
| `--api-key` | Static API key (min. 8 chars). Enables authentication for all API calls. |
| `--require-api-key` | Require an API key (stored keys from the Web UI / CLI are accepted). |

### `localmind pull REPO_ID [FILENAME]`

Download a `.gguf` from Hugging Face with a live progress bar, speed, ETA and resume support.

```bash
localmind pull Qwen/Qwen2.5-0.5B-Instruct-GGUF qwen2.5-0.5b-instruct-q4_k_m.gguf
localmind pull TheBloke/Llama-2-7B-Chat-GGUF            # filename omitted -> auto-picks a quant (prefers Q4_K_M)
localmind pull Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m   # quant hint
```

Downloads go to a temporary `.part` file inside `MODELS_DIR/.parts/` and are moved into place only after the SHA-256 digest is verified. Interrupted downloads resume when you run the same command again.

### `localmind list`

Show installed models with size, parameters, quantization and modification date.

### `localmind run MODEL_NAME`

Interactive terminal chat with real-time streaming.

```bash
localmind run qwen2.5-0.5b-instruct-q4_k_m
localmind run qwen2.5-0.5b-instruct-q4_k_m --system "You are a concise assistant." --temperature 0.7 --ctx 4096 --max-tokens 1024
```

In-chat commands: `/help`, `/clear`, `/system <text>`, `/exit` (or `/quit`). Press `Ctrl+C` during generation to stop the reply while keeping the partial text; press `Ctrl+C` at the prompt to exit.

### `localmind rm MODEL_NAME`

Delete a model file from `MODELS_DIR` (asks for confirmation; `--yes`/`-y` skips it).

### `localmind key ...`

Manage API keys stored in `MODELS_DIR/.localmind/keys.json` (works whether or not the server is running; a running server picks up changes immediately).

| Command | Description |
|---|---|
| `localmind key create [NAME] [--no-enable]` | Create a new key (`lm-...`), print it once with copy-ready OpenAI/curl examples, and switch *require API key* ON (unless `--no-enable`). |
| `localmind key list` | List keys (ID, name, prefix, created, last used) and show whether a key is required. |
| `localmind key delete KEY_ID` | Revoke a key by its ID. |
| `localmind key enable` | Require a valid API key for all API calls. |
| `localmind key disable` | Turn the requirement off (fails if a static key is forced via `--api-key` / `LOCALMIND_API_KEY`). |

```bash
localmind key create "open-webui"
localmind key list
localmind key delete 3f2a9c1b7d4e
localmind key disable
```

---

## Web UI

Open `http://127.0.0.1:11434/` while the server is running.

- **Top bar** — live system RAM usage (used / total, bar, percentage), currently loaded model, **Unload** button, **New chat**, **API Keys**, **Model Manager**.
- **Sidebar** — model dropdown (refresh button re-scans `MODELS_DIR`), generation settings (temperature, max tokens, keep-alive: `5m`, `30m`, `1h`, `Forever` or `Unload now`, system prompt), server info (threads, context, process RSS, model count, models folder, engine version, uptime), API base URL.
- **Chat** — token-by-token streaming; Markdown rendering (headings, lists, quotes, tables-style text, bold/italic, links) and fenced code blocks with a **Copy** button; **Stop** button cancels generation; generation stats (tokens, tokens/sec) shown under the reply.
- **Model Manager modal** — pull a model by Hugging Face repo ID + filename (leave filename empty to auto-pick) with progress bar, transferred bytes, speed and cancel; list installed models with size, parameters and quantization; delete with two-click confirmation.
- **API Keys modal** — toggle *Require API key*, create a key (shown once, with **Copy** and **Use in this browser**), store a key in the current browser, revoke keys with two-click confirmation, and copy an OpenAI Python / curl snippet for connecting apps.
- **Auth-aware** — if a key is required and the browser has none, the UI shows "API key required", opens the API Keys dialog automatically and recovers as soon as you save a valid key (or disable the requirement).
- **Responsive** — adapts to phone-width screens (sidebar collapses into a stacked panel, controls wrap).

The UI is one self-contained file: `static/index.html`. It stores your selected model, settings, chat history and (if you save one) your API key in browser `localStorage` (nothing leaves your machine). The selected model is loaded lazily when you send the first message; switching the dropdown marks that the current model will be swapped on the next send.

> **Important:** always open the UI at `http://127.0.0.1:11434/` while the server is running — do not double-click `static/index.html` (that opens a `file://` page which cannot call the API; the page detects this and shows instructions instead). If the server is restarted or briefly unreachable, an open tab shows "Server unreachable" and reconnects on its own: it checks every 1.5 s and, as soon as the server is back, shows "Reconnected", reloads the model list and resumes working. Messages you try to send while the server is down are kept in the input box instead of being lost.

---

## API reference

Base URL: `http://127.0.0.1:11434`

Interactive OpenAPI docs: **`/docs`**. All request/response bodies are JSON. Streaming routes use `stream: true` in the request body.

Errors:

- `/v1/*` routes return OpenAI-style errors: `{"error": {"message": "...", "type": "...", "param": null, "code": "..."}}` with HTTP 400 (`invalid_request_error`), 401 (`invalid_api_key`), 404 (`model_not_found`) or 500.
- All other routes return `{"error": "<message>"}` with an appropriate 4xx/5xx status.

### Authentication (optional API keys)

Out of the box every endpoint is open. When **Require API key** is on — or a static `api_key` / `--api-key` is configured — send your key with each request (see [API keys](#api-keys-openai--ollama-compatible)):

```bash
curl http://127.0.0.1:11434/api/tags -H "Authorization: Bearer lm-your-key-here"
curl http://127.0.0.1:11434/api/tags -H "x-api-key: lm-your-key-here"
```

Accepted headers: `Authorization: Bearer <key>` (also `token`/raw value), `x-api-key`, `api-key`, `x-localmind-key`. Without a valid key the server answers `401 Unauthorized` with `WWW-Authenticate: Bearer` (`{"error": {"..., "code": "invalid_api_key"}}` on `/v1/*`, `{"error": "..."}` elsewhere). Always public: `/`, `/favicon.ico`, `/health`, `/api/version`, `/api/auth/status`, `/static/*`. The `/api/keys*` management endpoints are reachable without a key from loopback (`127.0.0.1`/`::1`) only.

### Ollama-compatible endpoints

#### `GET /api/tags` — list installed models

```bash
curl http://127.0.0.1:11434/api/tags
```

```json
{
  "models": [
    {
      "name": "qwen2.5-0.5b-instruct-q4_k_m",
      "model": "qwen2.5-0.5b-instruct-q4_k_m",
      "modified_at": "2026-12-14T10:00:00.000000Z",
      "size": 491400032,
      "digest": "sha256:...",
      "details": {
        "parent_model": "",
        "format": "gguf",
        "family": "qwen2",
        "families": ["qwen2"],
        "parameter_size": "0.5B",
        "quantization_level": "Q4_K_M"
      }
    }
  ]
}
```

#### `POST /api/chat` — chat completion

```bash
# non-streaming
curl http://127.0.0.1:11434/api/chat -H "Content-Type: application/json" -d '{
  "model": "qwen2.5-0.5b-instruct-q4_k_m",
  "messages": [{"role": "user", "content": "Explain mmap in one sentence."}],
  "stream": false,
  "options": {"temperature": 0.7, "num_predict": 256}
}'

# streaming (NDJSON, one JSON object per line)
curl -N http://127.0.0.1:11434/api/chat -H "Content-Type: application/json" -d '{
  "model": "qwen2.5-0.5b-instruct-q4_k_m",
  "messages": [{"role": "user", "content": "Write a haiku about memory."}],
  "stream": true
}'
```

Streaming lines look like:

```json
{"model": "qwen2.5-0.5b-instruct-q4_k_m", "created_at": "2026-12-14T10:00:01.000000Z", "message": {"role": "assistant", "content": "Me"}, "done": false}
...
{"model": "qwen2.5-0.5b-instruct-q4_k_m", "created_at": "2026-12-14T10:00:02.000000Z", "message": {"role": "assistant", "content": ""}, "done": true, "done_reason": "stop", "total_duration": 1234567890, "load_duration": 98765432, "prompt_eval_count": 24, "prompt_eval_duration": 123456789, "eval_count": 42, "eval_duration": 1000000000}
```

Non-streaming returns a single object with the assistant message in `message.content` and the statistics fields. Durations are nanoseconds (Ollama convention).

Supported request fields:

- `model` (required) — model name as listed by `/api/tags` (with or without `.gguf`).
- `messages` — list of `{role, content}` (`system`, `user`, `assistant`, optional tool messages). Image content parts are rejected with HTTP 400 (text-only engine).
- `stream` — default `true`.
- `options` — `temperature`, `top_p`, `top_k`, `min_p`, `typical_p`, `tfs_z`, `repeat_penalty`, `presence_penalty`, `frequency_penalty`, `seed`, `num_predict` (> 0 limits output tokens), `num_ctx` (context size override for this request), `stop` (string or list), `mirostat`, `mirostat_tau`, `mirostat_eta`.
- `format` — `"json"` for JSON-constrained output, or a JSON-schema-like grammar object.
- `keep_alive` — seconds or a duration string (`"5m"`, `"1h"`), `0` to unload right after this request, negative to keep loaded until replaced/unloaded.
- `tools` — OpenAI-style tool definitions (returned as `message.tool_calls` in the final line when the model emits them).

#### `POST /api/generate` — text completion

```bash
curl http://127.0.0.1:11434/api/generate -H "Content-Type: application/json" -d '{
  "model": "qwen2.5-0.5b-instruct-q4_k_m",
  "prompt": "The capital of France is",
  "stream": false,
  "options": {"num_predict": 32, "temperature": 0.1}
}'
```

Fields: `model`, `prompt`, `stream` (default `true`), `system` (optional system prompt), `raw` (`true` = raw completion, `false` = apply the model's chat template), `options`, `format`, `keep_alive`. `images` is rejected with HTTP 400; `context` is accepted and ignored (the engine is stateless). Streaming lines carry `response` deltas and a final `done: true` line with statistics.

#### `POST /api/pull` — download a model from Hugging Face

```bash
# explicit repo + filename, streaming progress (NDJSON)
curl -N http://127.0.0.1:11434/api/pull -H "Content-Type: application/json" -d '{
  "repo_id": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
  "filename": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
  "stream": true
}'

# Ollama-style model reference (filename omitted -> auto-pick quant)
curl http://127.0.0.1:11434/api/pull -H "Content-Type: application/json" -d '{
  "model": "Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m",
  "stream": false
}'
```

Progress events:

```json
{"status": "pulling manifest"}
{"status": "pulling 3e4a...", "digest": "sha256:...", "total": 491400032, "completed": 1048576}
{"status": "verifying sha256 digest"}
{"status": "writing manifest"}
{"status": "success", "model": "qwen2.5-0.5b-instruct-q4_k_m", "filename": "qwen2.5-0.5b-instruct-q4_k_m.gguf", "path": "...", "size": 491400032, "sha256": "...", "digest": "sha256:...", "total": 491400032, "completed": 491400032}
```

Body aliases: `repo_id` or `model`/`name` (`owner/repo`, `owner/repo:quant`, or `owner/repo:filename`); `filename` optional. With `stream: false` the final event object is returned directly. Invalid references return 400; unknown repos/files return 404. Errors during streaming arrive as a final `{"error": "..."}` line. Existing files are replaced atomically only after verification; interrupted downloads resume from `.parts/`.

#### `DELETE /api/delete` — remove a model

```bash
curl -X DELETE http://127.0.0.1:11434/api/delete -H "Content-Type: application/json" -d '{"model": "qwen2.5-0.5b-instruct-q4_k_m"}'
```

Returns `{"status": "success", "model": "..."}`. If the model is currently loaded it is unloaded first. 404 if the file does not exist, 400 if no model was given, 409 if the model is busy serving a request.

### OpenAI-compatible endpoints

Use `http://127.0.0.1:11434/v1` as the base URL. Any non-empty API key is accepted.

#### `GET /v1/models`

```bash
curl http://127.0.0.1:11434/v1/models
```

```json
{"object": "list", "data": [{"id": "qwen2.5-0.5b-instruct-q4_k_m", "object": "model", "created": 1797283331, "owned_by": "localmind", "size": 491400032}]}
```

`GET /v1/models/{id}` returns one model or 404 (`code: "model_not_found"`).

#### `POST /v1/chat/completions`

```bash
# non-streaming
curl http://127.0.0.1:11434/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "qwen2.5-0.5b-instruct-q4_k_m",
  "messages": [{"role": "system", "content": "You are helpful."}, {"role": "user", "content": "Hi!"}],
  "temperature": 0.7,
  "max_tokens": 256,
  "stream": false
}'

# streaming (Server-Sent Events)
curl -N http://127.0.0.1:11434/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "qwen2.5-0.5b-instruct-q4_k_m",
  "messages": [{"role": "user", "content": "Count to five."}],
  "stream": true
}'
```

Streaming emits `chat.completion.chunk` objects (`choices[0].delta.content`), a final chunk with `finish_reason`, a usage-only chunk (`choices: []`, `usage: {prompt_tokens, completion_tokens, total_tokens}`), then `data: [DONE]`. Usage is always included regardless of `stream_options`.

Supported fields: `model`, `messages` (string content only; image parts are rejected), `stream`, `temperature`, `top_p`, `top_k`, `min_p`, `typical_p`, `tfs_z`, `max_tokens` / `max_completion_tokens`, `stop`, `presence_penalty`, `frequency_penalty`, `repeat_penalty`, `seed`, `response_format` (`{"type": "json_object"}` or a `json_schema`), `tools`, `tool_choice`, `keep_alive`, `num_ctx`, `mirostat`. Top-level `model` in responses is the model name you requested.

#### `POST /v1/completions`

```bash
curl http://127.0.0.1:11434/v1/completions -H "Content-Type: application/json" -d '{
  "model": "qwen2.5-0.5b-instruct-q4_k_m",
  "prompt": "Once upon a time",
  "max_tokens": 64,
  "temperature": 0.7
}'
```

Supports `stream: true` as well (`text_completion` chunks followed by `data: [DONE]`).

### Engine management endpoints (extensions)

| Endpoint | Description |
|---|---|
| `GET /` | Web UI. |
| `GET /health` | `{"status": "ok", "service": "localmind", "version": "1.0.0"}`. |
| `GET /api/status` | Loaded model, context size, busy flag, keep-alive, idle seconds, load duration, process RSS, system RAM (`total`, `used`, `available`, `percent`, `process_rss`), uptime, config summary, model count, engine version. Used by the Web UI for its RAM indicator. |
| `GET /api/ps` | Currently loaded model (or empty when nothing is loaded). |
| `POST /api/unload` | Unload the current model now (`{"status": "success", "unloaded": true|false, "model": "..."}`). |
| `GET /api/version` | `{"version": "0.5.7", "localmind_version": "1.0.0"}` — Ollama-compatible version probe: `version` is the Ollama API level we emulate (so Ollama clients/UI keep working), `localmind_version` is the LocalMind Engine version (same as `/health` and `/api/status`). |
| `GET /api/auth/status` | Public auth probe: `{"enabled", "require_api_key", "enforced_by_config", "env_key_set", "key_count"}`. |
| `GET /api/keys` | List stored keys (ID, name, masked prefix, created/last-used) + auth flags. Loopback without key allowed. |
| `POST /api/keys` | Create a key: body `{"name": "open-webui"}` → `201` with `{"key": "lm-...", ...}` (plaintext returned only this once). |
| `DELETE /api/keys/{key_id}` | Revoke a key (`404` if unknown). |
| `POST /api/keys/require` | Body `{"enabled": true|false}` → turn "require API key" on/off (`400` if locked by a static key from config/CLI/env). |
| `GET /docs` | Interactive OpenAPI documentation. |

---

## Connecting third-party apps

All of these talk to `http://127.0.0.1:11434/v1`. If **Require API key** is switched off (the default), any placeholder API key works; if it is on, paste a real LocalMind key (`lm-...`, create one in **API Keys** or with `localmind key create "open-webui"`) into the app's API-key field.

### Open WebUI

Run Open WebUI (e.g. `docker run -d -p 3000:8080 -e OPENAI_API_BASE_URL=http://host.docker.internal:11434/v1 -e OPENAI_API_KEY=localmind --add-host=host.docker.internal:host-gateway ghcr.io/open-webui/open-webui:main`), or in its admin settings → **Connections** → OpenAI API:

- Base URL: `http://127.0.0.1:11434/v1` (use `http://host.docker.internal:11434/v1` from inside Docker Desktop)
- API key: your LocalMind key (`lm-...`) when auth is on, otherwise anything (e.g. `localmind`)

Your models appear automatically in the model picker.

### Continue.dev

In `~/.continue/config.yaml` (or `config.json` in older versions):

```yaml
models:
  - name: LocalMind
    provider: openai
    model: qwen2.5-0.5b-instruct-q4_k_m   # exactly as shown by `localmind list`
    apiBase: http://127.0.0.1:11434/v1
    apiKey: lm-your-key-here   # or any placeholder if auth is off
    roles: [chat, edit, apply]
```

### AnythingLLM

Settings → **LLM Preference** → provider **Generic OpenAI**:

- Base URL: `http://127.0.0.1:11434/v1`
- API Key: `lm-your-key-here` (your LocalMind key when auth is on, otherwise `localmind`)
- Chat Model: the model name from `localmind list`
- Token context window: `4096` (or your configured `ctx_size`)

Then click **Save** and pick the workspace model.

---

## Memory management

LocalMind Engine is deliberately strict about RAM because 16 GB is quickly exhausted by a model plus your OS and browser:

- **Only one model is resident at a time.** Every generation holds an exclusive lease on the loaded model. A request for a *different* model waits for the current generation to finish, then:
  1. explicitly unloads and deletes the previous `Llama` instance,
  2. runs `gc.collect()` twice and trims the process working set (`EmptyWorkingSet` on Windows, `malloc_trim` on Linux),
  3. only then loads the new `.gguf`.
- **Serialized generation.** Concurrent requests to the same model queue up; they never create a second context. `/api/status` reports `busy: true` while a request is running.
- **Idle unload (keep-alive).** After a request finishes, the model stays loaded until `keep_alive` seconds of inactivity pass (default 300 s; reaper checks every 2 s and logs `idle for Ns (keep_alive)`), then it is unloaded and memory is returned.
- **Per-request keep-alive.** `keep_alive: 0` unloads immediately after that request; `keep_alive: -1` pins the model until it is replaced or unloaded; `keep_alive: "30m"` sets a 30-minute idle window. In the Web UI, the *Keep alive* setting maps to these values.
- **Cancellation.** Closing a stream (browser Stop button, client disconnect, or CLI Ctrl+C) cancels generation at the next token and releases the lease so the model can be swapped or unloaded promptly.
- **Memory-mapped loading.** `use_mmap: true` lets the OS page in weights on demand and drop clean pages under pressure instead of duplicating the file in the process heap.
- **Deleting a loaded model** unloads it first so Windows does not refuse to delete an open file.

A good rule of thumb for 16 GB RAM: models up to ~7B at Q4_K_M fit if you close other heavy apps; 0.5B–3B models at Q4/Q5/Q8 leave plenty of headroom for the OS and browser.

---

## CPU tuning notes (Intel i5 7th gen, 16 GB)

- `threads`: leave at `0` (auto = physical core count, 4 on an i5-7500). Using logical hyper-threads usually slows llama.cpp down.
- `ctx_size`: `4096` is the default. Larger contexts cost KV-cache RAM and prompt-processing time; smaller (2048) is fine for short chats.
- `n_batch`: `512` is a good default for CPU prompt processing.
- `use_mmap: true`, `use_mlock: false`.
- `n_gpu_layers: 0` (no GPU). If you later add a GPU, install a CUDA-enabled `llama-cpp-python` build and raise `n_gpu_layers`.
- Expect a few tokens per second on 1.5B–3B Q4 models and ~10–20 tok/s on 0.5B models on this class of CPU. Prefer Q4_K_M for the best speed/quality balance.

---

## Project structure

```
localmind-engine/
├── server.py              # FastAPI app: model manager, Ollama + OpenAI APIs, pull/delete, auth middleware, static UI
├── api_keys.py            # API key store (hashed keys in MODELS_DIR/.localmind/keys.json)
├── cli.py                 # Typer CLI: serve, pull, list, run, rm, key (create/list/delete/enable/disable)
├── config.py              # Settings loader (.env / config.json / env vars)
├── static/
│   └── index.html         # Single-file Web UI (HTML + CSS + JS, no build step)
├── requirements.txt       # Python dependencies (pinned llama-cpp-python 0.3.21 + wheel index)
├── pyproject.toml         # Packaging + `localmind` console script
├── .env.example           # Environment variable template
├── config.example.json    # config.json template
├── LocalMind.exe          # Standalone Windows app (server + API + Web UI in one file)
├── localmind_app.py       # Entry point used to build LocalMind.exe / LocalMind
├── build_exe.bat          # Rebuilds LocalMind.exe on Windows with PyInstaller
├── build_unix.sh          # Rebuilds LocalMind on Linux / macOS with PyInstaller
├── smoke_test.py          # End-to-end smoke test of a built binary (health, UI, API keys, OpenAI + Ollama chat) — run by CI
├── sign_windows.bat       # Signs LocalMind.exe with a trusted certificate (signtool, SHA-256 + timestamp)
├── sign_macos.sh          # Codesigns + notarizes LocalMind on macOS (Developer ID + notarytool)
├── .github/
│   └── workflows/
│       └── build-release.yml  # GitHub Actions: builds Windows/Linux/macOS(x64+arm64) + optional signing
├── localmind.ico          # Windows application icon
├── localmind.icns         # macOS application icon
├── LocalMind.bat          # Windows one-click launcher (starts server minimised + opens the Web UI)
├── start.bat              # Windows launcher (finds Python, installs deps, starts server in this console)
├── start.sh               # Linux/macOS launcher
├── localmind.cmd          # Windows CLI shim (`localmind.cmd pull ...`)
├── localmind              # POSIX CLI shim (`./localmind pull ...`)
├── models/                # Default MODELS_DIR (created on first run; ignored files are yours)
└── README.md
```

Runtime files created inside `MODELS_DIR`: `.parts/` (in-progress downloads), `.localmind/index.json` (cached SHA-256 digests so `/api/tags` does not re-hash files on every call) and `.localmind/keys.json` (hashed API keys + the *require API key* flag — never ship this file, it belongs to the running installation).

---

## Building executables from source

PyInstaller bundles Python and every dependency into one file, but **it cannot cross-compile**: a Linux binary must be built on Linux, a macOS binary on macOS, and Windows on Windows.

| Platform | Command | Output |
|---|---|---|
| Windows | `build_exe.bat` | `LocalMind.exe` next to the script |
| Linux | `./build_unix.sh` | `LocalMind` next to the script (ELF, same arch as the build machine) |
| macOS | `./build_unix.sh` | `LocalMind` next to the script (Mach-O, Intel or Apple Silicon — same arch as the build machine) |

`build_exe.bat` uses your installed Python 3.10–3.12 and installs PyInstaller if needed. `build_unix.sh` creates an isolated `.venv-build` virtual environment, installs `requirements.txt` + PyInstaller, adds `localmind.icns` as the icon on macOS, and copies the result into place. Both scripts pass the same PyInstaller flags (bundle `static/`, collect `llama_cpp`, uvicorn/anyio/huggingface_hub submodules and metadata, exclude huge unused packages such as torch/transformers/scipy/pandas) so the executable stays around 60 MB.

**Smoke test** — after building (and automatically in CI on every platform) run `python smoke_test.py LocalMind.exe` (or `python smoke_test.py ./LocalMind`). The script needs only the standard library: it downloads a tiny test model (SmolLM2-135M-Instruct Q4_K_M, ~100 MB), starts the binary on a free localhost port in a temporary folder, then checks `/health`, the Web UI at `/`, `/api/version`, `/v1/models`, `/api/tags`, creating an API key + enforcing it (401 without a key, 200 with `Authorization: Bearer`), and one OpenAI-style (`/v1/chat/completions`) plus one Ollama-style (`/api/chat`) chat request. Options: `--model-url <gguf url>` (use your own model), `--timeout <seconds>`, `--keep` (keep the temp folder).

**Build all four targets without owning those machines** — push this folder to a GitHub repository and use the included workflow `.github/workflows/build-release.yml`:

- **Actions → Build LocalMind Engine binaries → Run workflow** produces artifacts `LocalMind-windows-x64` (`LocalMind.exe`), `LocalMind-linux-x64` (built on Ubuntu 22.04 → needs glibc 2.35+, i.e. Ubuntu 22.04+, Debian 12+, Fedora 36+), `LocalMind-macos-x64` and `LocalMind-macos-arm64`.
- **Push a tag** (`git tag v1.0.0 && git push origin v1.0.0`) additionally creates a GitHub Release with `LocalMind-windows-x64.exe`, `LocalMind-linux-x64`, `LocalMind-macos-x64`, `LocalMind-macos-arm64` and a `SHA256SUMS` file (`sha256sum -c SHA256SUMS` to verify downloads). Every build is smoke-tested with `smoke_test.py` on its own OS before it is uploaded.
- On macOS/Linux after downloading an artifact: `chmod +x LocalMind` then `./LocalMind`. On macOS also run `xattr -dr com.apple.quarantine LocalMind` if Gatekeeper complains about a downloaded file.
- Optional signing runs automatically when the matching repository Secrets are set: `WINDOWS_PFX_BASE64`, `WINDOWS_PFX_PASSWORD`, `MACOS_CERT_P12_BASE64`, `MACOS_CERT_PASSWORD`, `MACOS_KEYCHAIN_PASSWORD`, `MACOS_SIGN_IDENTITY`, `MACOS_NOTARY_APPLE_ID`, `MACOS_NOTARY_TEAM_ID`, `MACOS_NOTARY_PASSWORD` (see the comments at the top of the workflow file).

---

## Code signing — removing SmartScreen / Gatekeeper warnings

### Why Windows SmartScreen shows a warning

When you download an unsigned exe, Windows attaches a *Mark of the Web* and SmartScreen shows **"Windows protected your PC"**. SmartScreen trusts an app only when (a) its file is signed with a certificate chaining to a public CA that Microsoft recognises, **and** (b) that certificate/app has built enough download reputation. So:

- **Self-signed certificates do NOT help** — SmartScreen and other PCs do not trust them. They are fine only for testing the signing mechanics on your own machine.
- **Free/unsigned builds** will keep showing the warning; users click **More info → Run anyway** (or right-click the file → *Properties* → tick *Unblock* before running).

### How to actually remove it (Windows)

1. **Get a trusted code-signing certificate** (choose one):
   - **Azure Trusted Signing** (Microsoft, ~US$10/month) — cheapest ongoing option; managed cloud signing with short-lived certificates. Requires identity/business validation in Azure (individuals can qualify with the right account/history; organisations usually need ~3 years of verifiable history). Works with `signtool` via the Trusted Signing dlib (`trusted-signing-cli`) or directly from the workflow.
   - **OV (Organisation Validation) certificate** (~US$150–250/year from DigiCert, Sectigo, GlobalSign, SSL.com, GoDaddy...) — general-purpose; SmartScreen reputation builds over downloads/time (a brand-new OV cert may still warn for days–weeks, then warnings disappear).
   - **EV (Extended Validation) certificate** (~US$250–400/year) — reviewed and trusted immediately by SmartScreen, no reputation warm-up period. Since 2023 all of these usually come with a hardware token/HSM or cloud signing service.
2. **Sign every build** (each new exe is a new file, so sign after each build). A `.pfx` export works with the included helper:

```bat
sign_windows.bat "C:\certs\localmind.pfx" "pfx-password"
```

   It finds `signtool.exe` in the Windows SDK, runs `signtool sign /fd SHA256 /td SHA256 /tr http://timestamp.digicert.com /f cert.pfx /p ... LocalMind.exe`, then verifies. Equivalently, with a certificate installed in your certificate store:

```bat
signtool sign /fd SHA256 /td SHA256 /tr http://timestamp.digicert.com /sha1 <certificate-thumbprint> LocalMind.exe
```

   The `/tr` timestamp (DigiCert, or `http://timestamp.globalsign.com/tsa/r6advanced1`, `http://ts.ssl.com`) keeps the signature valid after the certificate expires. For Azure Trusted Signing use its own sign command (e.g. `trusted-signing-cli -e https://<region>.codesigning.azure.net -a <account> -c <profile> -d LocalMind LocalMind.exe`).
3. **Verify**:

```bat
signtool verify /pa /v LocalMind.exe
powershell -Command "Get-AuthenticodeSignature .\LocalMind.exe | Format-List Status, SignerCertificate, TimeStamperCertificate"
```

   `Status : Valid` and your name in *SignerCertificate* mean it is signed correctly.
4. **Result**: with a trusted certificate (EV immediately; OV after reputation builds; Azure Trusted Signing once the certificate is trusted) SmartScreen no longer blocks the file, and the *Publisher* shown in the UAC prompt is your name instead of "Unknown publisher". Signing inside CI is already wired into `.github/workflows/build-release.yml` — add the certificate secrets and every release is signed automatically.

### macOS: Gatekeeper warning and notarization

Unsigned downloads show *"LocalMind cannot be opened because the developer cannot be verified"* (or *"is damaged"* after some transfers). Quick workarounds for users: right-click the file → **Open** → **Open**, or run `xattr -dr com.apple.quarantine LocalMind`, or allow it in *System Settings → Privacy & Security*.

To remove the warning for everyone:

1. Enrol in the **Apple Developer Program** (US$99/year) and create a **Developer ID Application** certificate.
2. Sign with hardened runtime and a timestamp: `codesign --force --options runtime --timestamp --sign "Developer ID Application: Your Name (TEAMID)" LocalMind` (the helper `./sign_macos.sh "<identity>"` does this and the next step).
3. **Notarize**: `xcrun notarytool store-credentials LocalMindNotary --apple-id you@example.com --team-id TEAMID --password <app-specific-password>` once, then `ditto -c -k --keepParent LocalMind LocalMind-notarize.zip && xcrun notarytool submit LocalMind-notarize.zip --keychain-profile LocalMindNotary --wait`. Notarized apps pass Gatekeeper cleanly on every Mac.
4. `spctl --assess --type execute --verbose=4 LocalMind` should report `accepted`.

### Linux

Linux has no SmartScreen/Gatekeeper equivalent. Just make sure the file is executable (`chmod +x LocalMind`) — the `.github` workflow artifacts preserve the executable bit, and `build_unix.sh` sets it.

---

## Troubleshooting

**Server crashes on startup or during model load with `0xc000001d` (Windows) / "Illegal instruction" (Linux).**
Your CPU lacks instructions used by newer llama.cpp builds. Confirm you installed the pinned wheel: `pip show llama-cpp-python` should report `0.3.21`. Reinstall with `pip install --force-reinstall --no-deps llama-cpp-python==0.3.21 --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu`.

**`pip install -r requirements.txt` tries to compile from source / fails building.**
Make sure the `--extra-index-url` and `--prefer-binary` lines at the top of `requirements.txt` are intact. On some platforms (e.g. macOS Intel, unusual Linux architectures) no prebuilt 0.3.21 wheel exists; install `cmake` and a C++ compiler, or use an arm64 macOS/Linux x86_64/aarch64 machine.

**Port 11434 is already in use.**
Another Ollama or LocalMind instance is running. Stop it, or start LocalMind on another port: `localmind serve --port 8080` (remember to update client base URLs).

**Windows: SmartScreen says "Windows protected your PC"; macOS says "cannot be opened because the developer cannot be verified".**
The binary is unsigned. Windows: click **More info → Run anyway**, or sign it with a trusted certificate ([Code signing](#code-signing--removing-smartscreen--gatekeeper-warnings)). macOS: right-click → **Open**, or `xattr -dr com.apple.quarantine LocalMind`, or build a signed/notarized binary with `./sign_macos.sh`. Linux: `chmod +x LocalMind`.

**`401 Unauthorized` / "a valid API key is required" / Web UI shows "API key required".**
An API key is required (switched on in **API Keys**, `localmind key enable`, `REQUIRE_API_KEY=true`, or a static `--api-key`/`LOCALMIND_API_KEY`). Send `Authorization: Bearer <key>` or `x-api-key: <key>`. In the browser open `http://127.0.0.1:11434/` → **API Keys** → paste a key under *This browser* (or create a new one). On the server machine you can always recover from the terminal: `localmind key create "new"`, `localmind key list` or `localmind key disable`. If the requirement is locked by a static key, start the server without `--api-key`/`LOCALMIND_API_KEY` and with `REQUIRE_API_KEY=false`.

**`localmind: command not found` / not recognized.**
Either activate the virtual environment and run `pip install -e . --no-deps`, or use `python cli.py <command>`, `start.bat` / `./start.sh`, or the shims `localmind.cmd` (Windows) / `./localmind` (Linux).

**Debian/Ubuntu: `error: externally-managed-environment`.**
Use a virtual environment (`python3 -m venv .venv && source .venv/bin/activate`) as shown in the install steps.

**Download fails with 401/403 for a model repo.**
The repository is gated. Accept its license on Hugging Face, create an access token, and set `HF_TOKEN=hf_...` in `.env` or the environment.

**Download stops mid-way.**
Run the same `localmind pull` command (or press Pull again in the Model Manager) — it resumes from the `.part` file in `MODELS_DIR/.parts/`.

**"model does not exist" even though the `.gguf` is in the folder.**
Check that the server's models folder (shown in the Web UI sidebar / `localmind list`) is the folder you copied the file into. Use `--models-dir` or `MODELS_DIR` to point at another drive. Click the refresh icon next to the model dropdown or reload `/api/tags`.

**Model loads but replies with raw text, empty output, or nonsense.**
The `.gguf` may lack an embedded chat template or use an unusual one. Try `CHAT_FORMAT` (e.g. `chatml`, `qwen`, `gemma`, `llama-3`) in `.env` / `config.json`, or use `"raw": true` with `/api/generate` for plain completion.

**Conversation gets cut off or the model forgets earlier turns.**
The context window (`ctx_size`, default 4096 tokens) is full. Lower `max_tokens`/`num_predict`, start a new chat, or raise `ctx_size` (costs RAM and speed). The Web UI and CLI trim older history to fit the context.

**Windows: "Access is denied" / "file is in use" when pulling over or deleting a model.**
The model is loaded. Unload it first (Web UI Unload button, `POST /api/unload`, or `DELETE /api/delete` which unloads automatically) and run the operation again.

**Generation is slow.**
CPU inference speed depends on model size and quantization. Use smaller models (0.5B–3B) and Q4_K_M quantizations, keep `threads` at the physical core count, avoid running other heavy apps, and keep the context reasonably small. First response after a swap is slower because the model is being loaded.

**The Web UI says "Server unreachable" / "Cannot reach the LocalMind server" / "Could not load the model list: Failed to fetch".**
The browser could not reach the LocalMind server. The server is not running yet, was stopped, or the page is not being served by it. On Windows double-click `LocalMind.bat` (it starts the server minimised and opens the UI); on Linux/macOS run `./start.sh` or `localmind serve`. Then open `http://127.0.0.1:11434/` — an already-open tab reconnects by itself within about 2 seconds and reloads the model list. Never open `static/index.html` directly from disk (`file://…`): that page cannot call the API, and LocalMind shows an instruction screen instead.

---

## Limitations

- CPU-focused (GPU offload only if you install a CUDA/Metal/Vulkan-enabled `llama-cpp-python` build and set `n_gpu_layers`).
- Text-only: image inputs are rejected (no vision models).
- One generation at a time per server (requests are queued to protect RAM).
- Pulls come from Hugging Face repositories containing `.gguf` files; the Ollama model registry is not used.
- No Modelfile / custom system-prompt registry — prompts are supplied per request, in the Web UI settings, or via CLI flags.
- Tool calling and JSON/grammar output depend on the model's own abilities; results vary by model.
- API keys are a single-server auth mechanism (no users/roles/quotas); keys are stored hashed in `MODELS_DIR/.localmind/keys.json`. Use HTTPS (a reverse proxy) if you expose the server beyond your LAN, because HTTP headers are sent in clear text.
- Prebuilt standalone binaries inside this offline Windows package are Windows-only; the Linux/macOS binaries are published on the GitHub **Releases** page (built by the Actions workflow) or can be built on those systems with `./build_unix.sh` (`LocalMind.exe` cannot run there; use `./start.sh` with Python meanwhile).

---

## Credits

Built on the excellent work of [`llama-cpp-python`](https://github.com/abetlen/llama-cpp-python) (llama.cpp bindings), [FastAPI](https://fastapi.tiangolo.com/), [huggingface_hub](https://huggingface.co/docs/huggingface_hub), [Typer](https://typer.tiangolo.com/) and [Rich](https://rich.readthedocs.io/).
