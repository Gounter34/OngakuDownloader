# OngakuDownloader

Aplicación web local para organizar y descargar, para uso personal, pistas de playlists de YouTube y YouTube Music.

## Inicio rápido

1. Haz doble clic en `instalar.bat` para preparar todo. Despues usa `start.bat` para abrir la aplicacion.
   `start.bat` tambien instala lo que falte en el primer inicio y abre la interfaz en el navegador.
2. Pega la URL de una playlist pública.
3. Revisa la selección, el formato, la portada y la carpeta de destino.
4. Pulsa **Descargar seleccionadas**.

La aplicación abre `http://127.0.0.1:8766` y solo escucha en tu equipo.

## Aplicación de escritorio (Windows)

La versión instalable se genera con `construir-instalador.ps1` y produce:

- `dist-installer/OngakuDownloader-Setup-<versión>.exe`: instalador por usuario (sin UAC) con acceso directo, desinstalador y las herramientas portables incluidas (FFmpeg/FFprobe mínimo propio de ~9 MB y el proveedor de tokens compilado y recortado).
- `dist-installer/OngakuDownloader-Portable-<versión>.zip`: misma carpeta `dist/OngakuDownloader` comprimida, para ejecutar sin instalar.
- `dist-installer/SHA256SUMS.txt`: hashes de ambos archivos.

La aplicación empaquetada abre una ventana propia con WebView2 (incluido en Windows 10/11); si WebView2 no está disponible, se abre en el navegador. No requiere Python, Node.js ni FFmpeg instalados en el equipo. Node.js (`node.exe` 24.22.0) ya no se empaqueta: al consultar YouTube por primera vez la app reutiliza el Node.js 22+ que ya esté instalado en el sistema (PATH); si no hay ninguno válido, lo descarga una sola vez desde nodejs.org (con SHA-256 fijo) en `%LOCALAPPDATA%\OngakuDownloader\tools\node\node.exe`. Si el Node del sistema falla al arrancar el proveedor, se intenta la copia descargada; si la descarga falla, el error se muestra en la interfaz. En la versión instalada las descargas van por defecto a `Música\OngakuDownloader` y el registro queda en `%LOCALAPPDATA%\OngakuDownloader\logs\app.log`. `OngakuDownloader.exe --self-test` inicia el servidor en un puerto libre, comprueba FFmpeg y el proveedor de tokens y sale.

- **Arranque rápido:** la ventana aparece de inmediato con una pantalla de carga; el servidor usa `waitress` y el proveedor de tokens de YouTube solo se inicia la primera vez que se consulta YouTube (después se reutiliza).
- **Registro:** el botón **Registro** de la cabecera muestra las últimas líneas de `app.log` (incluye tiempos de arranque `[inicio +Xs]`) sin salir de la aplicación.
- **Cola persistente:** si la app se cierra o reinicia con una descarga en curso, al volver a abrirla el trabajo se reanuda automáticamente y omite las canciones que ya quedaron en `ongaku-playlist.json`.
- **Progreso por canción:** mientras se descarga, cada pista activa muestra su porcentaje.
- **Barra de progreso en la barra de tareas:** la ventana de escritorio pinta el avance de la descarga sobre su icono en la barra de tareas de Windows (igual que Novelist TTS): indeterminada durante la prueba previa/cola, porcentaje acumulado durante la descarga y un aviso rojo breve de 5 s si termina con errores.

## Actualizaciones

