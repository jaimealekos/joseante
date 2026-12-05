# joseante 0.2

Aplicación de escritorio para Windows que descarga vídeo y audio de cualquier web compatible con [yt-dlp](https://github.com/yt-dlp/yt-dlp) y discos completos de Spotify, Bandcamp, SoundCloud y YouTube Music. Todo queda en una carpeta, convertido y etiquetado.

[![Cabecera animada](img/ladron.gif)](https://jaimealekos.github.io/joseante/)

<p align="center"><a href="https://jaimealekos.github.io/joseante/">Storyboard y guion visual</a></p>

| | |
|---|---|
| ![Álbum en curso](img/album.png) | ![Publicación con varios vídeos](img/tuit.png) |
| ![Álbum terminado](img/final.png) | ![Revisión de pistas dudosas](img/revisar.png) |

## Funciones

### Vídeo
- Salida MP4 (H.264 + AAC).
- Conversión por hardware: NVENC (NVIDIA), QSV (Intel) o AMF (AMD), detectado al arrancar. Sin ninguno, se pide a yt-dlp el vídeo ya en H.264 y solo se cambia el contenedor.
- Calidad máxima seleccionable: máxima, 2160, 1440, 1080, 720 o 480p.
- Subtítulos incrustados en los idiomas indicados.
- Recorte de un fragmento (inicio y fin) sin descargar el vídeo completo.

### Audio
- MP3 a un bitrate fijo o al de la fuente, o formato original sin recodificar.
- Los MP3 sueltos llevan título, artista y portada.

### Discos
- Spotify (canción, álbum o playlist), sin cuenta: se lee la página pública y el audio se busca en otras fuentes (ver más abajo).
- Bandcamp, SoundCloud (sets) y YouTube Music (álbumes): cada pista se descarga de su propio enlace.
- Carpeta `Artista - Año - Álbum` (con ` [FLAC]` si todas las pistas lo son), ficheros `NN - Artista - Título`, etiquetas ID3 completas y portada.
- Playlists en `Various Artists - Año - Nombre`, conservando el artista de cada pista.
- Antes de descargar se confirman artista, álbum, año y portada, ya rellenos.

### Listas y publicaciones
- Cada enlace se analiza al pegarlo. Si es una lista, se elige entre solo ese elemento, la lista entera o (en Audio) la lista como álbum.
- Las publicaciones con varios vídeos (X, Instagram…) se descargan completas y numeradas.

### Sesiones
- Inicio de sesión en una ventana propia de la aplicación (YouTube, X, Instagram…). Sus cookies se usan en cada descarga.
- Si una descarga falla por falta de sesión, se ofrece iniciarla.
- Sin sesión propia se usan las cookies de Firefox, si está instalado; si no, se descarga sin cookies.

### General
- Instancia única con cola: lo que llega con un trabajo en marcha espera su turno.
- Marcador para el navegador que envía la página actual a la aplicación.
- Resumen final con resolución, códec, duración y tamaño; sonido, notificación de Windows o cierre al terminar.
- Historial de descargas, con aviso si un enlace ya se descargó.
- Mensajes de error con la acción a tomar (iniciar sesión, vídeo privado, restricción regional, enlace roto…).
- yt-dlp, ffmpeg, ffprobe y deno se instalan junto a la aplicación y se actualizan cada 24 h.
- Asistente de primera ejecución: carpeta de destino, herramientas y marcador.

## Búsqueda de audio

Proceso para un enlace de Spotify o cualquier disco sin audio propio:

```
1. Lectura de la página pública
   pistas, artista, duración, álbum, año, portada

2. Búsqueda en paralelo en cinco fuentes (orden y fuentes activas configurables)
   Soulseek       disco completo (hasta 5 usuarios), después pista a pista
                  prioridad: FLAC, MP3 320, MP3 256; hueco libre, velocidad, cola
   YouTube Music  álbum oficial emparejado pista a pista, después canciones
   YouTube        título normalizado (sin «Remaster», «feat.»…)
   SoundCloud
   Bandcamp       buscador del sitio

3. Clasificación de cada candidato
   seguro     título y artista coinciden; duración ±3 s
   dudoso     duración ±8 s, o coincidencia parcial de título o artista
   descartado más de 8 s, título distinto, o versiones («live», «cover», «remix»,
              «karaoke», «sped up»…) que el original no indica

4. Descarga
   cada pista, de la primera fuente de su orden con candidato seguro,
   sin esperar al resto de pistas
   fallo                  siguiente candidato (hasta 3 por fuente) o fuente
   Soulseek sin datos     siguiente usuario tras 180 s
   Soulseek en cola       consulta al usuario; sin respuesta en 30 s, alternativa

5. Revisión
   pistas dudosas, no encontradas o fallidas: comparación de la muestra
   original con el candidato; se elige otro, se pega un enlace o se omite
```

Una pista nunca se sustituye sin coincidencia segura o confirmación.

## Configuración

Fichero `config.ini` junto al ejecutable, o en `%LOCALAPPDATA%\joseante` si esa carpeta no admite escritura. Los cambios hechos en la ventana se guardan al momento.

| Clave | Por defecto | Descripción |
|---|---|---|
| `output_dir` | `Descargas\joseante` | Carpeta de destino. |
| `tab` | `video` | Pestaña inicial: `video` o `audio`. |
| `video_quality` | `max` | `max`, `2160`, `1440`, `1080`, `720` o `480`. |
| `subtitles` | `false` | Incrustar subtítulos. |
| `subtitle_langs` | `es,en` | Idiomas de los subtítulos. |
| `audio_format` | `mp3` | `mp3` u `original`. |
| `mp3_bitrate` | `max` | `max`, `320`, `256`, `192`, `160` o `128`; `max` = el de la fuente. |
| `close_when_done` | `false` | Cerrar al terminar, con la cola vacía. |
| `play_sound_when_done` | `false` | Sonido al terminar. |
| `notify_when_done` | `true` | Notificación de Windows al terminar. |
| `first_run_done` | `false` | `false` muestra el asistente de primera ejecución. |
| `cookies_file` | `cookies.txt` | Cookies de la sesión en formato Netscape, para yt-dlp. |
| `last_update` | vacío | Última actualización de las herramientas (ISO-8601, UTC). |
| `source_order` | `soulseek,ytmusic,youtube,soundcloud,bandcamp` | Orden de las fuentes de audio. |
| `source_off` | vacío | Fuentes desactivadas. |
| `soulseek_user` | vacío | Usuario de Soulseek. |
| `soulseek_password` | vacío | Contraseña, cifrada con DPAPI (solo la descifra el mismo usuario de Windows). |
| `soulseek_quality` | `flacPreferido` | `flac`, `flacPreferido` o `cualquiera`. |
| `soulseek_port` | `2234` | Puerto de escucha (1024-65535). |
| `soulseek_wait` | `180` | Segundos sin datos antes de pasar a otro usuario (mínimo 30). |
| `soulseek_queue_auto` | `30` | Segundos de espera de respuesta cuando Soulseek pone una pista en cola; `0` = sin límite. |
| `log_lines` | `0` | Líneas del registro en pantalla; `0` = valor por defecto. |

Otros ficheros en la misma carpeta: `historial.jsonl` (últimas 500 descargas), `navegador\` (perfil de las sesiones) y `herramientas.json` (versiones instaladas).

## Marcador

El asistente de primera ejecución lo configura. Manualmente: registrar el protocolo con `joseante.exe --register` y crear un marcador con este destino:

```
javascript:(function(){var u=location.href;function p(){var a=document.createElement('a');a.href='ytdlp://'+encodeURIComponent(u);document.body.appendChild(a);a.click();a.remove();}var c=new AbortController();setTimeout(function(){c.abort();},60000);fetch('http://127.0.0.1:47821/add?url='+encodeURIComponent(u),{mode:'no-cors',signal:c.signal}).catch(p);})();
```

Con la aplicación abierta, el enlace se añade a su cola; cerrada, la abre.

## Requisitos

- Windows 10 u 11 con WebView2 Runtime (incluido en Windows 11).
- Para Soulseek, una cuenta propia. Si la misma cuenta se abre en otro cliente, joseante se desconecta.

## Compilación

```
python -m pip install -r requirements.txt
python -m pytest -q
go -C slskpuente test ./...
powershell -File deploy.ps1 -Destino <carpeta>
```

Requiere Python 3.12, Go y PyInstaller; las pruebas de la interfaz, playwright. `deploy.ps1` ejecuta las pruebas, compila `joseante.exe` y `joseante-slsk.exe` (puente de Soulseek) y los copia a la carpeta indicada. En desarrollo: `python -m joseante "<url>"`.

## Animación de la cabecera

La cabecera muestra una escena en pixel art que refleja el estado del trabajo. Todas sus escenas, sucesos y dibujos se pueden ver en [jaimealekos.github.io/joseante](https://jaimealekos.github.io/joseante/).

## Licencia

MIT. Ver [LICENSE](LICENSE). Fuente Iosevka bajo licencia OFL.
