# nVy

Instant Replay portable para cualquier GPU. Un solo `nVy.exe`, sin instalar nada.

## Obtener el .exe sin instalar nada (GitHub)
1. Crea un repositorio en GitHub y sube todo el contenido de esta carpeta
   (si no se sube la carpeta oculta `.github`, crea el archivo
   `.github/workflows/build.yml` a mano con "Add file > Create new file").
2. Ve a la pestana **Actions > Compilar nVy > Run workflow**.
3. Al terminar (unos 3 minutos) descarga el artefacto **nVy-portable**:
   es un zip que al descomprimir deja `nVy.exe`.

## Compilar en tu PC
Instala Python, copia `ffmpeg.exe` aqui y ejecuta `build.bat`. Resultado: `dist\nVy.exe`.
