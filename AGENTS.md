# AGENTS.md

## Comunicación

- Responde en español, de forma transparente y concisa.
- Mientras trabajas, no narres cada herramienta: comenta solo cambios de fase, causas de errores o imprevistos que cambien el plan.
- Al terminar: qué causó el problema (si aplica), archivos modificados y por qué, qué verificaste y qué queda pendiente. Ajusta la extensión a la complejidad.
- No hagas push ni publiques en GitHub salvo que se pida explícitamente.

## Flujo obligatorio tras cambios

1. Si el usuario pide explícitamente no generar `.exe`, respétalo y avisa de que los cambios quedan solo en código/pruebas.
2. En caso contrario: sube/bump `VERSION` (semver; actualiza también la línea `Listo · vX.Y.Z · yt-dlp …` del `README.md` si aplica), ejecuta `construir-instalador.ps1`, instala en silencio y abre la app instalada:
   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\construir-instalador.ps1"
   Start-Process -FilePath ".\dist-installer\OngakuDownloader-Setup-<version>.exe" `
     -ArgumentList "/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/NOICONS","/TASKS=","/CLOSEAPPLICATIONS" -Wait
   ```
3. Verifica la instalación en `%LOCALAPPDATA%\Programs\OngakuDownloader`:
   - `VERSION` coincide.
   - `OngakuDownloader.exe --self-test` devuelve `ok: true`, `ffmpeg: true`, `pot_provider: true`.
   - Opcionalmente `--lyrics-test <VIDEO_ID>`.
   - Abre `%LOCALAPPDATA%\Programs\OngakuDownloader\OngakuDownloader.exe` y comprueba `GET http://127.0.0.1:8766/api/health` (`version`, `ffmpeg`).
