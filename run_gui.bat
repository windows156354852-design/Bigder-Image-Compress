@echo off
cd /d "%~dp0"
python -c "import PIL, pillow_heif, tkinterdnd2" >nul 2>&1
if errorlevel 1 python -m pip install -r requirements.txt
start "" pythonw app.pyw
