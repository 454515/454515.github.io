@echo off
rem Run the local jc GUI (no repackaging needed). Double-click this file.
rem Keep this window open; close the jc window when done.
cd /d "%~dp0\.."
echo Starting local jc ...
".\.venv\Scripts\python.exe" ".\src\app.py" > run_local.log 2>&1
echo.
echo Exit code: %errorlevel%
if not "%errorlevel%"=="0" (
    echo FAILED to start. Error details are in run_local.log
    echo (in the project root folder). Send that file to Claude.
)
echo.
pause
