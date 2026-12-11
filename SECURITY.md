# Security

## Keep your API key out of git

Your keys belong in `.env` (gitignored) or the optional private gist sync
described below, never in a tracked file. If a key ever does end up in a commit,
treat it as compromised:

```
1. Go to  https://console.groq.com/keys
2. Revoke the exposed key and create a new one.
3. Put the new one in place:   setup.bat keys        (or paste it into Settings)
```

Removing the file in a later commit does not remove it from history, so
rotating the key is the real fix.

Builds ship without a key unless you ask for one:

- `setup.bat build --with-key` bakes `.env` into `QuietFlow.exe`. A baked key can
  be extracted from the binary, so keep such a build private.
- The Inno Setup installer's `Excludes` list keeps `.env`, `config.json`,
  `data\*` and `models\*` out of the installer.

## Where keys live now

| Location | What | Notes |
|---|---|---|
| `.env` | your keys, plaintext | gitignored; written with restrictive ACLs |
| private GitHub gist | the same keys | secret gist, reached through your own `gh` login |
| `QuietFlow.exe` | nothing, by default | only with `setup.bat build --with-key` |

`app/secrets.py` syncs keys between your machines through a **secret gist** rather
than GitHub Actions secrets — Actions secrets are write-only and a `git clone` can
never read them back. QuietFlow stores no token of its own; every call borrows the
`gh` CLI's credentials, so revoking `gh` revokes this. See `setup.bat keys`.

Nothing is encrypted at rest beyond what your OS provides: anyone with your GitHub
account has these keys. That is the trade being made for zero-touch sync.

## Auto-update runs remote code (know the trade-off)

QuietFlow keeps itself current by fast-forwarding `origin/main` and restarting,
and the launcher does a `git pull` on every start. There is **no commit signing,
tag pinning, or checksum**, so the mechanism that makes updates effortless is also
a supply-chain risk: anyone who compromised the GitHub account or the repo could
run code on every machine that auto-updates, within `update_check_minutes`
(default 60).

Mitigations:

- **Offline mode disables all of it** — `offline_mode: true` makes zero network
  calls (no fetch, no launcher pull, no key sync), enforced in `app/updater.py`,
  `launcher.py`, and `app/secrets.py`.
- Set `auto_update: false` (or `update_check_minutes: 0`) to update only when you
  choose, and review commits before pulling.
- A dirty working tree already pauses auto-update.

## What the app sends off your machine

| Feature | Leaves the machine | To |
|---|---|---|
| Dictation (online) | the recorded audio | Groq Whisper |
| Dictation (custom STT) | the recorded audio | only the server you set in `stt_custom_url` |
| Cleanup / Ask | the transcript | your chosen LLM provider |
| Ask about screen | a JPEG of the **active monitor only** | your chosen vision model |
| Offline mode | nothing | — |

Ask-about-screen deliberately captures one monitor, not the whole desktop, so a
second display (a password manager, banking, another chat) is not uploaded.
`data/pending/` holds raw audio of dictations that failed to transcribe; it is
gitignored and excluded from the installer, but it is unencrypted on disk.

## Reporting

Please report security problems privately through the repository's
**Security ▸ Report a vulnerability** page on GitHub rather than a public issue.
