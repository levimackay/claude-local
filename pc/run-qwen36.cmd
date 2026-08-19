@echo off
REM run-qwen36.cmd - launches llama-server with Qwen3.6-35B-A3B, the primary
REM claude-local backend model. Thin wrapper around run-model.cmd so the same
REM Ollama-unload + launch logic is shared with the fallback models.
REM
REM Env overrides: N_CPU_MOE (default 20), CTX (default 65536), see
REM run-model.cmd for the full list.

setlocal

set "SCRIPT_DIR=%~dp0"
set "MODEL_PATH=C:\llama\models\Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf"
set "ALIAS=qwen3.6-coder"

call "%SCRIPT_DIR%run-model.cmd" "%MODEL_PATH%" %ALIAS%

endlocal
