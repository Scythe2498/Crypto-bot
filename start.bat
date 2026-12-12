@echo off
setlocal EnableExtensions
title Crypto Paper Trader - simulated money only
pushd "%~dp0"

set "VENV=.venv"
set "VPY=%VENV%\Scripts\python.exe"
set "MARKER=%VENV%\setup_complete.txt"
set "REALDATA=data\BTC_USDT_1h.csv"

if exist "%MARKER%" goto :ready

rem ---------------------------------------------------------------- first-time setup
echo.
echo First-time setup: looking for Python 3.11 or newer...
set "PY="
for %%C in ("py -3" "python" "python3") do (
    if not defined PY (
        %%~C -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=%%~C"
    )
)
if not defined PY goto :no_python
echo Found Python: %PY%

if not exist "%VPY%" (
    echo Creating a private Python environment in the .venv folder...
    %PY% -m venv "%VENV%"
    if errorlevel 1 goto :fail_venv
)

echo Installing libraries - this takes a minute or two the first time...
"%VPY%" -m pip install --upgrade pip --quiet
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 goto :fail_pip

echo done> "%MARKER%"
echo.
echo Setup complete.
timeout /t 2 >nul

:ready
rem Make sure newer libraries are present (added when live paper trading arrived)
"%VPY%" -c "import cryptography, pyarrow" >nul 2>&1
if errorlevel 1 (
    echo Installing new libraries...
    "%VPY%" -m pip install -r requirements.txt --quiet
)

rem If arguments were given, e.g.  start.bat montecarlo --runs 100 , just run them.
if not "%~1"=="" (
    "%VPY%" run.py %*
    goto :end
)

rem ---------------------------------------------------------------------- dashboard
cls
echo ==================================================
echo    Crypto Paper Trader - SIMULATED MONEY ONLY
echo ==================================================
echo.
echo The dashboard opens in your web browser. It runs in the background,
echo so your scheduled bots keep trading after this window closes.
echo To shut it all down: Settings tab on the dashboard, or tools.bat option X.
echo.
"%VPY%" run.py open
if errorlevel 1 goto :fail
timeout /t 4 >nul
goto :end

rem ------------------------------------------------------------------------- errors
:no_python
echo.
echo Could not find Python 3.11 or newer on this computer.
echo.
echo  1. Download it from https://www.python.org/downloads/
echo  2. On the first installer screen, tick "Add python.exe to PATH"
echo  3. Run start.bat again
goto :fail

:fail_venv
echo.
echo Could not create the Python environment. Try running start.bat again;
echo if it keeps failing, delete the .venv folder and retry.
goto :fail

:fail_pip
echo.
echo Installing libraries failed - see the messages above.
echo Check your internet connection, then run start.bat again.
goto :fail

:fail
echo.
pause
popd
exit /b 1

:end
popd
endlocal
