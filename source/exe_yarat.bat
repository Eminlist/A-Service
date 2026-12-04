@echo off
chcp 65001 >nul
title Telefon Detektoru - EXE Yaratma
echo ============================================
echo   Telefon Detektoru - EXE hazirlanir...
echo ============================================
echo.

cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo XETA: Python tapilmadi!
    echo Evvelce python.org saytindan Python qurasdirin.
    echo Qurasdirarken "Add Python to PATH" qutusunu isaretlemeyi unutmayin.
    pause
    exit /b 1
)

echo [1/4] Lazimi kitabxanalar qurasdirilir...
pip install --quiet pyinstaller wmi pywin32 pyserial comtypes

if errorlevel 1 (
    echo XETA: Kitabxanalar qurasdirilarken problem yarandi.
    pause
    exit /b 1
)

echo [2/4] telefon_detektoru.py tapilir...
if not exist "telefon_detektoru.py" (
    echo XETA: telefon_detektoru.py bu qovluqda tapilmadi!
    echo Bu bat faylini skriptle eyni qovluga qoyun.
    pause
    exit /b 1
)

if not exist "phone_models.json.gz" (
    echo XETA: phone_models.json.gz ^(telefon modelleri bazasi^) bu qovluqda tapilmadi!
    echo Onu telefon_detektoru.py ile eyni qovluga qoyun ve ya baza_yenile.py ile yaradin.
    pause
    exit /b 1
)

echo [3/4] EXE hazirlanir, bir az geceb (pencereli rejimde, konsolsuz)...
rem Spec faylı Apple bazasını və yığılma vaxtını (versiya çipi) da EXE-yə qoyur
python -m PyInstaller --noconfirm TelefonDetektoru.spec

if not exist "dist\TelefonDetektoru.exe" (
    echo XETA: EXE yaradila bilmedi. Yuxaridaki mesajlara baxin.
    pause
    exit /b 1
)

echo [4/4] Windows basladiqda avtomatik acilmasi ucun qisayol yaradilir...
powershell -NoProfile -Command ^
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(\"$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\TelefonDetektoru.lnk\"); $s.TargetPath = \"%cd%\dist\TelefonDetektoru.exe\"; $s.WorkingDirectory = \"%cd%\dist\"; $s.Save()"

echo.
echo ============================================
echo   HAZIRDIR!
echo   EXE burdadir: dist\TelefonDetektoru.exe
echo   Windows her acilanda avtomatik islemeye
echo   basliyacaq (Startup qovluguna elave edildi).
echo ============================================
explorer "dist"

pause
