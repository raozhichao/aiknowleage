$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = (Resolve-Path -LiteralPath '.venv\Scripts\pythonw.exe').Path
$name = 'ShuoyuanKB-8002'
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    throw 'Task already exists'
}
if (Get-NetTCPConnection -State Listen -LocalPort 8002 -ErrorAction SilentlyContinue) {
    throw 'Port 8002 is in use'
}
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) "$name.lnk"
if (Test-Path -LiteralPath $shortcutPath) { throw 'Startup shortcut already exists' }
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $python
$shortcut.Arguments = '-m app.runtime'
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.Save()
Start-Process -FilePath $python -ArgumentList '-m','app.runtime' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru
