# Cursor compatibility

[← back to README](../README.md)

neocursor has no API contract with Cursor. It reads Cursor's signed-in session
off disk and speaks the same backend protocol the editor does, so a Cursor
update can change either side under us. This page records which Cursor build
each release was developed and tested against. When something breaks, the
first question is "which Cursor?", and the answer is here and in
`:NeocursorDebug` (`cursor : 3.32.25  token=encrypted v10`).

---

## Contents

- [Tested Cursor versions](#tested-cursor-versions)
- [How Cursor stores the session token](#how-cursor-stores-the-session-token)
- [What isn't a Cursor version](#what-isnt-a-cursor-version)
- [Recording a new version](#recording-a-new-version)

---

## Tested Cursor versions

| neocursor | Date | Built and tested against | What changed on Cursor's side |
|---|---|---|---|
| v0.5.0 | 2026-12-02 | **3.32.25** (live: macOS, and Linux via `test/docker_linux.sh --live`) | Token encrypted at rest; now decrypted on macOS, Linux and Windows |
| v0.4.0 | 2026-08-04 | **3.12.30** | none |
| v0.3.0 | 2026-07-29 | **3.12.30** | none |
| v0.2.0 | 2026-07-28 | **3.12.30** | none |
| v0.1.0 | 2026-07-24 | **3.12.30** | the protocol was reverse-engineered from this build |

"Live" means the real sidecar was run against Cursor's backend with a
signed-in install of that version, not only the synthesized one CI uses.

v0.5.0 also carries #12 and #13, which were developed on **3.18.9** in
September and re-tested on 3.32.25 for the release.

---

## How Cursor stores the session token

From Cursor 3.32, rolled out per account behind a server-side flag, the
`cursorAuth/accessToken` row in `state.vscdb` is no longer a plain JWT but

```
cursor-safe-storage:v1:<base64 of Electron safeStorage ciphertext>
```

Cursor only encrypts when it trusts the OS secrets manager, so what you get
depends on the platform:

| Platform | Cursor encrypts? | Format | Where the key lives |
|---|---|---|---|
| macOS | always | `v10`, AES-128-CBC | login keychain item `Cursor Safe Storage` |
| Windows | always | `v10`, AES-256-GCM | `%APPDATA%\Cursor\Local State`, protected by DPAPI for your Windows user |
| Linux with GNOME Keyring / libsecret or KWallet | yes | `v11`, AES-128-CBC | the keyring, item `Cursor Safe Storage` |
| Linux without a keyring, or `--password-store=basic` | no, the token stays plain | none | none |

`uv run --with cryptography cursor_token.py` (in the plugin directory) decrypts
your token the same way the sidecar does and prints only its shape, never the
token. What each platform needs is in
[Troubleshooting](./troubleshooting.md#signed-in-but-every-request-says-not-logged-in).

---

## What isn't a Cursor version

The sidecar sends `x-cursor-client-version: 1.1.3` on every request. That is
**not** the installed Cursor's version: it's a client version taken from
Cursor's bundle while reverse-engineering 3.12.30, and the backend has accepted
it ever since. The installed version is read from `state.vscdb`
(`cursor.startupMetrics.lastVersion`), which is the build that wrote the token
the sidecar reads.

---

## Recording a new version

When you tag a release, or when a fix depends on a Cursor change, add a row to
the table above with the Cursor version you ran. `:NeocursorDebug` and
`uv run cursor_paths.py` both print it.
