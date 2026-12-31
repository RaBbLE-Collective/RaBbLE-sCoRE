# install.ps1: set up a sCoRE node on Windows. Run from this folder:
#   powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
# the py launcher comes with the python.org installer; 3.12 is what the public server runs
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    Write-Host "Python is needed. Install it with:  winget install Python.Python.3.12"
    exit 1
}
py -3 "$PSScriptRoot\rabble_node.py" setup
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Start the node with:  py -3 $PSScriptRoot\rabble_node.py start"
