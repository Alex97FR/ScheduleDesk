param([Parameter(Mandatory = $true)][string]$Destination)

$ErrorActionPreference = 'Stop'
$source = Join-Path $env:ProgramFiles 'dotnet'
$destination = [System.IO.Path]::GetFullPath($Destination)
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\', '/')
$rootWithSeparator = $root + [System.IO.Path]::DirectorySeparatorChar
if (-not ($destination.Equals($root, [System.StringComparison]::OrdinalIgnoreCase) -or $destination.StartsWith($rootWithSeparator, [System.StringComparison]::OrdinalIgnoreCase))) {
    throw "Runtime destination must stay inside the workspace: $destination"
}

$fxr = Get-ChildItem -LiteralPath (Join-Path $source 'host\fxr') -Directory | Where-Object { $_.Name -match '^\d+\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
$core = Get-ChildItem -LiteralPath (Join-Path $source 'shared\Microsoft.NETCore.App') -Directory | Where-Object { $_.Name -match '^8\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
$desktop = Get-ChildItem -LiteralPath (Join-Path $source 'shared\Microsoft.WindowsDesktop.App') -Directory | Where-Object { $_.Name -match '^8\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
if (-not $fxr -or -not $core -or -not $desktop) { throw 'A .NET 8 desktop runtime is required on the build machine.' }
if ($core.Name.Split('.')[0] -ne '8' -or $desktop.Name.Split('.')[0] -ne '8') { throw 'The build machine must have .NET 8 installed.' }

New-Item -ItemType Directory -Force -Path $destination | Out-Null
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
