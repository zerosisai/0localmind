#!/usr/bin/env bash
# Codesign (and optionally notarize) LocalMind on macOS.
#
# Prerequisites:
#   - A "Developer ID Application" certificate from your Apple Developer account
#     (https://developer.apple.com/account/resources/certificates) installed in
#     your login keychain. List identities with:  security find-identity -v -p codesigning
#   - For notarization, store notary credentials once:
#       xcrun notarytool store-credentials LocalMindNotary \
#         --apple-id "you@example.com" --team-id "TEAMID" --password "app-specific-password"
#
# Usage:
#   ./sign_macos.sh "Developer ID Application: Your Name (TEAMID)" [notary-profile]
#   ./sign_macos.sh "Developer ID Application: Your Name (TEAMID)" --no-notarize
#
# Run ./build_unix.sh first so the LocalMind binary exists next to this script.
set -euo pipefail
cd "$(dirname "$0")"

BIN="LocalMind"
IDENTITY="${1:-}"
PROFILE="${2:-LocalMindNotary}"

if [ "$(uname -s)" != "Darwin" ]; then
  echo "[LocalMind] sign_macos.sh only works on macOS (codesign/notarytool are Apple tools)." >&2
  exit 1
fi
if [ -z "$IDENTITY" ]; then
  echo "Usage: ./sign_macos.sh \"Developer ID Application: Your Name (TEAMID)\" [notary-profile|--no-notarize]" >&2
  exit 1
fi
if [ ! -f "$BIN" ]; then
  echo "[LocalMind] $BIN not found - run ./build_unix.sh first." >&2
  exit 1
fi

echo "[LocalMind] Signing $BIN with identity: $IDENTITY"
echo "[LocalMind] (hardened runtime + secure timestamp)"
codesign --force --options runtime --timestamp --sign "$IDENTITY" "$BIN"
codesign --verify --strict --verbose=2 "$BIN"

if [ "$PROFILE" = "--no-notarize" ]; then
  echo "[LocalMind] Signature applied. Notarization skipped (--no-notarize)."
  spctl --assess --type execute --verbose=4 "$BIN" || true
  exit 0
fi

echo "[LocalMind] Submitting $BIN for notarization (profile: $PROFILE)..."
ditto -c -k --keepParent "$BIN" LocalMind-notarize.zip
if xcrun notarytool submit LocalMind-notarize.zip --keychain-profile "$PROFILE" --wait; then
  rm -f LocalMind-notarize.zip
  echo "[LocalMind] Notarization accepted. Gatekeeper fetches the ticket online the first time"
  echo "             the binary runs, so users will not see the 'unidentified developer' warning."
else
  rm -f LocalMind-notarize.zip
  echo "[LocalMind] Notarization did not complete. Store credentials first:" >&2
  echo "             xcrun notarytool store-credentials $PROFILE --apple-id you@example.com --team-id TEAMID --password app-specific-password" >&2
  exit 1
fi

spctl --assess --type execute --verbose=4 "$BIN" || true
