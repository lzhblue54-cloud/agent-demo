$CliArgs = $args
Set-Location -LiteralPath $PSScriptRoot
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$VenvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPython)) {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Write-Host "未检测到 python，请先安装 Python 3.12 及以上版本。" -ForegroundColor Red
        exit 1
    }
    Write-Host "[setup] 未检测到 .venv，正在创建虚拟环境并安装依赖..."
    & python -m venv .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $VenvPython -m pip install -e .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$EnvFile = Join-Path $PSScriptRoot ".env"
$EnvExample = Join-Path $PSScriptRoot ".env.example"
if (-not (Test-Path -LiteralPath $EnvFile)) {
    if (Test-Path -LiteralPath $EnvExample) {
        Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
        Write-Host "[setup] 已自动生成 .env，请先填写 LLM_API_KEY 等配置后重新运行 .\start.ps1" -ForegroundColor Yellow
    } else {
        Write-Host "[setup] 缺少 .env 配置文件，请先创建并填写 LLM_API_KEY / LLM_BASE_URL / MODEL。" -ForegroundColor Red
    }
    exit 2
}

& $VenvPython -m app @CliArgs
exit $LASTEXITCODE
