# 설치 폴더 내 독립 환경으로 실행. DB/원문은 별도 사용자 데이터 폴더.
param([switch]$NoBrowser, [int]$Port = 8765)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "먼저 install.ps1을 실행하세요" }
$runArgs = @("-m", "rag_studio.cli", "--local", "--port", "$Port")
if ($NoBrowser) { $runArgs += "--no-browser" }
& $python @runArgs
if ($LASTEXITCODE -ne 0) { throw "RAG Studio 실행 실패 ($LASTEXITCODE)" }
