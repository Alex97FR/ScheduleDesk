[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ReleaseDir,

    [Parameter(Mandatory = $true)]
    [string]$StubExePath,

    [Parameter(Mandatory = $true)]
    [string]$StagingZipPath,

    [Parameter(Mandatory = $true)]
    [string]$OutputExePath
)

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$AllowedItems = @(
    'ScheduleDesk.exe',
    'ScheduleDesk-Backend.exe',
    'ScheduleDesk.App.dll',
    'ScheduleDesk.App.deps.json',
    'ScheduleDesk.App.runtimeconfig.json',
    'README.md',
    'terminology.example.json',
    'runtime'
)

$BlockedExtensions = @('.pdb', '.log', '.bak', '.tmp')

function Add-ZipFileEntry {
    param(
        [System.IO.Compression.ZipArchive]$Archive,
        [string]$SourceFilePath,
        [string]$RelativeEntryPath
    )

    $entry = $Archive.CreateEntry($RelativeEntryPath.Replace('\', '/'), [System.IO.Compression.CompressionLevel]::Optimal)
    $entryStream = $entry.Open()
    try {
        $sourceStream = [System.IO.File]::OpenRead($SourceFilePath)
        try {
            $sourceStream.CopyTo($entryStream)
        } finally {
            $sourceStream.Dispose()
        }
    } finally {
        $entryStream.Dispose()
    }
}

function Build-CleanPayloadZip {
    param(
        [string]$ResolvedReleaseDir,
        [string]$TargetZipPath
    )

    $zipParent = Split-Path -Parent $TargetZipPath
    if ($zipParent -and -not (Test-Path -LiteralPath $zipParent)) {
        New-Item -ItemType Directory -Path $zipParent -Force | Out-Null
    }
    if (Test-Path -LiteralPath $TargetZipPath) {
        Remove-Item -LiteralPath $TargetZipPath -Force
    }

    $archive = [System.IO.Compression.ZipFile]::Open($TargetZipPath, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($itemName in $AllowedItems) {
            $itemPath = Join-Path $ResolvedReleaseDir $itemName
            if (-not (Test-Path -LiteralPath $itemPath)) {
                throw "Required release item is missing: $itemPath"
            }

            $itemInfo = Get-Item -LiteralPath $itemPath
            if (-not $itemInfo.PSIsContainer) {
                Add-ZipFileEntry -Archive $archive -SourceFilePath $itemInfo.FullName -RelativeEntryPath $itemName
                continue
            }

            $rootPrefix = $ResolvedReleaseDir.TrimEnd('\', '/') + '\'
            Get-ChildItem -LiteralPath $itemInfo.FullName -Recurse -File | ForEach-Object {
                $ext = $_.Extension.ToLowerInvariant()
                if ($BlockedExtensions -contains $ext) {
                    throw "Blocked artifact found inside release directory: $($_.FullName)"
                }
                $relPath = $_.FullName.Substring($rootPrefix.Length)
                Add-ZipFileEntry -Archive $archive -SourceFilePath $_.FullName -RelativeEntryPath $relPath
            }
        }
    } finally {
        $archive.Dispose()
    }
}

function Write-SingleExeWithTrailer {
    param(
        [string]$SourceStubPath,
        [string]$SourceZipPath,
        [string]$TargetExePath
    )

    $stubBytes = [System.IO.File]::ReadAllBytes($SourceStubPath)
    $payloadOffset = [Int64]$stubBytes.LongLength
    $payloadLength = (Get-Item -LiteralPath $SourceZipPath).Length

    $sha256Provider = [System.Security.Cryptography.SHA256]::Create()
    try {
        $zipReadStream = [System.IO.File]::OpenRead($SourceZipPath)
        try {
            $digestBytes = $sha256Provider.ComputeHash($zipReadStream)
        } finally {
            $zipReadStream.Dispose()
        }
    } finally {
        $sha256Provider.Dispose()
    }

    $tempOutputPath = $TargetExePath + '.tmp'
    if (Test-Path -LiteralPath $tempOutputPath) {
        Remove-Item -LiteralPath $tempOutputPath -Force
    }

    $outStream = [System.IO.File]::Open($tempOutputPath, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    try {
        $outStream.Write($stubBytes, 0, $stubBytes.Length)
        $zipStream = [System.IO.File]::OpenRead($SourceZipPath)
        try {
            $zipStream.CopyTo($outStream)
        } finally {
            $zipStream.Dispose()
        }

        $offsetBytes = [System.BitConverter]::GetBytes($payloadOffset)
        $lengthBytes = [System.BitConverter]::GetBytes($payloadLength)
        $magicBytes = [System.Text.Encoding]::ASCII.GetBytes('SDEXE001')
        if (-not [System.BitConverter]::IsLittleEndian) {
            [System.Array]::Reverse($offsetBytes)
            [System.Array]::Reverse($lengthBytes)
        }

        $outStream.Write($offsetBytes, 0, 8)
        $outStream.Write($lengthBytes, 0, 8)
        $outStream.Write($digestBytes, 0, 32)
        $outStream.Write($magicBytes, 0, 8)
    } finally {
        $outStream.Dispose()
    }

    if (Test-Path -LiteralPath $TargetExePath) {
        Remove-Item -LiteralPath $TargetExePath -Force
    }
    Move-Item -LiteralPath $tempOutputPath -Destination $TargetExePath -Force
    return $payloadOffset
}

function Assert-WrittenSingleExe {
    param(
        [string]$ExePath,
        [Int64]$ExpectedOffset,
        [Int64]$ExpectedLength
    )

    $stream = [System.IO.File]::OpenRead($ExePath)
    try {
        $trailerSize = 56
        if ($stream.Length -ne ($ExpectedOffset + $ExpectedLength + $trailerSize)) {
            throw "Written single-file EXE size mismatch."
        }

        $trailer = New-Object byte[] $trailerSize
        $stream.Seek($stream.Length - $trailerSize, [System.IO.SeekOrigin]::Begin) | Out-Null
        $readTotal = 0
        while ($readTotal -lt $trailerSize) {
            $n = $stream.Read($trailer, $readTotal, $trailerSize - $readTotal)
            if ($n -le 0) { throw "Failed to read written trailer." }
            $readTotal += $n
        }

        $magicText = [System.Text.Encoding]::ASCII.GetString($trailer, 48, 8)
        if ($magicText -ne 'SDEXE001') {
            throw "Written trailer magic mismatch: $magicText"
        }

        $readOffset = [System.BitConverter]::ToInt64($trailer, 0)
        $readLength = [System.BitConverter]::ToInt64($trailer, 8)
        if ($readOffset -ne $ExpectedOffset -or $readLength -ne $ExpectedLength) {
            throw "Written trailer offset/length mismatch."
        }

        $stream.Seek($readOffset, [System.IO.SeekOrigin]::Begin) | Out-Null
        $buffer = New-Object byte[] 65536
        $remaining = $readLength
        $hasher = [System.Security.Cryptography.SHA256]::Create()
        try {
            while ($remaining -gt 0) {
                $chunk = [int][Math]::Min([Int64]$buffer.Length, $remaining)
                $got = $stream.Read($buffer, 0, $chunk)
                if ($got -le 0) { throw "Unexpected EOF during trailer verification." }
                $hasher.TransformBlock($buffer, 0, $got, $null, 0) | Out-Null
                $remaining -= $got
            }
            $hasher.TransformFinalBlock([byte[]]@(), 0, 0) | Out-Null
            for ($i = 0; $i -lt 32; $i++) {
                if ($hasher.Hash[$i] -ne $trailer[16 + $i]) {
                    throw "Written payload SHA-256 self-check failed."
                }
            }
        } finally {
            $hasher.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
}

$resolvedReleaseDir = (Resolve-Path -LiteralPath $ReleaseDir).Path
$resolvedStubPath = (Resolve-Path -LiteralPath $StubExePath).Path
$resolvedZipPath = [System.IO.Path]::GetFullPath($StagingZipPath)
$resolvedOutputExe = [System.IO.Path]::GetFullPath($OutputExePath)

Build-CleanPayloadZip -ResolvedReleaseDir $resolvedReleaseDir -TargetZipPath $resolvedZipPath
$writtenOffset = Write-SingleExeWithTrailer -SourceStubPath $resolvedStubPath -SourceZipPath $resolvedZipPath -TargetExePath $resolvedOutputExe
$zipLength = (Get-Item -LiteralPath $resolvedZipPath).Length
Assert-WrittenSingleExe -ExePath $resolvedOutputExe -ExpectedOffset $writtenOffset -ExpectedLength $zipLength

$finalFileInfo = Get-Item -LiteralPath $resolvedOutputExe
$finalHash = (Get-FileHash -LiteralPath $resolvedOutputExe -Algorithm SHA256).Hash
Write-Host ("Single-file EXE built: {0} ({1} bytes, payloadOffset={2}, SHA256={3})" -f $finalFileInfo.FullName, $finalFileInfo.Length, $writtenOffset, $finalHash)
