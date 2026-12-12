@echo off
setlocal EnableExtensions
title tradebot tools - simulated money only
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

rem If arguments were given, e.g.  tools.bat montecarlo --runs 100 , just run them.
if not "%~1"=="" (
    "%VPY%" run.py %*
    goto :end
)

rem ---------------------------------------------------------------------- main menu
:menu
cls
echo ==================================================
echo    tradebot  -  real orders are locked in config.toml
echo ==================================================
echo.
echo    TESTING ON PAST / SIMULATED PRICES
echo    1. Backtest one strategy
echo    2. Compare all strategies
echo    3. Monte Carlo test (many markets)
echo    4. List strategies
echo    5. Download real BTC price history
echo    O. Optimize strategies on real BTC/ETH/DOGE history (a few minutes)
echo.
echo    ROBINHOOD CONNECTION
echo    K. Set up Robinhood API key
echo    T. Test Robinhood connection
echo.
echo    DASHBOARD AND SCHEDULED BOTS (start.bat opens it)
echo    X. Shut down the background dashboard and its bots
echo.
echo    OTHER
echo    6. Edit settings (config.toml)
echo    7. Open results folder
echo    8. Run self-checks
echo    9. Reinstall libraries
echo    Q. Quit
echo.
set "CH="
set /p "CH=Choose an option: "
if /i "%CH%"=="1" goto :backtest
if /i "%CH%"=="2" goto :compare
if /i "%CH%"=="3" goto :montecarlo
if /i "%CH%"=="4" goto :list
if /i "%CH%"=="5" goto :download
if /i "%CH%"=="6" goto :settings
if /i "%CH%"=="7" goto :results
if /i "%CH%"=="8" goto :selftest
if /i "%CH%"=="9" goto :reinstall
if /i "%CH%"=="K" goto :rh_keygen
if /i "%CH%"=="T" goto :stop_bg
echo.
"%VPY%" run.py stop
goto :pause_menu

:rh_test
if /i "%CH%"=="O" goto :optimize
if /i "%CH%"=="X" goto :stop_bg
if /i "%CH%"=="Q" goto :end
goto :menu

rem ------------------------------------------------------------------------ actions
:backtest
echo.
"%VPY%" run.py list
echo.
set "S="
set /p "S=Strategy name [Enter = the one set in config.toml]: "
call :ask_data
set "ARGS=backtest"
if defined S set "ARGS=%ARGS% -s %S%"
if defined DATAARG (
    set "ARGS=%ARGS% %DATAARG%"
) else (
    call :ask_seed
)
if defined SEEDARG set "ARGS=%ARGS% %SEEDARG%"
echo.
"%VPY%" run.py %ARGS%
goto :pause_menu

:compare
call :ask_data
set "ARGS=compare"
if defined DATAARG (
    set "ARGS=%ARGS% %DATAARG%"
) else (
    call :ask_seed
)
if defined SEEDARG set "ARGS=%ARGS% %SEEDARG%"
echo.
"%VPY%" run.py %ARGS%
goto :pause_menu

:montecarlo
set "RUNS="
set /p "RUNS=How many markets to test [Enter = 200]: "
if not defined RUNS set "RUNS=200"
call :ask_data
echo.
"%VPY%" run.py montecarlo --runs %RUNS% %DATAARG%
goto :pause_menu

:list
echo.
"%VPY%" run.py list
goto :pause_menu

:download
echo.
echo Downloads public price candles - no account or API key needed.
echo Tip: if you're in the US and binance fails, try binanceus.
echo.
"%VPY%" -c "import ccxt" >nul 2>&1
if errorlevel 1 (
    echo Installing the ccxt library...
    "%VPY%" -m pip install ccxt --quiet
)
set "EXCH="
set /p "EXCH=Exchange [Enter = binance]: "
if not defined EXCH set "EXCH=binance"
set "SINCE="
set /p "SINCE=Start date YYYY-MM-DD [Enter = 2022-01-01]: "
if not defined SINCE set "SINCE=2022-01-01"
echo.
"%VPY%" run.py download --exchange %EXCH% --symbol BTC/USDT --timeframe 1h --since %SINCE% --out "%REALDATA%"
goto :pause_menu

:settings
start "" notepad "config.toml"
goto :menu

:results
if not exist "results" mkdir "results"
start "" "results"
goto :menu

:selftest
echo.
"%VPY%" -m pytest -q tests
goto :pause_menu

:reinstall
echo.
"%VPY%" -m pip install -r requirements.txt
goto :pause_menu

rem ----------------------------------------------------------- robinhood connection
:rh_keygen
echo.
"%VPY%" run.py rh-keygen
echo.
set "R="
set /p "R=Open the .env file in Notepad now to paste your API key? (y/N): "
if /i "%R%"=="y" start "" notepad ".env"
goto :pause_menu

:rh_test
echo.
"%VPY%" run.py rh-test
goto :pause_menu

rem --------------------------------------------------------------------- optimizer
:optimize
echo.
set "RT="
set /p "RT=Cost of a buy+sell as a decimal [Enter = 0.019 for Robinhood's ~1.9%%]: "
if not defined RT set "RT=0.019"
echo.
"%VPY%" run.py optimize --round-trip %RT%
goto :pause_menu

rem ------------------------------------------------------------------------ helpers
:ask_data
set "DATAARG="
if not exist "%REALDATA%" goto :eof
set "R="
set /p "R=Use the real BTC history you downloaded? (y/N): "
if /i "%R%"=="y" set "DATAARG=--csv %REALDATA%"
goto :eof

:ask_seed
set "SEEDARG="
set "SEED="
set /p "SEED=Simulated market number [Enter = 42]: "
if defined SEED set "SEEDARG=--seed %SEED%"
goto :eof

:pause_menu
echo.
pause
goto :menu

rem ------------------------------------------------------------------------- errors
:no_python
echo.
echo Could not find Python 3.11 or newer on this computer.
echo.
echo  1. Download it from https://www.python.org/downloads/
echo  2. On the first installer screen, tick "Add python.exe to PATH"
echo  3. Run tools.bat again
goto :fail

:fail_venv
echo.
echo Could not create the Python environment. Try running tools.bat again;
echo if it keeps failing, delete the .venv folder and retry.
goto :fail

:fail_pip
echo.
echo Installing libraries failed - see the messages above.
echo Check your internet connection, then run tools.bat again.
goto :fail

:fail
echo.
pause
popd
exit /b 1

:end
popd
endlocal
