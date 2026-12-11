@echo off
rem ============================================================================
rem  QuietFlow setup - the ONE setup file.
rem
rem  Replaces the old install.bat + setup.bat + build.bat + build_now.bat, which
rem  had drifted into four copies of the same Python-discovery and venv-repair
rem  code with subtly different probes. Everything is a subcommand now:
rem
rem     setup.bat            Guided install. Start here on a new machine.
rem     setup.bat repair     Rebuild the venv, no questions. (run.bat calls this.)
rem     setup.bat build      Compile QuietFlow.exe. (--with-key to bake .env in)
rem     setup.bat offline    Set up offline speech-to-text models.
rem     setup.bat keys       Sync API keys from your GitHub account.
rem     setup.bat help       This list.
rem
rem  Flags:  --yes  answer prompts with defaults (CI / unattended)
rem  Env:    QF_NOPAUSE=1  never wait for a keypress (used by automation)
rem
rem  Idempotent: safe to re-run at any time.
rem ============================================================================
setlocal enableextensions
cd /d "%~dp0"

set "PROBE=import sounddevice,onnxruntime,keyboard,pystray,requests,numpy,PIL,pyperclip,dotenv"
set "VENVPY=.venv\Scripts\python.exe"

rem ---- argument parsing --------------------------------------------------
rem Positional (%~1 / %~2) parsing meant flag ORDER changed behaviour silently:
rem `setup.bat --yes build` ran the guided INSTALL and threw "build" away, and
rem `--with-key` only registered in the second slot. Scan every argument instead:
rem flags anywhere, first non-flag is the command, second is its sub-argument.
set "CMD="
set "SUB="
set "YES="
set "WITHKEY="

:parseargs
if "%~1"=="" goto parsed
if /i "%~1"=="--yes"      goto arg_yes
if /i "%~1"=="-y"         goto arg_yes
if /i "%~1"=="--with-key" goto arg_withkey
if not defined CMD goto arg_cmd
if not defined SUB goto arg_sub
shift
goto parseargs

:arg_yes
set "YES=--yes"
shift
goto parseargs

:arg_withkey
set "WITHKEY=1"
shift
goto parseargs

:arg_cmd
set "CMD=%~1"
shift
goto parseargs

:arg_sub
set "SUB=%~1"
shift
goto parseargs

:parsed
rem --yes also means "never block on a prompt", so an unattended run cannot hang
rem on the Python-download question the way it used to.
if defined YES set "QF_NOPAUSE=1"

rem "auto" is the pre-consolidation name for "repair"; kept so an old run.bat,
rem a stale desktop shortcut, or a half-updated checkout still works.
if /i "%CMD%"=="auto" set "CMD=repair"

if /i "%CMD%"=="help"    goto usage
if /i "%CMD%"=="--help"  goto usage
if /i "%CMD%"=="-h"      goto usage
if /i "%CMD%"=="/?"      goto usage
if /i "%CMD%"=="repair"  goto repair
if /i "%CMD%"=="build"   goto build
if /i "%CMD%"=="offline" goto offline
if /i "%CMD%"=="keys"    goto keys
if /i "%CMD%"==""        goto install

echo Unknown command "%CMD%".
echo.
goto usage

rem ---------------------------------------------------------------- usage ----
:usage
echo QuietFlow setup
echo.
echo   setup.bat            Guided install ^(start here on a new machine^)
echo   setup.bat repair     Rebuild the Python environment, no questions
echo   setup.bat build      Compile QuietFlow.exe ^(no key baked in^)
echo     ... build --with-key   bake .env into the exe ^(extractable - keep private^)
echo   setup.bat offline    Set up offline speech-to-text models
echo   setup.bat keys       Sync API keys from your GitHub account
echo   setup.bat help       This list
echo.
echo   Add --yes to skip prompts.
echo.
exit /b 0

rem -------------------------------------------------------------- install ----
:install
echo === QuietFlow install ===
call :needpy
if errorlevel 1 exit /b 1
call :needvenv
if errorlevel 1 exit /b 1

