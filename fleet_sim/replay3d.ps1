# Watch a stored episode in MetaDrive's 3D window.
#
#   .\replay3d.ps1 81234              # run id, as shown in the dashboard
#   .\replay3d.ps1 81234 --speed 2    # other options: .\replay3d.ps1 0 --help
#
# The episode is simulated again inside the worker image (Linux), so it is identical to the stored one:
# the same episode run natively on Windows can differ, because Bullet's floating point results are not
# the same across operating systems. The window reaches the Windows desktop through WSLg (Windows 11,
# Docker Desktop with the WSL 2 backend). The database must be running (docker compose up -d db).
param([Parameter(Mandatory = $true, Position = 0)][int]$RunId,
      [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
Push-Location $PSScriptRoot
try {
    docker compose --profile replay run --rm replay $RunId @Rest
} finally {
    Pop-Location
}
