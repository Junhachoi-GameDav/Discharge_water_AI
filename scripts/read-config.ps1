function Read-HydroConfig {
    [CmdletBinding()]
    param(
        [string]$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
    )

    $configPath = $env:HYDRO_CONFIG_FILE
    if ([string]::IsNullOrWhiteSpace($configPath)) {
        $configPath = Join-Path $RepositoryRoot 'config.json'
    }
    else {
        $configPath = [Environment]::ExpandEnvironmentVariables($configPath)
        if (-not [IO.Path]::IsPathRooted($configPath)) {
            $configPath = Join-Path $RepositoryRoot $configPath
        }
    }

    $configPath = [IO.Path]::GetFullPath($configPath)
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
        throw "Hydro config file not found: $configPath"
    }

    try {
        $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw "Unable to parse hydro config '$configPath': $($_.Exception.Message)"
    }

    if ($config.schemaVersion -ne 1) {
        throw "Unsupported hydro config schemaVersion '$($config.schemaVersion)'; expected 1."
    }
    foreach ($section in 'server', 'paths', 'collection') {
        if ($null -eq $config.$section) {
            throw "Hydro config is missing '$section'."
        }
    }

    foreach ($key in 'python', 'output', 'training', 'waterModel', 'releaseModel', 'snapshot', 'credentials') {
        $value = [string]$config.paths.$key
        if ([string]::IsNullOrWhiteSpace($value)) {
            throw "Hydro config paths.$key must be a non-empty path."
        }
        $config.paths.$key = Resolve-HydroConfigPath -Value $value -ConfigDirectory (Split-Path -Parent $configPath)
    }

    if ([string]::IsNullOrWhiteSpace([string]$config.server.host)) {
        throw 'Hydro config server.host must be non-empty.'
    }
    $port = 0
    if (-not [int]::TryParse([string]$config.server.port, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
        throw 'Hydro config server.port must be an integer from 1 through 65535.'
    }
    $config.server.port = $port

    $interval = 0
    if (-not [int]::TryParse([string]$config.collection.intervalMinutes, [ref]$interval) -or $interval -lt 1 -or $interval -gt 1440) {
        throw 'Hydro config collection.intervalMinutes must be an integer from 1 through 1440.'
    }
    $config.collection.intervalMinutes = $interval
    if ([string]::IsNullOrWhiteSpace([string]$config.collection.wrmsUrl)) {
        throw 'Hydro config collection.wrmsUrl must be non-empty.'
    }

    $config | Add-Member -NotePropertyName ConfigPath -NotePropertyValue $configPath -Force
    return $config
}

function Resolve-HydroConfigPath {
    param(
        [string]$Value,
        [string]$ConfigDirectory
    )

    $expanded = [Environment]::ExpandEnvironmentVariables($Value)
    if (-not [IO.Path]::IsPathRooted($expanded)) {
        $expanded = Join-Path $ConfigDirectory $expanded
    }
    return [IO.Path]::GetFullPath($expanded)
}