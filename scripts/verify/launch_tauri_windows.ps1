# Install Tauri via NSIS, launch the shell, and wait for the backend.
# Outputs BASE_URL to $env:GITHUB_ENV for subsequent steps.
$ErrorActionPreference = "Stop"

# 1. Run NSIS silent install (matches real user installer).
#    /S = silent, run the installer to completion before continuing.
$installer = Get-ChildItem dist/QwenPaw-Tauri-*-Windows-setup.exe |
  Select-Object -First 1
if (-not $installer) { throw "NSIS installer not found in dist/" }
Write-Host "Installing $($installer.Name) silently..."
$proc = Start-Process -FilePath $installer.FullName -ArgumentList "/S" `
  -Wait -PassThru -NoNewWindow
Write-Host "Installer exited with code $($proc.ExitCode)"
if ($proc.ExitCode -ne 0) {
  throw "NSIS installer failed (exit $($proc.ExitCode))"
}
# Tauri NSIS spawns elevated child + finishes immediately; allow time for
# files to settle.
Start-Sleep -Seconds 5

# 2. Locate the installed Tauri exe.
#    Priority: registry InstallLocation (canonical) → known candidate dirs.
$tauriExe = $null

# Try registry first — Tauri NSIS always writes InstallLocation.
foreach ($hive in @("HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")) {
  $reg = Get-ChildItem $hive -ErrorAction SilentlyContinue |
    Where-Object { (Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue).DisplayName -match "QwenPaw" } |
    Select-Object -First 1
  if ($reg) {
    $loc = (Get-ItemProperty $reg.PSPath).InstallLocation
    if ($loc -and (Test-Path $loc)) {
      $found = Get-ChildItem -Path $loc -Filter "qwenpaw-desktop.exe" `
        -Recurse -Depth 3 -ErrorAction SilentlyContinue |
        Select-Object -First 1
      if ($found) { $tauriExe = $found.FullName; break }
    }
  }
}

