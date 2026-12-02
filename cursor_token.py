#!/usr/bin/env python3
r"""Decode the access token Cursor stores in state.vscdb, on every platform.

Older Cursor builds keep `cursorAuth/accessToken` as a plain JWT. From 3.32
(rolled out per account behind the `cursor_auth_token_encryption_at_rest` flag)
Cursor seals it with Electron's safeStorage and stores

    "cursor-safe-storage:v1:" + base64(safeStorage.encryptString(jwt))

safeStorage is Chromium's os_crypt, so the bytes after that prefix are
"v10"/"v11" + ciphertext, and the key lives wherever os_crypt keeps it on this
OS. Cursor only encrypts when it trusts the OS secrets manager (see
`cursorAuthTokenStorageCodec.js` in Cursor's out/main.js):

    macOS    always       v10  AES-128-CBC, key = PBKDF2-SHA1(keychain
                               "Cursor Safe Storage" password, "saltysalt",
                               1003 rounds, 16 bytes), IV = 16 spaces
    Windows  always       v10  AES-256-GCM, 12-byte nonce, 16-byte tag; key =
                               DPAPI-unprotect("Local State" os_crypt.encrypted_key)
    Linux    libsecret /  v11  AES-128-CBC as macOS but 1 PBKDF2 round; password
             KWallet only      from the keyring ("Cursor Safe Storage")
    Linux    no keyring   —    token stays plain: Cursor won't encrypt with the
                               hardcoded "peanuts" key. v10 is still decoded in
                               case an older build wrote one.

AES comes from the `cryptography` package (the default sidecar_cmd pulls it in
next to httpx) and is imported only when a token is actually encrypted, so
plain-token setups never need it. The key never leaves this process: no argv,
no temp files.

Run this file directly to check decoding against your own install without
printing the token (macOS shows its keychain prompt):

    uv run --with cryptography cursor_token.py
"""
import base64
import binascii
import json
import re
import shutil
import subprocess
import sys

PREFIX = "cursor-safe-storage:v1:"
APP = "Cursor"  # Electron app name: keychain service, libsecret application, KWallet folder
SAFE_STORAGE = f"{APP} Safe Storage"

_SALT = b"saltysalt"
_CBC_IV = b" " * 16
_GCM_NONCE = 12

# What a bearer token can contain. A wrong CBC key still unpads cleanly about
# 1 time in 256; this turns that garbage into an error instead of a request.
_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._~+/=-]+")


class TokenError(RuntimeError):
    """The stored token can't be turned into a bearer token. Message is user-facing."""


def storage_format(value: str) -> str:
    """'plain' or 'encrypted v10' / 'encrypted v11' — never touches a key."""
    if not value.startswith(PREFIX):
        return "plain"
    try:
        # 8 chars = 6 bytes, a whole base64 quantum, so validate=True is fair
        head = base64.b64decode(value[len(PREFIX):][:8], validate=True)[:3]
    except (binascii.Error, ValueError):
        head = b""
    if not re.fullmatch(rb"v\d\d", head):
        return "encrypted (malformed)"
    return "encrypted " + head.decode("ascii")


# --- where the key lives, per OS --------------------------------------------
# One method per OS store. Specs subclass this to inject fixed secrets; the
# real methods shell out to the OS's own CLI so the "allow access" prompt is
# owned by a stable system binary rather than whichever Python uv picked.


