@echo off
setlocal DisableDelayedExpansion
:: Release template. Package with scripts/build_windows_installer.py after tagging.
title MyWhisper Installer
set "MW_FILE=%~f0"
echo MyWhisper for Windows
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $lines=[IO.File]::ReadAllLines($env:MW_FILE); function Read-Part($prefix,$digest){$p=@($lines | Where-Object {$_.StartsWith($prefix)}); if($p.Count -ne 1){throw 'Missing installer component'}; $b=[Convert]::FromBase64String($p[0].Substring($prefix.Length)); if(!$b.Length -or [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)).Replace('-','') -ne $digest){throw 'Installer integrity error. Download the complete Windows release.'}; return ,$b}; $install=Read-Part '::PS ' '@INSTALL_SHA@'; $update=Read-Part '::PY ' '@UPDATER_SHA@'; & ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($install))) -Commit '@COMMIT@' -Tag '@TAG@' -Updater $update"
set "result=%errorlevel%"
if not "%result%"=="0" echo Installation failed. Use the official release installer and check the message above.
pause
exit /b %result%
::PS @INSTALL_DATA@
::PY @UPDATER_DATA@