echo Installing dependencies...
"%VENVPY%" -m pip install -r requirements.txt
if errorlevel 1 echo WARNING: some dependencies failed - the self-check below will say which.

rem Interactive minimal setup (online vs offline, engine/model, API key), then a
rem self-check that proves the chosen mode actually runs before we call it done.
"%VENVPY%" -m app.install configure %YES%
"%VENVPY%" -m app.install selfcheck
set "CHECK=%errorlevel%"

echo.
if "%CHECK%"=="0" (
    echo Install OK.
    echo   - Run it:            run.bat
    echo   - Build the app:     setup.bat build   then double-click QuietFlow.exe
) else (
    echo Setup finished with issues - see the self-check above. Re-run setup.bat to fix.
)
call :maybepause
exit /b %CHECK%

rem --------------------------------------------------------------- repair ----
:repair
rem Silent path used by run.bat when the venv is missing or broken. No prompts,
rem no interactive configure - just make the environment importable again.
call :needpy
if errorlevel 1 exit /b 1
call :needvenv
if errorlevel 1 exit /b 1
"%VENVPY%" -m pip install -r requirements.txt >nul
"%VENVPY%" -c "%PROBE%" >nul 2>nul
if errorlevel 1 (
    echo Repair failed - dependencies still missing. Run: setup.bat
    call :maybepause
    exit /b 1
)
exit /b 0

rem ---------------------------------------------------------------- build ----
:build
echo === Building QuietFlow.exe ===
call :needpy
if errorlevel 1 exit /b 1
call :needvenv
if errorlevel 1 exit /b 1

echo Installing PyInstaller...
"%VENVPY%" -m pip install --upgrade pyinstaller
if errorlevel 1 (
    echo Could not install PyInstaller.
    call :maybepause
    exit /b 1
)

rem Key baking is now OPT-IN via:  setup.bat build --with-key
rem
rem It used to be automatic, which meant every QuietFlow.exe carried a live,
rem extractable API key - `strings QuietFlow.exe` is enough to recover it. That
rem was the only way to get a key onto a second machine. It no longer is: the app
rem pulls keys from your private gist on first run (setup.bat keys), so the
rem default build now ships clean and still works everywhere you are signed in.
set "ADDENV="
if defined WITHKEY if exist .env set ADDENV=--add-data ".env;."
if defined ADDENV (
    echo.
    echo   *** Embedding .env into the build. ***
    echo   A baked-in key can be extracted from the binary with a hex editor.
    echo   Keep this exe private, and never attach it to a release.
    echo.
) else (
    echo Building without an embedded key ^(the app syncs keys itself^).
)

echo Compiling QuietFlow.exe ^(no console window^)...
"%VENVPY%" -m PyInstaller --clean --noconfirm --onefile --noconsole %ADDENV% --name QuietFlow launcher.py
if errorlevel 1 (
    echo Build failed - see the PyInstaller output above.
    call :maybepause
    exit /b 1
)

copy /y dist\QuietFlow.exe QuietFlow.exe >nul
if errorlevel 1 (
    echo Could not copy the exe. Is QuietFlow still running? Quit it and rebuild.
    call :maybepause
    exit /b 1
)
echo.
echo Done. QuietFlow.exe is in this folder.
echo   Right-click the tray icon -^> "Start with Windows" to launch at login.
call :maybepause
exit /b 0

rem -------------------------------------------------------------- offline ----
:offline
call :needvenv
if errorlevel 1 exit /b 1
"%VENVPY%" -m app.offline_setup
set "RC=%errorlevel%"
call :maybepause
exit /b %RC%

rem ----------------------------------------------------------------- keys ----
:keys
call :needvenv
if errorlevel 1 exit /b 1
"%VENVPY%" -m app.secrets %SUB%
set "RC=%errorlevel%"
call :maybepause
exit /b %RC%

rem ============================== helpers =====================================

:maybepause
if not defined QF_NOPAUSE pause
exit /b 0

