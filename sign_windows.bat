@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title LocalMind Engine - code signing

rem Signs LocalMind.exe with a trusted code-signing certificate (SHA-256 + timestamp).
rem
rem Usage:
rem   sign_windows.bat ^<cert.pfx^> ^<password^> [file.exe]
rem   sign_windows.bat ^<cert-thumbprint^> [file.exe]
rem
rem   - .pfx file:  sign_windows.bat "C:\certs\mycert.pfx" "pfx-password"
rem   - installed certificate (Current User\Personal store): sign_windows.bat 0123456789ABCDEF... 
rem
rem IMPORTANT: SmartScreen only trusts certificates issued by a public CA
rem (DigiCert, Sectigo, GlobalSign, ... or Azure Trusted Signing). A self-signed
rem certificate does NOT remove the SmartScreen warning.

set "TARGET=%~dp0LocalMind.exe"
set "CERT=%~1"
set "PASS=%~2"
if not "%~3"=="" set "TARGET=%~3"

if "%CERT%"=="" (
  echo Usage:
  echo   sign_windows.bat ^<cert.pfx^> ^<password^> [file.exe]
  echo   sign_windows.bat ^<cert-thumbprint^> [file.exe]
  exit /b 1
)
if not exist "%TARGET%" (
  echo [LocalMind] File not found: %TARGET%
  exit /b 1
)

set "SIGNTOOL="
for /f "delims=" %%F in ('where signtool.exe 2^>nul') do if not defined SIGNTOOL set "SIGNTOOL=%%F"
if not defined SIGNTOOL (
  for /f "usebackq delims=" %%F in (`powershell -NoProfile -Command "Get-ChildItem '${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe' -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName"`) do set "SIGNTOOL=%%F"
)
if not defined SIGNTOOL (
  echo [LocalMind] signtool.exe was not found. Install the Windows SDK:
  echo             https://developer.microsoft.com/windows/downloads/windows-sdk/
  exit /b 1
)

echo [LocalMind] Signing %TARGET%
echo [LocalMind] Tool: %SIGNTOOL%
if /i "!CERT:~-4!"==".pfx" (
  if "%PASS%"=="" (
    echo [LocalMind] A password is required for a .pfx file.
    exit /b 1
  )
  "%SIGNTOOL%" sign /fd SHA256 /td SHA256 /tr http://timestamp.digicert.com /f "%CERT%" /p "%PASS%" "%TARGET%"
) else (
  "%SIGNTOOL%" sign /fd SHA256 /td SHA256 /tr http://timestamp.digicert.com /sha1 "%CERT%" "%TARGET%"
)
if errorlevel 1 (
  echo.
  echo [LocalMind] Signing failed - see the signtool message above.
  exit /b 1
)

"%SIGNTOOL%" verify /pa /v "%TARGET%"
if errorlevel 1 (
  echo [LocalMind] Signature verification failed.
  exit /b 1
)

echo.
powershell -NoProfile -Command "$s = Get-AuthenticodeSignature -FilePath '%TARGET%'; Write-Host ('Status : ' + $s.Status); Write-Host ('Signer : ' + $s.SignerCertificate.Subject); Write-Host ('Timestamp : ' + $s.TimeStamperCertificate.Subject)"
echo.
echo [LocalMind] Done. Signed with SHA-256 and an RFC 3161 timestamp (timestamp.digicert.com).
echo             The timestamp keeps the signature valid even after the certificate expires.
echo             SmartScreen reputation: an EV certificate is trusted immediately; an OV
echo             certificate builds reputation over downloads/time. New certificates can
echo             still show a warning for the first few days/weeks - that is normal.
exit /b 0
