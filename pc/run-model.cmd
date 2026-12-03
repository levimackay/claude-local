@echo off
REM run-model.cmd - generic llama-server launcher.
REM
REM Part of the claude-local llama-server backend. Used directly by
REM run-qwen36.cmd for the primary model, and can be called by hand for the
REM fallback models named in the design spec (GLM-4.7-Flash, Devstral Small 2).
REM
REM Usage:
REM   run-model.cmd "C:\llama\models\some-model.gguf" some-alias
REM
REM Env overrides (all optional):
REM   N_CPU_MOE   default 16      passed to --n-cpu-moe
REM   CTX         default 65536   passed to -c
REM   HOST        default 100.68.16.117
REM   PORT        default 8080
REM   LLAMA_BIN   default C:\llama\bin-b12383\llama-server.exe (C:\llama\bin is the Aug build, kept for rollback)
REM   LOG_FILE    default C:\llama\logs\server.log
REM   EXTRA_ARGS  default (empty) appended verbatim to the llama-server
REM               command line, e.g. for one-off tuning flags without
REM               editing this file

setlocal enabledelayedexpansion

set "MODEL_PATH=%~1"
set "ALIAS=%~2"

if "%MODEL_PATH%"=="" (
  echo Usage: run-model.cmd "path\to\model.gguf" alias-name
  exit /b 1
)
if "%ALIAS%"=="" (
  echo Usage: run-model.cmd "path\to\model.gguf" alias-name
  exit /b 1
)

if not defined N_CPU_MOE set "N_CPU_MOE=16"
if not defined CTX set "CTX=65536"
if not defined HOST set "HOST=100.68.16.117"
if not defined PORT set "PORT=8080"
if not defined LLAMA_BIN set "LLAMA_BIN=C:\llama\bin-b12383\llama-server.exe"
if not defined LOG_FILE set "LOG_FILE=C:\llama\logs\server.log"
if not defined THINKING set "THINKING=0"
REM Qwen3.6 thinks before every answer unless the chat template is told not
REM to. Thinking costs tokens and latency on every tool call, so it is off by
REM default; set THINKING=1 to compare.
set "THINK_ARGS=--reasoning off"
if "%THINKING%"=="1" set "THINK_ARGS=--reasoning on"
if not defined EXTRA_ARGS set "EXTRA_ARGS="

if not exist "%MODEL_PATH%" (
  echo ERROR: model file not found: %MODEL_PATH%
  exit /b 1
)
if not exist "%LLAMA_BIN%" (
  echo ERROR: llama-server.exe not found at %LLAMA_BIN%. Run install-llama.ps1 first.
  exit /b 1
)

if not exist "C:\llama\logs" mkdir "C:\llama\logs"

REM Only one of llama-server / Ollama can hold the GPU at a time. Ask Ollama
REM to drop whatever it currently has loaded (keep_alive 0). This is best
REM effort: if curl is missing or Ollama is not running, we just move on.
where curl >nul 2>nul
if %errorlevel%==0 (
  echo Checking for loaded Ollama models to unload...
  curl -s -m 5 http://localhost:11434/api/ps >nul 2>nul
  if %errorlevel%==0 (
    for /f "usebackq delims=" %%M in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "try { (Invoke-RestMethod -Uri 'http://localhost:11434/api/ps' -TimeoutSec 5).models | ForEach-Object { $_.name } } catch { }"`) do (
      echo Unloading Ollama model: %%M
      curl -s -m 10 http://localhost:11434/api/generate -d "{\"model\":\"%%M\",\"keep_alive\":0}" >nul 2>nul
    )
  ) else (
    echo Ollama not reachable on localhost:11434, nothing to unload.
  )
) else (
  echo curl not found, skipping Ollama unload step.
)

REM Overwrite (rotate) the log at the start of each run rather than
REM appending forever.
echo === run-model.cmd starting %DATE% %TIME% === > "%LOG_FILE%"
echo Model: %MODEL_PATH% >> "%LOG_FILE%"
echo Alias: %ALIAS% >> "%LOG_FILE%"
echo N_CPU_MOE=%N_CPU_MOE% CTX=%CTX% HOST=%HOST% PORT=%PORT% >> "%LOG_FILE%"

echo Starting llama-server (alias=%ALIAS%, n-cpu-moe=%N_CPU_MOE%, ctx=%CTX%)...
if defined EXTRA_ARGS echo Extra args:
"%LLAMA_BIN%" ^
  -m "%MODEL_PATH%" ^
  --alias %ALIAS% ^
  -ngl 99 --n-cpu-moe %N_CPU_MOE% ^
  --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 ^
  -c %CTX% --jinja -b 2048 -ub 2048 ^
  --host %HOST% --port %PORT% ^
  --metrics -np 1 %THINK_ARGS% %EXTRA_ARGS% >> "%LOG_FILE%" 2>&1

endlocal
