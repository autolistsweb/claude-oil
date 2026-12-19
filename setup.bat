@echo off
setlocal EnableDelayedExpansion
title Spider Swarm - bootstrap
rem ============================================================
rem  Spider Swarm installer bootstrap.
rem  Download THIS ONE file, double-click it, and it:
rem   1. checks for Git, Python 3 and MetaTrader 4
rem   2. downloads the whole project from GitHub
rem   3. installs the MT4 EA + harvest script
rem   4. installs dependencies (numpy)
rem   5. creates a desktop icon "Spider Swarm"
rem  Nothing here touches real money. Default = demo / paper.
rem ============================================================

set "REPO=https://github.com/autolistsweb/Claude-spider-trade.git"
set "INSTALL=%LOCALAPPDATA%\SpiderSwarm"
set "PROJ=%INSTALL%\Claude-spider-trade"

echo.
echo  [Spider Swarm] installer
echo  ------------------------
echo.

rem ---------- 1. prerequisites ---------------------------------------
where python >nul 2>&1
if errorlevel 1 (
    echo  Python 3 not found. Downloading and installing silently...
    curl -sSL -o "%TEMP%\python-setup.exe" https://www.python.org/ftp/python/3.13.0/python-3.13.0-amd64.exe
    "%TEMP%\python-setup.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1
)
where git >nul 2>&1
if errorlevel 1 (
    echo  Git not found. Please install it from https://git-scm.com/download/win and run this again.
    pause
    exit /b 1
)

rem ---------- 2. download the project ---------------------------------
echo  Downloading Spider Swarm from GitHub...
if exist "%INSTALL%" rmdir /s /q "%INSTALL%"
mkdir "%INSTALL%" 2>nul
git clone --depth 1 "%REPO%" "%PROJ%" >nul 2>&1
if not exist "%PROJ%\brain\swarm.py" (
    echo  Download failed. Check your internet and that the repo is public.
    echo  Repo: %REPO%
    pause
    exit /b 1
)
echo  Downloaded into %PROJ%
echo.

rem ---------- 3. python dependencies ----------------------------------
echo  Installing Python dependencies (numpy)...
python -m pip install --quiet --user -r "%PROJ%\requirements.txt" 2>nul
python -c "import numpy" >nul 2>&1
if errorlevel 1 (
    echo  numpy install failed - retry when online.
) else (
    echo  numpy ready.
)
echo.

rem ---------- 4. MetaTrader -------------------------------------------
echo  Searching for MetaTrader 4 data folders...
set "MT4="
for /d %%D in ("%APPDATA%\MetaQuotes\Terminal\*") do (
    if exist "%%D\MQL4\Experts" (
        if not defined MT4 set "MT4=%%D"
    )
)
if defined MT4 (
    echo  Found terminal at !MT4!
    copy /y "%PROJ%\mt4\SpiderSwarm.mq4" "!MT4!\MQL4\Experts\" >nul 2>&1
    copy /y "%PROJ%\mt4\SpiderSwarm.ex4" "!MT4!\MQL4\Experts\" >nul 2>&1
    copy /y "%PROJ%\mt4\SpiderHarvest.mq4" "!MT4!\MQL4\Scripts\" >nul 2>&1
    copy /y "%PROJ%\mt4\SpiderHarvest.ex4" "!MT4!\MQL4\Scripts\" >nul 2>&1
    echo  EA and harvest script installed into your MT4 folder.
    echo  In MT4: Navigator - right-click Expert Advisors - Refresh,
    echo  then drag "SpiderSwarm" onto your GOLD chart and your OIL chart.
    echo.
) else (
    echo  No MetaTrader 4 folder found under %APPDATA%\MetaQuotes\Terminal.
    echo  Install MetaTrader 4, log in once, then run setup.bat again.
    echo.
)

rem point the config at this terminal's Files folder
if defined MT4 (
    python "%PROJ%\brain\config_mt4.py" "!MT4!\MQL4\Files" "%PROJ%\swarm_config.json" >nul 2>&1
    echo  Config pointed at this MT4 terminal's Files folder.
)
echo.

rem ---------- 5. desktop icon -----------------------------------------
echo  Creating desktop icon...
(
echo @echo off
echo title Spider Swarm
echo cd /d "%PROJ%\brain"
echo python bridge.py
echo pause
)> "%PROJ%\brain\Run_Swarm.bat"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Spider Swarm.lnk');" ^
    "$s.TargetPath='%PROJ%\brain\Run_Swarm.bat';" ^
    "$s.WorkingDirectory='%PROJ%\brain';" ^
    "$s.Save()" 2>nul

echo  Done.
echo.
echo  NEXT STEPS
echo   1. MT4 -^> Navigator -^> Scripts -^> SpiderHarvest  (exports bar history)
echo   2. MT4 -^> attach SpiderSwarm to GOLD and OIL charts
echo   3. Double-click the Spider Swarm desktop icon to run the spiders
echo   4. GUI:  python "%PROJ%\brain\gui.py"
echo.
echo  DEMO / PAPER ONLY until you change InAllowLive after proof.
echo.
pause
