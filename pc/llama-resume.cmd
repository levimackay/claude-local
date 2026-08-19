@echo off
REM llama-resume.cmd - game mode off: restart llama-server and wait for it
REM to come back up.
REM
REM Runs the scheduled task (register-task.ps1's default TaskName is
REM "llama-server") and polls /health with curl.exe until it answers OK or
REM 90 seconds pass. Run locally on the PC after closing the game.

setlocal enabledelayedexpansion

set "TASK_NAME=llama-server"
set "HEALTH_URL=http://100.68.16.117:8080/health"
set "MAX_WAIT_SECONDS=90"

echo Starting scheduled task "%TASK_NAME%"...
schtasks /Run /TN "%TASK_NAME%"
if not %errorlevel%==0 (
  echo ERROR: could not start task "%TASK_NAME%". Is it registered? See register-task.ps1.
  exit /b 1
)

echo Waiting for %HEALTH_URL% to come up (up to %MAX_WAIT_SECONDS%s)...

set /a WAITED=0
:pollloop
curl.exe -s -m 3 -o nul -w "%%{http_code}" "%HEALTH_URL%" > "%TEMP%\llama-health-code.txt" 2>nul
set /p HEALTH_CODE=<"%TEMP%\llama-health-code.txt"
del "%TEMP%\llama-health-code.txt" >nul 2>nul

if "%HEALTH_CODE%"=="200" (
  echo.
  echo llama-server is up after %WAITED%s. Game mode OFF.
  goto :done
)

if %WAITED% geq %MAX_WAIT_SECONDS% (
  echo.
  echo TIMEOUT after %MAX_WAIT_SECONDS%s: %HEALTH_URL% never returned 200.
  echo Check the log: C:\llama\logs\server.log ^(or run status.ps1^)
  exit /b 1
)

<nul set /p "=."
timeout /t 3 /nobreak >nul
set /a WAITED+=3
goto :pollloop

:done
endlocal
