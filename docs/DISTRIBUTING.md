# Distributing QuietFlow

## Give this to someone: the installer

The easiest thing to hand a non-technical user is **`QuietFlow-Setup.exe`** —
the Inno Setup installer. It is:

- **Per-user, no admin/UAC prompt** (installs to `%localappdata%\QuietFlow`).
- **Self-contained** — it bundles the launcher, `main.py`, `app/`, and
  `requirements.txt` together, so it works standalone. (A lone downloaded
  `QuietFlow.exe` does **not** work by itself: the launcher expects those
  files beside it and will silently fail without them — always distribute
  the installer, or the source zip, not the bare exe.)
- **Self-bootstrapping** — on first run the bundled launcher finds or
  installs Python, builds a virtual environment, and installs dependencies.
  No separate "run setup.bat" step needed.
- **Self-updating** — it keeps the `.git` folder, so an installed copy
  still `git pull`s `origin/main` on launch.

Every tagged release (`vX.Y.Z`) is built automatically by
`.github/workflows/release.yml` and attaches three assets to the GitHub
Release:

1. **`QuietFlow-Setup.exe`** — the installer above. **This is the one to
   send people.**
2. **`QuietFlow-Source.zip`** — the tracked source tree (via `git archive`,
   so it excludes `.git`, `.venv`, `models/`, `data/`, and other build/
   runtime junk automatically), for anyone who'd rather run from source
   and call `setup.bat` / `setup.sh` themselves.
3. **`QuietFlow.exe`** — the bare launcher exe, kept for power users who
   already have a checkout of the repo and just want a fresh launcher
   binary to drop in. It will not run standalone — see above.

## Building it yourself / locally

1. `setup.bat build` — produces `QuietFlow.exe` (no key baked in by default;
   add `--with-key` only for a private copy),
   if present).
2. `installer\QuietFlow.iss` — wraps the folder into `QuietFlow-Setup.exe`.

To build the installer locally: install [Inno Setup](https://jrsoftware.org/isdl.php), then
open `installer\QuietFlow.iss` and press **Compile** (or run
`"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\QuietFlow.iss`). The
result lands in `installer\Output\QuietFlow-Setup.exe`.

The installer keeps the `.git` folder, so an installed copy still self-updates
from `origin/main`. It excludes `.venv` (the app rebuilds it on first launch),
caches, and your personal history.

## CI build (`.github/workflows/release.yml`)

Pushing a `v*` tag (or running the workflow manually) builds all three
release assets on a `windows-latest` runner:

1. PyInstaller builds the one-file launcher (`launcher.py` → `dist/QuietFlow.exe`).
2. That exe is copied next to the repo root as `QuietFlow.exe` (mirrors what
   `setup.bat build` does locally), so the installer step below has something to bundle.
3. Inno Setup is installed via `choco install innosetup` (the Windows runner
   image is not guaranteed to ship it — check before assuming it's preinstalled)
   and `ISCC.exe` compiles `installer\QuietFlow.iss`.
4. `git archive` produces `QuietFlow-Source.zip` from the committed tree.
5. All three files are attached to the GitHub Release.

No `.env`/API key is baked into the CI build on purpose — the release ships
without a key, so each machine supplies its own via the in-app setup flow.
(`setup.bat build --with-key` bakes your local key in, for a private copy only.)

## The SmartScreen / "unknown publisher" warning

Because the exe isn't code-signed, Windows shows **"Windows protected your PC"**
the first time it runs on a new machine. It's expected for any small unsigned app.
To get past it: click **More info**, then **Run anyway**. That's a one-time
prompt per machine.

You may also see a Microsoft Defender SmartScreen warning in the browser when
downloading the installer — choose **Keep** / **Keep anyway**.

## Antivirus / EDR flagging the `keyboard` dependency

QuietFlow's global push-to-talk hotkey is implemented with the `keyboard`
package, which installs a low-level keyboard hook to detect the hotkey
system-wide. That is exactly the mechanism antivirus and endpoint-detection
tools use to spot **keyloggers**, so it's common for Windows Defender or a
corporate EDR agent to flag `QuietFlow.exe` (or the installed `keyboard`
wheel) with a generic "PUA"/"keylogger-like behavior" heuristic warning, even
though QuietFlow only reacts to one configured hotkey and never logs or
transmits keystrokes.

If this happens:

- It is a **heuristic false positive**, not a detection of a specific known
  threat — check the AV's detail view; it usually names a generic behavior
  signature rather than a named malware family.
- On a personal machine: allow/"restore from quarantine" the file, or add an
  exclusion for the QuietFlow install folder (`%localappdata%\QuietFlow` for
  the installer, or wherever the source checkout lives).
- On a managed/corporate machine: this will likely need an allow-list entry
  from IT, since the user usually can't override EDR policy themselves. Point
  them at this section and at the `keyboard` package on PyPI if they want to
  verify the source.
- The only way to reduce this long-term across many machines is code-signing
  (see below) — a signed, reputable binary is far less likely to trip
  heuristic scanners than an unsigned one doing keyboard hooking.

## Removing the warning properly (optional)

The only real fix is an **Authenticode code-signing certificate**:

1. Buy a certificate from a CA (DigiCert, Sectigo, SSL.com, etc.). An **OV**
   cert still builds reputation over time; an **EV** cert clears SmartScreen
   immediately but costs more and needs a hardware token.
2. Sign the exe (and installer) with `signtool`:

   ```
   signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 ^
     /a QuietFlow.exe
   signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 ^
     /a installer\Output\QuietFlow-Setup.exe
   ```

   `signtool` ships with the Windows SDK. `/a` auto-picks your installed cert;
   `/tr` timestamps so the signature stays valid after the cert expires.

3. Add a signing step to `setup.bat build` (and to the CI workflow, if you want
   releases signed automatically) after the copy line.

Without a certificate, "More info -> Run anyway" is the expected, safe path for
your own machines.

## Updating an installed copy

Installed copies self-update via the in-app updater (it `git pull`s `origin/main`
on launch and every hour). To push an update to every machine, commit and push to
`main`. If you changed `requirements.txt` or `launcher.py`, re-run `setup.bat build` and
rebuild the installer, since those aren't picked up by a source-only pull.
