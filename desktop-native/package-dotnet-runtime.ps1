param([Parameter(Mandatory = $true)][string]$Destination)

$ErrorActionPreference = 'Stop'
$destination = [System.IO.Path]::GetFullPath($Destination)
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\', '/')
$rootWithSeparator = $root + [System.IO.Path]::DirectorySeparatorChar
if (-not ($destination.Equals($root, [System.StringComparison]::OrdinalIgnoreCase) -or $destination.StartsWith($rootWithSeparator, [System.StringComparison]::OrdinalIgnoreCase))) {
    throw "Runtime destination must stay inside the workspace: $destination"
}

$candidateRoots = @((Join-Path $root '.runtime-tools\dotnet'), (Join-Path $env:ProgramFiles 'dotnet'))
$selected = $null
foreach ($candidateRoot in $candidateRoots) {
    if (-not (Test-Path -LiteralPath $candidateRoot)) { continue }
    $fxrDir = Join-Path $candidateRoot 'host\fxr'
    $coreDir = Join-Path $candidateRoot 'shared\Microsoft.NETCore.App'
    $desktopDir = Join-Path $candidateRoot 'shared\Microsoft.WindowsDesktop.App'
    if (-not ((Test-Path -LiteralPath $fxrDir) -and (Test-Path -LiteralPath $coreDir) -and (Test-Path -LiteralPath $desktopDir))) { continue }

    $fxr = Get-ChildItem -LiteralPath $fxrDir -Directory | Where-Object { $_.Name -match '^\d+\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
    $core = Get-ChildItem -LiteralPath $coreDir -Directory | Where-Object { $_.Name -match '^8\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
    $desktop = Get-ChildItem -LiteralPath $desktopDir -Directory | Where-Object { $_.Name -match '^8\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
    if (-not ($fxr -and $core -and $desktop)) { continue }

    if ($null -eq $selected -or ([version]$desktop.Name -gt [version]$selected.Desktop.Name)) {
        $selected = [pscustomobject]@{ Root = $candidateRoot; Fxr = $fxr; Core = $core; Desktop = $desktop }
    }
}
if ($null -eq $selected) { throw 'A .NET 8 desktop runtime is required on the build machine.' }

$source = $selected.Root
$fxr = $selected.Fxr
$core = $selected.Core
$desktop = $selected.Desktop

New-Item -ItemType Directory -Force -Path $destination | Out-Null
foreach ($staleDir in @('host', 'shared')) {
    $stalePath = Join-Path $destination $staleDir
    if (Test-Path -LiteralPath $stalePath) {
        Remove-Item -LiteralPath $stalePath -Recurse -Force
    }
}
Copy-Item -LiteralPath (Join-Path $source 'dotnet.exe') -Destination $destination -Force
Copy-Item -LiteralPath (Join-Path $source 'LICENSE.txt') -Destination $destination -Force
Copy-Item -LiteralPath (Join-Path $source 'ThirdPartyNotices.txt') -Destination $destination -Force
$fxrDestination = Join-Path $destination (Join-Path 'host\fxr' $fxr.Name)
$coreDestination = Join-Path $destination (Join-Path 'shared\Microsoft.NETCore.App' $core.Name)
$desktopDestination = Join-Path $destination (Join-Path 'shared\Microsoft.WindowsDesktop.App' $desktop.Name)
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $fxrDestination), (Split-Path -Parent $coreDestination), (Split-Path -Parent $desktopDestination) | Out-Null
Copy-Item -LiteralPath $fxr.FullName -Destination (Split-Path -Parent $fxrDestination) -Recurse -Force
Copy-Item -LiteralPath $core.FullName -Destination (Split-Path -Parent $coreDestination) -Recurse -Force
Copy-Item -LiteralPath $desktop.FullName -Destination (Split-Path -Parent $desktopDestination) -Recurse -Force
