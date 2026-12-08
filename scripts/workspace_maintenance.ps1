[CmdletBinding()]
param(
    [switch]$Cleanup,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$Workspace = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$WorkspacePython = Join-Path $Workspace '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $WorkspacePython -PathType Leaf)) {
    $WorkspacePython = Get-Command python -CommandType Application | Select-Object -First 1 -ExpandProperty Source
}
$MaintenanceArgs = @('-B', '-X', 'utf8', '-m', 'scripts.workspace_maintenance')
if ($Cleanup) { $MaintenanceArgs += '--cleanup' }
if ($Json) { $MaintenanceArgs += '--json' }

Push-Location -LiteralPath $Workspace
try {
    & $WorkspacePython @MaintenanceArgs
    $MaintenanceExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $MaintenanceExitCode
