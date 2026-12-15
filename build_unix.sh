#!/usr/bin/env bash
# LocalMind Engine - build a single-file executable on Linux or macOS.
#
#   ./build_unix.sh
#
# Output: ./LocalMind (next to this script). The build must run on the same
# operating system you want to run it on - PyInstaller cannot cross-compile.
#   Linux  -> LocalMind (ELF, x86_64 / aarch64 depending on the build machine)
#   macOS  -> LocalMind (Mach-O, Intel or Apple Silicon depending on the build machine)
#
# Requires Python 3.10-3.12. A virtual environment is created/reused automatically
# in .venv-build so nothing is installed into the system Python.
set -euo pipefail
cd "$(dirname "$0")"

OS="$(uname -s)"
case "$OS" in
  Linux)  PLATFORM="linux" ;;
  Darwin) PLATFORM="macos" ;;
  *)
    echo "[LocalMind] Unsupported OS: $OS (expected Linux or macOS)." >&2
    echo "[LocalMind] On Windows run build_exe.bat instead." >&2
    exit 1
    ;;
esac

find_python() {
  for candidate in "$@"; do
    if command -v "$candidate" >/dev/null 2>&1 && \
       "$candidate" -c 'import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 12) else 1)' >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

BUILD_VENV="$PWD/.venv-build"
if [ -x "$BUILD_VENV/bin/python" ]; then
  PY="$BUILD_VENV/bin/python"
else
  BASE_PY="$(find_python python3.12 python3.11 python3.10 python3 python || true)"
  if [ -z "$BASE_PY" ]; then
    echo "[LocalMind] Python 3.10-3.12 was not found." >&2
    echo "            Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip" >&2
    echo "            macOS (Homebrew): brew install python@3.12" >&2
    exit 1
  fi
  echo "[LocalMind] Creating build virtual environment in .venv-build ..."
  if ! "$BASE_PY" -m venv "$BUILD_VENV"; then
    echo "[LocalMind] Could not create the virtual environment." >&2
    echo "            Debian/Ubuntu: sudo apt install python3-venv" >&2
    exit 1
  fi
  PY="$BUILD_VENV/bin/python"
fi

echo "[LocalMind] Using $("$PY" --version 2>&1) ($PY)"

echo "[LocalMind] Installing dependencies (first run only, this can take a few minutes)..."
"$PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
"$PY" -m pip install -r requirements.txt pyinstaller
if ! "$PY" -c "import PyInstaller" >/dev/null 2>&1; then
  echo "[LocalMind] PyInstaller is not available - the build cannot continue." >&2
  exit 1
fi

# Optional packages: include them only when they are importable, so a fresh
# environment never produces "hidden import not found" errors.
BUILD_ARGS=(
  --noconfirm --clean --onefile --console --name LocalMind
  --add-data "$PWD/static:static"
  --collect-all llama_cpp
  --collect-submodules uvicorn
  --collect-submodules anyio
  --collect-submodules huggingface_hub
)
if [ "$PLATFORM" = "macos" ] && [ -f "$PWD/localmind.icns" ]; then
  BUILD_ARGS+=(--icon "$PWD/localmind.icns")
fi
if "$PY" -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('hf_xet') else 1)" >/dev/null 2>&1; then
  BUILD_ARGS+=(--collect-all hf_xet)
fi
for mod in httptools websockets watchfiles; do
  if "$PY" -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('$mod') else 1)" >/dev/null 2>&1; then
    BUILD_ARGS+=(--hidden-import "$mod")
  fi
done
for meta in fastapi uvicorn huggingface_hub pydantic starlette; do
  BUILD_ARGS+=(--copy-metadata "$meta")
done
BUILD_ARGS+=(
  --exclude-module torch --exclude-module torchvision --exclude-module torchaudio
  --exclude-module transformers --exclude-module cv2 --exclude-module scipy
  --exclude-module pandas --exclude-module pyarrow --exclude-module sklearn
  --exclude-module onnxruntime --exclude-module av --exclude-module grpc
  --exclude-module boto3 --exclude-module botocore --exclude-module matplotlib
  --exclude-module lxml --exclude-module datasets --exclude-module tensorflow
  --exclude-module psycopg --exclude-module psycopg_binary
  --distpath "$PWD/dist_unix" --workpath "$PWD/build_unix" --specpath "$PWD/build_unix"
  "$PWD/localmind_app.py"
)

echo "[LocalMind] Building LocalMind for $PLATFORM - this can take a few minutes..."
"$PY" -m PyInstaller "${BUILD_ARGS[@]}"

if [ ! -f "$PWD/dist_unix/LocalMind" ]; then
  echo "[LocalMind] Build failed: dist_unix/LocalMind was not produced." >&2
  exit 1
fi

cp -f "$PWD/dist_unix/LocalMind" "$PWD/LocalMind"
chmod +x "$PWD/LocalMind"

SIZE="$(du -h "$PWD/LocalMind" | cut -f1)"
echo
echo "[LocalMind] Done - LocalMind ($PLATFORM, $SIZE) is ready in:"
echo "            $PWD/LocalMind"
echo
echo "Run it:  ./LocalMind"
if [ "$PLATFORM" = "macos" ]; then
  echo "If macOS says the app 'cannot be opened because the developer cannot be verified' or it was"
  echo "downloaded from the internet, either right-click it -> Open, or run:"
  echo "            xattr -dr com.apple.quarantine LocalMind"
  echo "To remove that warning properly for everyone, sign + notarize it (see README: Code signing)."
fi
