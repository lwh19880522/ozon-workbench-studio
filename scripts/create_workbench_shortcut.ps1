param(
    [string]$ShortcutPath = ''
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$LauncherScript = Join-Path $ProjectRoot 'scripts\workbench_launcher.py'
if ([string]::IsNullOrWhiteSpace($ShortcutPath)) {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $ShortcutPath = Join-Path $ProjectRoot 'Ozon V2.lnk'
}

$pythonwPath = Join-Path $ProjectRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonwPath)) {
    $pythonwPath = (Get-Command pythonw.exe -ErrorAction Stop).Source
}
$arguments = "`"$LauncherScript`""
$shell = New-Object -ComObject WScript.Shell
$temporaryShortcut = Join-Path ([IO.Path]::GetPathRoot($ProjectRoot)) ('ozon-launcher-' + [Guid]::NewGuid().ToString('N') + '.lnk')
$shortcut = $shell.CreateShortcut($temporaryShortcut)
$shortcut.TargetPath = (Get-Command powershell.exe -ErrorAction Stop).Source
$launchCommand = "& '" + (Join-Path $ProjectRoot 'scripts\launch_workbench.ps1').Replace("'", "''") + "'"
$encodedCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($launchCommand))
$shortcut.Arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -EncodedCommand ' + $encodedCommand
$shortcut.WindowStyle = 7
$shortcut.Description = 'Ozon V2 工具台一键启动 (One-click Workbench)'
$edgePath = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
if (Test-Path -LiteralPath $edgePath) {
    $shortcut.IconLocation = "$edgePath,0"
}
else {
    $shortcut.IconLocation = "$pythonwPath,0"
}
$shortcut.Save()
Move-Item -LiteralPath $temporaryShortcut -Destination $ShortcutPath -Force
Write-Output "SHORTCUT_CREATED PATH=$ShortcutPath"
