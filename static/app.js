const ACTIVE_JOB_KEY = "ongaku-active-job";

const state = {
  songs: [], filtered: [], playlistName: "Playlist", playlistUploader: "", playlistThumbnail: "",
  view: localStorage.getItem("music-view") || "grid", page: 1, pageSize: 100,
  coverSize: 500, jobId: null, pendingJobId: null, pollTimer: null, downloadPath: "",
  failed: [], warnings: [], preflightController: null,
  downloadedIds: new Set(), failedErrors: new Map(), manifestInfo: null,
  statusFilter: "all",
  previewUid: null, previewUrl: null, previewPlaying: false, previewLoadingUid: null, previewRetryUid: null, previewSeeking: false, sortMode: "original",
  jobStartedAt: null,
  previewVolume: (() => { try { const raw = localStorage.getItem("ongaku-volume-v2"); const value = Number(raw); return raw !== null && Number.isFinite(value) && value >= 0 && value <= 1 ? value : 0.5; } catch { return 0.5; } })(),
  coverOverlay: (() => { try { return localStorage.getItem("ongaku-cover-overlay") === "1"; } catch { return false; } })(),
  playerLyricsUid: null, playerLyricsLines: [], playerLyricsActive: -1,
  songsVersion: 0, duplicateCache: null, duplicateCacheVersion: -1
};

const loadState = {loadId: null, since: 0, timer: null, total: null};

