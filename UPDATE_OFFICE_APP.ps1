# Update the office Windows service only. The portable release uses its own launcher.
param([switch]$CheckOnly)
$ErrorActionPreference='Stop'
$office='C:\Animesha'
$source=Join-Path $PSScriptRoot 'AnimeshaEdge\src'
$dest=Join-Path $office 'src'
$service=Get-CimInstance Win32_Service -Filter "Name='AnimeshaEdge'"
if (!$service -or $service.PathName.Trim('"') -ne "$office\service\AnimeshaService.exe") {throw 'Unexpected office installation.'}
$files=@(
'archive.py','belt_daily.py','camera_ai_config.py','console.py','dashboard.py','evidence.py',
'goods.py','goods_stage.py','item_groups.py','operations.py','run.py','site_api.py','stream.py',
'test_mode.py','unified_worker.py','video_delivery_processor.py','ai\belt_inference.py',
'ai\object_detector.py','ai\printed_sacks.py','geometry\crossing_engine.py',
'tracking\hungarian_tracker.py','web\app.js','web\operations.html'
)
foreach($name in $files) {
    if(!(Test-Path -LiteralPath (Join-Path $source $name) -PathType Leaf)){throw "Missing source file $name"}
}
$identity=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$CheckOnly -and !$identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){
    throw 'Right-click UPDATE_OFFICE_APP.bat and select Run as administrator to restart the office service.'
}
$baseUrl='http://127.0.0.1:8800'
if ($service.State -eq 'Running') {
    $job=(Invoke-RestMethod "$baseUrl/api/deliveries/active_job" -TimeoutSec 20).job
    if ($job.status -in @('processing','queued')) {throw 'Finish the video job before updating.'}
    $settings=(Invoke-RestMethod "$baseUrl/api/settings" -TimeoutSec 20).settings
    if (!$settings) {throw 'Could not check active deliveries.'}
    foreach($key in $settings.PSObject.Properties){
        if ($key.Name -like 'belt.*.delivery' -and $key.Value){throw 'Finish the named camera delivery before updating.'}
    }
}
Write-Host 'Office installation and source files checked.'
if($CheckOnly){return}
$backup=Join-Path $office ('backups\app-'+(Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $backup |Out-Null
foreach($name in $files) {
    $old=Join-Path $dest $name
    $saved=Join-Path $backup $name
    if(Test-Path -LiteralPath $old){
        New-Item -ItemType Directory -Path (Split-Path $saved) -Force|Out-Null
        Copy-Item -LiteralPath $old -Destination $saved
    }
}
Write-Host "Previous code saved in $backup"
Stop-Service -Name AnimeshaEdge
try {
    foreach($name in $files) {
        Copy-Item -LiteralPath (Join-Path $source $name) -Destination (Join-Path $dest $name) -Force
    }
    Start-Service -Name AnimeshaEdge
    for($i=0;$i -lt 70;$i++){
        Start-Sleep -Seconds 2
        try {
            $page=Invoke-WebRequest "$baseUrl/operations" -UseBasicParsing -TimeoutSec 5
            if($page.Content.Contains('activeVideos')){
                $summary=Invoke-RestMethod "$baseUrl/operations/summary" -TimeoutSec 10
                if ($null -ne $summary.PSObject.Properties['videos']) {
                    Write-Host "Updated. Open $baseUrl/#/overview and press Ctrl+Shift+R."
                    return
                }
            }
        }catch{continue}
    }
    throw 'The updated console did not respond.'
}catch{
    $failure=$_
    Stop-Service -Name AnimeshaEdge
    foreach($name in $files) {
        $saved=Join-Path $backup $name
        $target=Join-Path $dest $name
        if(Test-Path -LiteralPath $saved){Copy-Item -LiteralPath $saved -Destination $target -Force}
        elseif(Test-Path -LiteralPath $target -PathType Leaf){Remove-Item -LiteralPath $target}
    }
    if($service.State -eq 'Running'){Start-Service -Name AnimeshaEdge}
    throw $failure
}
