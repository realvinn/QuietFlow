@echo off
rem ============================================================================
rem  QuietFlow - the ONE run file.
rem
rem     run.bat          Start QuietFlow. A mic icon appears in the system tray.
rem     run.bat debug    Same, but in a console so you can watch the logs.
rem     run.bat admin    Same, but elevated (for typing into administrator apps).
rem     run.bat help     This list.
rem
rem  Self-healing: if the Python environment is missing or broken it is repaired
rem  before launching, so this keeps working after a Python upgrade or a moved
rem  folder. Replaces the old run.bat + run_debug.bat pair.
rem ============================================================================
setlocal enableextensions
cd /d "%~dp0"

if /i "%~1"=="help"   goto usage
if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h"     goto usage
if /i "%~1"=="/?"     goto usage

rem An unrecognised argument must not be silently ignored: `run.bat dbug` used to
rem launch the normal windowed app, so a typo looked like "debug mode shows no logs".
set "DEBUG="
set "ADMIN="
if /i "%~1"=="debug" set "DEBUG=1"
if /i "%~1"=="admin" set "ADMIN=1"
if not defined DEBUG if not defined ADMIN if not "%~1"=="" (
    echo Unknown option "%~1".
    echo.
    goto usage
)

rem Windows refuses to let a normal-privilege app type into a window owned by an
rem ADMINISTRATOR process (UIPI). Dictation then silently does nothing in that one
rem app while working everywhere else. Matching its privilege level is the fix.
if defined ADMIN (
    echo Relaunching QuietFlow as administrator...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "Start-Process -Verb RunAs -FilePath '%~dp0run.bat'"
    exit /b 0
)

rem A missing pythonw.exe or an unimportable dependency both mean "not runnable".
rem Probe for the interpreter the chosen mode will actually use: a debug run needs
rem python.exe, a normal run needs pythonw.exe, and a venv can be missing one.
if defined DEBUG (
    set "LAUNCHER=.venv\Scripts\python.exe"
) else (
    set "LAUNCHER=.venv\Scripts\pythonw.exe"
)
if not exist "%LAUNCHER%" goto repair
.venv\Scripts\python.exe -c "import sounddevice,onnxruntime,keyboard,pystray,requests,numpy,PIL,pyperclip,dotenv" >nul 2>nul
if errorlevel 1 goto repair
goto launch

:repair
echo QuietFlow: Python environment missing or broken - repairing...
call setup.bat repair
if errorlevel 1 (
    echo Could not repair automatically. Run:  setup.bat
    exit /b 1
)

:launch
if defined DEBUG goto launch_debug
rem `start ""` hands off to pythonw and returns immediately, so the console window
rem this batch file ran in does not linger behind the tray app.
start "" "%LAUNCHER%" main.py
exit /b 0

:launch_debug
rem Deliberately NOT inside an if(...) block: %errorlevel% in a parenthesised block
rem is expanded when the block is parsed, i.e. before python has even run, so it
rem would always report the previous command's code.
.venv\Scripts\python.exe main.py
set "RC=%errorlevel%"
echo.
echo QuietFlow exited with code %RC%.
pause
exit /b %RC%

:usage
echo QuietFlow
echo.
echo   run.bat          Start QuietFlow ^(tray icon, no console^)
echo   run.bat debug    Start with a console so you can read the logs
echo   run.bat admin    Start elevated - needed to type into apps that
echo                    themselves run as administrator ^(Windows blocks it otherwise^)
echo   run.bat help     This list
echo.
echo   First time on this machine?  Run  setup.bat  first.
echo.
exit /b 0