La app instalada comprueba al iniciar si hay una versión nueva en [GitHub Releases](https://github.com/Gounter34/OngakuDownloader/releases). Si existe, aparece un botón **Actualización disponible · Instalar**: descarga `OngakuDownloader-Setup-<versión>.exe`, verifica su SHA-256 contra `SHA256SUMS.txt` del release (si el release no publica el hash, cancela) y lanza el instalador; la app se cierra al terminar la descarga. No se actualiza mientras haya descargas activas. En modo desarrollo o en el ZIP portable el botón abre la página del release.

Para publicar una versión: sube `VERSION`, ejecuta `construir-instalador.ps1`, crea una release con tag `v<versión>` y adjunta el Setup, el ZIP portable y `SHA256SUMS.txt`.

Solo se admiten **playlists públicas o no listadas**. Las playlists privadas no son compatibles: la aplicación no lee cookies ni sesiones de navegador (la interfaz muestra un aviso).

## Calidad

- **Opus:** prefiere la mejor fuente Opus disponible.
- **M4A:** prefiere la mejor fuente M4A disponible.
- **Calidad por canción (adaptativa, basada en el Opus real de YT Music):** YouTube Music sirve su audio en Opus y su calidad varía por subida (48, 96, 128, 160, 192, 256 kbps…). La app siempre elige la **mejor fuente Opus disponible de esa canción** (AAC solo si no hay Opus). Si el formato elegido es Opus se copia sin recodificar; si es **MP3** o **M4A**, se convierte con un margen proporcional al bitrate real para no perder calidad: MP3 ×1,5 y M4A/AAC ×1,25, redondeado al estándar superior y con techo 320 kbps. Ejemplos: Opus 48 → MP3 80 / M4A 64; Opus 96 → MP3 160 / M4A 128; Opus 128 → MP3 192 / M4A 160; Opus 160 → MP3 256 / M4A 224; Opus 192 → MP3 320 / M4A 256; Opus 256 → 320. No hay selector de kbps fijo: **Máxima** usa el mejor Opus de la canción; **Media alta**, **Media**, **Media baja** y **Baja** eligen el Opus más cercano al 75 %, 50 %, 37,5 % y 25 % de ese bitrate (excluyendo la variante superior cuando hay alternativas inferiores), aplicando el mismo margen a la salida. Si una canción solo ofrece pocas variantes Opus, varios niveles pueden coincidir en la misma fuente: refleja la calidad real disponible. Se implementa en `ongaku/adaptive.py` + `ongaku/ytdlp_cli.py` (una sola extracción por canción).

Para convertir formatos, incrustar portadas o redimensionarlas se necesita FFmpeg. El programa comprueba su disponibilidad al iniciar.

## Notas

- Usa la herramienta únicamente con contenido que tengas derecho a descargar.
- Las letras se buscan primero en los subtítulos publicados o generados por YouTube y, si la canción no tiene, en las letras de YouTube Music (vía `ytmusicapi`). Dependen de que existan en alguna de esas dos fuentes.
- Las letras encontradas se incrustan dentro del propio archivo: etiqueta `USLT` en MP3, `©lyr` en M4A y `LYRICS` en Opus. Los `.vtt` temporales se eliminan.
- **Carga progresiva de playlists:** al cargar una playlist se muestra un aviso con spinner, contador de canciones encontradas (y total aproximado si YouTube lo informa), barra de progreso y botón **Cancelar**. Las canciones empiezan a aparecer en cuanto llega la primera página (~2 s) y el resto se añade por tandas mientras la lista sigue cargando; funciona igual con miles de canciones. El polling incremental solo envía canciones nuevas y las listas pesadas (`downloaded_ids`, `failed_entries`) van únicamente en la primera consulta; en el frontend el texto de búsqueda se precalcula por canción y los duplicados se recalculan al terminar la carga, no en cada tanda. Cargar el índice de una playlist no arranca el proveedor de tokens (no lo necesita), por lo que el primer uso es más rápido.
- **Playlist incremental:** `ongaku-playlist.json` se guarda dentro de la carpeta de la playlist con la fecha, hora y las canciones descargadas (y las fallidas en `failed`). Se actualiza periódicamente durante la descarga (~cada 2 s) además de al terminar, para no perder progreso si la app se cierra a mitad. Al volver a cargar la misma playlist en esa carpeta, las canciones ya descargadas aparecen como **Descargada** y se desmarcan solas; **Solo nuevas** selecciona únicamente las pendientes. También se puede cargar manualmente otro archivo `ongaku-playlist.json` con **Importar registro (.json)**.
- **Porcentaje de playlist:** el selector **Porcentaje** + **Aplicar** selecciona ese porcentaje de las canciones pendientes, empezando por las primeras de la playlist (las ya descargadas se omiten). La opción **Otro %…** permite escribir cualquier porcentaje entre 1 y 100.
- **Vista previa de audio y mini reproductor:** al pasar el ratón por la portada aparece un botón **▶** que reproduce el audio de esa canción (resuelve un enlace temporal de googlevideo con yt-dlp y lo reproduce en el navegador/WebView; no descarga nada al disco). Al reproducir se abre un **mini reproductor** inferior con portada, título, artista, barra de progreso, **anterior / pausar / siguiente**, volumen (**− / deslizador / +**, guardado entre sesiones) y botón para cerrarlo. El primer clic precarga el enlace al pasar el ratón y se prefetcha la canción siguiente; la precarga se reutiliza al pulsar. La letra de YouTube Music también funciona en la app empaquetada (se incluyen sus archivos de idioma `locales`).
- **Seleccionar página:** la casilla de la barra del catálogo marca o desmarca solo las canciones de la página actual (100 por página, según la búsqueda o filtro activo); **Seleccionar todas** y **Quitar todas** afectan a toda la playlist.
- **Filtros rápidos del catálogo:** chips **Todas / Pendientes / Descargadas / Con error** con contador, combinables con la búsqueda y el orden. Las canciones fallidas muestran una etiqueta **Error** y se guardan en `ongaku-playlist.json` (`failed`); al completarse o reintentarse con éxito desaparecen de «Con error».
- **Opciones recordadas:** formato, calidad, portada, letras, conversión rápida M4A, descargas simultáneas y tiempo máximo/pista se guardan en el navegador entre sesiones.
- **Cabecera de playlist:** muestra la portada de la playlist, título, subidor, número de canciones y duración total estimada.
- **Resumen final de descarga:** al terminar indica completadas, recuperadas tras reintento y fallidas definitivas (con sus títulos); el botón de la bandeja de revisión se llama **Reintentar todas las fallidas**.
- **Tema claro/oscuro:** botón de icono (sol/luna) en la cabecera; la preferencia se guarda en el navegador.
- **Portada con datos (opcional):** interruptor en Opciones para superponer título, artista, botón **Ver letra** y la duración (abajo a la derecha) sobre la portada en la vista de cuadrícula.
- **Mini reproductor:** la barra de progreso es interactiva (arrastrar para adelantar/atrasar), el volumen se puede escribir con precisión (además del deslizador y −/+), y al terminar una canción se reproduce automáticamente la siguiente. Atajos de teclado: **Espacio** pausa/reproduce, **←/→** ±5 s, **↑/↓** volumen ±5 %, **Shift+←/Shift+→** anterior/siguiente (se desactivan al escribir en campos o con un modal abierto).
- **Ordenar lista:** botón **Ordenar** en la barra de herramientas con Orden original, Más recientes primero, Más antiguas primero, Título y Artista. Recientes/antiguas usan la posición en la playlist como orden de adición (la API no expone la fecha exacta de adición): las últimas añadidas van al final. El orden se mantiene mientras siguen llegando canciones.
- **Carga:** mientras llega la primera página se muestra un esqueleto animado en el catálogo además del aviso con contador y barra; el volumen del mini reproductor empieza al 50 % y se recuerda; la vista previa se resuelve en proceso con el cliente rápido `android_vr` (respaldo `default,mweb`), precarga en segundo plano las primeras canciones visibles y reintenta con otros clientes de YouTube (y una vez más si el navegador falla al reproducir).
- **Animaciones:** tarjetas al aparecer, modales, toasts, cajón de errores, barras de carga, mini reproductor y transiciones de tema/botones; se desactivan si el sistema pide movimiento reducido (`prefers-reduced-motion`).
- La versión de la app se muestra en la insignia de estado de la cabecera (`Listo · v1.0.0 · yt-dlp …`).
- La elección de carpeta se realiza con el botón **Elegir carpeta** y el selector nativo de Windows.
- Los nombres nuevos no incluyen el ID técnico de YouTube. Al volver a usar una carpeta de playlist, la aplicación también limpia esos IDs de archivos antiguos.
- La búsqueda e incrustación de letras se ejecuta en segundo plano mientras continúan las descargas de audio, con dos workers (la consulta de subtítulos sigue serializada para reducir errores `429`, pero la búsqueda de respaldo en YouTube Music se solapa con la siguiente canción).
- Si YouTube limita las letras, el audio conserva el estado de descarga completada y la letra aparece solo como aviso; nunca invalida la canción.
- Un error intermitente de PO Token o HTTP 403 se reintenta automáticamente con `visionos` (que mantiene el audio Opus) y, como último recurso, con `web_embedded,android_vr`. Un fallo aislado de EJS/«page needs to be reloaded» se registra como error individual sin cancelar el resto de la cola.
- Si YouTube responde `Video unavailable` con todos los clientes, el video original fue retirado o bloqueado. La aplicación lo identifica como un error individual y continúa con el resto de la cola.
- **Velocidad de descarga:** se eliminaron las esperas artificiales de yt-dlp entre peticiones y antes de cada descarga (`--sleep-interval`/`--max-sleep-interval`), dejando solo `--sleep-requests 0.1`; en una canción real la descarga pasó de ~9,3 s a ~5,8 s. **Descargas simultáneas** controla cuántas canciones se procesan a la vez: **4 recomendado**, con opciones 6 y 8 más rápidas pero con más riesgo de fallos o límites temporales de YouTube. **Tiempo máximo/pista** es el límite total por canción, incluidos reintentos automáticos; si se supera, se cancela esa pista y se sigue con la siguiente. Opus se copia sin recodificar; MP3 tarda poco (~1,5 s por cada 3,5 min); **Conversión rápida M4A** activa `-aac_coder fast` de FFmpeg (~6 s → ~2,7 s de codificación, calidad ligeramente menor) y viene **activada por defecto** (solo afecta a M4A). El modal de descarga muestra velocidad media, tiempo por pista y tiempo restante estimado; cada canción registra su calidad real (`Opus 106 kbps -> MP3 160 kbps`) en el Registro; antes de empezar se avisa si el espacio libre en disco parece insuficiente.
- **Errores de descarga:** `adaptive.py` ahora respeta `_download_retcode` de yt-dlp, de modo que un fallo de descarga o postprocesado devuelve código distinto de cero, se reintenta con otro cliente y no se marca como completada una canción sin archivo.
- **Enfriamiento automático ante HTTP 429:** si una descarga recibe `HTTP 429 / Too Many Requests`, la cola pausa automáticamente 30 s (60 s si se repite), baja la concurrencia efectiva a la mitad (4 → 2 → 1), registra el evento en el Registro y reintenta la misma canción (hasta 3 ciclos de enfriamiento). El modal muestra «Pausa automática por límite de YouTube» con el tiempo restante y la concurrencia actual. Si el error incluye challenge de bot/login, se mantiene el bloqueo del trabajo con el aviso correspondiente.



## Privacidad y seguridad

- Servicio local en 127.0.0.1:8766; no publicar este servidor en Internet.
- No incluye cuentas, analítica ni telemetría propia. Las consultas y descargas contactan con YouTube/Google; las portadas se cargan desde sus servidores.
- No lee cookies ni sesiones de navegador: yt-dlp se ejecuta siempre con `--ignore-config` y sin `--cookies-from-browser`. Solo funciona con playlists y vídeos públicos o no listados; los privados o con restricción de inicio de sesión muestran un aviso.
- Solo acepta enlaces HTTPS de YouTube. Bloquea solicitudes de otros sitios, hosts externos, carpetas de red y cuerpos que no sean objetos JSON.
- Los procesos de yt-dlp ignoran configuraciones externas del usuario. Se siguen utilizando el proveedor de tokens y EJS, dependencias externas necesarias para YouTube.
- Descargas, secretos, registros y entornos se excluyen de Git. No agregues archivos personales manualmente.
- El instalador y el script de compilación descargan dependencias desde PyPI, npm, nodejs.org, gyan.dev y el repositorio oficial del proveedor (siempre con SHA-256 fijo cuando aplica). Mantén las dependencias actualizadas; esta revisión no garantiza ausencia total de vulnerabilidades.
- El icono de tres barras se anima mientras la pestaña está visible y respeta movimiento reducido. Su visualización depende del navegador.

## Desarrollo

Requiere Python 3.12+, Node.js, npm, Git y FFmpeg/FFprobe en el PATH.
Pruebas: python -m unittest discover -s tests -v (incluye integración de la cola con yt-dlp simulado: éxito/manifiesto, reintentos, timeout y cancelación; y una comprobación estática de nombres globales indefinidos).

Ventana de escritorio en desarrollo (requiere `requirements-build.txt`): `& '.venv\Scripts\python.exe' desktop.py`; navegador: `desktop.py --browser`.
Compilar la app y el instalador: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File construir-instalador.ps1` (necesita Inno Setup 6 para el `.exe`; el ZIP portable se genera igualmente). `VERSION` es la fuente de la versión.

FFmpeg del paquete: `tools/build_ffmpeg_minimal.sh` compila un FFmpeg 9.0.2 estático y mínimo (solo audio opus/vorbis/aac/mp3/flac, portadas webp/png/jpeg, filtros scale/crop, metadatos y ffprobe; ~9 MB en total) en `.tools/ffmpeg-minimal/bin`. `tools/prepare_tools.ps1` lo usa si existe; si no, cae al FFmpeg essentials de Gyan (~201 MB). El workflow manual `.github/workflows/ffmpeg-minimal.yml` lo reconstruye en MSYS2 UCRT64 y sube el artefacto. Al habilitar libmp3lame el binario es GPLv3: las fuentes y versiones exactas (FFmpeg 9.0.2, zlib 1.3.1, Opus 1.5.2, libwebp 1.5.0, LAME 3.100) están fijadas en el script. Los tests de desarrollo siguen usando el FFmpeg completo de `.tools/ffmpeg` (necesita `lavfi`/`anullsrc`).

Código: `app.py` es la fachada de entrada; la implementación vive en `ongaku/` (`core.py` rutas/herramientas/proveedor, `quality.py` niveles de calidad adaptativos (fuente única), `manifest.py` registro de playlist, `lyrics.py` letras y subtítulos, `ytdlp.py` comandos/reintentos/preflight, `jobs.py` cola y recuperación, `webapp.py` rutas Flask, `updater.py` actualizaciones).

Prueba real contra YouTube (no descarga audio, solo resuelve una URL de un vídeo público; requiere Node y el proveedor preparado):
`$env:ONGAKU_LIVE_TESTS='1'; .venv\Scripts\python.exe -m unittest discover -s tests -p "test_youtube_live.py" -v`.

Prueba de estrés controlada (descarga en una carpeta temporal con el mismo pipeline de la app, mide tiempos y se detiene al detectar 429/login/bot/403 para no agravar un bloqueo):
`.venv\Scripts\python.exe tools\stress_test.py --playlist URL --songs 6 --levels 2,3,4`
o con vídeos concretos: `--urls ID1,ID2 --levels 1,2`. Opciones: `--format opus|mp3|m4a`, `--cover`, `--fast-aac`, `--pause`, `--no-stop`. Los límites de YouTube dependen de IP, región y momento, así que el resultado es orientativo.
El workflow `.github/workflows/youtube-smoke.yml` la ejecuta a diario para detectar roturas de yt-dlp o del proveedor; `.github/workflows/tests.yml` ejecuta la suite normal en cada push.

El proveedor oficial 2.0.2 se instala con los manifiestos revisados de runtime/, sin las herramientas de lint del proyecto externo. Se conserva su licencia GPL-3.0-only y se ejecuta como proceso separado. Sus dependencias y las de Python fueron auditadas antes de la publicación; deben volver a revisarse al actualizar.

Para actualizar el proveedor de tokens: edita `runtime/provider-package.json` (versión/overrides/allowScripts) y regenera el lock en una copia del servidor del proveedor con `npm install --package-lock-only` + `npm update --package-lock-only`; copia ambos archivos a `runtime/`, ejecuta `npm audit` (debe quedar en 0 vulnerabilidades), borra `%TEMP%\MiBibliotecaMusical\bgutil-ytdlp-pot-provider-*` y ejecuta `setup_runtime.py` para reinstalar y recompilar. El marcador `.ongaku-lock-sha256` detecta automáticamente cambios en el lock.

Referencias de seguridad: https://flask.palletsprojects.com/en/stable/web-security/ y https://github.com/yt-dlp/yt-dlp#configuration.

## Instalador para Windows

- **instalar.bat:** prepara las dependencias y termina sin abrir la aplicacion.
- **start.bat:** comprueba la instalacion y abre la aplicacion; reutiliza el servidor si ya esta abierto desde esta carpeta.
- Si falta Python 3.12+, Node.js 22+ con npm o Git, instala el paquete correspondiente mediante WinGet. Windows puede solicitar autorizacion o mostrar las condiciones del instalador.
- Si WinGet no esta disponible, muestra el enlace oficial de lo que falta. Instala ese componente y vuelve a ejecutar instalar.bat.
- Crea un entorno .venv dentro del proyecto. Instala alli las bibliotecas Python; no modifica las bibliotecas de otros proyectos.
- Si faltan FFmpeg o FFprobe, descarga FFmpeg Essentials 9.0.2 desde Gyan, comprueba su SHA-256 publicado y lo extrae en .tools/. Solo modifica el PATH del proceso actual.
- Instala el proveedor local de tokens con los manifiestos de dependencias revisados. Los siguientes inicios reutilizan los componentes ya preparados.
- Requiere Windows 10/11 de 64 bits y conexion a Internet para la primera instalacion. No omite solicitudes de permisos ni acepta automaticamente acuerdos de instalacion.
- .venv/, .tools/, vendor/ y descargas estan excluidos de Git.

Referencias del instalador: https://learn.microsoft.com/windows/package-manager/winget/install, https://nodejs.org/en/download y https://www.gyan.dev/ffmpeg/builds/.
