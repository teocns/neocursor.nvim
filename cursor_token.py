#!/usr/bin/env python3
"""Decode the access token Cursor stores in state.vscdb.

Older Cursor builds store `cursorAuth/accessToken` as a plain JWT. Cursor 3.x
encrypts it at rest (the `cursor.storage.authTokenEncryptionAtRest` flag): the
row then holds

    "cursor-safe-storage:v1:" + base64(Electron safeStorage.encryptString(jwt))

On macOS, Electron's safeStorage is Chromium's os_crypt: a "v10" header, then
AES-128-CBC with PKCS#7 padding, IV = 16 spaces, and the key derived as
PBKDF2-HMAC-SHA1(<"Cursor Safe Storage" keychain password>, "saltysalt",
1003 iterations, 16 bytes). Decryption shells out to `openssl` so the sidecar
keeps its single `httpx` dependency; the key comes from the login keychain via
`security`, which may show a one-time macOS access prompt.

Linux and Windows use different os_crypt schemes (libsecret/kwallet keys,
DPAPI); those raise a clear error instead of sending ciphertext as a token.
"""
import base64
import hashlib
import shutil
import subprocess
import sys

PREFIX = "cursor-safe-storage:v1:"
KEYCHAIN_SERVICE = "Cursor Safe Storage"


def keychain_password() -> str:
    """The safeStorage password Cursor keeps in the macOS login keychain."""
    r = subprocess.run(
        ["security", "find-generic-password", "-w", "-s", KEYCHAIN_SERVICE],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(
            f"cannot read '{KEYCHAIN_SERVICE}' from the keychain "
            f"({r.stderr.strip() or 'denied'}) — allow access when macOS asks"
        )
    return r.stdout.strip()


def decrypt_v10_mac(blob: bytes, password: str) -> str:
    """Chromium os_crypt v10 (macOS flavour) -> plaintext."""
    if blob[:3] != b"v10":
        raise RuntimeError(f"unsupported safeStorage header {blob[:3]!r}")
    if not shutil.which("openssl"):
        raise RuntimeError("openssl not found on PATH (needed to decrypt Cursor's token)")
    key = hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, 16)
    r = subprocess.run(
        ["openssl", "enc", "-d", "-aes-128-cbc", "-K", key.hex(), "-iv", (b" " * 16).hex()],
        input=blob[3:],
        capture_output=True,
    )
    if r.returncode != 0:
        raise RuntimeError(
            "decrypting Cursor's token failed: " + r.stderr.decode(errors="replace").strip()
        )
    return r.stdout.decode()


def decode(value: str, password=keychain_password, platform: str = sys.platform) -> str:
    """Stored value -> bearer token. Plain JWTs pass through untouched."""
    if not value.startswith(PREFIX):
        return value
    blob = base64.b64decode(value[len(PREFIX):])
    if platform != "darwin":
        raise RuntimeError(
            "Cursor stores its token encrypted (cursor-safe-storage) and decrypting it "
            f"is only implemented for macOS so far, not {platform}"
        )
    return decrypt_v10_mac(blob, password())
