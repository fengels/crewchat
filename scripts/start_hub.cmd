@echo off
rem Starts the crewchat bridge for the project in the current folder as its own
rem minimized window, unless one is already running. Close the window "crewchat bridge" to stop it.
rem Usage (from your project folder): path\to\crewchat\scripts\start_hub.cmd
setlocal
for %%I in ("%~dp0..") do set "CREWCHAT_HOME=%%~fI"
set "PYTHONPATH=%CREWCHAT_HOME%;%PYTHONPATH%"
python -m crewchat history -n 1 >nul 2>&1
if not errorlevel 1 (
  echo crewchat: bridge already running
  exit /b 0
)
start "crewchat bridge" /min python -m crewchat hub %*
echo crewchat: bridge started, open the page shown in the window "crewchat bridge"
exit /b 0
