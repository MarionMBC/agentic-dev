@echo off
rem agentic-dev V1.0 (congelado, tag v1.0.0) - worktree %AGENTIC_DEV_V1_ROOT% (por defecto %USERPROFILE%\agentic-dev-v1).
rem Instalado por `agentic-dev install-claude`.
rem -P: no anteponer el cwd a sys.path (desde el repo V2 importaria la V2).
setlocal
if not defined AGENTIC_DEV_V1_ROOT set "AGENTIC_DEV_V1_ROOT=%USERPROFILE%\agentic-dev-v1"
set "PYTHONPATH=%AGENTIC_DEV_V1_ROOT%;%PYTHONPATH%"
set "AGENTIC_DEV_FLOW=v1"
python -P -m agentic_dev %*
