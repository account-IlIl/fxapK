@echo off
setlocal
cd /d "%~dp0"
echo fxapK build
python -m PyInstaller --noconfirm --clean fxapk.spec
if not exist "dist\fxapK.exe" (
    echo.
    echo build failed - dist\fxapK.exe was not produced
    exit /b 1
)
for %%F in ("dist\fxapK.exe") do echo.
for %%F in ("dist\fxapK.exe") do echo built dist\fxapK.exe  %%~zF bytes
exit /b 0
