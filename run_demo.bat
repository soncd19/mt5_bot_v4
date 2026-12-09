@echo off
chcp 65001 >nul
title Bot V4 — Multi-Engine Adaptive Portfolio [DEMO]
cd /d "%~dp0"

echo ============================================================
echo   BOT V4 — MULTI-ENGINE ADAPTIVE PORTFOLIO (DEMO WATCHDOG)
echo   5 Tai san: XAUUSDm, USOILm, BTCUSDm, ETHUSDm, JP225m
echo   LUU Y: Neu dang chay Bot V3 Real tren cung may, hay cau hinh
echo   MT5_PATH tro toi thu muc MT5 thu hai trong .env.demo!
echo ============================================================
echo.

:loop
echo [%date% %time%] Dang khoi dong main_v4.py --env demo ...
python main_v4.py --env demo
set EXIT_CODE=%ERRORLEVEL%
if %EXIT_CODE%==0 (
    echo [%date% %time%] Bot V4 da dung an toan (exit code 0).
    goto end
)
echo [%date% %time%] Bot V4 thoat bat ngo (exit code %EXIT_CODE%). Khoi dong lai sau 10 giay...
timeout /t 10 /nobreak >nul
goto loop

:end
pause
