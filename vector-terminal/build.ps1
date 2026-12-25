$ErrorActionPreference = 'Stop'
npm --prefix $PSScriptRoot run build
if ($LASTEXITCODE -ne 0) { throw 'Tasks build failed. Run npm ci in vector-terminal first.' }
$source = Join-Path $PSScriptRoot 'src'
$output = Join-Path $PSScriptRoot 'dist'
New-Item -ItemType Directory -Force -Path $output | Out-Null
Get-ChildItem -LiteralPath $source | Copy-Item -Destination $output -Recurse -Force