4. Limpia artefactos antiguos de `dist-installer\` (`Setup`/`Portable` de versiones previas) y conserva `SHA256SUMS.txt` actual.
5. El build tarda varios minutos; puede lanzarse en segundo plano, pero no informes de que terminó hasta recibir el resultado.

## Entorno y comandos

- Windows + PowerShell, Python 3.12 en `.venv`, Node 22+ (actualmente 24).
- El proyecto empaqueta un FFmpeg mínimo (`tools/build_ffmpeg_minimal.sh` → `.tools/ffmpeg-minimal/bin`, ~9 MB) sin filtros `lavfi`; **los tests de desarrollo necesitan el FFmpeg essentials completo**:
  ```powershell
  $ff = (Resolve-Path ".\.tools\ffmpeg\ffmpeg-9.0.2-essentials_build\bin").Path
  $env:PATH = "$ff;$env:PATH"
  & ".\.venv\Scripts\python.exe" -X utf8 -m unittest discover -s tests -v
  ```
- Comprobación rápida de sintaxis JS: `node --check .\static\app.js`.
- Tests de integración de cola: `tests/test_jobs_flow.py` usa yt-dlp simulado (sin red). `tests/test_code_quality.py` detecta nombres globales indefinidos con `symtable`: no lo elimines; los mocks de `subprocess.Popen` ya ocultaron antes `NameError` reales.
- Tests live contra YouTube (no descargan audio, solo preflight; requieren proveedor PO Token y `python setup_runtime.py`):
  ```powershell
  $env:ONGAKU_LIVE_TESTS='1'; & ".\.venv\Scripts\python.exe" -m unittest discover -s tests -p "test_youtube_live.py" -v
  ```
- Prueba de estrés controlada (descarga en carpeta temporal con el pipeline real; se detiene ante 429/login/bot/403). **Puede provocar un bloqueo temporal de la IP de YouTube**; no la ejecutes en bucle ni con niveles agresivos sin permiso:
  ```powershell
  & ".\.venv\Scripts\python.exe" tools\stress_test.py --playlist URL --songs 8 --levels 2,3,4,6,8 --pause 5
  ```
- Para scripts Python/PowerShell complejos con comillas o `$(`, crea un archivo temporal en vez de pasar here-strings por PowerShell; suele romper la interpolación.

## Arquitectura

- `app.py`: fachada de compatibilidad; reexporta nombres de `ongaku/*` para tests y scripts antiguos. La implementación real vive en `ongaku/`.
- `desktop.py`: lanzador de escritorio y entrypoint del ejecutable congelado. `--yt-dlp ...` delega en `ongaku.ytdlp_cli`; `--self-test`, `--lyrics-test`, `--browser`, `--port` (por defecto 8766). El servidor usa Waitress y tareas en hilos.
- `ongaku/webapp.py`: Flask local (solo `127.0.0.1`, CSP, validación de `Origin`/`Sec-Fetch-Site`, cuerpo máximo 4 MB).
- `ongaku/jobs.py`: cola de descargas; cada canción es un subproceso con `build_command(...)`; perfiles de reintento, cancelación, timeout por pista, enfriamiento automático ante HTTP 429 (pausa 30/60 s y concurrencia 4→2→1), manifiesto incremental (`ongaku-playlist.json`) y cola de letras. `job.active` solo debe contener pistas que realmente están ejecutándose.
- `ongaku/ytdlp.py` + `ongaku/adaptive.py` + `ongaku/ytdlp_cli.py`: construcción de comandos, preflight y calidad adaptativa. El flag interno `--ongaku-dynamic-quality=<tier>` lo quita `ytdlp_cli`; `adaptive.py` inspecciona formatos una sola vez y elige la mejor fuente Opus real, calculando el bitrate de salida sin inflar canciones de baja calidad.
- `ongaku/quality.py`: **fuente única** de niveles/etiquetas/ratios/bitrates de respaldo; la plantilla Jinja de `templates/index.html` se renderiza con `QUALITY_OPTIONS`. No dupliques listas de niveles en otros archivos.
- `ongaku/lyrics.py`: letras de YouTube Music unificadas en `_fetch_ytmusic_payload` (primero vídeo exacto, luego búsqueda por título/artista) y subtítulos/incrustación en audio.
- `ongaku/core.py`: rutas, FFmpeg/Node, proveedor PO Token (puerto 4416), nombres de archivo y utilidades de medios. `ongaku/manifest.py`: registro JSON atómico. `ongaku/playlist_loader.py`: carga incremental de playlists. `ongaku/updater.py`: actualizaciones GitHub con SHA-256. `ongaku/taskbar.py`: barra de tareas Windows.
- `templates/index.html`, `static/app.js`, `static/app.css`: frontend vanilla sin build step; `static/app.js` es grande (~1.500 líneas) y `app.css` tiene bloques históricos; evita añadir más parches al final sin consolidar.
- Variables/archivos de datos: congelado en `%LOCALAPPDATA%\OngakuDownloader` (logs en `logs/app.log`); en desarrollo en `data/`. `tools/` contiene scripts de build/estres; `build/`, `dist/`, `dist-installer/`, `.tools/`, `.venv/`, `data/` son generados/ignorados.

## Reglas de dominio que no debe romper un agente

- **Sin cookies/sesiones de navegador:** solo playlists/vídeos públicos o no listados. No reintroducir `--cookies-from-browser` ni UI de sesión; los mensajes de playlist privada deben explicar que no se usan cookies.
- **Calidad adaptativa:** no hay selector fijo de kbps; siempre se parte del mejor Opus real de cada canción. Opus se copia; MP3 usa ×1,5 y M4A/AAC ×1,25, redondeado al estándar superior y con techo 320. Los niveles son ratios del mejor Opus (100/75/50/37,5/25 %) y excluyen la variante superior en niveles inferiores. La conversión rápida M4A (`-aac_coder fast`) está activada por defecto.
- **Opciones por defecto:** 4 descargas simultáneas (el backend acepta hasta 8; la UI ofrece 1,2,3,4,6,8); 15 min de tiempo máximo por pista (es límite total con reintentos, no espera entre reintentos).
- **yt-dlp:** no llames a `yt_dlp.main()` dentro de un proceso que ya creó un `YoutubeDL`: recarga plugins y provoca `PoTokenProvider ... already registered`. Usa `parse_options` + `YoutubeDL.download` (como `adaptive._run_standard`). El perfil de respaldo fiable es `visionos`; `mweb`/`web_safari` solos suelen no devolver formatos; `web_embedded,android_vr` es último recurso.
- `adaptive.download_adaptive` debe propagar `ydl._download_retcode`; yt-dlp puede “fallar” en descarga/postprocesado sin lanzar excepción (con `ignoreerrors='only_download'`).
- **Manifiesto:** escrituras atómicas y bajo lock; se guarda periódicamente durante el trabajo y siempre al final/cancelar. `failed` guarda fallos persistentes para el filtro «Con error»; al completar se limpia.
- **Frontend:** filtros de estado (`Todas/Pendientes/Descargadas/Con error`) se combinan con búsqueda y orden; opciones de descarga persistidas en `localStorage` (`ongaku-download-options-v1`); atajos del reproductor solo fuera de inputs/modales; el prefetch de vista previa se limpia al cargar otra playlist.
- No ejecutes pruebas de estrés/descargas masivas sin necesidad: YouTube responde 429/challenge por IP tras ráfagas y puede tardar en desbloquearse. La caché de `/api/track-details` y `/api/lyrics` existe para reducir peticiones; no la elimines.
