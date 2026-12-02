#!/usr/bin/env python3
"""Token decoding spec: plain tokens, and Cursor 3.32+'s encrypted-at-rest token
on macOS, Windows and Linux.

    uv run --with cryptography test/token_spec.py

No keychain, keyring or Cursor install is touched. Three kinds of evidence:

  * real-implementation fixtures: Linux ciphertexts sealed by Electron 43.8.9
    (Cursor 3.32.25's Electron) with app name "Cursor" — regenerate them with
    test/safestorage_linux.sh
  * round-trips sealed here with Chromium's os_crypt parameters, for the
    platforms a container can't run (macOS keychain, Windows DPAPI)
  * stub CLIs on PATH for the key lookups (`security`, `secret-tool`,
    `kwallet-query`), pinning the exact arguments and every failure message

Every failure message is also checked for the word "ready": init.lua treats
any sidecar stderr line containing it as the ready signal.
"""
import base64
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cursor_token as ct  # noqa: E402

from cryptography.hazmat.primitives import padding  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

_fails = []
_messages = []  # every TokenError text, for the "ready" guard at the end


def check(name, got, want: object = True):
    """got may be a thunk: an exception then fails this check instead of
    aborting the spec, so one broken platform can't hide the others."""
    if callable(got):
        try:
            got = got()
        except Exception as e:
            got = f"raised {type(e).__name__}: {e}"
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        print(f"       got  {got!r}\n       want {want!r}")
        _fails.append(name)


def raises(fn):
    """The TokenError message fn raises; None if it returned or raised anything
    else (a stray ValueError is a bug, not a user-facing error)."""
    try:
        fn()
    except ct.TokenError as e:
        _messages.append(str(e))
        return str(e)
    except Exception as e:
        print(f"       (raised {type(e).__name__}, not TokenError: {e})")
    return None


# Deliberately not JWT-shaped, and the keyring key below is a readable
# placeholder: secret scanners flag credential-looking fixtures.
TOKEN = "plain-token-fixture"


class Keys(ct.KeySource):
    """Fixed secrets instead of the OS stores."""

    def __init__(self, mac=b"mac-pw", linux=b"linux-pw", win=b"k" * 32):
        self.mac, self.linux, self.win = mac, linux, win

    def macos_password(self):
        return self.mac

    def linux_password(self):
        return self.linux

    def windows_key(self):
        return self.win


def wrap(header: bytes, body: bytes) -> str:
    return ct.PREFIX + base64.b64encode(header + body).decode()


def seal_cbc(plain: bytes, password: bytes, rounds: int) -> bytes:
    key = hashlib.pbkdf2_hmac("sha1", password, b"saltysalt", rounds, 16)
    p = padding.PKCS7(128).padder()
    e = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).encryptor()
    return e.update(p.update(plain) + p.finalize()) + e.finalize()


def seal_gcm(plain: bytes, key: bytes, nonce: bytes = b"n" * 12) -> bytes:
    return nonce + AESGCM(key).encrypt(nonce, plain, None)


# --- Electron 43.8.9 on Linux (test/safestorage_linux.sh) --------------------
ELECTRON = {
    "linux_v11": "cursor-safe-storage:v1:djExZIu4575u1UCtZ6DoKd1gx8/+VGzMlNBnwTo+nyHJq9U=",
    "linux_v10": "cursor-safe-storage:v1:djEwX8/I7v/BAblHkuMj/HJPZTIXL1dWnPmQZwfodcvSekE=",
}
KEYRING_KEY = b"fixture-keyring-key"  # pre-seeded by safestorage_linux.sh

print("plain tokens")
for plat in ("darwin", "linux", "win32"):
    check(f"{plat}: a plain JWT passes through untouched", lambda: ct.decode(TOKEN, platform=plat, keys=Keys()), TOKEN)
check("storage_format: plain", ct.storage_format(TOKEN), "plain")

print("Linux, sealed by real Electron 43.8.9")
check("libsecret/KWallet v11 decrypts with the keyring password",
      lambda: ct.decode(ELECTRON["linux_v11"], platform="linux", keys=Keys(linux=KEYRING_KEY)), TOKEN)
check("basic_text v10 decrypts with Chromium's fixed key, no keyring asked",
      lambda: ct.decode(ELECTRON["linux_v10"], platform="linux", keys=Keys(linux=None)), TOKEN)
