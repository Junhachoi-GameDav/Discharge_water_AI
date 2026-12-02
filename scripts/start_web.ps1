param(
    [switch]$Build,
    [int]$Port = -1,
    [string]$HostName
)
$ErrorActionPreference = 'Stop'

. (Join-Path $PSScriptRoot 'read-config.ps1')
$hydroConfig = Read-HydroConfig

if ($Port -eq -1) {
    $Port = $hydroConfig.server.port
}
if ($Port -lt 1 -or $Port -gt 65535) {
    throw 'Port must be an integer from 1 through 65535.'
}
if ([string]::IsNullOrWhiteSpace($HostName)) {
    $HostName = [string]$hydroConfig.server.host
}
if ([string]::IsNullOrWhiteSpace($HostName) -or $HostName -match '[\s/\\]') {
    throw 'HostName must be a valid IP address or host name.'
}
$parsedAddress = $null
$isIpAddress = [Net.IPAddress]::TryParse($HostName, [ref]$parsedAddress)
$isDnsName = $HostName -match '^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)(\.([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?))*$'
if (-not $isIpAddress -and -not $isDnsName) {
    throw 'HostName must be a valid IP address or DNS name.'
}

$reservoirWebRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../apps/web'))
$listening = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if ($listening.Count -gt 0) {
    throw "Port $Port is already in use. Stop the existing web server before starting or rebuilding."
}

Push-Location $reservoirWebRoot
$previousConfigPath = $env:HYDRO_CONFIG_FILE
try {
    if ($Build) {
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) {
            throw 'Production build failed.'
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $reservoirWebRoot '.next-production/BUILD_ID'))) {
        throw 'Production build is missing. Run this script with -Build.'
    }

    $env:HYDRO_CONFIG_FILE = $hydroConfig.ConfigPath
    $reservoirNode = (Get-Command node).Source
    $reservoirNext = Join-Path $reservoirWebRoot 'node_modules/next/dist/bin/next'
    $reservoirServer = Start-Process -FilePath $reservoirNode -ArgumentList "`"$reservoirNext`"", 'start', '--hostname', $HostName, '--port', $Port -WorkingDirectory $reservoirWebRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $reservoirWebRoot 'production-server.log') -RedirectStandardError (Join-Path $reservoirWebRoot 'production-server-error.log') -PassThru
    Write-Output "Production web server started: PID $($reservoirServer.Id), host $HostName, port $Port"
}
finally {
    $env:HYDRO_CONFIG_FILE = $previousConfigPath
    Pop-Location
}