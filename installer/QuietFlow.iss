; QuietFlow installer (Inno Setup 6+).
; Build:  install Inno Setup, then either open this in the IDE and press Compile,
; or run:  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\QuietFlow.iss
; Output: installer\Output\QuietFlow-Setup.exe
;
; Run `setup.bat build` FIRST so QuietFlow.exe exists, then build this installer.
; The installed copy keeps its .git folder, so the in-app auto-updater still works.

#define MyAppName "QuietFlow"
#define MyAppVersion "1.1.0"
#define MyAppExe "QuietFlow.exe"
; Repo root is one level up from this script:
#define SrcDir ".."

[Setup]
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=QuietFlow
DefaultDirName={localappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Per-user install -> no admin/UAC, and the app can rebuild .venv in place.
PrivilegesRequired=lowest
OutputBaseFilename=QuietFlow-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile=
UninstallDisplayName={#MyAppName}

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start QuietFlow when I sign in"; GroupDescription: "Startup:"

[Files]
; Ship the whole repo EXCEPT rebuildable junk, SECRETS, and personal data.
;
; The exclusions below are not cosmetic. Without them this installer shipped:
;   .env                     -> the maker's live API keys, in plaintext
;   config.json              -> the maker's personal settings, incl. mic device index
;   data\history.*.jsonl     -> every dictation the maker has ever made
;   data\pending\*           -> raw recorded AUDIO of dictations that failed to transcribe
;   models\*                 -> a 142 MB Hugging Face cache that re-downloads anyway
;
; .git is deliberately kept: the in-app auto-updater fast-forwards origin/main, and
; without a git dir an installed copy can never update itself. Be aware that this
; also ships the repository HISTORY. Any credential ever committed is recoverable
; from it, so rotate anything that was ever in a tracked file before distributing.
; The Excludes value stays on ONE physical line on purpose. Inno's line-span
; backslash is only recognised when preceded by a space, so wrapping mid-string
; ("...build.log,\") silently leaves the quote unterminated and ISCC aborts with
; "Missing closing quote on parameter Excludes". Not worth the readability.
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".venv\*,.python\*,dist\*,build\*,__pycache__\*,*.pyc,launcher.log,build.log,.env,config.json,data\*,models\*,installer\Output\*,.pytest_cache\*,*.spec"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{commondesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: startup

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "Launch QuietFlow"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\.python"
Type: filesandordirs; Name: "{app}\__pycache__"
