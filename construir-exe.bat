@echo off
rem Crea dist\RescateWhatsApp.exe (un solo archivo, no necesita Python instalado para usarlo).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" ( py -3 -m venv .venv 2>nul || python -m venv .venv )
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --name RescateWhatsApp ^
  --paths rescate\_vendor --collect-submodules rescate --collect-submodules ccl_chromium_reader ^
  --add-data "rescate\static;rescate\static" --add-data "rescate\_vendor\LICENSE-ccl_chromium_reader.txt;rescate\_vendor" ^
  --hidden-import tkinter --hidden-import tkinter.filedialog run.py
echo.
echo Listo: dist\RescateWhatsApp.exe
pause
