@echo off
chcp 65001 >nul
title Bot V4 — Multi-Engine Adaptive Portfolio [REAL]
cd /d "%~dp0"

echo ============================================================
echo   CANH BAO: KHOI DONG BOT V4 TREN TAI KHOAN TIEN THAT (REAL)
echo   Hay chac chan da forward-test Demo on dinh va khong trung
echo   terminal MT5 voi Bot V3 neu chay song song.
echo ============================================================
set /p CONFIRM="Nhap YES de xac nhan chay REAL: "
if /i not "%CONFIRM%"=="YES" (
    echo Da huy khoi dong REAL.
    pause
    exit /b 0
)

:loop
echo [%date% %time%] Dang khoi dong main_v4.py --env real ...
python main_v4.py --env real
set EXIT_CODE=%ERRORLEVEL%
if %EXIT_CODE%==0 (
    echo [%date% %time%] Bot V4 REAL da dung an toan (exit code 0).
    goto end
)
echo [%date% %time%] Bot V4 REAL thoat bat ngo (exit code %EXIT_CODE%). Khoi dong lai sau 10 giay...
timeout /t 10 /nobreak >nul
goto loop

:end
pause
