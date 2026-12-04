@echo off
set "ROOT=%~dp0"
cd /d "%ROOT%"
if exist "%ROOT%.venv\Scripts\python.exe" (
    "%ROOT%.venv\Scripts\python.exe" -m afk_core.cli %*
    goto :done
)
if exist "%ROOT%Game-AFK-OneDragon.exe" (
    "%ROOT%Game-AFK-OneDragon.exe" --cli %*
    goto :done
)
echo [Game-AFK-OneDragon] neither .venv nor Game-AFK-OneDragon.exe found.
pause
exit /b 1
:done
pause
