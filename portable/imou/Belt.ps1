param([ValidateSet(8800,8817)][int]$Port=8817,[switch]$Restore,[switch]$Check)
$ErrorActionPreference='Stop'
$base="http://127.0.0.1:$Port"
$mac=((Read-Host 'Enter the registered belt camera MAC address') -replace '[:-]','').Trim().ToLowerInvariant()
if ($mac -notmatch '^[0-9a-f]{12}$') {throw 'Enter a valid camera MAC address.'}
$id="custom_sangam_imou_${mac}_v1"
$session=New-Object Microsoft.PowerShell.Commands.WebRequestSession
function Invoke-BeltApi($path,$body=$null) {
    $options=@{Uri="$base/api/$path";WebSession=$session;TimeoutSec=90;UseBasicParsing=$true}
    if ($null -ne $body) {
        $options.Method='Post'
        $options.Body=[Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $body -Depth 28 -Compress))
        $options.ContentType='application/json'
    }
    $result=Invoke-RestMethod @options
    if ($result.ok -eq $false) { throw "Request failed at $path. $($result.errors)" }
    return $result
}
$auth=Invoke-BeltApi 'auth/state'
if ($auth.password_set -and !$auth.authenticated) {
    $secret=Read-Host 'Local console password (not camera password)' -AsSecureString
    $credential=New-Object System.Management.Automation.PSCredential('console',$secret)
    $null=Invoke-BeltApi 'auth/login' @{password=$credential.GetNetworkCredential().Password}
    $credential=$null
}
$cams=@((Invoke-BeltApi 'bootstrap').cameras | Where-Object { ($_.mac -replace '[:-]','') -eq $mac })
if ($cams.Count -ne 1) {throw 'Need exactly one registered IMOU camera with the entered MAC.'}
$slot=$cams[0].slot
$read='cameras/ai-config?slot='+[Uri]::EscapeDataString($slot)
$current=Invoke-BeltApi $read
if ($current.camera.role -ne 'belt' -or !$current.ai_config) {throw 'Camera must already be configured for the conveyor.'}
$folder=Join-Path $env:LOCALAPPDATA "Sangam-Belt-Loadouts\$Port\$mac"
$file=Join-Path $folder 'original.json'
if ($Restore) {
    $profile=Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($profile.slot -ne $slot) {throw 'Original backup does not match this camera slot.'}
} else {
    $profile=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'IMOU-Belt.json') -Raw -Encoding UTF8 | ConvertFrom-Json
}
$null=Invoke-BeltApi 'cameras/ai-config/validate' @{slot=$slot;ai_config=$profile.ai_config}
Write-Host "Verified $slot on port $Port. Current worker running: $($current.service_status.running)"
if ($Check) {return}
$null=New-Item -ItemType Directory -Path $folder -Force
$backup=@{slot=$slot;ai_config=$current.ai_config;line=$current.camera.line;schedule=$cams[0].schedule}
$history=Join-Path $folder ((Get-Date -Format 'yyyyMMdd-HHmmss-fff')+'.json')
$backup | ConvertTo-Json -Depth 28 | Set-Content -LiteralPath $history -Encoding UTF8
if (!(Test-Path -LiteralPath $file)) {Copy-Item -LiteralPath $history -Destination $file}
Write-Host "Backup saved in $folder"
if (!$Restore) {
    $saved=Invoke-BeltApi 'ai/presets/save' @{preset_id=$id;name='Sangam IMOU - Belt Sacks (fixed ROI)';purpose='conveyor_counting';description='Tight belt ROI [0.495,0.02,0.855,0.985], horizontal line at 56 percent. Up IN, down OUT.';config=$profile.ai_config}
    $profile.ai_config=$saved.preset.config
    $profile | Add-Member -NotePropertyName schedule -NotePropertyValue @{mode='always'} -Force
}
function Set-BeltProfile($target) {
    $null=Invoke-BeltApi 'cameras/ai-config/save' @{slot=$slot;ai_config=$target.ai_config;line=$target.line;apply_now=$true;start_if_stopped=$false}
    if ($null -eq $target.line) { $null=Invoke-BeltApi 'cameras/line' @{slot=$slot;line=$null} }
    if ($target.schedule) {
        $result=Invoke-BeltApi 'cameras/schedule' @{slot=$slot;schedule=$target.schedule}
        if ($result.camera.schedule.mode -ne $target.schedule.mode) {throw 'Could not verify the camera schedule.'}
    }
}
try {
    Set-BeltProfile $profile
    $new=Invoke-BeltApi $read
    if ($new.ai_config.model.model_id -ne $profile.ai_config.model.model_id -or
        ($new.ai_config.roi.bounds -join ',') -ne ($profile.ai_config.roi.bounds -join ',') -or
        ($new.camera.line.p1 -join ',') -ne ($profile.line.p1 -join ',') -or
        ($new.camera.line.p2 -join ',') -ne ($profile.line.p2 -join ',') -or
        [bool]$new.camera.line.flip -ne [bool]$profile.line.flip) {throw 'Read-back did not match the loadout.'}
    Write-Host "Saved and verified $slot. Model $($new.ai_config.model.model_id), ROI $($new.ai_config.roi.bounds)"
    Write-Host 'Refresh Live View. Check direction with one sack.'
} catch {
    Write-Warning 'Could not verify the update. Attempting to restore previous settings.'
    Set-BeltProfile $backup
    throw
}
