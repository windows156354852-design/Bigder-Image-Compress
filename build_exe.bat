@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==== Build BigderImageCompress.exe (2-3 min) ====
python --version >nul 2>&1
if errorlevel 1 (
  echo Python not found. Please install Python 3.12 first.
  pause
  exit /b
)
echo [1/3] Installing packages...
python -m pip install --upgrade -r requirements.txt
echo [2/3] Running tests...
python -m pytest tests -q
if errorlevel 1 (
  echo Tests failed. Please screenshot the error above.
  pause
  exit /b
)
echo [3/3] Building...
python -m PyInstaller --noconfirm --onefile --windowed --name BigderImageCompress ^
  --collect-all tkinterdnd2 --collect-all pillow_heif app.pyw
if exist dist\BigderImageCompress.exe (
  copy /y dist\BigderImageCompress.exe BigderImageCompress.exe >nul
  rmdir /s /q build
  del /q BigderImageCompress.spec
  echo.
  echo Done! BigderImageCompress.exe is in this folder.
) else (
  echo Build failed. Please screenshot the error above.
)
pause
