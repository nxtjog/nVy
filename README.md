# nVy

Clipea con un atajo. Presionas tu tecla, nVy graba la pantalla **con el audio del PC**
(Spotify, el juego, o ambos a la vez), suena un sonido, y pasado el tiempo que elegiste
guarda el mp4 solo. Funciona en segundo plano desde la bandeja del sistema.

## Cómo se usa
1. Abre `nVy.exe`. Elige tu atajo (botón **Cambiar**) y la duración del clip. **Guardar ajustes**.
2. Puedes cerrar la ventana: nVy sigue en la bandeja.
3. Presiona tu atajo: graba N segundos y guarda el clip en `Videos\nVy` (o la carpeta que elijas).

La ventana te dice si el audio del PC está activo, y cada clip dice **con audio** o **SIN AUDIO**
con el motivo.

## Sonido al clipear
Pon un archivo llamado **`sonido.mp3`** (o `.wav`, `.ogg`, `.m4a`) en la raíz de este repo.
La compilación lo incluye y suena al presionar el atajo (se usan sus primeros 3 s).
Ese sonido no queda grabado dentro del clip. También puedes elegir otro desde la ventana
(**Sonido del clip > Elegir**). Sin archivo, suena un tono de respaldo.

## Obtener el programa sin instalar nada (GitHub)
1. Sube todo el contenido de esta carpeta a tu repositorio (incluida la carpeta oculta `.github`;
   si no se sube, crea `.github/workflows/build.yml` a mano con *Add file > Create new file*).
2. Ve a **Actions > Compilar nVy > Run workflow**.
3. Al terminar (unos 3 minutos) descarga el artefacto **nVy**: es un zip.
   Descomprímelo y abre `nVy.exe`. Mantén todos los archivos de la carpeta juntos.

## Compilar en tu PC
Instala Python, copia `ffmpeg.exe` aquí y ejecuta `build.bat`. Resultado: `dist\nVy\nVy.exe`.

## Notas
- Si el atajo no responde dentro de un juego, abre nVy como administrador.
- Se distribuye como carpeta (no un solo .exe) porque así los antivirus lo marcan mucho menos.
- Solo Windows para el audio del PC.