def _run(cmd):
    """Run a key-lookup CLI; None if it hangs (a locked keyring with no prompter) or is missing."""
    try:
        return subprocess.run(cmd, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None


class KeySource:
    def macos_password(self) -> bytes:
        if not shutil.which("security"):
            raise TokenError("macOS `security` tool not found; cannot read Cursor's keychain entry")
        r = subprocess.run(
            ["security", "find-generic-password", "-w", "-s", SAFE_STORAGE],
            capture_output=True,
        )
        if r.returncode == 0:
            return r.stdout.rstrip(b"\r\n")
        err = r.stderr.decode(errors="replace").strip()
        if r.returncode == 44 or "could not be found" in err:
            raise TokenError(
                f"no '{SAFE_STORAGE}' item in the login keychain; open Cursor once so it creates it"
            )
        raise TokenError(
            f"macOS refused access to '{SAFE_STORAGE}' in the keychain ({err or 'denied'}). "
            "Restart Neovim and choose Allow when macOS asks"
        )

    def linux_password(self) -> bytes:
        tried = []
        if shutil.which("secret-tool"):
            # Electron registers the os_crypt password under application=<app
            # name>; the lowercase spelling covers distro repackages.
            for app in (APP, APP.lower()):
                r = _run(["secret-tool", "lookup", "application", app])
                if r and r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip()
            tried.append("libsecret (secret-tool)")
        else:
            tried.append("libsecret (secret-tool not installed)")
        for tool in ("kwallet-query", "kwallet-query5", "kwallet-query6"):
            if shutil.which(tool):
                r = _run([tool, "-r", SAFE_STORAGE, "-f", f"{APP} Keys", "kdewallet"])
                if r and r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip()
                tried.append(f"KWallet ({tool})")
                break
        else:
            tried.append("KWallet (kwallet-query not installed)")
        raise TokenError(
            f"Cursor's token is encrypted with a key from your keyring, but '{SAFE_STORAGE}' "
            f"wasn't found. Tried: {', '.join(tried)}. Install libsecret-tools (secret-tool) "
            "or kwallet-query, and make sure the keyring is unlocked"
        )

    def windows_key(self) -> bytes:
        import cursor_paths  # deferred: specs import this module without a Cursor dir

        path = cursor_paths.support_dir() / "Local State"
        try:
            with open(path, encoding="utf-8") as fh:
                enc = json.load(fh)["os_crypt"]["encrypted_key"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise TokenError(f"cannot read os_crypt.encrypted_key from {path}: {e}")
        try:
            blob = base64.b64decode(enc)
        except (binascii.Error, ValueError, TypeError):
            blob = b""
        if not blob.startswith(b"DPAPI"):
            raise TokenError(f"unexpected os_crypt key format in {path}")
        return _dpapi_unprotect(blob[5:])


def _dpapi_unprotect(data: bytes) -> bytes:
    """CryptUnprotectData for the current Windows user, via ctypes (no pywin32)."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)
    ):
        raise TokenError(f"Windows DPAPI could not unlock Cursor's key: {ctypes.WinError()}")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


# --- AES ---------------------------------------------------------------------


def _crypto():
    try:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise TokenError(
            "Cursor stores its token encrypted and decrypting it needs the `cryptography` "
            "package. The default sidecar_cmd includes it; a custom one needs "
            '"--with", "cryptography" (uv) or `pip install cryptography`'
        ) from None
    return padding, Cipher, algorithms, modes, AESGCM


def _pbkdf2_key(password: bytes, rounds: int) -> bytes:
    import hashlib

    return hashlib.pbkdf2_hmac("sha1", password, _SALT, rounds, 16)


def _cbc_decrypt(key: bytes, body: bytes) -> bytes:
    padding, Cipher, algorithms, modes, _ = _crypto()
    if not body or len(body) % 16:
        raise TokenError("Cursor's encrypted token is truncated")
    d = Cipher(algorithms.AES(key), modes.CBC(_CBC_IV)).decryptor()
    padded = d.update(body) + d.finalize()
    try:
        u = padding.PKCS7(128).unpadder()
        return u.update(padded) + u.finalize()
    except ValueError:
        raise TokenError("Cursor's token did not decrypt (wrong key?)") from None


def _gcm_decrypt(key: bytes, body: bytes) -> bytes:
    *_, AESGCM = _crypto()
    if len(body) < _GCM_NONCE + 16:
        raise TokenError("Cursor's encrypted token is truncated")
    try:
        return AESGCM(key).decrypt(body[:_GCM_NONCE], body[_GCM_NONCE:], None)
    except Exception:  # InvalidTag, or a key of the wrong length
        raise TokenError("Cursor's token did not decrypt (wrong key?)") from None


# --- entry point -------------------------------------------------------------


def decode(value: str, platform: str = sys.platform, keys: "KeySource | None" = None) -> str:
    """Stored value -> bearer token. Plain tokens pass through untouched."""
    if not value.startswith(PREFIX):
        return value
    try:
        blob = base64.b64decode(value[len(PREFIX):], validate=True)
    except (binascii.Error, ValueError):
        raise TokenError("Cursor's encrypted token is not valid base64") from None
    keys = keys or KeySource()
    head, body = blob[:3], blob[3:]

    if platform == "darwin" and head == b"v10":
        plain = _cbc_decrypt(_pbkdf2_key(keys.macos_password(), 1003), body)
    elif platform == "win32" and head == b"v10":
        plain = _gcm_decrypt(keys.windows_key(), body)
    elif platform not in ("darwin", "win32") and head == b"v11":
        plain = _cbc_decrypt(_pbkdf2_key(keys.linux_password(), 1), body)
    elif platform not in ("darwin", "win32") and head == b"v10":
        plain = _cbc_decrypt(_pbkdf2_key(b"peanuts", 1), body)
    else:
        raise TokenError(
            f"Cursor's token uses an encryption header neocursor doesn't know on {platform} "
            f"({head!r}); please report your Cursor version"
        )

    try:
        token = plain.decode("ascii")
    except UnicodeDecodeError:
        token = ""
    if not _TOKEN_SHAPE.fullmatch(token):
        raise TokenError("Cursor's token decrypted to something that isn't a token (wrong key?)")
    return token


if __name__ == "__main__":
    # Diagnostic: prove decoding works on this machine without printing secrets.
    import sqlite3

    import cursor_paths

    con = sqlite3.connect(cursor_paths.state_db_uri(), uri=True)
    row = con.execute("SELECT value FROM ItemTable WHERE key='cursorAuth/accessToken'").fetchone()
    con.close()
    if not row:
        sys.exit(f"no cursorAuth/accessToken in {cursor_paths.state_db()}")
    print(f"stored as   {storage_format(row[0])}")
    try:
        tok = decode(row[0])
    except TokenError as e:
        sys.exit(f"decode      FAILED: {e}")
    parts = tok.split(".")
    print(f"decoded     {len(tok)} chars, {len(parts)} dot-separated parts"
          f"{' (JWT shape)' if len(parts) == 3 else ''}")
