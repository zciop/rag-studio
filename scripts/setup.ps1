# Windows 로컬 설치·실행. 외부 계정 없이 SQLite + 로컬 저장소 사용.
param([switch]$NoBrowser, [int]$Port = 8765)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv를 설치하세요: https://docs.astral.sh/uv/"
}
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    throw "Node.js LTS를 설치하세요: https://nodejs.org/"
}
if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
    throw "pnpm 9를 설치하세요: npm install -g pnpm@9"
}
uv sync --locked
if ($LASTEXITCODE -ne 0) { throw "Python 설치 실패" }
Push-Location frontend
try {
    pnpm install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw "프론트 설치 실패" }
    pnpm build
    if ($LASTEXITCODE -ne 0) { throw "프론트 빌드 실패" }
} finally { Pop-Location }
& "$PSScriptRoot\start-local.ps1" -NoBrowser:$NoBrowser -Port $Port
