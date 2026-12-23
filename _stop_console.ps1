# ============================================================================
#  _stop_console.ps1 -- one-click stop for the GPU console web server.
#
#  KEEP THIS FILE PURE ASCII.  Windows PowerShell 5.1 reads BOM-less files in
#  the OEM codepage, so any Chinese in here would be mangled.  The Chinese
#  banner lives in _help_stop.txt and is read back as explicit UTF-8, then
#  written with Write-Host (which goes through the console API and therefore
#  renders correctly whatever the active code page is).
#
#  Strategy, in order:
#    1. Ask every plausible port to shut down over HTTP (POST /api/shutdown).
#       A graceful stop also lets the launcher window close by itself.
#    2. Whatever is still listening gets killed, using only plain Win32 tools:
#         netstat -ano   -> owning PID of the listening socket
#         tasklist       -> confirm the image really is python
#         taskkill /F    -> stop it
#       No WMI: Get-CimInstance is unavailable on some machines, which made an
#       earlier version of this script unable to clean anything up.
#    3. Remove the record files.
#
#  Exit codes:  0 = stopped something,  3 = nothing was running,  1 = still up
# ============================================================================
param([int[]]$Ports)

$ErrorActionPreference = 'Continue'

$here     = Split-Path -Parent $MyInvocation.MyCommand.Path
$pidFile  = Join-Path $here 'server.pid'
$portFile = Join-Path $here 'server.port'
$helpFile = Join-Path $here '_help_stop.txt'

if (Test-Path -LiteralPath $helpFile) {
    Get-Content -LiteralPath $helpFile -Encoding UTF8 | ForEach-Object { Write-Host $_ }
}

function Read-IntFile($path, $fallback) {
    if (Test-Path -LiteralPath $path) {
        $raw = Get-Content -LiteralPath $path -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($raw -match '^\s*\d+\s*$') { return [int]$raw.Trim() }
    }
    return $fallback
}

function Test-PortServing($port) {
    try {
        Invoke-WebRequest -Uri ("http://127.0.0.1:{0}/" -f $port) -UseBasicParsing -TimeoutSec 2 | Out-Null
        return $true
    } catch {
        return $false
    }
}

function Get-ListenPid($port) {
    # netstat -ano row looks like:
    #   TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  34812
    # so match LISTENING anywhere (the PID is the last token), never at end-of-line.
    foreach ($line in (netstat -ano)) {
        $t = $line.Trim()
        if ($t -notmatch 'LISTENING') { continue }
        $parts = $t -split '\s+'
        if ($parts.Count -lt 5) { continue }
        if ($parts[1] -match (':' + $port + '$')) {
            return [int]$parts[$parts.Count - 1]
        }
    }
    return 0
}

function Get-ImageName($procId) {
    # Get-Process first: no external tool, works for anything we can see.
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($p) { return ($p.ProcessName + '.exe') }
    # Fallback for machines where Get-Process is restricted.
    $out = tasklist /FI ("PID eq {0}" -f $procId) /NH /FO CSV 2>$null
    foreach ($line in @($out)) {
        if ($line -match '^"([^"]+)"') { return $matches[1] }
    }
    return ''
}

# --- candidate ports ---------------------------------------------------------
if ($Ports -and $Ports.Count -gt 0) {
    $ports = @($Ports)
} else {
    $ports = @()
    $recorded = Read-IntFile $portFile 0
    if ($recorded -gt 0) { $ports += $recorded }
    foreach ($p in 8765..8784) { if ($ports -notcontains $p) { $ports += $p } }
}

# --- 1. graceful shutdown ----------------------------------------------------
$graceful = 0
foreach ($port in $ports) {
    try {
        $reply = Invoke-RestMethod -Method Post `
            -Uri ("http://127.0.0.1:{0}/api/shutdown" -f $port) -TimeoutSec 3
        if ($reply.ok) {
            $graceful++
            Write-Host ("  shutdown accepted on port {0}" -f $port)
        }
    } catch { }
}

if ($graceful -gt 0) {
    $recordedPid = Read-IntFile $pidFile 0
    for ($i = 0; $i -lt 40; $i++) {
        if ($recordedPid -le 0) { break }
        if (-not (Get-Process -Id $recordedPid -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 200
    }
    Start-Sleep -Milliseconds 400
}

# --- 2. kill whatever is still holding a port --------------------------------
$killed = 0
foreach ($port in $ports) {
    if (-not (Test-PortServing $port)) { continue }
    $ownerPid = Get-ListenPid $port
    if ($ownerPid -le 0) {
        Write-Host ("  port {0} is busy but netstat did not name the owner" -f $port)
        continue
    }
    $image = Get-ImageName $ownerPid
    if (-not $image) {
        Write-Host ("  port {0} is held by PID {1}, but the process could not be identified" -f $port, $ownerPid)
        Write-Host ("    stop it manually:  taskkill /PID {0} /F" -f $ownerPid)
        continue
    }
    if ($image -notmatch '^python') {
        Write-Host ("  port {0} is held by PID {1} ({2}) - not a python process, leaving it alone" -f $port, $ownerPid, $image)
        continue
    }
    Write-Host ("  force stopping PID {0} ({1}) on port {2}" -f $ownerPid, $image, $port)
    $ok = $false
    try {
        Stop-Process -Id $ownerPid -Force -ErrorAction Stop
        $ok = $true
    } catch {
        Write-Host ("    Stop-Process: " + $_.Exception.Message)
    }
    if (-not $ok) {
        taskkill /PID $ownerPid /F 2>&1 | ForEach-Object { Write-Host ("    " + $_) }
    }
    $killed++
    Start-Sleep -Milliseconds 500
}
if ($killed -gt 0) { Start-Sleep -Milliseconds 500 }

# --- 3. tidy up --------------------------------------------------------------
$still = @()
foreach ($port in $ports) { if (Test-PortServing $port) { $still += $port } }

if ($still.Count -eq 0) {
    foreach ($f in @($pidFile, $portFile)) {
        if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue }
    }
}

# Also drop any leftover askpass helpers. They do not store the passphrase on
# disk (it is passed through the child process environment), but stale files
# should still be removed. server.py removes its own copy on a clean exit; this
# covers the case where the console window was killed instead.
foreach ($name in @('gpu_console_askpass.cmd', 'gpu_console_askpass.sh', 'gpu_console_askpass.py', 'gpu_console_known_hosts')) {
    $helper = Join-Path $env:TEMP $name
    if (Test-Path -LiteralPath $helper) {
        Remove-Item -LiteralPath $helper -Force -ErrorAction SilentlyContinue
    }
}

Write-Host ''
if ($graceful -eq 0 -and $killed -eq 0 -and $still.Count -eq 0) {
    Write-Host '  no GPU console server found.'
    exit 3
}
if ($still.Count -gt 0) {
    Write-Host ("  still serving on port(s): {0}" -f ($still -join ', '))
    Write-Host '  failed to stop the server.'
    exit 1
}
Write-Host '  server stopped.'
exit 0
