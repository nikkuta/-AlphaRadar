#Requires -Version 5.1
<#
.SYNOPSIS
    One-click deploy AlphaRadar frontend to Vercel (Windows PowerShell)

.DESCRIPTION
    This script enters frontend/ and calls the official Vercel CLI.
    Requires VERCEL_TOKEN environment variable. Set it first:

        [Environment]::SetEnvironmentVariable("VERCEL_TOKEN", "your-token", "User")

    Then reopen PowerShell and run this script.
#>

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$FrontendDir = Join-Path $ProjectRoot "frontend"

Write-Host "========================================" -ForegroundColor Cyan
Write-Host " AlphaRadar Frontend Vercel Deployer  " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

# 1. Check VERCEL_TOKEN
if (-not $env:VERCEL_TOKEN) {
    Write-Host "[ERROR] VERCEL_TOKEN environment variable not found." -ForegroundColor Red
    Write-Host ""
    Write-Host "Setup steps:" -ForegroundColor Yellow
    Write-Host "  1. Open Vercel Dashboard: https://vercel.com/dashboard" -ForegroundColor White
    Write-Host "  2. Settings -> Tokens -> Create Token" -ForegroundColor White
    Write-Host "  3. Copy the new token" -ForegroundColor White
    Write-Host "  4. Run in PowerShell:" -ForegroundColor White
    Write-Host ""
    Write-Host '     [Environment]::SetEnvironmentVariable("VERCEL_TOKEN", "your-token", "User")' -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  5. Reopen PowerShell and run this script again" -ForegroundColor White
    Write-Host ""
    Write-Host "NOTE: Keep your token secret. Do not share it or commit it." -ForegroundColor Magenta
    Write-Host ""
    pause
    exit 1
}

Write-Host "[OK] VERCEL_TOKEN is set" -ForegroundColor Green
Write-Host ""

# 2. Check frontend directory
if (-not (Test-Path $FrontendDir)) {
    Write-Host "[ERROR] frontend directory not found: $FrontendDir" -ForegroundColor Red
    Write-Host "Please place this script in the project root." -ForegroundColor Yellow
    pause
    exit 1
}

Write-Host "[OK] frontend directory found: $FrontendDir" -ForegroundColor Green
Write-Host ""

# 3. Deploy
Write-Host "[DEPLOY] Calling Vercel CLI for production deploy..." -ForegroundColor Cyan
Write-Host ""

Set-Location $FrontendDir

try {
    npx vercel --prod --yes --token $env:VERCEL_TOKEN

    if ($LASTEXITCODE -eq 0) {
        Write-Host ""
        Write-Host "[SUCCESS] Frontend deployed to Vercel!" -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "[FAILED] Vercel CLI exited with code: $LASTEXITCODE" -ForegroundColor Red
    }
} catch {
    Write-Host ""
    Write-Host "[ERROR] Deployment failed:" -ForegroundColor Red
    Write-Host $_ -ForegroundColor Red
}

Write-Host ""
Write-Host "Press any key to close..." -ForegroundColor Gray
pause
