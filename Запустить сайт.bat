@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PYEXE="
set "PYARG="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PYEXE (
  if exist "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" (
    set "PYEXE=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
    set "PYARG=-3"
  )
)
if not defined PYEXE (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    echo %%P | find /i "WindowsApps" >nul
    if errorlevel 1 if not defined PYEXE set "PYEXE=%%P"
  )
)
if not defined PYEXE (
  echo Python 3.10+ not found. Install it from https://www.python.org/downloads/
  pause
  exit /b 1
)

cd /d "%~dp0hotel-is"
start "HotelIS server" /min cmd /d /c ""%PYEXE%" %PYARG% main.py web"
timeout /t 3 /nobreak >nul
start "" http://127.0.0.1:8000/
echo Site opened: http://127.0.0.1:8000/
echo To stop the server, close the minimized "HotelIS server" window.
pause
