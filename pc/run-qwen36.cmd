@echo off
REM run-qwen36.cmd - launches llama-server with Qwen3.6-35B-A3B, the primary
REM claude-local backend model. Thin wrapper around run-model.cmd so the same
REM Ollama-unload + launch logic is shared with the fallback models.
REM
REM The UD-IQ3_S quant (13.7 GB) fits entirely in the 16 GB card, so no
REM expert layers go to system RAM. Measured on 2026-12-02 against the
REM UD-Q4_K_XL quant with 16 expert layers on the CPU:
REM   decode   74 tok/s vs 34 tok/s
REM   prefill  ~2400 tok/s vs ~1000 tok/s (12k prompt)
REM 131072 is the largest context that stays on the GPU: 58 tok/s decode with
REM 100k tokens filled. 163840 and up spill into shared memory: 661-817 tok/s
REM prefill and 46-56 tok/s decode.
REM
REM Rollback: set MODEL_PATH back to the Q4_K_XL file, N_CPU_MOE=16 and
REM CTX=65536.
REM
REM Env overrides: N_CPU_MOE (default 0), CTX (default 131072), see
REM run-model.cmd for the full list.

setlocal

set "SCRIPT_DIR=%~dp0"
set "MODEL_PATH=D:\models\Qwen3.6-35B-A3B-UD-IQ3_S.gguf"
set "ALIAS=qwen3.6-coder"
if not defined N_CPU_MOE set "N_CPU_MOE=0"
if not defined CTX set "CTX=131072"

call "%SCRIPT_DIR%run-model.cmd" "%MODEL_PATH%" %ALIAS%

endlocal
