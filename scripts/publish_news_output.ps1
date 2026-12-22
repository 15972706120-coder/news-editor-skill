[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$OutputRoot,
    [Parameter(Mandatory)][string]$WorkRoot,
    [Parameter(Mandatory)][ValidatePattern('^\d{4}-\d{2}-\d{2}$')][string]$Date,
    [ValidateRange(0,999)][int]$Sequence = 0,
    [Parameter(Mandatory)][Alias('ChineseTitle')][string]$CoverTitle,
    [Parameter(Mandatory)][string]$CoverSubtitle,
    [Parameter(Mandatory)][string]$FinalVideo,
    [Parameter(Mandatory)][string]$Cover,
    [Parameter(Mandatory)][string]$AcceptanceReport,
    [Parameter(Mandatory)][string]$EditorialReport,
    [string]$PythonExecutable = 'python',
    [string]$LedgerPath,
    [string]$PreviousSha256,
    [switch]$LocalOnly,
    [switch]$Replace
)
$ErrorActionPreference = 'Stop'
if ($PythonExecutable -eq 'python' -and -not (Get-Command 'python' -ErrorAction SilentlyContinue)) {
    $PythonExecutable = 'python3'
}
# Keep literal paths and Unicode titles intact, including when the caller used Set-Location.
function Resolve-DeliveryPath([string]$Value) {
    $expanded = [Environment]::ExpandEnvironmentVariables($Value)
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($expanded)
}
$options = @('-X','utf8',(Join-Path $PSScriptRoot 'local_delivery.py'),
    '--workspace',(Resolve-DeliveryPath $WorkRoot),'--date',$Date,'--sequence',$Sequence,
    '--title',$CoverTitle.Trim(),'--subtitle',$CoverSubtitle.Trim(),
    '--video',(Resolve-DeliveryPath $FinalVideo),'--cover',(Resolve-DeliveryPath $Cover),
    '--acceptance',(Resolve-DeliveryPath $AcceptanceReport),'--editorial',(Resolve-DeliveryPath $EditorialReport))
if ($OutputRoot) { $options += @('--output-root',(Resolve-DeliveryPath $OutputRoot)) }
if ($LedgerPath) { $options += @('--db',(Resolve-DeliveryPath $LedgerPath)) }
if ($PreviousSha256) { $options += @('--previous-sha256',$PreviousSha256.ToLowerInvariant()) }
if ($Replace) { $options += '--replace' }
if ($LocalOnly) { $options += '--local-only' }
if (-not $PSCmdlet.ShouldProcess("$Date $CoverTitle", 'Register one local news video')) {
    if (-not $WhatIfPreference) { return }
    $options += '--dry-run'
}
$result = & $PythonExecutable @options
if ($LASTEXITCODE -ne 0) { throw 'Local delivery validation or registration failed.' }
$result | ConvertFrom-Json
