@echo off
setlocal
set "RESERVOIR_WEB_ROOT=%~dp0apps\web"
echo Starting reservoir web server. Press Ctrl+C to stop.
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "& { $ErrorActionPreference = 'Stop'; try { if (-not (Test-Path -LiteralPath (Join-Path $env:RESERVOIR_WEB_ROOT 'package.json'))) { throw 'apps/web/package.json was not found. Keep this BAT beside config.json and the apps folder.' }; if (-not (Get-Command node.exe -ErrorAction SilentlyContinue)) { throw 'Install Node.js and reopen this BAT.' }; if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw 'npm.cmd was not found. Install Node.js.' }; Set-Location -LiteralPath $env:RESERVOIR_WEB_ROOT; if (-not (Test-Path -LiteralPath 'node_modules/next/package.json')) { & npm.cmd ci; if ($LASTEXITCODE -ne 0) { throw 'npm ci failed.' } }; if (-not (Test-Path -LiteralPath '.next-production/BUILD_ID')) { & npm.cmd run build; if ($LASTEXITCODE -ne 0) { throw 'Web build failed.' } }; & npm.cmd start; if ($LASTEXITCODE -ne 0) { throw 'Web server exited with an error.' } } catch { Write-Host $_.Exception.Message -ForegroundColor Red; exit 1 } }"
if errorlevel 1 (
  echo.
  echo Web server could not start. See the message above.
  pause
  exit /b 1
)
endlocal
