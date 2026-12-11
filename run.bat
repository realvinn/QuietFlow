@echo off
rem SQF launcher. "run.bat" starts it with no console window; "run.bat debug" keeps a console with the log.
setlocal
set "HERE=%~dp0"
if not exist "%HERE%.venv\Scripts\pythonw.exe" (
  echo First run: creating the environment...
  py -3 -m venv "%HERE%.venv" || python -m venv "%HERE%.venv" || (echo Python 3.10+ is needed & exit /b 1)
  "%HERE%.venv\Scripts\python.exe" -m pip install --quiet -r "%HERE%requirements.txt" || (echo pip install failed & exit /b 1)
)
if /i "%~1"=="debug" (
  "%HERE%.venv\Scripts\python.exe" -m sqf --debug
) else if /i "%~1"=="" (
  start "" "%HERE%.venv\Scripts\pythonw.exe" "%HERE%sqf.pyw"
) else (
  "%HERE%.venv\Scripts\python.exe" -m sqf %*
)
