@echo off
rem Double-click to set Henkan up: gets Python if the PC has none, then opens Henkan Setup, which
rem installs the Python packages, the VC++ 2008 runtime the DBTool needs, finds the devkit and makes
rem the shortcuts.
setlocal
cd /d "%~dp0"
set "PYURL=https://www.python.org/ftp/python/3.13.11/python-3.13.11-amd64.exe"

call :findpy
if defined PY goto setup

echo Henkan needs Python 3, and this PC doesn't have it (or Windows can't find it).
echo.
choice /c YN /m "Download and install Python 3.13 from python.org now (just for you, no admin needed)"
if errorlevel 2 goto nopython

where winget >nul 2>nul
if not errorlevel 1 (
    echo Installing Python with winget...
    winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements
    call :findpy
    if defined PY goto setup
)

echo Downloading the Python installer...
set "PYEXE=%TEMP%\henkan-python-setup.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing -Uri '%PYURL%' -OutFile '%PYEXE%'"
if not exist "%PYEXE%" goto nodownload
echo Installing Python (a minute or two)...
"%PYEXE%" /quiet InstallAllUsers=0 PrependPath=1 Include_tcltk=1 Include_pip=1 Include_launcher=1 Include_test=0
del "%PYEXE%" >nul 2>nul
call :findpy
if defined PY goto setup
goto nopython

:setup
echo Opening Henkan Setup...
%PY% "%~dp0installer.py" %*
exit /b %errorlevel%

rem ---- find a real Python: PATH, the py launcher, then the per-user install folder (PATH is not
rem      refreshed in this window right after installing)
:findpy
set "PY="
for /f "delims=" %%p in ('where python 2^>nul') do if not defined PY call :trypy "%%p"
if not defined PY (
    py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
)
if not defined PY for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PY call :trypy "%%d\python.exe"
if not defined PY for /d %%d in ("%ProgramFiles%\Python3*") do if not defined PY call :trypy "%%d\python.exe"
exit /b 0

:trypy
rem the Microsoft Store's "python" stand-in is on PATH even with no Python installed
if not exist "%~1" exit /b 0
"%~1" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY="%~1""
exit /b 0

:nodownload
echo.
echo The download failed (no internet?). Install Python from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH"), then double-click "Install Henkan.bat" again.
pause
exit /b 1

:nopython
echo.
echo Install Python 3 from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
echo then double-click "Install Henkan.bat" again.
pause
exit /b 1