# Fallback: search known install candidate directories.
if (-not $tauriExe) {
  $candidateRoots = @(
    (Join-Path $env:LOCALAPPDATA "QwenPaw Desktop"),
    (Join-Path $env:LOCALAPPDATA "Programs\QwenPaw Desktop"),
    (Join-Path $env:ProgramFiles "QwenPaw Desktop"),
    (Join-Path ${env:ProgramFiles(x86)} "QwenPaw Desktop")
  )
  foreach ($root in $candidateRoots) {
    if (Test-Path $root) {
      $found = Get-ChildItem -Path $root -Filter "qwenpaw-desktop.exe" `
        -Recurse -Depth 3 -ErrorAction SilentlyContinue |
        Select-Object -First 1
      if ($found) { $tauriExe = $found.FullName; break }
    }
  }
}

if (-not $tauriExe) {
  Write-Host "=== DEBUG: install location not found ==="
  Write-Host "Registry entries matching QwenPaw:"
  foreach ($hive in @("HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                      "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")) {
    Get-ChildItem $hive -ErrorAction SilentlyContinue |
      Where-Object { (Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue).DisplayName -match "QwenPaw" } |
      ForEach-Object { Write-Host "  $((Get-ItemProperty $_.PSPath).InstallLocation)" }
  }
  throw "Tauri exe not found after NSIS install"
}
Write-Host "Installed at: $tauriExe"

# 2b. Verify WebView2 bootstrapper is bundled in the install.
$installRoot = Split-Path $tauriExe -Parent
$wv2Files = Get-ChildItem -Path $installRoot -Filter "*WebView2*" `
  -Recurse -Depth 3 -ErrorAction SilentlyContinue
if ($wv2Files) {
  Write-Host "WebView2 bootstrapper present: $($wv2Files[0].Name)"
} else {
  Write-Host "::warning::WebView2 bootstrapper not found in install dir"
}

# 3. Launch the full Tauri shell with CDP debugging enabled.
#    This makes WebView2 expose a Chrome DevTools Protocol port so
#    Playwright can connect_over_cdp() to the real embedded webview.
#    Chromium 136+ / WebView2 136+ ignores --remote-debugging-port on the
#    default user data directory, so point WebView2 at a dedicated folder.
$cdpPort = 9222
$wv2UserDataDir = Join-Path $env:RUNNER_TEMP "qwenpaw-webview2-cdp"
New-Item -ItemType Directory -Force -Path $wv2UserDataDir | Out-Null
$env:WEBVIEW2_USER_DATA_FOLDER = $wv2UserDataDir
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=$cdpPort"
$stdoutLog = Join-Path $env:RUNNER_TEMP "qwenpaw-desktop-stdout.log"
$stderrLog = Join-Path $env:RUNNER_TEMP "qwenpaw-desktop-stderr.log"
$workingDir = Join-Path $env:USERPROFILE ".qwenpaw"
$env:QWENPAW_WORKING_DIR = $workingDir
$desktop = Start-Process -FilePath $tauriExe -PassThru `
  -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog

$portFile = Join-Path $workingDir "desktop_port"
$runtimeFile = Join-Path $workingDir "runtime\shared\runtime.json"
$port = $null
$portSource = ""
$backendLastError = ""

function Write-DesktopDiagnostics {
  $logDir = Join-Path $env:RUNNER_TEMP "qwenpaw-desktop-logs"
  New-Item -ItemType Directory -Force -Path $logDir | Out-Null
  $config = Get-Content console/src-tauri/tauri.conf.json -Raw | ConvertFrom-Json
  $nativeLogs = Join-Path $env:LOCALAPPDATA "$($config.identifier)\logs"
  $logs = @(
    $stdoutLog,
    $stderrLog,
    (Join-Path $workingDir "desktop.log"),
    (Join-Path $workingDir "runtime\shared\launcher.log")
  )
  $logs += @(Get-ChildItem $nativeLogs -Filter "*.log*" `
    -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName)
  foreach ($log in $logs) {
    if (Test-Path $log -PathType Leaf) {
      Copy-Item $log $logDir -Force -ErrorAction Continue
      Write-Host "=== $log ==="
      Get-Content $log -Tail 80 -ErrorAction Continue | ForEach-Object { Write-Host $_ }
    }
  }
  Write-Host "=== Backend readiness probe state ==="
  $desktopPortExists = Test-Path $portFile -PathType Leaf
  $desktopPortValue = if ($desktopPortExists) {
    try {
      "$(Get-Content $portFile -Raw -ErrorAction Stop)".Trim()
    } catch {
      "<read error: $($_.Exception.Message)>"
    }
  } else {
    "<missing>"
  }
  $runtimeJsonExists = Test-Path $runtimeFile -PathType Leaf
  $runtimeJsonPort = if ($runtimeJsonExists) {
    try {
      "$((Get-Content $runtimeFile -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop).port)"
    } catch {
      "<parse error: $($_.Exception.Message)>"
    }
  } else {
    "<missing>"
  }
  Write-Host "desktop_port ($portFile): exists=$desktopPortExists value=$desktopPortValue"
  Write-Host "runtime.json ($runtimeFile): exists=$runtimeJsonExists port=$runtimeJsonPort"
  Write-Host "last_probe: port=$port source=$portSource error=$backendLastError"
  Write-Host "=== Desktop process snapshot ==="
  Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @("qwenpaw-desktop.exe", "qwenpaw-backend.exe") } |
    Select-Object -Property @("Name", "ProcessId", "ParentProcessId", "CommandLine") |
    Format-List | Out-String | Write-Host
}

