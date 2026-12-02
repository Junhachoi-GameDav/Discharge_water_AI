param(
    [Parameter(Mandatory = $true)]
    [string]$ConfigFile,
    [Parameter(Mandatory = $true)]
    [string]$PythonPath
)
$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not [IO.Path]::IsPathRooted($ConfigFile)) {
    $ConfigFile = Join-Path $repoRoot $ConfigFile
}
$env:HYDRO_CONFIG_FILE = [IO.Path]::GetFullPath($ConfigFile)
Set-Location $repoRoot
& $PythonPath -m services.realtime.worker --once --python $PythonPath
exit $LASTEXITCODE