@echo off
rem Rescate de WhatsApp: instala lo necesario la primera vez y abre la interfaz en el navegador.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Preparando el entorno por primera vez...
  py -3 -m venv .venv 2>nul || python -m venv .venv
  if errorlevel 1 (
    echo No se encontro Python 3.10 o superior. Instalalo desde https://www.python.org/downloads/ y vuelve a abrir este archivo.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
".venv\Scripts\python.exe" -m rescate %*
pause
