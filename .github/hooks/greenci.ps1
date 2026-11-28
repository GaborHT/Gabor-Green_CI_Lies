<#
greenci hook launcher (Windows).

Every failure path ends with `exit 0` and `{}` on stdout. The harness treats a
non-zero preToolUse exit as *deny*, so a missing interpreter here would lock the
agent out of every tool rather than simply skipping the quality gate.

`python3` is deliberately never used: on Windows it usually resolves to the
Microsoft Store "App Execution Alias" stub, which is not an interpreter and exits
9009 with "Python was not found".
#>
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Resolve-Path (Join-Path $here '..\..')
$bootstrap = Join-Path $root 'hook\src\hook\_bootstrap.py'

# The package venv first: it is the only interpreter guaranteed to have the
# runtime dependencies installed.
$candidates = @(
    (Join-Path $root 'hook\.venv\Scripts\python.exe')
)
foreach ($name in @('python3.14', 'python3.13', 'python')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { $candidates += $cmd.Source }
}

foreach ($python in $candidates) {
    if (-not $python) { continue }
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { continue }
    # Reject the 0-byte Microsoft Store alias stubs under WindowsApps.
    if ($python -like '*\WindowsApps\*') { continue }
    & $python $bootstrap
    exit 0
}

[Console]::Error.WriteLine('greenci hook: no Python interpreter found, so the quality gate did not run.')
Write-Output '{}'
exit 0
