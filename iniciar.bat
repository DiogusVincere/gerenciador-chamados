@echo off
chcp 65001 >nul
title Suporte TI - Telefonia e Internet (Servidor Local)
cd /d "%~dp0"

echo ========================================================
echo   SISTEMA DE SUPORTE TI - TELEFONIA E INTERNET
echo ========================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Criando ambiente virtual Python (.venv)...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Nao foi possivel criar o ambiente virtual. Verifique se o Python esta instalado.
        pause
        exit /b 1
    )
)

echo [2/3] Verificando dependencias...
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, jinja2, python_multipart, openpyxl, qrcode, PIL" >nul 2>&1
if not errorlevel 1 goto dependencies_ready
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [ERRO] Falha ao instalar dependencias do requirements.txt.
    pause
    exit /b 1
)

:dependencies_ready
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-Content 'config.json' -Raw | ConvertFrom-Json).port"`) do set "PORT=%%P"
if not defined PORT set "PORT=8000"

set "BIND_ADDR=127.0.0.1"
if defined SUPORTE_TI_PASSWORD (
    set "BIND_ADDR=0.0.0.0"
    for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "(Get-Content 'config.json' -Raw | ConvertFrom-Json).host"`) do set "BIND_ADDR=%%H"
)

echo [3/3] Iniciando servidor local na porta %PORT%...
echo.
echo   - No seu PC: http://localhost:%PORT%
if "%BIND_ADDR%"=="0.0.0.0" (
    for /f "tokens=2 delims=:" %%A in ('ipconfig ^| findstr /c:"IPv4"') do (
        for /f "tokens=*" %%I in ("%%A") do echo   - Na rede: http://%%I:%PORT%
    )
) else (
    echo   - Uso neste PC. Configure SUPORTE_TI_PASSWORD para acesso pela rede.
)
echo.
echo   Mantenha esta janela aberta enquanto estiver usando o sistema.
echo ========================================================
echo.

".venv\Scripts\python.exe" -m uvicorn app.main:app --host "%BIND_ADDR%" --port %PORT%
pause
