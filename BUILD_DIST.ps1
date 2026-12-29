param([string]$Models = 'C:\Animesha\models', [switch]$Release)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = '.\.edge-build\Scripts\python.exe'
    if (!(Test-Path $python)) {
        py -3.12 -m venv .edge-build
        & $python -m pip install -r portable/requirements-build.txt
        if ($LASTEXITCODE) { throw 'Build dependency installation failed' }
    }
    & $python -c "import psycopg, psycopg_pool, psycopg_binary"
    if ($LASTEXITCODE) {
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            uv pip install --python $python -r portable/requirements-build.txt
        } else {
            & $python -m pip install -r portable/requirements-build.txt
        }
        if ($LASTEXITCODE) { throw 'Missing build dependencies' }
    }
    $options = @()
    if ($Release) { $options += '--release' }
    & $python -u portable/build.py $Models @options
    if ($LASTEXITCODE) { throw 'Portable build failed' }
} finally { Pop-Location }
