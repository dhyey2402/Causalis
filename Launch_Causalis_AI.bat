@echo off
setlocal
cd /d "%~dp0"
echo Launching CAUSALIS — Urban Decision Intelligence ^& Traffic Simulation Platform...
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 launch.py %*
) else (
  python launch.py %*
)
if %errorlevel% neq 0 (
  echo.
  echo Launch failed with exit code %errorlevel%.
  echo Ensure Python 3.10+ is installed and dependencies from requirements.txt are available.
  pause
)
