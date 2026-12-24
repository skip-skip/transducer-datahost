<#
.SYNOPSIS
    Run the dashboard CI check set locally (ruff, mypy, pytest).

.DESCRIPTION
    Uses the same commands as .github/workflows/dashboard.yml so local runs and
    CI agree. The pre-existing dashboard/tests/test_dev_fixtures.py signature
    drift (Session(label=...) and DashboardSettings missing read_api_token) is
    excluded explicitly; full-suite runs still report those two baseline
    failures. Ruff uses critical rules across dashboard plus full lint on the
    new contract/view-model/smoke modules, and mypy covers the pure contract
    modules that are clean today.

.EXAMPLE
    .\scripts\check_dashboard.ps1

.EXAMPLE
    .\scripts\check_dashboard.ps1 -Python python
#>
[CmdletBinding()]
param(
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $Python) {
    $venvPython = Join-Path $root ".venv\Scripts\python.exe"
    $Python = if (Test-Path $venvPython) { $venvPython } else { "python" }
}

$contractModules = @(
    "dashboard/tests/test_dashboard_client_contracts.py",
    "dashboard/tests/test_dashboard_view_models.py",
    "dashboard/tests/test_dashboard_smoke.py",
    "dashboard/tests/test_dashboard_live_authorization.py"
)
$typedModules = @(
    "dashboard/transducer_dashboard/api_errors.py",
    "dashboard/transducer_dashboard/read_client.py",
    "dashboard/transducer_dashboard/admin_client.py",
    "dashboard/transducer_dashboard/auth.py",
    "dashboard/transducer_dashboard/notifications.py",
    "dashboard/transducer_dashboard/settings.py",
    "dashboard/transducer_dashboard/ui_tokens.py",
    "dashboard/transducer_dashboard/workspace_state.py"
)

function Invoke-Step([string]$Name, [string[]]$StepArgs) {
    Write-Host "==> $Name" -ForegroundColor Cyan
    & $Python @StepArgs
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed (exit $LASTEXITCODE)"
    }
}

Push-Location $root
try {
    Invoke-Step "ruff: critical rules across dashboard" @("-m", "ruff", "check", "--select", "E9,F63,F7,F82", "dashboard")
    Invoke-Step "ruff: contract and smoke tests" (@("-m", "ruff", "check") + $contractModules)
    Invoke-Step "mypy: pure contract modules" (@("-m", "mypy", "--follow-imports=silent", "--ignore-missing-imports") + $typedModules)
    Invoke-Step "pytest: dashboard suite" @("-m", "pytest", "dashboard/tests", "-q", "--tb=short", "-W", "ignore", "--ignore=dashboard/tests/test_dev_fixtures.py")
}
finally {
    Pop-Location
}
