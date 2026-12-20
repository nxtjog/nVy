@echo off
REM Compila nVy.exe portable (un solo archivo, con FFmpeg y logo dentro).
REM Requisitos: Python 3.9+ y ffmpeg.exe en esta carpeta.

if not exist ffmpeg.exe (
  echo Falta ffmpeg.exe en esta carpeta.
  echo Descargalo de https://www.gyan.dev/ffmpeg/builds/ ^(essentials, carpeta bin^)
  pause
  exit /b 1
)

pip install -r requirements.txt pyinstaller || goto :error
pyinstaller --noconsole --onefile --name nVy --icon nvy.ico --add-data "logo.png;." --add-data "ffmpeg.exe;." nvy.py || goto :error

echo.
echo Listo: dist\nVy.exe
pause
exit /b 0

:error
echo Algo fallo durante la compilacion.
pause
exit /b 1
