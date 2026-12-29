# 개발 모드: 백엔드(8765) + Vite(5173) 동시 실행. 데이터는 ./runtime.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:RAG_STUDIO_DEV = "1"

uv sync --locked
if ($LASTEXITCODE -ne 0) { throw "Python 설치 실패" }
Push-Location frontend
try {
    pnpm install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw "프론트 설치 실패" }
} finally { Pop-Location }

$backend = Start-Process -PassThru -NoNewWindow uv -ArgumentList "run", "rag-studio", "--local", "--no-browser"
try {
    Push-Location frontend
    pnpm dev
} finally {
    Pop-Location
    if ($backend -and -not $backend.HasExited) { Stop-Process -Id $backend.Id }
}