check("storage_format names the header", ct.storage_format(ELECTRON["linux_v11"]), "encrypted v11")
check("the BSDs take the Linux path", lambda: ct.decode(ELECTRON["linux_v10"], platform="freebsd14", keys=Keys()), TOKEN)
check("a wrong keyring password fails loudly",
      raises(lambda: ct.decode(ELECTRON["linux_v11"], platform="linux", keys=Keys(linux=b"nope"))) is not None)

print("macOS v10 (AES-128-CBC, 1003 PBKDF2 rounds)")
mac_v10 = wrap(b"v10", seal_cbc(TOKEN.encode(), b"mac-pw", 1003))
check("round-trips with the keychain password", lambda: ct.decode(mac_v10, platform="darwin", keys=Keys()), TOKEN)
check("a wrong password fails loudly, not with garbage",
      raises(lambda: ct.decode(mac_v10, platform="darwin", keys=Keys(mac=b"wrong"))) is not None)
check("Linux round count would not decrypt it (pins 1003)",
      raises(lambda: ct.decode(wrap(b"v11", seal_cbc(TOKEN.encode(), b"mac-pw", 1003)),
                               platform="linux", keys=Keys(linux=b"mac-pw"))) is not None)

print("Windows v10 (AES-256-GCM, key from Local State)")
win_v10 = wrap(b"v10", seal_gcm(TOKEN.encode(), b"k" * 32))
check("round-trips with the DPAPI-unlocked key", lambda: ct.decode(win_v10, platform="win32", keys=Keys()), TOKEN)
check("a wrong key fails the GCM tag",
      raises(lambda: ct.decode(win_v10, platform="win32", keys=Keys(win=b"x" * 32))) is not None)
check("a truncated blob is rejected",
      raises(lambda: ct.decode(wrap(b"v10", b"short"), platform="win32", keys=Keys())) is not None)

with tempfile.TemporaryDirectory() as td:
    # windows_key's file half; DPAPI itself only exists on Windows.
    os.environ["CURSOR_CONFIG_DIR"] = td
    state = {"os_crypt": {"encrypted_key": base64.b64encode(b"DPAPI" + b"k" * 32).decode()}}
    Path(td, "Local State").write_text(json.dumps(state), encoding="utf-8")
    real_dpapi = ct._dpapi_unprotect
    ct._dpapi_unprotect = lambda b: b  # identity: the file layout is what's under test
    try:
        check("reads os_crypt.encrypted_key and strips the DPAPI marker", lambda: ct.KeySource().windows_key(), b"k" * 32)
        Path(td, "Local State").write_text("{}", encoding="utf-8")
        check("a Local State without the key names the file",
              "Local State" in (raises(lambda: ct.KeySource().windows_key()) or ""))
    finally:
        ct._dpapi_unprotect = real_dpapi
        del os.environ["CURSOR_CONFIG_DIR"]

if sys.platform == "win32":
    # The one piece no other OS can run: real DPAPI for the runner's user, then
    # the whole unstubbed chain Local State -> DPAPI -> AES-256-GCM -> token.
    print("Windows DPAPI (real, current user)")
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def dpapi_protect(data: bytes) -> bytes:  # what Chromium does to the os_crypt key
        buf = ctypes.create_string_buffer(data, len(data))
        src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
        assert ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)

    key = os.urandom(32)
    sealed_key = dpapi_protect(key)
    check("CryptUnprotectData through ctypes gives the key back", lambda: ct._dpapi_unprotect(sealed_key), key)
    check("a blob DPAPI didn't make fails loudly",
          raises(lambda: ct._dpapi_unprotect(b"not a dpapi blob")) is not None)
    with tempfile.TemporaryDirectory() as td:
        os.environ["CURSOR_CONFIG_DIR"] = td
        Path(td, "Local State").write_text(json.dumps(
            {"os_crypt": {"encrypted_key": base64.b64encode(b"DPAPI" + sealed_key).decode()}}), encoding="utf-8")
        try:
            check("end to end: Local State + DPAPI + GCM, nothing stubbed",
                  lambda: ct.decode(wrap(b"v10", seal_gcm(TOKEN.encode(), key)), platform="win32"), TOKEN)
        finally:
            del os.environ["CURSOR_CONFIG_DIR"]

