@echo off
rem agentic-dev V1.0 (congelado, tag v1.0.0). Instalado por `agentic-dev install-claude`.
rem -P: no anteponer el cwd a sys.path (desde el repo V2 importaria la V2).
set "PYTHONPATH=C:\Users\Mario\agentic-dev-v1;%PYTHONPATH%"
set "AGENTIC_DEV_FLOW=v1"
python -P -m agentic_dev %*
