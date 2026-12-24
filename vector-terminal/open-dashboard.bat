@echo off
setlocal
set "server=%~dp0serve_dashboard.py"
set "runtime=%~dp0..\.venv\Scripts\python.exe"
if exist "%runtime%" (
    "%runtime%" -B "%server%"
) else (
    python -B "%server%"
)
if errorlevel 1 pause
