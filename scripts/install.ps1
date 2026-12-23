# Embedded with the updater and the reviewed commit ID in the release asset.
param(
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$Commit,
    [Parameter(Mandatory)][ValidatePattern('^v[0-9]+\.[0-9]+\.[0-9]+$')][string]$Tag,
    [Parameter(Mandatory)][byte[]]$Updater
)
$ErrorActionPreference = "Stop"
$RepoUrl = "https://github.com/MatanCH2020/MyWhisper.git"
$InstallDir = Join-Path $env:USERPROFILE "MyWhisper"
function Assert-NativeSuccess([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed with exit code $LASTEXITCODE" }
}
# Metadata can veto an obsolete installer but can never select the code to run.
$release = Invoke-RestMethod -Uri "https://api.github.com/repos/MatanCH2020/MyWhisper/releases/latest" -Headers @{"User-Agent"="MyWhisper"} -TimeoutSec 20
if ($release.draft -ne $false -or $release.prerelease -ne $false -or $release.tag_name -cne $Tag) {
    throw "Download the current stable MyWhisper installer from GitHub Releases."
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
    Assert-NativeSuccess "Git installation"
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Reopen PowerShell so Git is available" }
}
if (Test-Path -LiteralPath $InstallDir) {
    $dir = Get-Item -LiteralPath $InstallDir -Force
    if (-not $dir.PSIsContainer -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Expected a local installation directory."
    }
}
if (Test-Path -LiteralPath (Join-Path $InstallDir ".git") -PathType Container) {
    $origin = & git.exe -C $InstallDir remote get-url origin
    Assert-NativeSuccess "Check installation origin"
    if ($origin -ne $RepoUrl) { throw "Unrecognized installation. No changes made." }
    $cfg = Get-Content -LiteralPath (Join-Path $InstallDir ".venv\pyvenv.cfg")
    $homeLine = $cfg | Where-Object { $_ -match '^home\s*=' } | Select-Object -First 1
    if (-not $homeLine) { throw "Cannot find the installed Python environment" }
    $basePy = Join-Path (($homeLine -split '=', 2)[1].Trim()) "python.exe"
    $bootstrap = Join-Path ([IO.Path]::GetTempPath()) ("mywhisper-updater-" + [guid]::NewGuid().ToString('N') + ".py")
    # Keep a write-exclusive handle to the verified bytes until Python exits.
    $stream = [IO.File]::Open($bootstrap, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try {
        $stream.Write($Updater, 0, $Updater.Length)
        $stream.Flush()
        Remove-Item Env:__PYVENV_LAUNCHER__ -ErrorAction SilentlyContinue
        & $basePy -I $bootstrap --root $InstallDir --tag $Tag --expected-commit $Commit
        Assert-NativeSuccess "Update"
    } finally {
        $stream.Dispose()
        Remove-Item -LiteralPath $bootstrap -Force
    }
    return
}
if (Test-Path -LiteralPath $InstallDir) {
    if (Get-ChildItem -LiteralPath $InstallDir -Force | Select-Object -First 1) {
        throw "The installation folder already contains files and is not a Git checkout"
    }
}
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("Desktop")
$linkPath = Join-Path $desktop "MyWhisper.lnk"
if (Test-Path -LiteralPath $linkPath) {
    throw "A MyWhisper desktop shortcut already exists. Preserve it before creating a new installation."
}
& git.exe clone --no-checkout --branch $Tag --single-branch $RepoUrl $InstallDir
Assert-NativeSuccess "Repository clone"
$target = & git.exe -C $InstallDir rev-parse --verify "refs/tags/$Tag^{commit}"
Assert-NativeSuccess "Release tag verification"
if ($target -cne $Commit) { throw "Release commit mismatch. Setup was not run." }
& git.exe -C $InstallDir checkout --detach $Commit
Assert-NativeSuccess "Release checkout"
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $InstallDir "scripts\setup.ps1")
Assert-NativeSuccess "Setup"
$lnk = $ws.CreateShortcut($linkPath)
$lnk.TargetPath = Join-Path $env:WINDIR "System32\wscript.exe"
$lnk.Arguments = '"' + (Join-Path $InstallDir "scripts\run_mywishper.vbs") + '"'
$lnk.WorkingDirectory = $InstallDir
$lnk.Description = "MyWhisper - Hebrew dictation"
$lnk.IconLocation = Join-Path $InstallDir "app\assets\icon.ico"
$lnk.Save()
Start-Process -WindowStyle Hidden -FilePath $lnk.TargetPath -ArgumentList $lnk.Arguments -WorkingDirectory $InstallDir
Write-Host "Installation verified. MyWhisper is starting." -ForegroundColor Green
