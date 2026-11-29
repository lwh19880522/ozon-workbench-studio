$LocalProjectRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:TEMP = Join-Path $LocalProjectRoot '.local\tmp'
$env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = Join-Path $LocalProjectRoot '.local\pip-cache'
$env:npm_config_cache = Join-Path $LocalProjectRoot '.local\npm-cache'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $LocalProjectRoot '.local\playwright'
New-Item -ItemType Directory -Path $env:TEMP,$env:PIP_CACHE_DIR -Force | Out-Null
