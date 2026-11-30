@echo off
setlocal
set "market="
if /I "%~1"=="KR" set "market=KR"
if /I "%~1"=="US" set "market=US"
set "marketRetry="
if /I "%~2"=="--force" set "marketRetry=--force"
if defined market if "%~2"=="" goto run
if defined market if defined marketRetry if "%~3"=="" goto run
echo Usage: market_update.bat KR or US [--force] 1>&2
exit /b 1
:run
rem Run the POSIX pipeline in WSL using its Linux-native project checkout.
if not defined WHALE_WSL_ROOT (
    echo Set WHALE_WSL_ROOT to the absolute WSL project directory. 1>&2
    exit /b 1
)
wsl.exe --cd "%WHALE_WSL_ROOT%" --exec python3 -m private_accounts.market_batch "%market%" %marketRetry%
exit /b %ERRORLEVEL%
