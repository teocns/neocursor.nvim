#!/bin/sh
# Run the whole suite on real Linux from a macOS/other checkout.
#
#   test/docker_linux.sh              # synthesized Cursor install (no secrets)
#   test/docker_linux.sh --live       # + copy the host's real Cursor session in,
#                                     #   so the sidecar talks to the live backend
#
# --live copies your Cursor auth token into a throwaway container (never into an
# image layer, and the mount is read-only). It's the only way to prove the Linux
# path end-to-end against the real backend; skip it if you'd rather not.
#
# Only a minimal session crosses over: the token, the Cursor version and the
# machine ids, built with fake_cursor_home.py — not your chats or settings.
# Cursor 3.32+ seals the token with the macOS keychain, which the container
# can't reach, so it's decrypted here first (macOS asks for keychain access).
# The container then sees what Linux Cursor writes without a keyring: a plain
# token.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
LIVE=${1:-}
MAC_CURSOR="$HOME/Library/Application Support/Cursor"
IMAGE=${NC_TEST_IMAGE:-alpine:3.22}

# Built as positional params, not a string: "Application Support" has a space in
# it, and an unquoted mount list splits on it.
set -- --rm -i -v "$ROOT:/src:ro"
if [ "$LIVE" = "--live" ]; then
  [ -d "$MAC_CURSOR" ] || { echo "no Cursor install at $MAC_CURSOR" >&2; exit 1; }
  SESSION=$(mktemp -d)
  trap 'rm -rf "$SESSION"' EXIT
  (cd "$ROOT" && CURSOR_CONFIG_DIR="$MAC_CURSOR" uv run -q --with cryptography python - "$SESSION" <<'HOST'
import shutil, sqlite3, sys
from pathlib import Path
sys.path[:0] = [".", "test"]
import cursor_paths, cursor_token, fake_cursor_home
con = sqlite3.connect(cursor_paths.state_db_uri(), uri=True)
stored = con.execute("SELECT value FROM ItemTable WHERE key='cursorAuth/accessToken'").fetchone()[0]
con.close()
out = Path(sys.argv[1])
fake_cursor_home.build(out, token=cursor_token.decode(stored), version=cursor_paths.app_version() or "unknown")
shutil.copy(cursor_paths.storage_json(), out / "User" / "globalStorage" / "storage.json")
print(f"live session: Cursor {cursor_paths.app_version()}, token {cursor_token.storage_format(stored)} on the host")
HOST
  )
  set -- "$@" -v "$SESSION:/cursor-src:ro"
fi

docker run "$@" -e LIVE="$LIVE" "$IMAGE" sh -es <<'CONTAINER'
set -eu
echo "=== $(cat /etc/os-release | sed -n 's/^PRETTY_NAME=//p') $(uname -m) ==="
apk add --no-cache neovim python3 ca-certificates >/dev/null

# uv is how users actually launch the sidecar, so prefer it; fall back to a
# preinstalled httpx if this image doesn't carry a uv package.
if apk add --no-cache uv >/dev/null 2>&1; then
  export UV_CACHE_DIR=/tmp/uv
  echo "launcher: uv"
else
  apk add --no-cache py3-httpx py3-h2 py3-cryptography >/dev/null
  export NC_SIDECAR_CMD=python3
  echo "launcher: system python3 + py3-httpx + py3-cryptography (no uv package in image)"
fi

# Copy out of the read-only mount so pycache/uv writes and SQLite WAL work.
cp -r /src /w && cd /w

if [ "$LIVE" = "--live" ]; then
  mkdir -p /root/.config
  cp -r /cursor-src /root/.config/Cursor
  echo "using the host's real Cursor session at ~/.config/Cursor"
fi

echo; echo "--- path resolution ---";        python3 test/paths_spec.py
echo; echo "--- token decoding ---";         ${NC_SIDECAR_CMD:-uv run --with cryptography} test/token_spec.py
echo; echo "--- sidecar handshake ---";      python3 test/handshake_spec.py
echo; echo "--- headless tab flow ---";      nvim --headless -u NONE -c "luafile test/flow_spec.lua"

if [ "$LIVE" = "--live" ]; then
  echo; echo "--- live backend round-trip (real token, Linux paths) ---"
  { printf '%s\n' '{"id":1,"path":"demo.py","content":"def add(a, b):\n    return a + \n","line":1,"col":15,"language":"python"}'
    sleep 20
  } | ${NC_SIDECAR_CMD:-uv run --with httpx[http2] --with cryptography} sidecar.py 2>&1 | tail -1
fi
CONTAINER
