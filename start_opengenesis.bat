@echo off
chcp 65001 >nul
echo === OpenGenesis Launcher ===
set "PYTHONPATH=%~dp0engine"
echo Starting backend server...
start "OpenGenesis Backend" cmd /k "python -m api.main"
timeout /t 3 /nobreak >nul
echo Opening frontend in browser...
start http://127.0.0.1:8000/static/index.html
echo Done. Do not close backend window while running.
pause
