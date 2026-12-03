@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -c "import django, taverngym, PIL" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install --no-index --disable-pip-version-check --find-links "%~dp0wheels" -r requirements.txt
    if errorlevel 1 goto failed
)
echo Open http://127.0.0.1:8767 in your browser.
".venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8767 --noreload
if errorlevel 1 goto failed
exit /b

:failed
echo Startup failed. Check Python 3.12 x64 and port 8767.
pause
exit /b 1
