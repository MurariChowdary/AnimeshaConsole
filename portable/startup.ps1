$ErrorActionPreference='Stop'
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$name='Animesha-Sangam-'+$identity.User.Value
$exe=Join-Path $PSScriptRoot 'runtime\AnimeshaEdge.exe'
if (!(Test-Path -LiteralPath $exe)) { throw 'Extract the complete folder first.' }
Write-Host "Windows account $($identity.Name). Use the same account that runs Animesha."
$mode=Read-Host 'B = boot before login (requires admin and Windows password), L = at login, D = disable startup'
if ($mode -eq 'D') {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    exit
}
if ($mode -notin 'B','L') {throw 'Cancelled'}
$action=New-ScheduledTaskAction -Execute $exe -Argument '--background' -WorkingDirectory $PSScriptRoot
$settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$params=@{TaskName=$name; Action=$action; Settings=$settings; Force=$true}
if ($mode -eq 'B') {
    $admin=New-Object Security.Principal.WindowsPrincipal($identity)
    if (!$admin.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {throw 'Run SETUP_STARTUP.bat as administrator using the same Windows account, or choose L.'}
    $params.Trigger=New-ScheduledTaskTrigger -AtStartup
    $cred=Get-Credential -UserName $identity.Name -Message 'Windows password for startup before sign-in'
    if (!$cred -or $cred.UserName -ne $identity.Name) {throw 'Account mismatch'}
    Register-ScheduledTask @params -User $identity.Name -Password $cred.GetNetworkCredential().Password -RunLevel Limited
} else {
    $params.Trigger=New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
    $principal=New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask @params -Principal $principal
}
Write-Host 'Startup installed. To use recovery now, stop the manual copy and start the task.'
if ((Read-Host 'Start the task now? [y/N]') -eq 'y') {Start-ScheduledTask -TaskName $name}
