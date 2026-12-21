@echo off
rem Startet den agentchat-Hub im Hauptordner als eigenes, minimiertes Fenster,
rem falls er noch nicht laeuft. Das Fenster "agentchat hub" schliessen beendet ihn.
setlocal
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
set "HUB_URL=http://127.0.0.1:8765/"
python -c "import urllib.request; urllib.request.urlopen('%HUB_URL%history?n=1', timeout=1)" >nul 2>&1
if not errorlevel 1 (
  echo agentchat: Hub laeuft bereits auf %HUB_URL%
  exit /b 0
)
start "agentchat hub" /min /d "%ROOT%" python tools\agentchat\hub.py
echo agentchat: Hub gestartet auf %HUB_URL%
exit /b 0
