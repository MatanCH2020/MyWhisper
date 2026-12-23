# Only run the local copy from a released Windows installation.
# Keep the whole installation as a recovery copy, including unknown user files.
$ErrorActionPreference = "Stop"

function Assert-MyWhisperInstallation([string]$Root, [string]$ScriptDirectory) {
    $expected = [IO.Path]::GetFullPath((Join-Path $env:USERPROFILE "MyWhisper"))
    if ($Root -ne $expected -or $ScriptDirectory -ne (Join-Path $expected "scripts")) {
        throw "Run the local uninstaller from the standard MyWhisper installation."
    }
    foreach ($relative in @(".", ".git", "scripts", "app", ".venv", "app\main.py",
                             "app\version.py", "scripts\run_mywishper.vbs")) {
        $item = Get-Item -LiteralPath (Join-Path $Root $relative) -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Refusing to remove a redirected installation."
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $Root ".git") -PathType Container)) {
        throw "Linked worktrees cannot be uninstalled."
    }
    $top = & git.exe -C $Root rev-parse --show-toplevel
    if ($LASTEXITCODE -ne 0 -or [IO.Path]::GetFullPath($top) -ne $Root) {
        throw "Not the installation repository."
    }
    $origin = & git.exe -C $Root remote get-url origin
    if ($LASTEXITCODE -ne 0 -or $origin -ne "https://github.com/MatanCH2020/MyWhisper.git") {
        throw "Not an official MyWhisper checkout."
    }
    $branch = & git.exe -C $Root rev-parse --abbrev-ref HEAD
    if ($LASTEXITCODE -ne 0 -or $branch -cne "HEAD") { throw "Refusing a development checkout." }
    $tag = & git.exe -C $Root describe --tags --exact-match HEAD
    if ($LASTEXITCODE -ne 0 -or $tag -cnotmatch '^v[0-9]+\.[0-9]+\.[0-9]+$') {
        throw "The installation does not match a stable release."
    }
    $changes = & git.exe --no-optional-locks -C $Root status --porcelain --untracked-files=no
    if ($LASTEXITCODE -ne 0 -or $changes) { throw "Installation files have changed. Preserve them first." }
}

function Test-MyWhisperShortcut($Link, [string]$Root, [bool]$Startup) {
    $arguments = '"' + (Join-Path $Root "scripts\run_mywishper.vbs") + '"'
    if ($Startup) { $arguments += " --startup" }
    return ($Link.TargetPath -eq (Join-Path $env:WINDIR "System32\wscript.exe") -and
            $Link.WorkingDirectory -eq $Root -and $Link.Arguments -eq $arguments)
}

if (-not $PSScriptRoot) { throw "Use the installed script." }
$installDir = Split-Path -Parent $PSScriptRoot
Assert-MyWhisperInstallation $installDir $PSScriptRoot
$created = $false
$guard = [Threading.Mutex]::new($false, "MyWhisper_MatanDigital_SingleInstance_v1", [ref]$created)
try {
    if (-not $created) { throw "Exit MyWhisper and wait for updates to finish before uninstalling." }
    $shell = New-Object -ComObject WScript.Shell
    $links = foreach ($folder in "Desktop", "Startup") {
        $path = Join-Path ([Environment]::GetFolderPath($folder)) "MyWhisper.lnk"
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $startup = $folder -eq "Startup"
        if (Test-MyWhisperShortcut ($shell.CreateShortcut($path)) $installDir $startup) {
            [pscustomobject]@{Path=$path; Startup=$startup}
        }
    }

    $parent = Split-Path -Parent $installDir
    $name = "MyWhisper-Backup-" + [guid]::NewGuid().ToString('N')
    $backup = [IO.Path]::GetFullPath((Join-Path $parent $name))
    if ((Split-Path -Parent $backup) -ne $parent -or (Test-Path -LiteralPath $backup)) {
        throw "Cannot reserve a safe recovery path."
    }
    Set-Location -LiteralPath $parent
    Rename-Item -LiteralPath $installDir -NewName $name -ErrorAction Stop
    Write-Host "Recovery copy including personal data and all program files: $backup"
    if ((Test-Path -LiteralPath $installDir) -or -not (Test-Path -LiteralPath $backup -PathType Container)) {
        throw "Unable to confirm the recovery copy."
    }
    foreach ($entry in $links) {
        $item = Get-Item -LiteralPath $entry.Path -Force
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            -not (Test-MyWhisperShortcut ($shell.CreateShortcut($entry.Path)) $installDir $entry.Startup)) {
            throw "Shortcut changed during removal. It was left in place."
        }
        Remove-Item -LiteralPath $entry.Path -ErrorAction Stop
        if (Test-Path -LiteralPath $entry.Path) { throw "Shortcut removal failed." }
    }
    Write-Host "MyWhisper uninstalled. No backup files were deleted." -ForegroundColor Green
} finally {
    $guard.Dispose()
}
