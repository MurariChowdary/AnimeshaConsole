# start.ps1 -- one command to run Animesha on a Windows edge PC.
#
#   .\start.ps1 console                  the site console (opens it if the service already runs)
#   .\start.ps1 install-service          install the Windows service (services.msc): at boot, no sign-in (Admin)
#   .\start.ps1 service-status           is the service up?
#   .\start.ps1 manager                  Animesha Manager: the Windows app for all of this
#   .\start.ps1 uninstall-service        stop it and remove it (Admin)
#   .\start.ps1 autostart                older option: start the console at logon instead
#   .\start.ps1 test                     every test suite
#   .\start.ps1 store --camera entrance  one camera, the whole store preset
#   .\start.ps1 s2t-sync                 the Stock2Track sync agent on its own
#
# The same modes as start.sh, so the README's ./start.sh <mode> examples work as
# .\start.ps1 <mode>. Anything after the mode passes straight through.
#
# If PowerShell refuses to run scripts ("running scripts is disabled"), use
# start.cmd instead -- it runs this file with the execution policy bypassed for
# this one process, without changing the machine's policy.
#
# Safe to run repeatedly: setup steps are skipped once they're done.

param(
    [Parameter(Position = 0)]
    [string]$Mode = "console",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest = @()
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# No mode word but arguments (`.\start.ps1 --source ...`) means the live preset,
# as with start.sh. No arguments at all -- a double-click -- means the console,
# which is what someone at a Windows edge PC wants far more often.
if (-not $PSBoundParameters.ContainsKey("Mode") -and $Rest.Count -gt 0) { $Mode = "live" }

# Python writes UTF-8 to its console and its log files whatever the code page:
# the services print arrows, dashes and people's names, and cp1252 cannot.
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$VenvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$Detector = "models\face_detection_yunet_2023mar.onnx"
$Recognizer = "models\face_recognition_sface_2021dec.onnx"
$DetectorPerson = "models\object_detection_yolox_2022nov.onnx"

function Info($text) { Write-Host "-> $text" -ForegroundColor Cyan }

# Run a program whose stderr may say something. Under "Stop", Windows PowerShell
# 5.1 turns any native stderr line into a terminating error, even with 2>$null --
# a failed "import cv2" probe or a "task not found" would abort the whole script.
# Callers check $LASTEXITCODE instead.
function Invoke-Native([scriptblock]$command) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $command } finally { $ErrorActionPreference = $saved }
}

function Find-Python {
    # The py launcher first: it is what a python.org install puts on PATH, and it
    # can pick 3.12 specifically. `python` alone is often the Microsoft Store
    # stub on a fresh Windows, which opens the Store instead of running anything.
    if ($env:PYTHON_BIN) { return @($env:PYTHON_BIN) }
    foreach ($version in @("3.12", "3.11")) {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            Invoke-Native { & py "-$version" -c "import sys" 2>$null }
            if ($LASTEXITCODE -eq 0) { return @("py", "-$version") }
        }
    }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python -and $python.Source -notlike "*WindowsApps*") { return @($python.Source) }
    throw "No Python 3.11/3.12 found. Install it from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH'), then run this again."
}

function Require-Source([string[]]$argv) {
    foreach ($a in $argv) {
        if ($a -match '^--(source|camera)(=|$)' -or $a -in @("-h", "--help")) { return }
    }
    Write-Host "This build only talks to external cameras -- an RTSP/RTSPS/HTTP camera" -ForegroundColor Yellow
    Write-Host "or a video file. Pass one of:"
    Write-Host "  .\start.ps1 $Mode --source rtsps://user:pass@192.168.1.45:554/video/live?channel=1"
    Write-Host "  .\start.ps1 $Mode --source clip.mp4"
    Write-Host "  .\start.ps1 $Mode --camera entrance      (a camera configured in .\start.ps1 console)"
    exit 1
}

function Need-PersonDetector {
    if (-not (Test-Path $DetectorPerson)) {
        Info "Downloading the person detector (34 MB, once)"
        & $VenvPy -m src.download_models
    }
}

$ServiceName = "AnimeshaEdge"                 # services.msc: "Animesha Edge Server"
$ServiceDisplay = "Animesha Edge Server"
$ServiceDescription = "Animesha edge server: cameras, the site console (http://localhost:8800), Stock2Track sync and remote access."
$ServiceTask = "Animesha Edge Server"         # the older Task Scheduler install, replaced by the service
$ConsoleUrl = "http://localhost:8800/"

