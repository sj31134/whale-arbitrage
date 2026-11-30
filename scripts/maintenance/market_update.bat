@echo off
setlocal
if /I "%~1"=="KR" goto run
if /I "%~1"=="US" goto run
echo Usage: market_update.bat KR or US
exit /b 1
:run
rem Run the POSIX pipeline in WSL using its Linux-native project checkout.
if not defined WHALE_WSL_ROOT exit /b 1
wsl.exe --cd "%WHALE_WSL_ROOT%" python3 -m private_accounts.market_batch %~1
exit /b %ERRORLEVEL%
