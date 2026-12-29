# 로컬 릴리스 후보: Node 없이 설치, 데이터 폴더는 건드리지 않는다.
param([switch]$NoLaunch, [int]$Port = 8765)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv를 설치하세요: https://docs.astral.sh/uv/"
}
$wheel = @(Get-ChildItem -File -Filter "*.whl")
if ($wheel.Count -ne 1) { throw "wheel 파일을 확인하세요" }
$manifest = Get-Content manifest.json -Raw | ConvertFrom-Json
$expected = @($wheel[0].Name, "requirements.txt", "install.ps1", "run.ps1", "README.md", "DATA_MODEL_CARDS.md")
$names = @($manifest.PSObject.Properties.Name)
if (@(Compare-Object -ReferenceObject $expected -DifferenceObject $names -CaseSensitive).Count -ne 0) { throw "설치 manifest 필수 파일 불일치" }
foreach ($entry in $manifest.PSObject.Properties) {
    $name = $entry.Name
    if ([IO.Path]::GetFileName($name) -ne $name) { throw "잘못된 manifest 경로" }
    if (-not (Test-Path -LiteralPath $name -PathType Leaf)) { throw "파일 누락: $name" }
    $actual = (Get-FileHash -LiteralPath $name -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $entry.Value.sha256) { throw "SHA256 불일치: $name" }
}
uv venv --python 3.12 .venv
if ($LASTEXITCODE -ne 0) { throw "가상환경 생성 실패" }
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
uv pip sync --require-hashes --python $python requirements.txt
if ($LASTEXITCODE -ne 0) { throw "의존성 설치 실패" }
uv pip install --python $python --no-deps $wheel[0].FullName
if ($LASTEXITCODE -ne 0) { throw "Studio 설치 실패" }
if (-not $NoLaunch) { & "$PSScriptRoot\run.ps1" -Port $Port }