rem Ensure PYEXE points at a usable Python 3.10+, offering to install one if not.
:needpy
set "PYEXE="
call :findpy
if defined PYEXE goto :needpy_ok

echo.
echo Could not find Python 3.10+ on this PC.
if defined YES goto :needpy_fail
if defined QF_NOPAUSE goto :needpy_fail
echo QuietFlow can download and install the official Python 3.12 build for you
echo now ^(about 30 MB, per-user, no admin rights needed^).
set "GETPY=y"
set /p "GETPY=Download and install Python now? [Y/n] "
if /i "%GETPY%"=="n" goto :needpy_fail
call :getpy
call :findpy
if defined PYEXE goto :needpy_ok

:needpy_fail
echo.
echo Still no usable Python 3.10+. Fastest ways to get one:
echo   - winget:  winget install -e --id Python.Python.3.12
echo   - or https://python.org  ^(tick "Add python.exe to PATH"^)
echo Then re-run setup.bat.
echo.
call :maybepause
exit /b 1

:needpy_ok
echo Using Python: %PYEXE%
exit /b 0

rem Ensure .venv exists and can import the runtime deps; rebuild it if not.
:needvenv
call :venvok
if not errorlevel 1 exit /b 0
if not defined PYEXE call :needpy
if not defined PYEXE exit /b 1
echo Creating / repairing the virtual environment...
if exist .venv rmdir /s /q .venv
"%PYEXE%" -m venv .venv
if errorlevel 1 (
    echo Failed to create the virtual environment.
    call :maybepause
    exit /b 1
)
"%VENVPY%" -m pip install --upgrade pip >nul
exit /b 0

:venvok
if not exist "%VENVPY%" exit /b 1
"%VENVPY%" -c "%PROBE%" >nul 2>nul
exit /b %errorlevel%

rem Best-effort per-user Python install; never fatal. On failure we fall through
rem and :findpy simply finds nothing, so the caller prints manual instructions.
:getpy
echo.
echo Downloading the official Python installer...
set "PYGETVER=3.12.7"
set "PYGETURL=https://www.python.org/ftp/python/%PYGETVER%/python-%PYGETVER%-amd64.exe"
set "PYGETTMP=%TEMP%\quietflow-python-installer.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri '%PYGETURL%' -OutFile '%PYGETTMP%' -UseBasicParsing } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 (
    echo Download failed - check your internet connection.
    exit /b 0
)
echo Running the installer ^(per-user, adds Python to PATH^)...
"%PYGETTMP%" /passive InstallAllUsers=0 PrependPath=1 Include_test=0
del /q "%PYGETTMP%" >nul 2>nul
exit /b 0

:findpy
for %%V in (-3.13 -3.12 -3.11 -3.10 -3) do (
    if not defined PYEXE for /f "delims=" %%i in ('py %%V -c "import sys;print(sys.executable)" 2^>nul') do call :checkpy "%%i"
)
if not defined PYEXE for /f "delims=" %%i in ('where python 2^>nul') do if not defined PYEXE call :checkpy "%%i"
if not defined PYEXE for /f "delims=" %%i in ('where python3 2^>nul') do if not defined PYEXE call :checkpy "%%i"
if not defined PYEXE if defined PYTHON call :checkpy "%PYTHON%"
if not defined PYEXE for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PYEXE call :checkpy "%%d\python.exe"
if not defined PYEXE for /d %%d in ("C:\Python3*") do if not defined PYEXE call :checkpy "%%d\python.exe"
if not defined PYEXE for /d %%d in ("C:\Program Files\Python3*") do if not defined PYEXE call :checkpy "%%d\python.exe"
exit /b 0

:checkpy
if defined PYEXE exit /b 0
set "cand=%~1"
if not exist "%cand%" exit /b 0
"%cand%" -c "import sys,venv; assert sys.version_info[:2]>=(3,10)" >nul 2>nul
if not errorlevel 1 set "PYEXE=%cand%"
exit /b 0
