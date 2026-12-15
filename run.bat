@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Virtual environment bana raha hoon...
  python -m venv .venv || goto :error
)
echo Packages install ho rahe hain (pehli dafa kuch minute lagte hain)...
.venv\Scripts\python.exe -m pip install -q -r requirements-autoapply.txt || goto :error
if not exist .venv\.chromium_ok (
  echo Auto Apply ke liye Chromium install ho raha hai - sirf pehli dafa...
  .venv\Scripts\python.exe -m playwright install chromium || goto :error
  echo ok> .venv\.chromium_ok
)
if not exist .env (
  copy .env.example .env >nul
  echo .env file ban gayi. Is mein apni keys paste karein, Save karein, Notepad band karein.
  notepad .env
)
.venv\Scripts\python.exe main.py
pause
exit /b 0
:error
echo.
echo Masla aa gaya. Upar wala error parhein. README ka "Common errors" section dekhein.
pause
exit /b 1