# 4. Wait for the sidecar to publish its port and respond.
#    Prefer desktop_port at WORKING_DIR root (~/.qwenpaw), and fall back to
#    runtime\shared\runtime.json (the canonical discovery file Tauri uses) in
#    case desktop_port is missing, locked, or stale.
$backendReady = $false
$deadline = (Get-Date).AddSeconds(120)
while ((Get-Date) -lt $deadline) {
  $desktop.Refresh()
  if ($desktop.HasExited) {
    Write-DesktopDiagnostics
    throw "Tauri shell exited before readiness (exit $($desktop.ExitCode))"
  }
  $candidates = @()
  if (Test-Path $portFile -PathType Leaf) {
    try {
      $rawPort = Get-Content $portFile -Raw -ErrorAction Stop
      if ($rawPort) {
        $trimmedPort = $rawPort.Trim()
        if ($trimmedPort -match '^\d+$') {
          $candidates += [PSCustomObject]@{
            Source = "desktop_port"
            Port = $trimmedPort
          }
        }
      }
    } catch {
      $backendLastError = "read desktop_port failed: $($_.Exception.Message)"
    }
  }
  if (Test-Path $runtimeFile -PathType Leaf) {
    try {
      $runtimeRaw = Get-Content $runtimeFile -Raw -ErrorAction Stop
      if ($runtimeRaw) {
        $runtimeMeta = $runtimeRaw | ConvertFrom-Json -ErrorAction Stop
        $runtimePort = "$($runtimeMeta.port)".Trim()
        if ($runtimePort -match '^\d+$' -and
            @($candidates | Where-Object { $_.Port -eq $runtimePort }).Count -eq 0) {
          $candidates += [PSCustomObject]@{
            Source = "runtime.json"
            Port = $runtimePort
          }
        }
      }
    } catch {
      $backendLastError = "read runtime.json failed: $($_.Exception.Message)"
    }
  }
  foreach ($candidate in $candidates) {
    $port = $candidate.Port
    $portSource = $candidate.Source
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:$port/api/version" `
        -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
      if ($r.StatusCode -eq 200) {
        Write-Host "Tauri app ready on port $port (source: $portSource)"
        $backendReady = $true
        break
      }
      $backendLastError = "GET /api/version on $port ($portSource) returned status $($r.StatusCode)"
    } catch {
      $backendLastError = "GET /api/version on $port ($portSource) failed: $($_.Exception.Message)"
    }
  }
  if ($backendReady) {
    break
  }
  Start-Sleep -Seconds 2
}
if (-not $backendReady) {
  Write-DesktopDiagnostics
  throw "Tauri backend did not become ready within 120s (shell PID $($desktop.Id))"
}

# 5. Auto-init creates BOOTSTRAP.md during startup. Remove it afterwards so
#    the verifier can drive the agent in normal QA mode.
$bootstrapMd = Join-Path $workingDir "workspaces\default\BOOTSTRAP.md"
if (Test-Path $bootstrapMd) { Remove-Item -Force $bootstrapMd }

# 6. Wait for CDP endpoint to become available.
$cdpUrl = "http://127.0.0.1:$cdpPort"
$cdpReady = $false
$cdpLastError = ""
for ($i = 1; $i -le 15; $i++) {
  try {
    $r = Invoke-WebRequest -Uri "$cdpUrl/json/version" `
      -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
    if ($r.StatusCode -eq 200) {
      Write-Host "CDP ready at $cdpUrl"
      $cdpReady = $true
      break
    }
  } catch {
    $cdpLastError = $_.Exception.Message
    Start-Sleep -Seconds 1
  }
}
if (-not $cdpReady) {
  Write-Host "::warning::CDP not available ($cdpLastError), falling back to standalone browser"
  Write-Host "=== WebView2 process snapshot ==="
  Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -eq "msedgewebview2.exe" } |
    Select-Object -Property @("ProcessId", "ParentProcessId", "CommandLine") |
    Format-List | Out-String | Write-Host
  $cdpUrl = ""
}

$baseUrl = "http://127.0.0.1:$port"
$env:BASE_URL = $baseUrl
$env:CDP_URL = $cdpUrl
"BASE_URL=$baseUrl" | Out-File -FilePath $env:GITHUB_ENV -Encoding utf8 -Append
"CDP_URL=$cdpUrl" | Out-File -FilePath $env:GITHUB_ENV -Encoding utf8 -Append
Write-Host "BASE_URL=$baseUrl"
Write-Host "CDP_URL=$cdpUrl"
