@echo off
setlocal
cd /d "%~dp0"
if not exist ".env" copy /Y ".env.example" ".env" >nul
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 goto fail
)
if not exist ".venv\installed-pilot.txt" (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto fail
  echo installed>".venv\installed-pilot.txt"
)
".venv\Scripts\python.exe" launch.py --port 8000
if errorlevel 1 goto fail
exit /b 0
:fail
echo Check Python 3.10 or newer, setup internet, and whether port 8000 is already in use.
pause
exit /b 1
