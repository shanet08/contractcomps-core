@echo off
rem ContractComps launcher for one Windows PC. Copy to start_contractcomps.cmd (git-ignored) and double-click it.
rem Passwords are typed each start, hidden, and live only in this window: never saved or printed.
cd /d "%~dp0"

call :ask CC_PASSWORD "App sign-in password"
if not defined CC_PASSWORD (echo An app password is required. & pause & exit /b 1)
rem Blank admin password = Admin screen (named logins, AI key, cap) stays off this session.
call :ask CC_ADMIN_PASSWORD "Admin password (Enter to skip)"
if not defined CC_ADMIN_PASSWORD echo Admin screen is off this session.

start "" http://127.0.0.1:8000
python -m uvicorn app:app --host 127.0.0.1 --port 8000
pause
exit /b

:ask
set "%~1="
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "$s = Read-Host '%~2' -AsSecureString; [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))"`) do set "%~1=%%p"
exit /b
