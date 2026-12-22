@echo off
chcp 65001 >nul
title Hamyar Corp Setup
echo === Hamyar Corp - Windows Setup ===
set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=C:\Program Files\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" (
  start http://82.148.232.56:8899/
  goto :done
)
start "" "%EDGE%" --app=http://82.148.232.56:8899/ --window-size=1100,800
:done
powershell -NoProfile -Command ^
 "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\HamyarCorp.lnk');" ^
 "$s.TargetPath='cmd';$s.Arguments='/c start \"\" \"%EDGE%\" --app=http://82.148.232.56:8899/ --window-size=1100,800';$s.WindowStyle=7;$s.IconLocation='%EDGE%';$s.Save()"
echo Installed! Desktop shortcut: HamyarCorp
timeout /t 3 >nul
