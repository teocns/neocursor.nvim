#!/usr/bin/env python3
"""Token decoding spec: plaintext passthrough and Cursor 3.x encrypted-at-rest.

    python test/token_spec.py

No keychain and no Cursor install: the encrypted fixture is produced here with
the same os_crypt v10 parameters Electron uses on macOS, and the keychain
lookup is replaced by a fixed password. The round-trip needs `openssl` on PATH
and is skipped (not failed) where a runner lacks it.
"""
import base64
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cursor_token  # noqa: E402

_fails = []


def check(name, got, want=True):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        print(f"       got  {got!r}\n       want {want!r}")
        _fails.append(name)


def raises(fn):
    try:
        fn()
    except RuntimeError as e:
        return str(e)
    return None


def seal(plaintext: str, password: str) -> str:
    """What Cursor writes: prefix + base64("v10" + AES-128-CBC(pbkdf2 key))."""
    key = hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, 16)
    ct = subprocess.run(
        ["openssl", "enc", "-e", "-aes-128-cbc", "-K", key.hex(), "-iv", (b" " * 16).hex()],
        input=plaintext.encode(),
        capture_output=True,
        check=True,
    ).stdout
    return cursor_token.PREFIX + base64.b64encode(b"v10" + ct).decode()


# Deliberately not JWT-shaped: decode() only cares about the prefix, and a
# realistic-looking token here trips secret scanners for no benefit.
TOKEN = "plain-token-fixture"

print("plaintext")
check("a plain token passes through untouched", cursor_token.decode(TOKEN, platform="linux"), TOKEN)

print("encrypted, non-macOS")
blob = cursor_token.PREFIX + base64.b64encode(b"v10" + b"\0" * 16).decode()
msg = raises(lambda: cursor_token.decode(blob, password=lambda: "x", platform="win32"))
check("raises instead of sending ciphertext as a token", msg is not None)
check("names the platform", bool(msg and "win32" in msg))

print("encrypted, macOS")
check(
    "an unknown safeStorage header is rejected",
    raises(lambda: cursor_token.decrypt_v10_mac(b"v11" + b"\0" * 16, "x")) is not None,
)
if shutil.which("openssl"):
    sealed = seal(TOKEN, "spec-password")
    check(
        "v10 round-trips with the keychain password",
        cursor_token.decode(sealed, password=lambda: "spec-password", platform="darwin"),
        TOKEN,
    )
    check(
        "a wrong password fails loudly, not with garbage",
        raises(lambda: cursor_token.decode(sealed, password=lambda: "wrong-password", platform="darwin"))
        is not None,
    )
else:
    print("  skip v10 round-trip (no openssl on PATH)")

if _fails:
    print(f"\n{len(_fails)} FAILED")
    sys.exit(1)
print("\nall ok")
