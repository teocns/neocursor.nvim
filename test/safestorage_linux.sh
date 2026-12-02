#!/bin/sh
# Seal a known token with real Electron safeStorage on Linux, exactly as
# Cursor 3.32+ seals cursorAuth/accessToken, then decrypt it with
# cursor_token.py through the real keyring CLI. Prints the fixtures that
# test/token_spec.py embeds.
#
#   test/safestorage_linux.sh             # Electron 43.8.9 = Cursor 3.32.25's
#   ELECTRON=44.0.0 test/safestorage_linux.sh
#
# Two cases, the two Cursor can produce or meet on Linux:
#   GNOME keyring (libsecret)   v11, key in the keyring      <- Cursor encrypts
#   --password-store=basic      v10, Chromium's fixed key    <- Cursor keeps the
#                                                               token plain; v10
#                                                               is decoded anyway
# Bump ELECTRON when Cursor moves to a new Electron major (Cursor.app →
# Contents/Frameworks/Electron Framework.framework/Resources/Info.plist).
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
ELECTRON=${ELECTRON:-43.8.9}
IMAGE="neocursor-safestorage:$ELECTRON"
APP=$(mktemp -d)
trap 'rm -rf "$APP"' EXIT

docker build -q -t "$IMAGE" - >/dev/null <<DOCKERFILE
FROM node:22-bookworm
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \\
      xvfb xauth dbus-x11 gnome-keyring libsecret-tools \\
      libnss3 libatk1.0-0 libatk-bridge2.0-0 libgtk-3-0 libgbm1 libasound2 libxss1 libxshmfence1 libdrm2 \\
      python3 python3-cryptography >/dev/null && rm -rf /var/lib/apt/lists/*
RUN mkdir /electron && cd /electron && npm i -s --no-audit --no-fund electron@$ELECTRON
DOCKERFILE

# App name "Cursor" is what picks the keyring entry (application=Cursor).
cat > "$APP/package.json" <<'JSON'
{ "name": "Cursor", "productName": "Cursor", "version": "0.0.0", "main": "main.js" }
JSON
cat > "$APP/main.js" <<'JS'
const { app, safeStorage } = require('electron');
app.whenReady().then(() => {
  const out = { electron: process.versions.electron, name: app.getName() };
  try {
    // Cursor does this when launched with --password-store=basic.
    if (app.commandLine.getSwitchValue('password-store') === 'basic') safeStorage.setUsePlainTextEncryption?.(true);
    out.backend = safeStorage.getSelectedStorageBackend?.() ?? 'n/a';
    out.value = 'cursor-safe-storage:v1:' + safeStorage.encryptString(process.env.FIXTURE_TOKEN).toString('base64');
  } catch (e) { out.error = String(e); }
  console.log('RESULT ' + JSON.stringify(out));
  app.quit();
});
JS

docker run --rm -i -v "$ROOT:/src:ro" -v "$APP:/app:ro" "$IMAGE" bash -s <<'CONTAINER'
set -eu
# Neither value may look like a credential: secret scanners (GitGuardian) flag
# JWT-shaped strings and random-looking keys, even in fixtures.
export FIXTURE_TOKEN="plain-token-fixture"
KEYRING_KEY="fixture-keyring-key"
eval "$(dbus-launch --sh-syntax)"
echo -n throwaway | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1
# Pre-seed the os_crypt entry so Electron reuses it instead of generating a
# random one: the key and the v11 ciphertext come out the same on every run.
printf %s "$KEYRING_KEY" | secret-tool store --label="Cursor Safe Storage" application Cursor
seal() {
  cd /app && XDG_CURRENT_DESKTOP=GNOME timeout 120 xvfb-run -a /electron/node_modules/.bin/electron . --no-sandbox "$@" 2>/dev/null \
    | sed -n 's/^RESULT //p'
}
V11=$(seal); V10=$(seal --password-store=basic)
cd /src && python3 - "$V11" "$V10" "$(secret-tool lookup application Cursor)" <<'PY'
import json, sys
import cursor_token as ct
want = "plain-token-fixture"
v11, v10, key = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3]
if key != "fixture-keyring-key":
    print(f"Electron replaced the pre-seeded keyring entry; fixtures would not be stable"); sys.exit(1)
fails = 0
for label, r in (("libsecret", v11), ("basic", v10)):
    if "error" in r:
        print(f"{label}: Electron refused: {r['error']}"); fails += 1; continue
    got = ct.decode(r["value"], platform="linux")  # real KeySource -> real secret-tool
    ok = got == want
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} Electron {r['electron']} {label:9} backend={r['backend']:15} "
          f"{ct.storage_format(r['value'])}")
print("\nfixtures for test/token_spec.py:")
print(json.dumps({"linux_v11": v11.get("value"), "linux_v10": v10.get("value")}, indent=1))
sys.exit(1 if fails else 0)
PY
CONTAINER
