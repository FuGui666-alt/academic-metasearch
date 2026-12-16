[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ProjectRoot,
    [switch]$ValidateOnly
)

$ErrorActionPreference = "Stop"

function Get-ConfiguredPort {
    $raw = $env:METASEARCH_PORT
    if ([string]::IsNullOrEmpty($raw)) { return 8000 }
    if ($raw -cnotmatch "\A[0-9]{1,5}\z") {
        throw "METASEARCH_PORT must be an integer from 1 to 65535."
    }
    $value = [int]$raw
    if ($value -lt 1 -or $value -gt 65535) {
        throw "METASEARCH_PORT must be an integer from 1 to 65535."
    }
    return $value
}

function Test-FullyQualifiedPath {
    param([string]$Value)
    if ([string]::IsNullOrEmpty($Value)) { return $false }
    $normalized = $Value.Replace([char]92, [char]47)
    # IsPathRooted also accepts C:run.py and /run.py; neither proves a cwd.
    return $normalized -match "\A(?:[A-Za-z]:/|//[^/?]+/[^/?]+(?:/|\z))"
}

function Test-ProjectProcess {
    param($ProcessInfo, [string]$Root)
    if ($null -eq $ProcessInfo -or [string]::IsNullOrEmpty($ProcessInfo.ExecutablePath)) {
        return $false
    }
    if (-not (Test-FullyQualifiedPath $ProcessInfo.ExecutablePath)) { return $false }
    $exe = [IO.Path]::GetFullPath($ProcessInfo.ExecutablePath)
    # ASCII source also works with Windows PowerShell 5.1 default script decoding.
    $appName = -join @([char]0x5b66, [char]0x672f, [char]0x5143, [char]0x641c, [char]0x7d22)
    $appExe = $appName + ".exe"
    $portablePaths = @(
        (Join-Path $Root $appExe),
        (Join-Path $Root ("dist/" + $appName + "/" + $appExe))
    )
    if ($portablePaths -contains $exe) { return $true }
    if ([IO.Path]::GetFileName($exe) -notmatch "^python(?:w|3(?:[.][0-9]+)?)?[.]exe$") {
        return $false
    }
    if ([string]::IsNullOrEmpty($ProcessInfo.CommandLine)) { return $false }
    $tokens = @([regex]::Matches($ProcessInfo.CommandLine, '"([^"]*)"|([^\s"]+)') | ForEach-Object {
        if ($_.Groups[1].Success) { $_.Groups[1].Value } else { $_.Groups[2].Value }
    })
    # Only recognize a direct script launch, never -c/-m or a path in another argument.
    if ($tokens.Count -lt 2) { return $false }
    if ([IO.Path]::GetFileName($tokens[0]) -notmatch "^python(?:w|3(?:[.][0-9]+)?)?(?:[.]exe)?$") {
        return $false
    }
    $index = 1
    while ($index -lt $tokens.Count -and $tokens[$index] -in @("-B", "-u", "-O", "-OO", "-E", "-s", "-S", "-I")) {
        $index++
    }
    if ($index -ge $tokens.Count -or -not (Test-FullyQualifiedPath $tokens[$index])) {
        return $false
    }
    return [IO.Path]::GetFullPath($tokens[$index]) -eq (Join-Path $Root "run.py")
}

# Main
try {
    $port = Get-ConfiguredPort
    if ($ValidateOnly) { Write-Output $port; exit 0 }
    $root = (Resolve-Path -LiteralPath $ProjectRoot -ErrorAction Stop).ProviderPath
    Write-Output "Stopping Academic Metasearch (port $port)..."
    # Query all listening sockets once: an empty result is not a command failure.
    $owners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
        Where-Object { $_.LocalPort -eq $port } |
        Select-Object -ExpandProperty OwningProcess -Unique)
    if ($owners.Count -eq 0) { Write-Output "Not running."; exit 0 }
    $checked = @()
    foreach ($ownerId in $owners) {
        $info = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerId" -ErrorAction Stop
        if (-not (Test-ProjectProcess $info $root) -or $null -eq $info.CreationDate) {
            throw "Refusing to stop PID ${ownerId}: identity is not proven to belong to this project."
        }
        $checked += $info
    }
    # Recheck identity/creation time to reduce the chance of stopping a reused PID.
    foreach ($original in $checked) {
        $ownerId = $original.ProcessId
        $current = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerId" -ErrorAction Stop
        if (-not (Test-ProjectProcess $current $root) -or
            $current.CreationDate -ne $original.CreationDate -or
            $current.ExecutablePath -ne $original.ExecutablePath -or
            $current.CommandLine -ne $original.CommandLine) {
            throw "Refusing to stop PID ${ownerId}: process identity changed during inspection."
        }
        Stop-Process -Id $ownerId -Force -ErrorAction Stop
        Write-Output "Stopped PID $ownerId."
    }
    exit 0
} catch {
    [Console]::Error.WriteLine("[ERROR] " + $_.Exception.Message)
    exit 1
}