const $ = (id) => document.getElementById(id);
const escapeHtml = (value = "") => String(value).replace(/[&<>'"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[c]));

const THEME_KEY = "ongaku-theme";
const DOWNLOAD_OPTIONS_KEY = "ongaku-download-options-v1";
const SVG_PLAY = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 5.2v13.6L19 12z"/></svg>';
const SVG_PAUSE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 5h4v14H7zM13 5h4v14h-4z"/></svg>';
const SVG_SPIN = '<span class="mini-spin" aria-hidden="true"></span>';
const SVG_SUN = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.2" fill="currentColor"/><g stroke="currentColor" stroke-width="2" stroke-linecap="round" fill="none"><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M18.7 5.3l-1.6 1.6M6.9 17.1l-1.6 1.6"/></g></svg>';
const SVG_MOON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.2 14.6A8.4 8.4 0 0 1 9.4 3.8a8.5 8.5 0 1 0 10.8 10.8z" fill="currentColor"/></svg>';

function applyTheme(theme) {
  const value = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = value;
  const meta = $("themeColorScheme");
  if (meta) meta.content = value;
  const button = $("themeToggle");
  if (button) {
    button.innerHTML = value === "light" ? SVG_MOON : SVG_SUN;
    const label = value === "light" ? "Cambiar a modo oscuro" : "Cambiar a modo claro";
    button.title = label;
    button.setAttribute("aria-label", label);
  }
  try { localStorage.setItem(THEME_KEY, value); } catch { /* storage unavailable */ }
}

applyTheme(localStorage.getItem(THEME_KEY) || "dark");

function saveActiveJob() {
  try { sessionStorage.setItem(ACTIVE_JOB_KEY, JSON.stringify({jobId: state.jobId, downloadPath: state.downloadPath})); } catch { /* storage unavailable */ }
}

function clearActiveJob() {
  try { sessionStorage.removeItem(ACTIVE_JOB_KEY); } catch { /* storage unavailable */ }
}

function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toast").classList.add("hidden"), 3000);
}

async function api(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: {"Content-Type": "application/json", ...(options.headers || {})}
  });
  let data;
  try { data = await response.json(); } catch { data = {}; }
  if (!response.ok) {
    const error = new Error(data.error || `Error ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function durationText(seconds) {
  if (!Number.isFinite(Number(seconds))) return "—";
  const value = Math.max(0, Math.round(Number(seconds)));
  return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")}`;
}

function normalizeTitle(title) {
  return String(title || "")
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
    .replace(/\b(official|oficial|video|audio|lyric|lyrics|letra|hd|hq|remaster(?:ed|izado)?|feat|ft)\b/g, " ")
    .replace(/[\[\](){}|·•_\-–—]/g, " ").replace(/\s+/g, " ").trim();
}

function duplicateGroups() {
  if (state.duplicateCache && state.duplicateCacheVersion === state.songsVersion) return state.duplicateCache;
  const groups = new Map();
  for (const song of state.songs) {
    if (song._dupKey === undefined) song._dupKey = normalizeTitle(song.title);
    const key = song._dupKey;
    if (!key) continue;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(song);
  }
  const result = [...groups.values()].filter(group => group.length > 1);
  state.duplicateCache = result;
  state.duplicateCacheVersion = state.songsVersion;
  return result;
}

function invalidateDuplicateCache() {
  state.songsVersion += 1;
  state.duplicateCache = null;
}

function songHasError(song) {
  return Boolean(song && song.failed && !song.downloaded);
}

function matchesStatusFilter(song) {
  switch (state.statusFilter) {
    case "pending": return !song.downloaded && !songHasError(song);
    case "downloaded": return Boolean(song.downloaded);
    case "failed": return songHasError(song);
    default: return true;
  }
}

function updateFilterChips(downloaded, failed) {
  const total = state.songs.length;
  const pending = total - downloaded - failed;
  $("countAll").textContent = String(total);
  $("countPending").textContent = String(pending);
  $("countDownloaded").textContent = String(downloaded);
  $("countFailed").textContent = String(failed);
  document.querySelectorAll(".filter-chip").forEach(button => {
    const active = button.dataset.status === state.statusFilter;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function songSearchText(song) {
  if (song._searchText === undefined) {
    song._searchText = `${song.title || ""} ${song.artist || ""}`.toLocaleLowerCase();
  }
  return song._searchText;
}

function updateCounts() {
  let selected = 0;
  let downloaded = 0;
  let failed = 0;
  for (const song of state.songs) {
    if (song.selected) selected += 1;
    if (song.downloaded) downloaded += 1;
    else if (songHasError(song)) failed += 1;
  }
  $("selectedCount").textContent = selected;
  $("resultCount").textContent = `${state.filtered.length} resultados`;
  if (!loadState.loadId) {
    const groups = duplicateGroups();
    const count = groups.reduce((sum, group) => sum + group.length, 0);
    $("duplicateCount").textContent = count;
    $("duplicateCount").classList.toggle("hidden", count === 0);
  } else {
    // Durante el streaming no recalcular duplicados en cada tanda.
    $("duplicateCount").classList.add("hidden");
  }
  updateFilterChips(downloaded, failed);
}

function applyFilter(resetPage = true) {
  const query = $("searchInput").value.trim().toLocaleLowerCase();
  state.filtered = state.songs.filter(song => {
    if (!matchesStatusFilter(song)) return false;
    if (!query) return true;
    return songSearchText(song).includes(query);
  });
  if (resetPage) state.page = 1;
  renderSongs();
}

function renderSongs() {
  const start = (state.page - 1) * state.pageSize;
  const pageSongs = state.filtered.slice(start, start + state.pageSize);
  const container = $("songs");
  container.className = `songs ${state.view}-view${loadState.loadId ? " streaming" : ""}${state.coverOverlay ? " overlay-info" : ""}`;
  container.innerHTML = pageSongs.map(song => `
    <article class="song-card ${song.selected ? "selected" : ""}" data-uid="${escapeHtml(song.uid)}">
      <input class="song-check" type="checkbox" ${song.selected ? "checked" : ""} aria-label="Seleccionar ${escapeHtml(song.title)}">
      <div class="cover">
        ${song.thumbnail ? `<img src="${escapeHtml(song.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ""}
        <button class="preview-btn" data-preview="${escapeHtml(song.uid)}" type="button" aria-label="Escuchar vista previa de ${escapeHtml(song.title)}" title="Escuchar vista previa"><span class="preview-icon" aria-hidden="true"></span></button>
        <span class="song-number">#${song.index}</span>
        <div class="song-cover-overlay">
          <strong class="cover-title" title="${escapeHtml(song.title)}">${escapeHtml(song.title)}</strong>
          <span class="cover-artist" title="${escapeHtml(song.artist)}">${escapeHtml(song.artist)}</span>
          <div class="cover-actions">
            <button class="lyrics-btn cover-lyrics-btn" data-lyrics="${escapeHtml(song.uid)}" type="button">Ver letra</button>
            <span class="cover-duration">${durationText(song.duration)}</span>
          </div>
        </div>
      </div>
      <div class="song-body">
        <h3 class="song-title" title="${escapeHtml(song.title)}">${escapeHtml(song.title)}</h3>
        <p class="song-artist" title="${escapeHtml(song.artist)}">${escapeHtml(song.artist)}</p>
        <div class="song-footer">
          ${song.downloaded ? `<span class="downloaded-tag" title="Ya descargada en una descarga anterior">Descargada</span>` : ""}
          ${!song.downloaded && songHasError(song) ? `<span class="error-tag" title="${escapeHtml(song.failedError || "Falló en el último intento")}">Error</span>` : ""}
          <span class="duration">${durationText(song.duration)}</span>
          <button class="lyrics-btn" data-lyrics="${escapeHtml(song.uid)}">Ver letra</button>
        </div>
      </div>
    </article>`).join("");
  $("emptyState").textContent = state.songs.length
    ? "No hay canciones para este filtro o búsqueda."
    : "No hay coincidencias para esa búsqueda.";
  $("emptyState").classList.toggle("hidden", state.filtered.length > 0);
  bindSongEvents();
  renderPagination();
  updateCounts();
  const visible = pageSongs.length > 0 && pageSongs.every(song => song.selected);
  $("selectVisible").checked = visible;
  $("selectVisible").indeterminate = pageSongs.some(song => song.selected) && !visible;
  scheduleVisiblePrefetch();
}

function bindSongEvents() {
  document.querySelectorAll(".song-card").forEach(card => {
    const song = state.songs.find(item => item.uid === card.dataset.uid);
    card.querySelector(".song-check").addEventListener("change", event => {
      song.selected = event.target.checked;
      card.classList.toggle("selected", song.selected);
      updateCounts();
    });
    card.addEventListener("mouseenter", () => { if (song) prefetchPreview(song); });
  });
  document.querySelectorAll("[data-lyrics]").forEach(button => button.addEventListener("click", event => {
    event.stopPropagation();
    showLyrics(state.songs.find(song => song.uid === button.dataset.lyrics));
  }));
  document.querySelectorAll("[data-preview]").forEach(button => {
    const song = state.songs.find(item => item.uid === button.dataset.preview);
    button.addEventListener("mouseenter", () => { if (song) prefetchPreview(song); });
    button.addEventListener("focus", () => { if (song) prefetchPreview(song); });
    button.addEventListener("click", async event => {
      event.stopPropagation();
      event.preventDefault();
      if (song) await togglePreview(song);
    });
  });
  updatePreviewButtons();
}

let previewAudio = null;
const previewRequests = new Map();
const autoPrefetchQueue = [];
const autoPrefetchTried = new Set();
let autoPrefetchActive = 0;
const AUTO_PREFETCH_LIMIT = 8;
const AUTO_PREFETCH_CONCURRENCY = 2;

function pumpAutoPrefetch() {
  while (autoPrefetchActive < AUTO_PREFETCH_CONCURRENCY && autoPrefetchQueue.length) {
    const song = autoPrefetchQueue.shift();
    if (!song || !song.url || previewRequests.has(song.url)) continue;
    autoPrefetchActive += 1;
    fetchPreview(song)
      .then(() => { if (state.previewUid === song.uid) updatePlayerBar(); })
      .catch(() => {})
      .finally(() => { autoPrefetchActive -= 1; pumpAutoPrefetch(); });
  }
}

let previewPrefetchTimer = null;
function scheduleVisiblePrefetch() {
  clearTimeout(previewPrefetchTimer);
  previewPrefetchTimer = setTimeout(() => {
    if (!state.filtered.length) return;
    const start = (state.page - 1) * state.pageSize;
    const visible = state.filtered.slice(start, start + AUTO_PREFETCH_LIMIT);
    for (const song of visible) {
      if (!song || !song.url || previewRequests.has(song.url) || autoPrefetchTried.has(song.url)) continue;
      if (autoPrefetchQueue.some(item => item.url === song.url)) continue;
      if (autoPrefetchQueue.length >= AUTO_PREFETCH_LIMIT) break;
      autoPrefetchTried.add(song.url);
      autoPrefetchQueue.push(song);
    }
    pumpAutoPrefetch();
  }, 400);
}

function ensurePreviewAudio() {
  if (previewAudio) return previewAudio;
  previewAudio = new Audio();
  previewAudio.preload = "auto";
  previewAudio.volume = state.previewVolume;
  previewAudio.addEventListener("ended", () => {
    state.previewPlaying = false;
    const nextSong = adjacentPreviewSong(1);
    if (nextSong && nextSong.uid !== state.previewUid) {
      togglePreview(nextSong);
      return;
    }
    updatePreviewButtons();
  });
  previewAudio.addEventListener("pause", () => { state.previewPlaying = false; updatePreviewButtons(); });
  previewAudio.addEventListener("play", () => { state.previewPlaying = true; updatePreviewButtons(); });
  previewAudio.addEventListener("timeupdate", updatePlayerProgress);
  previewAudio.addEventListener("durationchange", updatePlayerProgress);
  previewAudio.addEventListener("loadedmetadata", updatePlayerProgress);
  previewAudio.addEventListener("error", handlePreviewAudioError);
  return previewAudio;
}

function handlePreviewAudioError() {
  const song = currentPreviewSong();
  if (!song || !state.previewUrl) return;
  if (state.previewRetryUid !== song.uid) {
    state.previewRetryUid = song.uid;
    previewAudio.pause();
    state.previewPlaying = false;
    state.previewUrl = null;
    state.previewLoadingUid = song.uid;
    updatePreviewButtons();
    fetchPreview(song, true).then(data => {
      if (state.previewUid !== song.uid) return;
      state.previewUrl = data.audio_url;
      previewAudio.src = data.audio_url;
      previewAudio.play().catch(() => { toast("Pulsa reproducir para escuchar la vista previa."); });
    }).catch(error => { toast(error.message); }).finally(() => {
      if (state.previewLoadingUid === song.uid) state.previewLoadingUid = null;
      updatePreviewButtons();
    });
  } else {
    toast("El navegador no pudo reproducir el audio de esta canción.");
    state.previewPlaying = false;
    updatePreviewButtons();
  }
}

function setPreviewVolume(value) {
  const volume = Math.max(0, Math.min(1, Number(value) || 0));
  state.previewVolume = volume;
  if (previewAudio) previewAudio.volume = volume;
  $("volumeSlider").value = String(Math.round(volume * 100));
  $("volumeNumber").value = String(Math.round(volume * 100));
  try { localStorage.setItem("ongaku-volume-v2", String(volume)); } catch { /* storage unavailable */ }
}

function currentPreviewSong() {
  return state.songs.find(song => song.uid === state.previewUid) || null;
}

function renderSeek(percent) {
  const seek = $("playerSeek");
  if (!seek) return;
  const value = Math.max(0, Math.min(100, Number(percent) || 0));
  seek.value = String(value);
  seek.style.setProperty("--seek", `${value}%`);
}

function updatePlayerProgress() {
  const audio = previewAudio;
  const duration = audio && Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : 0;
  const percent = duration && audio ? Math.max(0, Math.min(100, audio.currentTime / duration * 100)) : 0;
  if (!state.previewSeeking) renderSeek(percent);
  if (audio) syncPlayerLyrics(audio.currentTime);
}

function resetPlayerLyrics() {
  state.playerLyricsUid = null;
  state.playerLyricsLines = [];
  state.playerLyricsActive = -1;
}

function closePlayerLyrics() {
  $("playerLyricsModal").classList.add("hidden");
  resetPlayerLyrics();
}

function syncPlayerLyrics(time, force = false) {
  if ($("playerLyricsModal").classList.contains("hidden")) return;
  const lines = state.playerLyricsLines;
  if (!lines.length) return;
  let active = -1;
  for (let index = 0; index < lines.length; index += 1) {
    if (Number(lines[index].start) <= time + 0.15) active = index;
    else break;
  }
  if (!force && active === state.playerLyricsActive) return;
  const previous = state.playerLyricsActive;
  state.playerLyricsActive = active;
  const body = $("playerLyricsBody");
  body.querySelectorAll(".lyric-line").forEach((node, index) => node.classList.toggle("active", index === active));
  if (active < 0 || (active === previous && !force)) return;
  const node = body.querySelector(`[data-line-index="${active}"]`);
  if (!node) return;
  const nodeRect = node.getBoundingClientRect();
  const bodyRect = body.getBoundingClientRect();
  if (force || nodeRect.top < bodyRect.top || nodeRect.bottom > bodyRect.bottom) {
    const target = body.scrollTop + (nodeRect.top - bodyRect.top) - (bodyRect.height - nodeRect.height) / 2;
    body.scrollTo({top: Math.max(0, target), behavior: "smooth"});
  }
}

async function loadPlayerLyrics(song) {
  if (!song) return;
  resetPlayerLyrics();
  state.playerLyricsUid = song.uid;
  $("playerLyricsTitle").textContent = song.title;
  $("playerLyricsArtist").textContent = song.artist || "";
  const cover = $("playerLyricsCover");
  if (song.thumbnail) { cover.src = song.thumbnail; cover.classList.remove("hidden"); }
  else { cover.removeAttribute("src"); cover.classList.add("hidden"); }
  const status = $("playerLyricsStatus");
  const body = $("playerLyricsBody");
  status.textContent = "Buscando letra…";
  status.classList.remove("hidden");
  body.classList.add("hidden");
  body.innerHTML = "";
  try {
    const data = await api("/api/lyrics", {
      method: "POST",
      body: JSON.stringify({url: song.url, title: song.title, artist: song.artist || ""})
    });
    if (state.playerLyricsUid !== song.uid || $("playerLyricsModal").classList.contains("hidden")) return;
    const lines = Array.isArray(data.lines)
      ? data.lines.filter(line => line && Number.isFinite(Number(line.start)))
      : [];
    if (lines.length && data.synced) {
      state.playerLyricsLines = lines;
      state.playerLyricsActive = -1;
      body.innerHTML = lines.map((line, index) => `<p class="lyric-line" data-line-index="${index}" data-start="${Number(line.start)}">${escapeHtml(line.text || "♪")}</p>`).join("");
      body.querySelectorAll("[data-line-index]").forEach(node => node.addEventListener("click", () => {
        const line = state.playerLyricsLines[Number(node.dataset.lineIndex)];
        const audio = previewAudio;
        if (line && audio && Number.isFinite(audio.duration) && audio.duration > 0) {
          audio.currentTime = Math.max(0, Math.min(audio.duration, Number(line.start) || 0));
          updatePlayerProgress();
        }
      }));
      status.classList.add("hidden");
      body.classList.remove("hidden");
      syncPlayerLyrics(previewAudio ? previewAudio.currentTime : 0, true);
    } else if (data.lyrics) {
      body.innerHTML = String(data.lyrics).trim().split(/\r?\n/).map(line => `<p class="lyric-line plain">${escapeHtml(line || " ")}</p>`).join("");
      status.textContent = "Esta canción no tiene letra con tiempos; se muestra la letra completa.";
      status.classList.remove("hidden");
      body.classList.remove("hidden");
    } else {
      status.textContent = data.lyrics_error || "No hay letra disponible para esta canción.";
      status.classList.remove("hidden");
    }
  } catch (error) {
    if (state.playerLyricsUid !== song.uid) return;
    status.textContent = error.message || "No se pudo cargar la letra.";
    status.classList.remove("hidden");
  }
}

async function openPlayerLyrics() {
  const song = currentPreviewSong();
  if (!song) return;
  $("playerLyricsModal").classList.remove("hidden");
  await loadPlayerLyrics(song);
}

function updatePlayerBar() {
  const bar = $("playerBar");
  const song = currentPreviewSong();
  if (!song) {
    bar.classList.add("hidden");
    document.body.classList.remove("has-player");
    return;
  }
  bar.classList.remove("hidden");
  document.body.classList.add("has-player");
  $("playerTitle").textContent = song.title;
  $("playerArtist").textContent = song.artist || "";
  const cover = $("playerCover");
  if (song.thumbnail) { cover.src = song.thumbnail; cover.classList.remove("hidden"); }
  else { cover.removeAttribute("src"); cover.classList.add("hidden"); }
  const loading = state.previewLoadingUid === song.uid;
  const toggle = $("playerToggle");
  toggle.innerHTML = loading ? SVG_SPIN : (state.previewPlaying ? SVG_PAUSE : SVG_PLAY);
  toggle.disabled = loading;
  toggle.title = loading ? "Cargando vista previa…" : `${state.previewPlaying ? "Pausar" : "Reproducir"} (Espacio)`;
  toggle.setAttribute("aria-label", toggle.title);
  $("volumeSlider").value = String(Math.round(state.previewVolume * 100));
  $("volumeNumber").value = String(Math.round(state.previewVolume * 100));
  updatePlayerProgress();
}

function updatePreviewButtons() {
  document.querySelectorAll("[data-preview]").forEach(button => {
    const uid = button.dataset.preview;
    const playing = uid === state.previewUid && state.previewPlaying;
    const loading = uid === state.previewLoadingUid;
    button.classList.toggle("playing", playing);
    button.classList.toggle("loading", loading);
    button.setAttribute("aria-pressed", playing ? "true" : "false");
    const icon = button.querySelector(".preview-icon") || button.querySelector("span");
    if (icon) {
      if (loading) icon.innerHTML = SVG_SPIN;
      else icon.innerHTML = playing ? SVG_PAUSE : SVG_PLAY;
    }
  });
  updatePlayerBar();
}

function fetchPreview(song, force = false) {
  const key = song.url;
  if (force || !previewRequests.has(key)) {
    if (force) previewRequests.delete(key);
    const promise = api("/api/preview", {
      method: "POST",
      body: JSON.stringify({url: song.url, force})
    }).catch(error => { previewRequests.delete(key); throw error; });
    previewRequests.set(key, promise);
    if (previewRequests.size > 80) previewRequests.delete(previewRequests.keys().next().value);
  }
  return previewRequests.get(key);
}

function prefetchPreview(song) {
  if (!song || !song.url) return;
  fetchPreview(song).then(() => { if (state.previewUid === song.uid) updatePlayerBar(); }).catch(() => {});
}

function adjacentPreviewSong(step) {
  if (!state.songs.length) return null;
  let index = state.songs.findIndex(song => song.uid === state.previewUid);
  if (index < 0) index = 0;
  return state.songs[(index + step + state.songs.length) % state.songs.length];
}

function stopPreview() {
  if (previewAudio) { previewAudio.pause(); previewAudio.removeAttribute("src"); previewAudio.load(); }
  state.previewUid = null;
  state.previewUrl = null;
  state.previewPlaying = false;
  state.previewLoadingUid = null;
  closePlayerLyrics();
  updatePreviewButtons();
}

async function togglePreview(song) {
  const audio = ensurePreviewAudio();
  const uid = song.uid;
  if (state.previewLoadingUid === uid) return;
  if (state.previewUid === uid && state.previewUrl) {
    if (audio.paused) {
      try { await audio.play(); } catch { toast("No se pudo reproducir la vista previa."); }
    } else {
      audio.pause();
    }
    updatePreviewButtons();
    return;
  }
  audio.pause();
  const lyricsOpen = !$("playerLyricsModal").classList.contains("hidden");
  state.previewUid = uid;
  state.previewUrl = null;
  state.previewPlaying = false;
  state.previewRetryUid = null;
  state.previewLoadingUid = uid;
  updatePreviewButtons();
  if (lyricsOpen) loadPlayerLyrics(song);
  try {
    const data = await fetchPreview(song);
    if (state.previewUid !== uid) return;
    state.previewUrl = data.audio_url;
    audio.src = data.audio_url;
    audio.currentTime = 0;
    updatePlayerBar();
    try {
      await audio.play();
    } catch {
      toast("Pulsa reproducir para escuchar la vista previa.");
    }
    const nextSong = adjacentPreviewSong(1);
    if (nextSong && nextSong.uid !== song.uid) prefetchPreview(nextSong);
  } catch (error) {
    if (state.previewUid === uid) { state.previewUid = null; state.previewUrl = null; }
    toast(error.message);
  } finally {
    if (state.previewLoadingUid === uid) state.previewLoadingUid = null;
    updatePreviewButtons();
  }
}

function renderPagination() {
  const pages = Math.ceil(state.filtered.length / state.pageSize);
  const nav = $("pagination");
  if (pages <= 1) { nav.innerHTML = ""; return; }
  const candidates = new Set([1, pages, state.page - 2, state.page - 1, state.page, state.page + 1, state.page + 2]);
  const numbers = [...candidates].filter(n => n >= 1 && n <= pages).sort((a, b) => a - b);
  let previous = 0;
  nav.innerHTML = numbers.map(n => {
    const gap = n - previous > 1 ? `<span class="muted">…</span>` : "";
    previous = n;
    return `${gap}<button data-page="${n}" class="${n === state.page ? "active" : ""}">${n}</button>`;
  }).join("");
  nav.querySelectorAll("button").forEach(button => button.addEventListener("click", () => {
    state.page = Number(button.dataset.page);
    renderSongs();
    $("songs").scrollIntoView({behavior: "smooth", block: "start"});
  }));
}

function showLoadProgress(title, detail) {
  $("loadProgressTitle").textContent = title;
  $("loadProgressDetail").textContent = detail;
  $("loadProgressTrack").classList.add("indeterminate");
  $("loadProgressFill").style.width = "35%";
  $("loadProgress").classList.remove("hidden");
  $("loadStatus").classList.add("hidden");
  $("cancelLoadBtn").disabled = false;
  $("cancelLoadBtn").textContent = "Cancelar";
  $("loadBtn").disabled = true;
}

function updateLoadProgress(found, total) {
  const detail = total
    ? `${found} de ~${total} canciones encontradas…`
    : `${found} canciones encontradas…`;
  $("loadProgressTitle").textContent = state.playlistName && state.playlistName !== "Playlist"
    ? `Cargando «${state.playlistName}»`
    : "Cargando playlist…";
  $("loadProgressDetail").textContent = detail;
  if (total) {
    $("loadProgressTrack").classList.remove("indeterminate");
    $("loadProgressFill").style.width = `${Math.max(2, Math.min(100, Math.round(found / total * 100)))}%`;
  }
}

function hideLoadProgress() {
  $("loadProgress").classList.add("hidden");
  $("loadBtn").disabled = false;
}

function showLoadError(message) {
  hideLoadProgress();
  $("loadStatus").className = "inline-status error";
  $("loadStatus").textContent = message;
  $("loadStatus").classList.remove("hidden");
}

function playlistSongsChanged() {
  invalidateDuplicateCache();
  if ($("searchInput").value.trim()) applyFilter(true);
  else { state.filtered = [...state.songs]; renderSongs(); }
  updateManifestBar();
}

function showCatalogSkeleton() {
  const container = $("songs");
  container.className = `songs ${state.view}-view${state.coverOverlay ? " overlay-info" : ""} loading-skeleton`;
  container.innerHTML = Array.from({length: 8}, () => '<div class="skeleton-card" aria-hidden="true"><div class="skeleton-cover"></div><div class="skeleton-line"></div><div class="skeleton-line short"></div></div>').join("");
  $("emptyState").classList.add("hidden");
  $("pagination").innerHTML = "";
  $("selectVisible").checked = false;
  $("selectVisible").indeterminate = false;
}

const SORT_LABELS = {
  original: "Orden original",
  recent: "Más recientes primero",
  oldest: "Más antiguas primero",
  title: "Título",
  artist: "Artista"
};

function sortedSongs(songs, mode) {
  const collator = new Intl.Collator("es", {numeric: true, sensitivity: "base"});
  const list = [...songs];
  const byIndex = (a, b) => (Number(a.index) || 0) - (Number(b.index) || 0);
  switch (mode) {
    case "recent":
      // La API de playlist no expone la fecha de adición: la posición en la
      // playlist es el orden de adición (las últimas añadidas van al final).
      list.sort((a, b) => byIndex(b, a));
      break;
    case "oldest":
      list.sort((a, b) => byIndex(a, b));
      break;
    case "title":
      list.sort((a, b) => collator.compare(a.title || "", b.title || "") || byIndex(a, b));
      break;
    case "artist":
      list.sort((a, b) => collator.compare(a.artist || "", b.artist || "") || collator.compare(a.title || "", b.title || "") || byIndex(a, b));
      break;
    default:
      list.sort(byIndex);
  }
  return list;
}

function updateSortMenu() {
  const menu = $("sortMenu");
  if (!menu) return;
  menu.querySelectorAll("[data-sort]").forEach(button => {
    const active = button.dataset.sort === state.sortMode;
    button.classList.toggle("active", active);
    button.setAttribute("aria-checked", active ? "true" : "false");
  });
  const sortBtn = $("sortBtn");
  if (sortBtn) {
    sortBtn.setAttribute("aria-expanded", menu.classList.contains("hidden") ? "false" : "true");
    sortBtn.title = `Ordenar la lista (actual: ${SORT_LABELS[state.sortMode] || SORT_LABELS.original})`;
  }
}

function applySort(mode) {
  state.sortMode = mode in SORT_LABELS ? mode : "original";
  state.songs = sortedSongs(state.songs, state.sortMode);
  invalidateDuplicateCache();
  updateSortMenu();
  if (state.songs.length) applyFilter(true);
}

function playlistDurationLabel() {
  const total = state.songs.reduce((sum, song) => {
    const value = Number(song.duration);
    return sum + (Number.isFinite(value) && value > 0 ? value : 0);
  }, 0);
  if (!total) return "";
  const minutes = Math.max(1, Math.round(total / 60));
  if (minutes >= 60) {
    const hours = Math.floor(minutes / 60);
    const rest = String(minutes % 60).padStart(2, "0");
    return `${hours} h ${rest} min`;
  }
  return `${minutes} min`;
}

function updatePlaylistMeta(extra = "") {
  const parts = [`${state.songs.length} canciones`];
  if (state.playlistUploader) parts.push(state.playlistUploader);
  const duration = playlistDurationLabel();
  if (duration) parts.push(duration);
  if (extra) parts.push(extra);
  $("playlistMeta").textContent = parts.join(" · ");
}

function updatePlaylistCover() {
  const cover = $("playlistCover");
  if (!cover) return;
  if (state.playlistThumbnail) {
    cover.src = state.playlistThumbnail;
    cover.classList.remove("hidden");
  } else {
    cover.removeAttribute("src");
    cover.classList.add("hidden");
  }
}

function setFailedEntries(entries) {
  const map = new Map();
  (Array.isArray(entries) ? entries : []).forEach(item => {
    if (item && item.id) map.set(String(item.id), String(item.error || ""));
  });
  state.failedErrors = map;
  state.songs.forEach(song => {
    const id = String(song.id || "");
    const error = map.get(id);
    song.failed = error !== undefined && !song.downloaded;
    song.failedError = song.failed ? error : "";
  });
}

function updateFailedAfterJob(job) {
  const results = job.results || [];
  const completed = new Set(results
    .filter(result => result.status === "completed" && result.song && result.song.id)
    .map(result => String(result.song.id)));
  completed.forEach(id => state.failedErrors.delete(id));
  (job.errors || []).forEach(item => {
    const id = String((item.song && item.song.id) || "");
    if (id) state.failedErrors.set(id, String(item.error || ""));
  });
  state.songs.forEach(song => {
    const id = String(song.id || "");
    if (completed.has(id)) state.failedErrors.delete(id);
    const hasError = state.failedErrors.has(id) && !song.downloaded;
    song.failed = hasError;
    song.failedError = hasError ? state.failedErrors.get(id) : "";
  });
  state.songs.forEach(song => { if (completed.has(String(song.id || ""))) song.downloaded = true; });
}

async function loadPlaylist() {
  const url = $("playlistUrl").value.trim();
  if (!url) return toast("Pega el enlace de una playlist.");
  if (loadState.loadId) return;
  stopPreview();
  clearTimeout(previewPrefetchTimer);
  autoPrefetchQueue.length = 0;
  autoPrefetchTried.clear();
  previewRequests.clear();
  showLoadProgress("Cargando playlist…", "Conectando con YouTube…");
  try {
    const data = await api("/api/playlist", {
      method: "POST",
      body: JSON.stringify({
        url,
        download_root: $("downloadRoot").value.trim()
      })
    });
    loadState.loadId = data.load_id;
    loadState.since = 0;
    loadState.total = null;
    state.playlistName = "Playlist";
    state.playlistUploader = "";
    state.playlistThumbnail = "";
    state.songs = [];
    state.filtered = [];
    state.page = 1;
    state.downloadedIds = new Set();
    state.failedErrors = new Map();
    state.manifestInfo = null;
    state.sortMode = "original";
    state.statusFilter = "all";
    updateSortMenu();
    updatePlaylistCover();
    invalidateDuplicateCache();
    $("playlistTitle").textContent = "Cargando…";
    $("playlistMeta").textContent = "";
    $("workspace").classList.remove("hidden");
    showCatalogSkeleton();
    updateCounts();
    $("resultCount").textContent = "Cargando…";
    pollPlaylistLoad();
  } catch (error) {
    showLoadError(error.message);
  }
}

async function pollPlaylistLoad() {
  const id = loadState.loadId;
  if (!id) return;
  try {
    const data = await api(`/api/playlist/loads/${id}?since=${loadState.since}`);
    if (loadState.loadId !== id) return;
    if (data.total) loadState.total = data.total;
    if (data.title && data.title !== state.playlistName) {
      state.playlistName = data.title;
      $("playlistTitle").textContent = data.title;
    }
    if (data.uploader && data.uploader !== state.playlistUploader) state.playlistUploader = data.uploader;
    if (data.thumbnail && data.thumbnail !== state.playlistThumbnail) {
      state.playlistThumbnail = data.thumbnail;
      updatePlaylistCover();
    }
    if (Array.isArray(data.downloaded_ids)) {
      state.downloadedIds = new Set(data.downloaded_ids);
      state.manifestInfo = data.found ? data : null;
      updateManifestBar();
    }
    if (Array.isArray(data.failed_entries)) setFailedEntries(data.failed_entries);
    const incoming = data.songs || [];
    if (incoming.length) {
      incoming.forEach(song => {
        const downloaded = Boolean(song.downloaded);
        const failedError = state.failedErrors.get(String(song.id));
        state.songs.push({
          ...song,
          uid: `${song.id || "track"}-${song.index}`,
          selected: !downloaded,
          failed: failedError !== undefined && !downloaded,
          failedError: failedError !== undefined ? failedError : "",
          _searchText: `${song.title || ""} ${song.artist || ""}`.toLocaleLowerCase(),
        });
      });
      loadState.since = data.next_offset;
      if (state.sortMode !== "original") state.songs = sortedSongs(state.songs, state.sortMode);
      playlistSongsChanged();
    }
    updatePlaylistMeta(data.status === "loading" ? "cargando…" : "");
    const totalLabel = loadState.total ? ` de ~${loadState.total}` : "";
    const detail = data.status === "loading"
      ? `${state.songs.length}${totalLabel} canciones encontradas…`
      : `${state.songs.length} canciones`;
    updateLoadProgress(state.songs.length, loadState.total);

    if (data.status === "done") {
      loadState.loadId = null;
      hideLoadProgress();
      updatePlaylistMeta();
      $("loadStatus").classList.add("hidden");
      setView(state.view);
      toast(`Playlist cargada: ${state.songs.length} canciones.`);
      $("workspace").scrollIntoView({behavior: "smooth", block: "start"});
      return;
    }
    if (data.status === "cancelled") {
      loadState.loadId = null;
      hideLoadProgress();
      updatePlaylistMeta();
      if (!state.songs.length) { $("songs").innerHTML = ""; $("workspace").classList.add("hidden"); }
      $("loadStatus").className = "inline-status";
      $("loadStatus").textContent = "Carga de la playlist cancelada.";
      $("loadStatus").classList.remove("hidden");
      return;
    }
    if (data.status === "error") {
      loadState.loadId = null;
      updatePlaylistMeta();
      if (!state.songs.length) { $("songs").innerHTML = ""; $("workspace").classList.add("hidden"); }
      showLoadError(data.error || "No se pudo leer la playlist.");
      return;
    }
    loadState.timer = setTimeout(pollPlaylistLoad, 350);
  } catch (error) {
    if (loadState.loadId !== id) return;
    if (error.status === 404) {
      loadState.loadId = null;
      showLoadError("La carga de la playlist ya no está disponible. Inténtalo de nuevo.");
      return;
    }
    $("loadProgressDetail").textContent = `Reintentando… (${error.message})`;
    loadState.timer = setTimeout(pollPlaylistLoad, 1200);
  }
}

async function cancelPlaylistLoad() {
  if (!loadState.loadId) return;
  $("cancelLoadBtn").disabled = true;
  $("cancelLoadBtn").textContent = "Cancelando…";
  try {
    await api(`/api/playlist/loads/${loadState.loadId}/cancel`, {method: "POST", body: "{}"});
    $("loadProgressDetail").textContent = "Cancelando la carga…";
  } catch (error) {
    toast(error.message);
    $("cancelLoadBtn").disabled = false;
    $("cancelLoadBtn").textContent = "Cancelar";
  }
}

function setView(view) {
  state.view = view;
  localStorage.setItem("music-view", view);
  $("gridViewBtn").classList.toggle("active", view === "grid");
  $("listViewBtn").classList.toggle("active", view === "list");
  renderSongs();
}

function showDuplicates() {
  const groups = duplicateGroups();
  if (!groups.length) return toast("No se encontraron canciones repetidas.");
  $("duplicateGroups").innerHTML = groups.map((group, groupIndex) => `
    <section class="duplicate-group">
      <h3>Grupo ${groupIndex + 1} · ${escapeHtml(group[0].title)}</h3>
      ${group.map(song => `
        <label class="duplicate-track">
          <input type="checkbox" data-dup-id="${escapeHtml(song.uid)}" ${song.selected ? "checked" : ""}>
          ${song.thumbnail ? `<img src="${escapeHtml(song.thumbnail)}" alt="" loading="lazy" decoding="async" width="48" height="48" referrerpolicy="no-referrer">` : "<span></span>"}
          <span><strong>${escapeHtml(song.title)}</strong><small>#${song.index} · ${escapeHtml(song.artist)}</small></span>
        </label>`).join("")}
    </section>`).join("");
  $("duplicatesModal").classList.remove("hidden");
}

$("duplicateGroups").addEventListener("change", event => {
  const input = event.target.closest("[data-dup-id]");
  if (!input) return;
  const song = state.songs.find(item => item.uid === input.dataset.dupId);
  if (song) song.selected = input.checked;
  updateCounts();
});

async function showLyrics(song) {
  if (!song) return;
  $("lyricsTitle").textContent = song.title;
  $("lyricsText").textContent = "Buscando letra o subtítulos…";
  $("lyricsModal").classList.remove("hidden");
  try {
    const data = await api("/api/track-details", {method: "POST", body: JSON.stringify({url: song.url, include_lyrics: true})});
    $("lyricsText").textContent = data.lyrics_available && data.lyrics
      ? data.lyrics
      : (data.lyrics_error || "No hay letra ni subtítulos disponibles para esta canción.");
  } catch (error) { $("lyricsText").textContent = error.message; }
}

function downloadPayload(songs) {
  return {
    songs, playlist_name: state.playlistName,
    format: $("formatSelect").value,
    quality: $("qualitySelect").value,
    cover: $("coverToggle").checked,
    cover_size: state.coverSize,
    lyrics: $("lyricsToggle").checked,
    fast_aac: $("fastAacToggle").checked,
    concurrency: Number($("concurrencySelect").value),
    timeout_minutes: Number($("timeoutSelect").value),
    download_root: $("downloadRoot").value.trim()
  };
}

function formatDateTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? String(iso) : date.toLocaleString("es", {dateStyle: "short", timeStyle: "short"});
}

function applyDownloadedIds(ids, meta = null) {
  state.downloadedIds = new Set(ids || []);
  state.manifestInfo = meta;
  if (meta && Array.isArray(meta.failed_entries)) {
    state.failedErrors = new Map(meta.failed_entries.filter(item => item && item.id).map(item => [String(item.id), String(item.error || "")]));
  }
  state.songs.forEach(song => {
    const id = String(song.id || "");
    song.downloaded = state.downloadedIds.has(id);
    if (song.downloaded) {
      song.selected = false;
      state.failedErrors.delete(id);
    }
    const hasError = state.failedErrors.has(id) && !song.downloaded;
    song.failed = hasError;
    song.failedError = hasError ? state.failedErrors.get(id) : "";
  });
  updateManifestBar();
}

function updateManifestBar() {
  const bar = $("manifestBar");
  if (!state.songs.length) { bar.classList.add("hidden"); return; }
  bar.classList.remove("hidden");
  const downloaded = state.songs.filter(song => song.downloaded).length;
  const pending = state.songs.length - downloaded;
  if (downloaded) {
    const when = state.manifestInfo && state.manifestInfo.updated_at
      ? ` (registro actualizado el ${formatDateTime(state.manifestInfo.updated_at)})` : "";
    $("manifestInfo").textContent = `${downloaded} de ${state.songs.length} canciones ya estaban descargadas${when}. Quedan ${pending} nuevas.`;
  } else if (state.manifestInfo && state.manifestInfo.found) {
    $("manifestInfo").textContent = "El registro cargado no coincide con ninguna canción de esta playlist.";
  } else {
    $("manifestInfo").textContent = "Sin canciones marcadas como descargadas. Puedes importar el registro .json de una descarga anterior.";
  }
  $("onlyNewBtn").classList.toggle("hidden", downloaded === 0);
}

async function refreshManifestFromFolder() {
  if (!state.songs.length) return;
  try {
    const data = await api("/api/manifest/check", {
      method: "POST",
      body: JSON.stringify({download_root: $("downloadRoot").value.trim(), playlist_name: state.playlistName})
    });
    applyDownloadedIds(data.found ? data.downloaded_ids : [], data.found ? data : null);
    renderSongs();
  } catch (error) { toast(error.message); }
}

function newJobId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
  return `job-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

function finishDownloadModal(title, summary) {
  $("cancelBtn").classList.add("hidden");
  $("closeDownloadBtn").classList.remove("hidden");
  $("downloadTitle").textContent = title;
  if (summary) $("downloadSummary").textContent = summary;
}

function renderDownloadResultDetails(job) {
  const results = job.results || [];
  const recovered = results.filter(result => result.status === "completed" && result.recovered_after_retry);
  const failed = results.filter(result => result.status === "failed");
  const box = $("downloadResultDetails");
  if (!recovered.length && !failed.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const blocks = [];
  if (recovered.length) {
    blocks.push(`<strong>Recuperadas tras reintento (${recovered.length}):</strong><ul>${recovered.map(result => {
      const attempts = Number(result.attempts) > 1 ? ` · ${result.attempts} intentos` : "";
      return `<li>${escapeHtml((result.song && result.song.title) || "Canción")}${attempts}</li>`;
    }).join("")}</ul>`);
  }
  if (failed.length) {
    blocks.push(`<strong>Fallidas definitivas (${failed.length}):</strong><ul>${failed.map(result =>
      `<li>${escapeHtml((result.song && result.song.title) || "Canción")}</li>`).join("")}</ul>`);
  }
  box.innerHTML = blocks.join("");
  box.classList.remove("hidden");
}

function finalJobSummary(job) {
  const results = job.results || [];
  const recovered = results.filter(result => result.status === "completed" && result.recovered_after_retry).length;
  const failed = results.filter(result => result.status === "failed").length || Number(job.failed) || 0;
  const cancelled = results.filter(result => result.status === "cancelled").length || Number(job.cancelled_count) || 0;
  const parts = [`${Number(job.succeeded) || 0} completada${Number(job.succeeded) === 1 ? "" : "s"}`];
  if (recovered) parts.push(`${recovered} recuperada${recovered === 1 ? "" : "s"} tras reintento`);
  if (failed) parts.push(`${failed} fallida${failed === 1 ? "" : "s"} definitiva${failed === 1 ? "" : "s"}`);
  if (cancelled) parts.push(`${cancelled} cancelada${cancelled === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

function formatEta(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total >= 3600) return `${Math.floor(total / 3600)} h ${Math.floor(total % 3600 / 60)} min`;
  if (total >= 60) return `${Math.floor(total / 60)} min ${String(total % 60).padStart(2, "0")} s`;
  return `${total} s`;
}

function updateDownloadMetrics(job) {
  const node = $("downloadMetrics");
  if (!node) return;
  const total = Number(job.total) || 0;
  const finished = Number(job.finished) || 0;
  const startedMs = Number(job.started_at) ? Number(job.started_at) * 1000 : state.jobStartedAt;
  if (!total || !startedMs) { node.textContent = ""; return; }
  const nowSeconds = Date.now() / 1000;
  if (["downloading", "queued"].includes(job.status) && job.rate_limit_until && nowSeconds < Number(job.rate_limit_until)) {
    const left = Math.max(1, Math.ceil(Number(job.rate_limit_until) - nowSeconds));
    node.textContent = `Pausa automática por límite de YouTube: quedan ~${left} s · concurrencia ${job.concurrency_limit || "?"}`;
    return;
  }
  const elapsed = Math.max(0.1, (Date.now() - startedMs) / 1000);
  if (job.status === "cancelling") { node.textContent = "Cancelando procesos activos…"; return; }
  if (finished <= 0) { node.textContent = "Calculando velocidad…"; return; }
  const perSong = elapsed / finished;
  const rate = finished / elapsed * 60;
  let text = `${perSong.toFixed(2).replace(".", ",")} s/pista · ${rate.toFixed(1).replace(".", ",")} pistas/min`;
  if (job.concurrency_limit) text += ` · concurrencia ${job.concurrency_limit}`;
  if (finished < total && ["downloading", "queued"].includes(job.status)) {
    text += ` · quedan ~${formatEta(perSong * (total - finished))}`;
  }
  node.textContent = text;
}

async function startDownload(songs, retryLabel = "") {
  if (!songs.length) return toast("Selecciona al menos una canción.");
  if (state.jobId || state.pendingJobId) return toast("Ya hay una descarga activa.");
  const clientJobId = newJobId();
  state.pendingJobId = clientJobId;
  state.preflightController = new AbortController();
  state.failed = [];
  state.warnings = [];
  $("errorsPanel").classList.add("hidden");
  $("downloadModal").classList.remove("hidden");
  $("downloadTitle").textContent = "Descargando playlist";
  $("downloadSummary").textContent = retryLabel || "Probando acceso con una canción antes de crear la cola…";
  $("progressFill").style.width = "0%";
  $("progressPercent").textContent = "0%";
  $("progressNumbers").textContent = `0 de ${songs.length}`;
  $("downloadMetrics").textContent = "";
  $("downloadResultDetails").classList.add("hidden");
  $("downloadResultDetails").innerHTML = "";
  state.jobStartedAt = null;
  $("activeTracks").innerHTML = "";
  $("destinationPath").textContent = "—";
  $("cancelBtn").classList.remove("hidden");
  $("closeDownloadBtn").classList.add("hidden");
  $("openFolderBtn").disabled = true;
  try {
    const payload = {...downloadPayload(songs), job_id: clientJobId};
    const data = await api("/api/downloads", {
      method: "POST",
      body: JSON.stringify(payload),
      signal: state.preflightController.signal
    });
    state.jobId = data.job_id;
    state.downloadPath = data.download_path;
    state.jobStartedAt = Date.now();
    saveActiveJob();
    $("destinationPath").textContent = data.download_path;
    $("openFolderBtn").disabled = false;
    if (data.disk_warning) toast(data.disk_warning);
    pollJob();
  } catch (error) {
    if (error.name === "AbortError") finishDownloadModal("Descarga cancelada", "Prueba previa cancelada.");
    else finishDownloadModal("No se pudo iniciar la descarga", error.message);
  } finally {
    state.pendingJobId = null;
    state.preflightController = null;
  }
}

async function pollJob() {
  if (!state.jobId) return;
  try {
    const job = await api(`/api/downloads/${state.jobId}`);
    const percent = job.total ? Math.round(job.finished / job.total * 100) : 0;
    $("progressFill").style.width = `${percent}%`;
    $("progressPercent").textContent = `${percent}%`;
    $("progressNumbers").textContent = `${job.finished} de ${job.total}`;
    updateDownloadMetrics(job);
    $("downloadSummary").textContent = job.status === "cancelling"
      ? "Cancelando procesos activos…"
      : job.status === "adding_lyrics"
        ? `Audio completado · incrustando letras (${job.succeeded} canciones)…`
      : `${job.succeeded} completadas · ${job.failed} con error${job.cancelled_count ? ` · ${job.cancelled_count} canceladas` : ""}`;
    $("activeTracks").innerHTML = job.active.slice(0, 8).map(track => {
      const progress = Number.isFinite(Number(track.progress)) ? Math.max(0, Math.min(100, Number(track.progress))) : 0;
      return `<div class="active-track"><span class="active-title">↓ ${escapeHtml(track.title)}</span><span class="active-percent">${progress > 0 ? `${Math.round(progress)}%` : "…"}</span></div>`;
    }).join("");
    if (["completed", "completed_with_errors", "cancelled", "blocked"].includes(job.status)) {
      state.failed = job.errors || [];
      state.warnings = job.warnings || [];
      state.jobId = null;
      clearActiveJob();
      const completedIds = (job.results || [])
        .filter(result => result.status === "completed" && result.song && result.song.id)
        .map(result => result.song.id);
      if (completedIds.length) {
        completedIds.forEach(id => state.downloadedIds.add(id));
        state.manifestInfo = {found: true, updated_at: new Date().toISOString()};
      }
      updateFailedAfterJob(job);
      state.songs.forEach(song => { if (state.downloadedIds.has(song.id)) song.downloaded = true; });
      renderSongs();
      updateManifestBar();
      const summary = finalJobSummary(job);
      finishDownloadModal(
        job.status === "blocked" ? "YouTube bloqueó la descarga" : (job.status === "cancelled" ? "Descarga cancelada" : (job.failed ? "Descarga terminada con avisos" : "Descarga completada")),
        job.fatal_error || summary
      );
      renderDownloadResultDetails(job);
      if (state.failed.length || state.warnings.length) showIssues();
      return;
    }
  } catch (error) {
    if (error.status === 404) {
      state.jobId = null;
      clearActiveJob();
      finishDownloadModal("Trabajo no disponible", "El trabajo ya no existe en el servidor (la aplicación pudo reiniciarse).");
      return;
    }
    $("downloadSummary").textContent = error.message;
  }
  state.pollTimer = setTimeout(pollJob, 1000);
}

function showIssues() {
  const errors = state.failed;
  const warnings = state.warnings;
  $("issuesTitle").textContent = [
    errors.length ? `${errors.length} descarga${errors.length === 1 ? "" : "s"} con error` : "",
    warnings.length ? `${warnings.length} aviso${warnings.length === 1 ? "" : "s"}` : ""
  ].filter(Boolean).join(" · ");
  $("errorsList").innerHTML = errors.map((item, index) => `
    <article class="error-item">
      <strong>${escapeHtml(item.song.title)}</strong>
      <pre>${escapeHtml(item.error)}</pre>
      <div class="error-actions"><button class="secondary-btn" data-retry-index="${index}">Reintentar esta canción</button></div>
    </article>`).join("");
  $("errorsList").querySelectorAll("[data-retry-index]").forEach(button => button.addEventListener("click", () => {
    const item = state.failed[Number(button.dataset.retryIndex)];
    clearActiveJob();
    startDownload([item.song], `Reintentando: ${item.song.title}`);
  }));
  $("retryAllBtn").classList.toggle("hidden", errors.length === 0);
  $("warningsList").innerHTML = warnings.map(item => `
    <article class="error-item warning-item">
      <strong>${escapeHtml((item.song && item.song.title) || "Canción")}</strong>
      <pre>${escapeHtml(item.warning || "")}</pre>
    </article>`).join("");
  $("warningsBlock").classList.toggle("hidden", warnings.length === 0);
  $("errorsPanel").classList.remove("hidden");
}

async function cancelDownload() {
  const pending = !state.jobId && state.pendingJobId;
  const jobId = state.jobId || state.pendingJobId;
  if (!jobId) return;
  $("cancelBtn").disabled = true;
  try {
    await api(`/api/downloads/${jobId}/cancel`, {method: "POST", body: "{}"});
    if (pending) {
      $("downloadSummary").textContent = "Cancelando prueba previa…";
      if (state.preflightController) state.preflightController.abort();
    } else {
      $("downloadSummary").textContent = "Cancelando procesos activos…";
    }
  } catch (error) { toast(error.message); }
  finally { $("cancelBtn").disabled = false; }
}

function resumeSavedJob() {
  let saved = null;
  try { saved = JSON.parse(sessionStorage.getItem(ACTIVE_JOB_KEY) || "null"); } catch { saved = null; }
  if (!saved || !saved.jobId) return;
  state.jobId = saved.jobId;
  state.downloadPath = saved.downloadPath || "";
  state.jobStartedAt = Date.now();
  $("downloadResultDetails").classList.add("hidden");
  $("downloadResultDetails").innerHTML = "";
  $("downloadModal").classList.remove("hidden");
  $("downloadTitle").textContent = "Descargando playlist";
  $("downloadSummary").textContent = "Recuperando el estado de la descarga…";
  $("destinationPath").textContent = state.downloadPath || "—";
  $("openFolderBtn").disabled = !state.downloadPath;
  $("cancelBtn").classList.remove("hidden");
  $("closeDownloadBtn").classList.add("hidden");
  pollJob();
}

async function checkForUpdates() {
  try {
    const data = await api("/api/update/check");
    if (!data.update_available) return;
    const banner = $("updateBanner");
    banner.textContent = data.can_install
      ? `Actualización ${data.latest_version} disponible · Instalar`
      : `Actualización ${data.latest_version} disponible · Ver en GitHub`;
    banner.classList.remove("hidden");
    banner.onclick = async () => {
      if (!data.can_install) {
        window.open(data.html_url, "_blank", "noopener");
        return;
      }
      if (!window.confirm(`¿Descargar e instalar OngakuDownloader ${data.latest_version}? La aplicación se cerrará al terminar la descarga.`)) return;
      banner.disabled = true;
      banner.textContent = "Descargando actualización…";
      try {
        await api("/api/update/install", {method: "POST", body: "{}"});
        banner.textContent = "Instalando actualización…";
      } catch (error) {
        toast(error.message);
        banner.disabled = false;
        banner.textContent = `Actualización ${data.latest_version} disponible · Instalar`;
      }
    };
  } catch { /* Sin releases publicadas o sin conexión: no molestar al iniciar. */ }
}

async function showDiagnosticsLog() {
  $("logModal").classList.remove("hidden");
  $("logText").textContent = "Cargando…";
  try {
    const data = await api("/api/diagnostics/log");
    $("logPath").textContent = `${data.path}${data.exists ? "" : " (todavía no existe)"}`;
    $("logText").textContent = data.lines && data.lines.length ? data.lines.join("\n") : "El registro está vacío.";
    $("logText").scrollTop = $("logText").scrollHeight;
  } catch (error) { $("logText").textContent = error.message; }
}

function restoreDownloadOptions() {
  let saved = {};
  try {
    const raw = localStorage.getItem(DOWNLOAD_OPTIONS_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    saved = parsed && typeof parsed === "object" ? parsed : {};
  } catch { saved = {}; }
  for (const [id, key] of [["formatSelect", "format"], ["qualitySelect", "quality"], ["concurrencySelect", "concurrency"], ["timeoutSelect", "timeout_minutes"]]) {
    const select = $(id);
    const value = saved[key];
    if (select && value !== undefined && Array.from(select.options).some(option => option.value === String(value))) {
      select.value = String(value);
    }
  }
  for (const [id, key] of [["coverToggle", "cover"], ["lyricsToggle", "lyrics"], ["fastAacToggle", "fast_aac"]]) {
    const input = $(id);
    if (input && typeof saved[key] === "boolean") input.checked = saved[key];
  }
}

function saveDownloadOptions() {
  const payload = {
    format: $("formatSelect").value,
    quality: $("qualitySelect").value,
    cover: $("coverToggle").checked,
    lyrics: $("lyricsToggle").checked,
    fast_aac: $("fastAacToggle").checked,
    concurrency: $("concurrencySelect").value,
    timeout_minutes: $("timeoutSelect").value
  };
  try { localStorage.setItem(DOWNLOAD_OPTIONS_KEY, JSON.stringify(payload)); } catch { /* storage unavailable */ }
}

function handlePlayerShortcut(event) {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  const target = event.target;
  if (target && target.closest && target.closest("input, textarea, select, button, [contenteditable='true'], [contenteditable='']")) return;
  if (document.querySelector(".modal:not(.hidden)")) return;
  const song = currentPreviewSong();
  const bar = $("playerBar");
  if (!song || !bar || bar.classList.contains("hidden")) return;
  const audio = previewAudio;
  if (event.code === "Space" || event.key === " ") {
    event.preventDefault();
    togglePreview(song);
    return;
  }
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    const direction = event.key === "ArrowRight" ? 1 : -1;
    if (event.shiftKey) {
      const adjacent = adjacentPreviewSong(direction);
      if (adjacent) {
        event.preventDefault();
        togglePreview(adjacent);
      }
      return;
    }
    if (!audio || !Number.isFinite(audio.duration) || audio.duration <= 0) return;
    event.preventDefault();
    audio.currentTime = Math.max(0, Math.min(audio.duration, audio.currentTime + direction * 5));
    updatePlayerProgress();
    return;
  }
  if (event.key === "ArrowUp" || event.key === "ArrowDown") {
    event.preventDefault();
    setPreviewVolume(state.previewVolume + (event.key === "ArrowUp" ? 0.05 : -0.05));
  }
}

async function init() {
  restoreDownloadOptions();
  try {
    const health = await api("/api/health");
    const version = health.version ? `v${health.version} · ` : "";
    $("serverBadge").textContent = health.ffmpeg ? `Listo · ${version}yt-dlp ${health.yt_dlp}` : `Falta FFmpeg · ${version}yt-dlp ${health.yt_dlp}`;
    $("serverBadge").className = `server-badge ${health.ffmpeg ? "ok" : "bad"}`;
    $("downloadRoot").value = health.default_download_path;
    $("downloadRoot").title = health.default_download_path;
  } catch { $("serverBadge").textContent = "Servidor no disponible"; $("serverBadge").className = "server-badge bad"; }
  $("coverOverlayToggle").checked = Boolean(state.coverOverlay);
  updateSortMenu();
  resumeSavedJob();
  checkForUpdates();
}

$("loadBtn").addEventListener("click", loadPlaylist);
$("cancelLoadBtn").addEventListener("click", cancelPlaylistLoad);
["formatSelect", "qualitySelect", "coverToggle", "lyricsToggle", "fastAacToggle", "concurrencySelect", "timeoutSelect"].forEach(id => {
  $(id).addEventListener("change", saveDownloadOptions);
});
document.querySelectorAll(".filter-chip").forEach(button => button.addEventListener("click", () => {
  state.statusFilter = button.dataset.status || "all";
  applyFilter(true);
}));
document.addEventListener("keydown", handlePlayerShortcut);
$("playerToggle").addEventListener("click", async () => { const song = currentPreviewSong(); if (song) await togglePreview(song); });
$("playerPrev").addEventListener("click", () => { const song = adjacentPreviewSong(-1); if (song) togglePreview(song); });
$("playerNext").addEventListener("click", () => { const song = adjacentPreviewSong(1); if (song) togglePreview(song); });
$("playerClose").addEventListener("click", stopPreview);
$("playerLyricsBtn").addEventListener("click", openPlayerLyrics);
$("playerSeek").addEventListener("pointerdown", () => { state.previewSeeking = true; });
$("playerSeek").addEventListener("pointerup", () => { state.previewSeeking = false; updatePlayerProgress(); });
$("playerSeek").addEventListener("input", event => {
  const percent = Number(event.target.value);
  renderSeek(percent);
  const audio = previewAudio;
  if (audio && Number.isFinite(audio.duration) && audio.duration > 0) {
    audio.currentTime = Math.max(0, Math.min(audio.duration, audio.duration * percent / 100));
  }
});
$("playerSeek").addEventListener("change", () => { state.previewSeeking = false; updatePlayerProgress(); });
$("volumeNumber").addEventListener("change", event => {
  let value = Number(event.target.value);
  if (!Number.isFinite(value)) value = Math.round(state.previewVolume * 100);
  value = Math.max(0, Math.min(100, Math.round(value)));
  setPreviewVolume(value / 100);
});
$("sortBtn").addEventListener("click", event => {
  event.stopPropagation();
  $("sortMenu").classList.toggle("hidden");
  updateSortMenu();
});
$("sortMenu").querySelectorAll("[data-sort]").forEach(button => button.addEventListener("click", () => {
  applySort(button.dataset.sort);
  $("sortMenu").classList.add("hidden");
  updateSortMenu();
}));
document.addEventListener("click", event => {
  if (!event.target.closest(".sort-control")) {
    $("sortMenu").classList.add("hidden");
    updateSortMenu();
  }
});
$("volumeSlider").addEventListener("input", event => setPreviewVolume(Number(event.target.value) / 100));
$("volumeDown").addEventListener("click", () => setPreviewVolume(state.previewVolume - 0.1));
$("volumeUp").addEventListener("click", () => setPreviewVolume(state.previewVolume + 0.1));
setPreviewVolume(state.previewVolume);
$("playlistUrl").addEventListener("keydown", event => { if (event.key === "Enter") loadPlaylist(); });
$("logBtn").addEventListener("click", showDiagnosticsLog);
$("themeToggle").addEventListener("click", () => {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});
$("searchInput").addEventListener("input", () => applyFilter(true));
$("gridViewBtn").addEventListener("click", () => setView("grid"));
$("listViewBtn").addEventListener("click", () => setView("list"));
$("duplicatesBtn").addEventListener("click", showDuplicates);
$("selectAllBtn").addEventListener("click", () => { state.songs.forEach(song => song.selected = true); renderSongs(); });
$("clearAllBtn").addEventListener("click", () => { state.songs.forEach(song => song.selected = false); renderSongs(); });
$("onlyNewBtn").addEventListener("click", () => {
  state.songs.forEach(song => song.selected = !song.downloaded);
  renderSongs();
  const count = state.songs.filter(song => song.selected).length;
  toast(count ? `${count} canciones nuevas seleccionadas.` : "No hay canciones nuevas para seleccionar.");
});
$("importManifestBtn").addEventListener("click", () => $("manifestFile").click());
$("manifestFile").addEventListener("change", async event => {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.size > 2_000_000) return toast("El archivo de registro es demasiado grande.");
  try {
    const content = await file.text();
    const data = await api("/api/manifest/inspect", {method: "POST", body: JSON.stringify({content})});
    applyDownloadedIds(data.downloaded_ids || [], data);
    renderSongs();
    const matched = state.songs.filter(song => song.downloaded).length;
    toast(matched
      ? `Registro importado: ${matched} canciones marcadas como descargadas.`
      : "El registro se importó, pero no coincide con canciones de esta playlist.");
  } catch (error) { toast(error.message); }
});
$("percentSelect").addEventListener("change", () => {
  const custom = $("percentSelect").value === "custom";
  $("percentCustom").classList.toggle("hidden", !custom);
  $("percentSuffix").classList.toggle("hidden", !custom);
  if (custom) $("percentCustom").focus();
});
$("applyPercentBtn").addEventListener("click", () => {
  if (!state.songs.length) return toast("Carga una playlist primero.");
  let percent;
  if ($("percentSelect").value === "custom") {
    percent = Number($("percentCustom").value);
    if (!Number.isFinite(percent) || percent < 1 || percent > 100) return toast("Escribe un porcentaje entre 1 y 100.");
    percent = Math.round(percent);
  } else {
    percent = Number($("percentSelect").value) || 0;
  }
  const pending = state.songs.filter(song => !song.downloaded);
  if (!pending.length) return toast("Todas las canciones de esta playlist ya están descargadas.");
  const count = Math.max(1, Math.ceil(pending.length * percent / 100));
  const chosen = new Set(pending.slice(0, count));
  state.songs.forEach(song => { song.selected = chosen.has(song); });
  renderSongs();
  toast(`${count} de ${pending.length} canciones pendientes seleccionadas (${percent}%).`);
});
$("chooseFolderBtn").addEventListener("click", async () => {
  const button = $("chooseFolderBtn");
  button.disabled = true;
  try {
    const data = await api("/api/select-folder", {
      method: "POST",
      body: JSON.stringify({initial: $("downloadRoot").value})
    });
    if (!data.cancelled && data.path) {
      $("downloadRoot").value = data.path;
      $("downloadRoot").title = data.path;
      await refreshManifestFromFolder();
    }
  } catch (error) { toast(error.message); }
  finally { button.disabled = false; }
});
$("selectVisible").addEventListener("change", event => {
  const start = (state.page - 1) * state.pageSize;
  state.filtered.slice(start, start + state.pageSize).forEach(song => song.selected = event.target.checked);
  renderSongs();
});
$("coverOverlayToggle").addEventListener("change", event => {
  state.coverOverlay = event.target.checked;
  try { localStorage.setItem("ongaku-cover-overlay", state.coverOverlay ? "1" : "0"); } catch { /* storage unavailable */ }
  renderSongs();
});
$("coverSizes").querySelectorAll("button").forEach(button => button.addEventListener("click", () => {
  state.coverSize = Number(button.dataset.size);
  $("coverSizes").querySelectorAll("button").forEach(item => item.classList.toggle("active", item === button));
}));
$("downloadBtn").addEventListener("click", () => startDownload(state.songs.filter(song => song.selected)));
$("cancelBtn").addEventListener("click", cancelDownload);
$("closeDownloadBtn").addEventListener("click", () => { $("downloadModal").classList.add("hidden"); $("downloadTitle").textContent = "Descargando playlist"; });
$("openFolderBtn").addEventListener("click", async () => {
  try { await api("/api/open-folder", {method: "POST", body: JSON.stringify({path: state.downloadPath})}); }
  catch (error) { toast(error.message); }
});
$("retryAllBtn").addEventListener("click", () => startDownload(state.failed.map(item => item.song), "Reintentando canciones fallidas…"));
function hideModal(id) {
  $(id).classList.add("hidden");
  if (id === "duplicatesModal") renderSongs();
  if (id === "playerLyricsModal") resetPlayerLyrics();
}
document.querySelectorAll("[data-close]").forEach(button => button.addEventListener("click", () => {
  hideModal(button.dataset.close);
}));
document.querySelectorAll(".modal").forEach(modal => modal.addEventListener("click", event => {
  if (event.target === modal && modal.id !== "downloadModal") hideModal(modal.id);
}));
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  $("sortMenu").classList.add("hidden");
  updateSortMenu();
  document.querySelectorAll(".modal:not(.hidden)").forEach(modal => {
    if (modal.id === "downloadModal") return;
    hideModal(modal.id);
  });
});

init();



(() => {
  const icon = document.getElementById("appFavicon");
  if (!icon) return;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let timer = null;
  let frame = 0;
  const draw = () => {
    const bars = [16, 32, 22].map((height, index) => {
      const h = Math.round(height * (0.75 + 0.25 * Math.sin(frame * 0.7 + index * 1.4)));
      return '<rect x="' + (18 + index * 11) + '" y="' + (49 - h) + '" width="7" height="' + h + '" rx="3.5"/>';
    }).join("");
    icon.href = "data:image/svg+xml," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs><linearGradient id="red" x2="1" y2="1"><stop stop-color="#ff3d58"/><stop offset="1" stop-color="#ff6b4a"/></linearGradient></defs><rect width="64" height="64" rx="18" fill="url(#red)"/><g fill="white">' + bars + '</g></svg>');
    frame += 1;
  };
  const update = () => {
    if (timer) clearInterval(timer);
    timer = null;
    if (reducedMotion.matches) {
      icon.href = "/static/favicon.svg?v=1";
    } else if (!document.hidden) {
      draw();
      timer = setInterval(draw, 250);
    }
  };
  document.addEventListener("visibilitychange", update);
  reducedMotion.addEventListener("change", update);
  window.addEventListener("pagehide", () => clearInterval(timer));
  update();
})();
