@echo off
REM llama-status.cmd - cmd wrapper around status.ps1.
REM
REM Convenience double-click entry point for the same health check
REM status.ps1 already provides (GPU memory, port 8080 listening, log
REM tail, live /health check). Run locally on the PC.

setlocal

set "SCRIPT_DIR=%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%status.ps1"

endlocal