function Test-Console {
    try { (Invoke-WebRequest -Uri "http://127.0.0.1:8800/api/auth/state" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 }
    catch { $false }
}

function Require-Admin([string]$what) {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host "$what changes what Windows starts at boot, so it needs Administrator." -ForegroundColor Yellow
        Write-Host "Right-click the Start button > 'Terminal (Admin)' or 'Windows PowerShell (Admin)', then:"
        Write-Host "    cd `"$PSScriptRoot`""
        Write-Host "    .\start.cmd $what"
        exit 1
    }
}

# service\AnimeshaService.exe from its C# source, with the .NET Framework 4
# compiler that ships in every Windows 10/11 -- built here so no binary is ever
# downloaded or committed. Rebuilt when the source is newer.
function Build-CSharp([string]$name, [string]$what, [string[]]$options) {
    $source = Join-Path $PSScriptRoot "service\$name.cs"
    $exe = Join-Path $PSScriptRoot "service\$name.exe"
    if ((Test-Path $exe) -and (Get-Item $exe).LastWriteTime -ge (Get-Item $source).LastWriteTime) { return $exe }
    $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe" }
    if (-not (Test-Path $csc)) { throw "The .NET Framework 4 compiler (csc.exe) is missing -- turn on '.NET Framework 4.8' in Windows Features." }
    Info "Building $what ..."
    Invoke-Native { & $csc /nologo "/out:$exe" @options $source | Out-Host }
    if ($LASTEXITCODE -ne 0) { throw "Could not build service\$name.exe -- see the messages above." }
    return $exe
}

function Build-ServiceHost {
    Build-CSharp "AnimeshaService" "the Windows service host" @("/target:exe", "/reference:System.ServiceProcess.dll")
}

# Animesha Manager: the small Windows app to install, control and set up the service.
function Build-Manager {
    Build-CSharp "AnimeshaManager" "Animesha Manager" @("/target:winexe",
        "/win32icon:$(Join-Path $PSScriptRoot 'assets\animesha.ico')",
        "/win32manifest:$(Join-Path $PSScriptRoot 'service\AnimeshaManager.manifest')",
        "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
        "/reference:System.ServiceProcess.dll", "/reference:System.Web.Extensions.dll")
}

# "Animesha Manager" in the Start menu and on the desktop -- for everyone when
# run as Administrator (install-service), else for this user.
function Add-ManagerShortcuts([string]$exe, [bool]$everyone) {
    $shell = New-Object -ComObject WScript.Shell
    $places = if ($everyone) {
        @([Environment]::GetFolderPath("CommonPrograms"), [Environment]::GetFolderPath("CommonDesktopDirectory"))
    } else {
        @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))
    }
    foreach ($folder in $places) {
        $link = $shell.CreateShortcut((Join-Path $folder "Animesha Manager.lnk"))
        $link.TargetPath = $exe
        $link.WorkingDirectory = Split-Path $exe
        $link.IconLocation = "$exe,0"
        $link.Description = "Install, control and set up the Animesha edge server"
        $link.Save()
    }
}

function Run-Py([string[]]$argv) {
    & $VenvPy @argv
    exit $LASTEXITCODE
}

# --- 1. virtualenv ---------------------------------------------------------
if (-not (Test-Path $VenvPy)) {
    $py = Find-Python
    Info "Creating virtualenv with $($py -join ' ') ..."
    $pyExe = $py[0]
    $pyArgs = @()
    if ($py.Length -gt 1) { $pyArgs = $py[1..($py.Length - 1)] }
    & $pyExe @pyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtualenv." }
    & $VenvPy -m pip install --quiet --upgrade pip
}

# --- 2. dependencies -------------------------------------------------------
Invoke-Native { & $VenvPy -c "import cv2, numpy, scipy" 2>$null }
if ($LASTEXITCODE -ne 0) {
    Info "Installing dependencies (opencv-python, numpy, scipy) ..."
    & $VenvPy -m pip install --quiet -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed -- see the messages above." }
}

# --- 3. models -------------------------------------------------------------
if (-not (Test-Path $Detector) -or -not (Test-Path $Recognizer)) {
    Info "Downloading models (~37 MB, one time) ..."
    & $VenvPy -m src.download_models
}

# --- 3.5. .env -------------------------------------------------------------
# Optional and never committed: KEY=value lines exported to this process, the
# same as start.sh's `set -a; source .env`.
if (Test-Path ".env") {
    foreach ($line in Get-Content ".env") {
        $line = $line.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line -match '^\s*(?:export\s+)?([^=\s]+)\s*=\s*(.*)$') {
            $value = $Matches[2].Trim().Trim('"').Trim("'")
            Set-Item -Path "Env:$($Matches[1])" -Value $value
        }
    }
}

# --- 4. dispatch -----------------------------------------------------------
switch ($Mode) {
    "enroll" {
        if ($Rest.Count -eq 0 -or $Rest[0].StartsWith("-")) {
            Write-Host 'Usage: .\start.ps1 enroll "Your Name" --source ...' -ForegroundColor Yellow
            exit 1
        }
        $name = $Rest[0]
        $more = @(); if ($Rest.Count -gt 1) { $more = $Rest[1..($Rest.Count - 1)] }
        Write-Host ""
        Write-Host "Enrolling: $name"
        Write-Host "  A window will open. With a green box on your face, press SPACE to capture."
        Write-Host ""
        Run-Py (@("-m", "src.enroll", "--name", $name) + $more)
    }
    "events"         { Run-Py (@("-m", "src.show_events") + $Rest) }
    "count"          { Require-Source $Rest; Need-PersonDetector; Run-Py (@("-m", "src.count") + $Rest) }
    "run"            { Require-Source $Rest; Need-PersonDetector; Run-Py (@("-m", "src.run") + $Rest) }
    "store" {
        Require-Source $Rest; Need-PersonDetector
        $enrolled = @(Get-ChildItem -Path known_faces -Recurse -Include *.jpg -ErrorAction SilentlyContinue).Count
        if ($enrolled -eq 0) {
            Write-Host ""
            Write-Host "Nobody is enrolled, so no worker can be recognised: attendance stays empty"
            Write-Host "and every visit counts as a customer. Enrol each worker (with their consent):"
            Write-Host '    .\start.ps1 enroll "Worker Name" --source ...'
            Write-Host ""
        }
        Run-Py (@("-m", "src.run", "--count", "--visits", "--track-attendance") + $Rest)
    }
    "goods"          { Require-Source $Rest; Run-Py (@("-m", "src.goods") + $Rest) }
    "deliveries"     { Run-Py (@("-m", "src.goods_log") + $Rest) }
    "attendance"     { Run-Py (@("-m", "src.attendance") + $Rest) }
    "test" {
        # Every suite runs even if an earlier one fails, so one report shows everything.
        $status = 0
        foreach ($suite in @("tests.test_counting", "tests.test_goods", "tests.test_item_groups", "tests.test_s2t_snapshots", "tests.test_platform", "tests.test_camera_check", "tests.test_site_api", "tests.test_item_text", "tests.test_service", "tests.test_relay", "tests.test_belt_sessions")) {
            Write-Host ""
            Write-Host "== $suite" -ForegroundColor Cyan
            if ($suite -eq "tests.test_counting") { & $VenvPy -m $suite @Rest } else { & $VenvPy -m $suite }
            if ($LASTEXITCODE -ne 0) { $status = 1 }
        }
        exit $status
    }
    "line"           { Require-Source $Rest; Need-PersonDetector; Run-Py (@("-m", "src.line") + $Rest) }
    "check"          { Require-Source $Rest; Need-PersonDetector; Run-Py (@("-m", "src.check") + $Rest) }
    "camera-info"    { Require-Source $Rest; Run-Py (@("-m", "src.camera_info") + $Rest) }
    "probe"          { Run-Py (@("-m", "src.camera_probe") + $Rest) }
    "pos"            { Run-Py (@("-m", "src.pos") + $Rest) }
    "validate"       { Run-Py (@("-m", "src.validate") + $Rest) }
    "review"         { Run-Py (@("-m", "src.review") + $Rest) }
    "who"            { Run-Py (@("-m", "src.who") + $Rest) }
    "group-unknowns" { Run-Py (@("-m", "src.backfill_strangers") + $Rest) }
    "merge-unknowns" { Run-Py (@("-m", "src.merge_strangers") + $Rest) }
    "clean-gallery"  { Run-Py (@("-m", "src.clean_gallery") + $Rest) }
    "dashboard"      { Run-Py (@("-m", "src.dashboard") + $Rest) }
    "console" {
        # Already up (the service, or another window)? Then the console is just
        # a page: open it rather than start a second one that cannot bind.
        if ($Rest.Count -eq 0 -and (Test-Console)) {
            Write-Host "Animesha is already running -- opening $ConsoleUrl"
            Start-Process $ConsoleUrl
            exit 0
        }
        Run-Py (@("-m", "src.console") + $Rest)
    }
    "open" { Start-Process $ConsoleUrl }
    "manager" {
        # Build (first time, or after an update) and open Animesha Manager.
        $exe = Build-Manager
        $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        Add-ManagerShortcuts $exe $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        Start-Process -FilePath $exe
        Write-Host "Animesha Manager is open, and in the Start menu and on the desktop from now on."
    }
    "install-service" {
        # A real Windows service (services.msc): "Animesha Edge Server", LocalSystem,
        # automatic start at boot before anyone signs in, no window. The service is
        # service\AnimeshaService.exe, compiled here from its C# source by the
        # compiler every Windows already has -- nothing is downloaded. It runs
        # src.service, which keeps the console up; Windows restarts the service
        # itself if it ever fails.
        Require-Admin "install-service"
        $exe = Build-ServiceHost
        # Run from Animesha Manager, its own exe is in use and cannot be rebuilt;
        # the install must not fail over that -- the running copy keeps working.
        try { Add-ManagerShortcuts (Build-Manager) $true }
        catch { Write-Host "Animesha Manager was not rebuilt because it is open. It still works; '.\start.cmd manager' updates it later." -ForegroundColor Yellow }
        # Replace the older Task Scheduler install, and anything it left running.
        if (Get-ScheduledTask -TaskName $ServiceTask -ErrorAction SilentlyContinue) {
            Info "Replacing the older scheduled-task install ..."
            Stop-ScheduledTask -TaskName $ServiceTask -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $ServiceTask -Confirm:$false
        }
        if (Get-ScheduledTask -TaskName "Animesha Console" -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName "Animesha Console" -Confirm:$false
        }
        $existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if ($existing) {
            Info "Updating the existing service ..."
            if ($existing.Status -ne "Stopped") { Stop-Service -Name $ServiceName -Force }
            Invoke-Native { sc.exe config $ServiceName binPath= "`"$exe`"" start= auto | Out-Null }
        } else {
            # Stop whatever runs by hand or from the old task: the service starts its own.
            Invoke-Native { & $VenvPy -m src.service --stop | Out-Null }
            New-Service -Name $ServiceName -BinaryPathName "`"$exe`"" -DisplayName $ServiceDisplay `
                -StartupType Automatic -Description $ServiceDescription | Out-Null
        }
        # If the service itself ever fails, Windows starts it again: after 5 s, 10 s, then every 30 s.
        Invoke-Native { sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null }
        Invoke-Native { sc.exe failureflag $ServiceName 1 | Out-Null }
        Start-Service -Name $ServiceName
        Write-Host "Starting..." -NoNewline
        for ($i = 0; $i -lt 30 -and -not (Test-Console); $i++) { Start-Sleep -Seconds 2; Write-Host "." -NoNewline }
        Write-Host ""
        $shortcut = Join-Path ([Environment]::GetFolderPath("CommonDesktopDirectory")) "Animesha.url"
        $icon = Join-Path $PSScriptRoot "assets\animesha.ico"
        Set-Content -Path $shortcut -Encoding ASCII `
            -Value "[InternetShortcut]`r`nURL=$ConsoleUrl`r`nIconFile=$icon`r`nIconIndex=0`r`n"
        if (Test-Console) {
            Write-Host "Animesha is now the Windows service '$ServiceDisplay' (services.msc)." -ForegroundColor Green
            Write-Host "It starts with Windows (no sign-in needed), restarts itself if it stops, and" -ForegroundColor Green
            Write-Host "keeps cameras, schedules, sync and remote access running." -ForegroundColor Green
            Write-Host "Open the console any time: $ConsoleUrl  (or the 'Animesha' icon on the desktop)"
        } else {
            Write-Host "The service is installed but the console has not answered yet. Check:" -ForegroundColor Yellow
            Write-Host "  .\start.cmd service-status   and   data\logs\service.log, data\logs\console.log"
        }
    }
    "uninstall-service" {
        Require-Admin "uninstall-service"
        $existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if ($existing) {
            # Stopping the service halts everything; the cameras that were running
            # come back if Animesha is started again (by hand, or a new install).
            if ($existing.Status -ne "Stopped") { Stop-Service -Name $ServiceName -Force }
            Invoke-Native { sc.exe delete $ServiceName | Out-Null }
            Write-Host "Removed the '$ServiceDisplay' service."
        }
        if (Get-ScheduledTask -TaskName $ServiceTask -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $ServiceTask -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $ServiceTask -Confirm:$false
            Write-Host "Removed the older '$ServiceTask' scheduled task."
        }
        Invoke-Native { & $VenvPy -m src.service --stop }
        Remove-Item -Path (Join-Path ([Environment]::GetFolderPath("CommonDesktopDirectory")) "Animesha.url") -ErrorAction SilentlyContinue
        Write-Host "Animesha is stopped and will not start with Windows. Run it by hand with: .\start.cmd console"
    }
    "service-status" {
        $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if ($svc) {
            Write-Host "Windows service: '$ServiceDisplay' ($ServiceName) is $($svc.Status), start type $($svc.StartType)"
        } elseif (Get-ScheduledTask -TaskName $ServiceTask -ErrorAction SilentlyContinue) {
            Write-Host "Older scheduled-task install. Switch to the Windows service with: .\start.cmd install-service (as Administrator)" -ForegroundColor Yellow
        } else {
            Write-Host "Windows service: not installed   (install with: .\start.cmd install-service, as Administrator)"
        }
        Invoke-Native { & $VenvPy -m src.service --status }
        exit $LASTEXITCODE
    }
    "api"            { Run-Py (@("-m", "src.api") + $Rest) }
    "s2t-sync"       { Run-Py (@("-m", "src.s2t_sync") + $Rest) }
    "belt" {
        # The belt counter (src/item_groups.py); belt.sh's checks are bash, so
        # on Windows the module is run directly with the same arguments.
        Require-Source $Rest
        Run-Py (@("-m", "src.item_groups") + $Rest)
    }
    "faces" {
        $dir = "data\faces"
        $all = @(Get-ChildItem -Path $dir -Recurse -Filter *.jpg -ErrorAction SilentlyContinue)
        $unknown = @($all | Where-Object { $_.Name -like "*_Unknown*" })
        Write-Host ""
        Write-Host "Saved faces are in:  $(Join-Path $PSScriptRoot $dir)"
        Write-Host "  $($all.Count) saved, $($unknown.Count) of them not yet identified"
        Write-Host ""
        if ($all.Count -eq 0) {
            Write-Host "Nothing saved yet -- the camera only keeps faces when asked:"
            Write-Host "    .\start.ps1 --save-faces --save-unknown-only --source ..."
        } else {
            Write-Host "Name them with:  .\start.ps1 review"
            Start-Process explorer.exe (Join-Path $PSScriptRoot $dir)
        }
    }
    "watch" {
        Require-Source $Rest
        Write-Host ""
        Write-Host "Running unattended."
        Write-Host "  each new stranger -> data\faces\    (name them: .\start.ps1 review)"
        Write-Host "  recognised faces  -> logged only, gallery left alone"
        Write-Host ""
        Run-Py (@("-m", "src.app", "--save-faces") + $Rest)
    }
    "autostart" {
        # A logon task for this user, not a service: the console needs no admin
        # rights, and a camera opened from a service session cannot show the
        # preview windows the setup tools use. Set the PC to sign in
        # automatically and this survives power cuts and Windows updates; the
        # console then restarts the cameras that were running (Runner.resume).
        $task = "Animesha Console"
        if ($Rest -contains "--remove") {
            schtasks /Delete /TN $task /F | Out-Null
            Write-Host "Removed the '$task' logon task."
            exit 0
        }
        $cmd = Join-Path $PSScriptRoot "start.cmd"
        schtasks /Create /TN $task /SC ONLOGON /RL LIMITED /F /TR "`"$cmd`" console --no-open" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Could not create the logon task." }
        Write-Host "The console will start at every logon of $env:USERNAME, resume the cameras"
        Write-Host "that were running, and restart Stock2Track sync if it is switched on."
        Write-Host "Remove it with:  .\start.ps1 autostart --remove"
    }
    "live" { Require-Source $Rest; Run-Py (@("-m", "src.app") + $Rest) }
    default {
        # No mode word: everything is arguments for the live preset, exactly as
        # `./start.sh --source ...` does.
        $argv = @($Mode) + $Rest
        Require-Source $argv
        Run-Py (@("-m", "src.app") + $argv)
    }
}