print("malformed and unknown")
check("not base64", raises(lambda: ct.decode(ct.PREFIX + "!!!", platform="darwin", keys=Keys())) is not None)
check("storage_format: malformed", ct.storage_format(ct.PREFIX + "!!!"), "encrypted (malformed)")
for plat, head in (("win32", b"v20"), ("darwin", b"v11"), ("linux", b"v12")):
    msg = raises(lambda: ct.decode(wrap(head, b"\0" * 32), platform=plat, keys=Keys())) or ""
    check(f"{plat}: unknown header {head.decode()} is named, not guessed", plat in msg and head.decode() in msg)
garbage = wrap(b"v10", seal_cbc(bytes(range(128, 160)), b"mac-pw", 1003))  # valid padding, not a token
check("a clean decrypt that isn't a token is still an error",
      raises(lambda: ct.decode(garbage, platform="darwin", keys=Keys())) is not None)

print("cryptography missing (custom sidecar_cmd)")
saved = {k: v for k, v in sys.modules.items() if k == "cryptography" or k.startswith("cryptography.")}
for k in saved:
    sys.modules[k] = None  # makes `import cryptography...` raise ImportError
sys.modules["cryptography"] = None
try:
    msg = raises(lambda: ct.decode(mac_v10, platform="darwin", keys=Keys())) or ""
    check("says which package and how to add it", "cryptography" in msg and "sidecar_cmd" in msg)
    check("plain tokens still work without it", lambda: ct.decode(TOKEN, platform="darwin", keys=Keys()), TOKEN)
finally:
    for k in list(sys.modules):
        if k == "cryptography" or k.startswith("cryptography."):
            del sys.modules[k]
    sys.modules.update(saved)

# --- key lookups through stub CLIs ------------------------------------------
# POSIX-only: the stubs are shell scripts. The real CLIs were exercised by hand
# (macOS keychain) and in Docker (GNOME keyring) — see the PR notes.
if os.name == "posix":
    print("key lookup CLIs (stubbed on PATH)")

    def with_stubs(stubs, fn):
        with tempfile.TemporaryDirectory() as bindir:
            for name, script in stubs.items():
                p = Path(bindir, name)
                p.write_text("#!/bin/sh\n" + script + "\n")
                p.chmod(p.stat().st_mode | stat.S_IEXEC)
            old = os.environ["PATH"]
            os.environ["PATH"] = bindir  # only the stubs: a real keyring must never answer
            try:
                return fn()
            finally:
                os.environ["PATH"] = old

    log = Path(tempfile.mkdtemp(), "argv")
    rec = f"printf '%s|' \"$@\" >> {log}; echo >> {log}"  # one line per call, args |-separated
    got = with_stubs({"security": f'{rec}; printf "s3cret\\n"'}, lambda: ct.KeySource().macos_password())
    check("macOS: reads the password, trailing newline stripped", got, b"s3cret")
    check("macOS: asks for exactly the 'Cursor Safe Storage' service",
          log.read_text().strip(), "find-generic-password|-w|-s|Cursor Safe Storage|")
    msg = with_stubs({"security": "echo 'The specified item could not be found in the keychain.' >&2; exit 44"},
                     lambda: raises(lambda: ct.KeySource().macos_password())) or ""
    check("macOS: missing item says to open Cursor", "open Cursor" in msg)
    msg = with_stubs({"security": "echo 'User canceled the operation.' >&2; exit 128"},
                     lambda: raises(lambda: ct.KeySource().macos_password())) or ""
    check("macOS: a denied prompt says how to allow it", "Allow" in msg and "canceled" in msg)

    log.write_text("")
    got = with_stubs({"secret-tool": f'{rec}; [ "$3" = "cursor" ] && printf pw-lower || exit 1'},
                     lambda: ct.KeySource().linux_password())
    check("Linux: falls back to the lowercase app name", got, b"pw-lower")
    check("Linux: looks up application=Cursor first",
          log.read_text().split(), ["lookup|application|Cursor|", "lookup|application|cursor|"])
    got = with_stubs({"secret-tool": "exit 1", "kwallet-query": 'printf kw-pw'},
                     lambda: ct.KeySource().linux_password())
    check("Linux: KWallet answers when libsecret has nothing", got, b"kw-pw")
    msg = with_stubs({}, lambda: raises(lambda: ct.KeySource().linux_password())) or ""
    check("Linux: nothing installed names both tools", "secret-tool" in msg and "kwallet-query" in msg)

check("no failure message contains 'ready' (init.lua's ready signal)",
      [m for m in _messages if "ready" in m.lower()], [])

if _fails:
    print(f"\n{len(_fails)} FAILED")
    sys.exit(1)
print("\nall ok")
