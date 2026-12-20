@echo off
REM Compila nVy en tu PC (carpeta dist\nVy con nVy.exe).
REM Requisitos: Python 3.9+ y ffmpeg.exe en esta carpeta.
REM Si hay un sonido.mp3 (o .wav) en esta carpeta, se incluye y suena al clipear.

if not exist ffmpeg.exe (
  echo Falta ffmpeg.exe en esta carpeta.
  echo Descargalo de https://www.gyan.dev/ffmpeg/builds/ ^(essentials, carpeta bin^)
  pause
  exit /b 1
)

pip install -r requirements.txt pyinstaller || goto :error

set SND=
for %%e in (mp3 wav ogg m4a aac flac) do if exist sonido.%%e set SND=--add-data "sonido.%%e;."

pyinstaller --noconsole --name nVy --icon nvy.ico --add-data "logo.png;." --add-data "ffmpeg.exe;." --collect-all pyaudiowpatch %SND% nvy.py || goto :error

echo.
echo Listo: dist\nVy\nVy.exe
pause
exit /b 0

:error
echo Algo fallo durante la compilacion.
pause
exit /b 1
