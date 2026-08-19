@echo off
REM llama-pause.cmd - game mode: stop llama-server and free the GPU.
REM
REM Stops the scheduled task (so it does not immediately restart itself,
REM RestartCount=3 in register-task.ps1) and kills any running
REM llama-server.exe. Tolerant of either step failing if nothing is
REM running -- this is meant to be double-clicked before gaming, safe to
REM run even if the server is already stopped.
REM
REM Run locally on the PC (double-click, or from an elevated prompt).
REM TaskName must match register-task.ps1's default ("llama-server").

setlocal

set "TASK_NAME=llama-server"

echo Stopping scheduled task "%TASK_NAME%"...
schtasks /End /TN "%TASK_NAME%" >nul 2>nul
if %errorlevel%==0 (
  echo   task ended.
) else (
  echo   task was not running or does not exist, skipping.
)

echo Killing llama-server.exe (if running)...
taskkill /IM llama-server.exe /F >nul 2>nul
if %errorlevel%==0 (
  echo   llama-server.exe killed.
) else (
  echo   llama-server.exe was not running.
)

echo.
echo Game mode ON: llama-server is stopped, GPU is free. Run llama-resume.cmd when done gaming.

endlocal
