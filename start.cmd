@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    where python >nul 2>nul
    if errorlevel 1 (
        echo 未检测到 python，请先安装 Python 3.12 及以上版本。
        exit /b 1
    )
    echo [setup] 未检测到 .venv，正在创建虚拟环境并安装依赖...
    python -m venv .venv
    if errorlevel 1 exit /b %ERRORLEVEL%
    "%VENV_PY%" -m pip install -e .
    if errorlevel 1 exit /b %ERRORLEVEL%
)

if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo [setup] 已自动生成 .env，请先填写 LLM_API_KEY 等配置后重新运行 start.cmd
    ) else (
        echo [setup] 缺少 .env 配置文件，请先创建并填写 LLM_API_KEY / LLM_BASE_URL / MODEL。
    )
    exit /b 2
)

"%VENV_PY%" -m app %*
exit /b %ERRORLEVEL%
