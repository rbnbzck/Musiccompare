/* Frontend-Logik für das Discord Musik-KO-Turnier (Top 64) */

const STORAGE_USER_KEY = "ko_music_participant_v1";
const STORAGE_ADMIN_KEY = "ko_music_admin_pw_v1";
const STORAGE_VOLUME_KEY = "ko_music_volume_v1";
const SKIP_PICK = 0;

const state = {
  tournament: null,
  participant: null, // { id, username, edit_token, picks, is_completed, winner_song_id }
  mySlots: null, // Persönlicher Zufalls-Turnierbaum dieses Mitglieds
  picks: {}, // { "r0-m0": songId, ... }
  history: [], // Undo-Stack von Match-IDs
  currentMatch: null, // { r, m, matchId, songA, songB }
  bracketMode: "mine", // "mine" | "consensus" | "participant"
  bracketFilter: "all", // "all" | "top" | "bottom" | "finals"
  inspectParticipant: null,
  results: null,
  adminPassword: sessionStorage.getItem(STORAGE_ADMIN_KEY) || "",
  activeView: "arena",
  volume: Number(localStorage.getItem(STORAGE_VOLUME_KEY) ?? 0.4),
  lastNonZeroVolume: 0.4,
};

if (Number.isNaN(state.volume) || state.volume < 0 || state.volume > 1) {
  state.volume = 0.4;
}
state.lastNonZeroVolume = state.volume > 0 ? state.volume : 0.4;

// --- Einheitliche Audio-Steuerung (HTML5-Hörprobe mit Lautstärkeregler + Spotify/YouTube Embed) ---
let spotifyIFrameAPI = null;
let duelRenderGen = 0;
let pendingSpotifyMounts = [];
const previewCacheClient = new Map(); // songId -> { preview_url, cover_url }
const duelPlayers = {
  left: null, // { type, controller, iframe, isPlaying }
  right: null,
};
const previewAudios = {
  left: null, // { audio, boxEl, btnEl, seekEl, timeEl }
  right: null,
};

window.onSpotifyIframeApiReady = (IFrameAPI) => {
  spotifyIFrameAPI = IFrameAPI;
  flushPendingSpotifyMounts();
};

function formatSec(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "0:00";
  const s = Math.floor(sec);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function applyVolumeToAll(vol) {
  state.volume = Math.max(0, Math.min(1, vol));
  if (state.volume > 0) state.lastNonZeroVolume = state.volume;
  localStorage.setItem(STORAGE_VOLUME_KEY, String(state.volume));

  for (const side of ["left", "right"]) {
    if (previewAudios[side]?.audio) {
      previewAudios[side].audio.volume = state.volume;
    }
  }
  const slider = document.getElementById("volume-slider");
  const pct = document.getElementById("volume-pct");
  const icon = document.getElementById("btn-mute-toggle");
  const valInt = Math.round(state.volume * 100);
  if (slider) slider.value = String(valInt);
  if (pct) pct.textContent = `${valInt}%`;
  if (icon) icon.textContent = valInt === 0 ? "🔇" : valInt < 45 ? "🔉" : "🔊";
}

function stopPreviewSide(side) {
  const slot = previewAudios[side];
  if (!slot) return;
  try {
    slot.audio.pause();
  } catch {}
  slot.boxEl?.classList.remove("is-playing");
  if (slot.btnEl) slot.btnEl.textContent = "▶";
}

function stopEmbedSide(side) {
  const p = duelPlayers[side];
  if (!p) return;
  if (p.type === "spotify" && p.controller) {
    p.isPlaying = false;
    try {
      p.controller.pause();
    } catch {}
  } else if (p.type === "youtube" && p.iframe?.contentWindow) {
    p.isPlaying = false;
    try {
      p.iframe.contentWindow.postMessage(
        JSON.stringify({ event: "command", func: "pauseVideo", args: "" }),
        "*"
      );
    } catch {}
  }
}

function destroyDuelPlayers() {
  duelRenderGen += 1;
  pendingSpotifyMounts = [];
  for (const side of ["left", "right"]) {
    stopPreviewSide(side);
    if (previewAudios[side]?.audio) {
      previewAudios[side].audio.src = "";
    }
    previewAudios[side] = null;

    const p = duelPlayers[side];
    if (p?.type === "spotify" && p.controller) {
      try {
        p.controller.pause();
        if (typeof p.controller.destroy === "function") p.controller.destroy();
      } catch {}
    }
    duelPlayers[side] = null;
  }
}

function pauseEverythingExcept(activeSide, activeKind) {
  const otherSide = activeSide === "left" ? "right" : "left";
  stopPreviewSide(otherSide);
  stopEmbedSide(otherSide);
  if (activeKind === "preview") {
    stopEmbedSide(activeSide);
  } else {
    stopPreviewSide(activeSide);
  }
}

function pauseOtherSide(activeSide) {
  pauseEverythingExcept(activeSide, "embed");
}

function mountSpotifyController(side, mountId, song, gen) {
  const mountEl = document.getElementById(mountId);
  if (!mountEl || gen !== duelRenderGen) return;

  if (!spotifyIFrameAPI) {
    pendingSpotifyMounts.push({ side, mountId, song, gen });
    // Fallback nach 4s, falls Spotify-API-Skript blockiert wurde
    setTimeout(() => {
      if (gen !== duelRenderGen || duelPlayers[side]) return;
      const el = document.getElementById(mountId);
      if (el && !spotifyIFrameAPI) {
        el.innerHTML = buildEmbedIframe(song, false);
      }
    }, 4000);
    return;
  }

  spotifyIFrameAPI.createController(
    mountEl,
    {
      width: "100%",
      height: 152,
      uri: `spotify:track:${song.spotify_id}`,
      theme: "dark",
    },
    (EmbedController) => {
      if (gen !== duelRenderGen) {
        try {
          if (typeof EmbedController.destroy === "function") EmbedController.destroy();
        } catch {}
        return;
      }

      const slot = {
        type: "spotify",
        controller: EmbedController,
        iframe: null,
        isPlaying: false,
      };
      duelPlayers[side] = slot;

      EmbedController.addListener("playback_update", (e) => {
        if (gen !== duelRenderGen) return;
        const playing = Boolean(e?.data && e.data.isPaused === false);
        if (playing && !slot.isPlaying) {
          slot.isPlaying = true;
          pauseOtherSide(side);
        } else if (!playing) {
          slot.isPlaying = false;
        }
      });
    }
  );
}

function flushPendingSpotifyMounts() {
  const queue = pendingSpotifyMounts.slice();
  pendingSpotifyMounts = [];
  for (const item of queue) {
    if (item.gen === duelRenderGen) {
      mountSpotifyController(item.side, item.mountId, item.song, item.gen);
    }
  }
}

// YouTube-Events abfangen, damit auch YouTube <-> Spotify / YouTube <-> YouTube sich gegenseitig pausieren
window.addEventListener("message", (event) => {
  if (typeof event.data !== "string") return;
  let data;
  try {
    data = JSON.parse(event.data);
  } catch {
    return;
  }
  if (data?.event === "onStateChange" && data.info === 1) {
    for (const side of ["left", "right"]) {
      const p = duelPlayers[side];
      if (p?.type === "youtube" && p.iframe?.contentWindow === event.source) {
        p.isPlaying = true;
        pauseOtherSide(side);
      }
    }
  }
});

// --- Helpers ---
function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg, type = "info") {
  const wrap = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `HTTP ${res.status}`);
  }
  return data;
}

function getSongById(id) {
  if (!state.tournament || id == null) return null;
  const list = state.tournament.songs_by_seed || state.tournament.slots || [];
  return list.find((s) => s && s.id === Number(id)) || null;
}

function songDisplayLabel(song) {
  if (!song) return "Unbekannt";
  return song.artist ? `${song.artist} – ${song.title}` : song.title;
}

function getExternalListenUrl(song) {
  if (song.spotify_id) return `https://open.spotify.com/track/${song.spotify_id}`;
  if (song.url) return song.url;
  return getSpotifySearchUrl(song);
}

function getSpotifySearchUrl(song) {
  if (song.spotify_id) return `https://open.spotify.com/track/${song.spotify_id}`;
  const q = encodeURIComponent(`${song.artist || ""} ${song.title || ""}`.trim());
  return `https://open.spotify.com/search/${q}`;
}

function extractDeezerId(url) {
  const m = String(url || "").match(/deezer\.com\/(?:[a-z]{2}\/)?track\/(\d+)/i);
  return m ? m[1] : "";
}

function buildEmbedIframe(song, autoplay = false) {
  if (song.spotify_id) {
    return `<iframe class="spotify-iframe" src="https://open.spotify.com/embed/track/${encodeURIComponent(
      song.spotify_id
    )}?utm_source=generator&theme=0" allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture" loading="lazy"></iframe>`;
  }
  if (song.youtube_id) {
    const ap = autoplay ? "1" : "0";
    return `<iframe class="youtube-iframe" src="https://www.youtube-nocookie.com/embed/${encodeURIComponent(
      song.youtube_id
    )}?autoplay=${ap}&rel=0&enablejsapi=1" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen loading="lazy"></iframe>`;
  }
  const dzId = extractDeezerId(song.url);
  if (dzId) {
    return `<iframe class="spotify-iframe" src="https://widget.deezer.com/widget/dark/track/${encodeURIComponent(
      dzId
    )}" allow="encrypted-media; clipboard-write" loading="lazy"></iframe>`;
  }
  return "";
}

// --- Bracket Math (mirrors scoring.py inkl. eigenem Random-Baum pro Mitglied & R64-Skip) ---
function getMySlots() {
  return state.mySlots || state.tournament?.slots || [];
}

function getSlotWinnerId(picks, r, m, customSlots = null) {
  const slots = customSlots || getMySlots();
  if (r === 0) {
    const a = slots[2 * m] || null;
    const b = slots[2 * m + 1] || null;
    if (a && !b) return a.id; // Automatisches Quali-Freilos
    if (!a && b) return b.id;
  } else {
    const prevA = getSlotWinnerId(picks, r - 1, 2 * m, slots);
    const prevB = getSlotWinnerId(picks, r - 1, 2 * m + 1, slots);
    if (prevA === null || prevB === null) return null;
    if (prevA === SKIP_PICK && prevB === SKIP_PICK) return SKIP_PICK;
    if (prevA === SKIP_PICK && prevB > 0) return prevB; // Freilos wegen Skip!
    if (prevB === SKIP_PICK && prevA > 0) return prevA; // Freilos wegen Skip!
  }
  const key = `r${r}-m${m}`;
  if (!(key in picks) || picks[key] === null || picks[key] === undefined) return null;
  return Number(picks[key]);
}

function getMatchCompetitors(picks, r, m, customSlots = null) {
  const slots = customSlots || getMySlots();
  if (r === 0) {
    return [slots[2 * m] || null, slots[2 * m + 1] || null];
  }
  const prevA = getSlotWinnerId(picks, r - 1, 2 * m, slots);
  const prevB = getSlotWinnerId(picks, r - 1, 2 * m + 1, slots);
  return [
    prevA === SKIP_PICK ? "SKIP" : getSongById(prevA),
    prevB === SKIP_PICK ? "SKIP" : getSongById(prevB),
  ];
}

function isRealSong(comp) {
  return Boolean(comp && comp !== "SKIP" && typeof comp === "object");
}

function cleanPicksLocally(rawPicks) {
  const t = state.tournament;
  if (!t || t.bracket_size < 2) return {};
  const clean = {};
  const skipRound = t.skip_allowed_round;
  for (const round of t.rounds) {
    for (let m = 0; m < round.match_count; m++) {
      const key = `r${round.round_idx}-m${m}`;
      const [a, b] = getMatchCompetitors(clean, round.round_idx, m);
      // Freilose / Doppel-Skips brauchen keinen Pick
      if (!isRealSong(a) || !isRealSong(b)) continue;
      if (!(key in rawPicks) || rawPicks[key] === null || rawPicks[key] === undefined) continue;
      const chosen = Number(rawPicks[key]);
      if (chosen === a.id || chosen === b.id) {
        clean[key] = chosen;
      } else if (skipRound !== null && round.round_idx === skipRound && chosen === SKIP_PICK) {
        clean[key] = SKIP_PICK;
      }
    }
  }
  return clean;
}

function countPlayableMatchesForPicks(picks) {
  const t = state.tournament;
  if (!t || t.bracket_size < 2) return 0;
  // Zählt alle regulär noch spielbaren Duelle (Basis - durch Skips entstandene Freilose)
  let savedByes = 0;
  for (const round of t.rounds) {
    if (round.round_idx === 0) continue;
    for (let m = 0; m < round.match_count; m++) {
      const [a, b] = getMatchCompetitors(picks, round.round_idx, m);
      if (a === "SKIP" || b === "SKIP") {
        savedByes += 1;
      }
    }
  }
  return Math.max(1, (t.total_matches || 0) - savedByes);
}

function getRealMatchPositionInRound(roundIdx, matchIdx) {
  const t = state.tournament;
  if (!t) return { pos: matchIdx + 1, total: 1 };
  const round = t.rounds[roundIdx];
  if (!round) return { pos: matchIdx + 1, total: 1 };
  let pos = 0;
  let total = 0;
  for (let m = 0; m < round.match_count; m++) {
    const [a, b] = getMatchCompetitors(state.picks, roundIdx, m);
    if (isRealSong(a) && isRealSong(b)) {
      total += 1;
      if (m === matchIdx) pos = total;
    }
  }
  return { pos: pos || 1, total: total || round.real_match_count || round.match_count };
}

function findNextUnpickedMatch() {
  const t = state.tournament;
  if (!t || t.bracket_size < 2) return null;
  for (const round of t.rounds) {
    for (let m = 0; m < round.match_count; m++) {
      const key = `r${round.round_idx}-m${m}`;
      if (!(key in state.picks)) {
        const [a, b] = getMatchCompetitors(state.picks, round.round_idx, m);
        if (isRealSong(a) && isRealSong(b)) {
          return { r: round.round_idx, m, matchId: key, songA: a, songB: b };
        }
      }
    }
  }
  return null;
}

function getWinnerSongFromPicks(picks) {
  const t = state.tournament;
  if (!t || !t.rounds.length) return null;
  const lastRound = t.rounds[t.rounds.length - 1].round_idx;
  const wId = getSlotWinnerId(picks, lastRound, 0);
  return wId && wId > 0 ? getSongById(wId) : null;
}

// --- Navigation ---
function switchView(viewName) {
  if (state.activeView === "arena" && viewName !== "arena") {
    destroyDuelPlayers();
  }
  state.activeView = viewName;
  document.querySelectorAll(".view").forEach((el) => el.classList.remove("active"));
  document.getElementById(`view-${viewName}`)?.classList.add("active");
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelector("main.container")?.classList.toggle("wide-view", viewName === "bracket");

  if (viewName === "arena") renderArena();
  if (viewName === "bracket") renderBracket();
  if (viewName === "results") loadAndRenderResults();
  if (viewName === "admin") initAdminView();
}

// --- Initial Load ---
async function loadTournament() {
  state.tournament = await api("/api/tournament");
  document.getElementById("nav-title").textContent = state.tournament.title;
  const songCnt = state.tournament.real_song_count || state.tournament.bracket_size;
  const sizeLabel = state.tournament.has_play_in
    ? `${songCnt} Songs (Quali + Top ${state.tournament.bracket_size / 2})`
    : `Top ${songCnt} KO-System`;
  document.getElementById("nav-subtitle").textContent =
    state.tournament.bracket_size >= 2
      ? `${sizeLabel} · ${state.tournament.completed_participants} fertige Teilnehmer`
      : "Noch keine Songs geladen";
  document.title = state.tournament.title;

  // Gespeicherten Teilnehmer aus localStorage wiederherstellen
  if (!state.participant) {
    const savedRaw = localStorage.getItem(STORAGE_USER_KEY);
    if (savedRaw) {
      try {
        const saved = JSON.parse(savedRaw);
        if (saved?.username && saved?.edit_token) {
          const res = await api("/api/participants", {
            method: "POST",
            body: JSON.stringify({ username: saved.username, edit_token: saved.edit_token }),
          });
          if (res.participant && res.participant.edit_token) {
            setActiveParticipant(res.participant, res.slots || null);
          } else {
            localStorage.removeItem(STORAGE_USER_KEY);
          }
        }
      } catch {
        localStorage.removeItem(STORAGE_USER_KEY);
      }
    }
  }
}

function setActiveParticipant(participant, slots = null) {
  state.participant = participant;
  if (Array.isArray(slots) && slots.length) {
    state.mySlots = slots;
  }
  state.picks = cleanPicksLocally(participant.picks || {});
  if (participant.edit_token) {
    localStorage.setItem(
      STORAGE_USER_KEY,
      JSON.stringify({
        id: participant.id,
        username: participant.username,
        edit_token: participant.edit_token,
      })
    );
  }
  const pill = document.getElementById("user-pill");
  document.getElementById("user-pill-name").textContent = participant.username;
  pill.classList.remove("hidden");
}

function clearActiveParticipant() {
  state.participant = null;
  state.mySlots = null;
  state.picks = {};
  state.history = [];
  state.currentMatch = null;
  localStorage.removeItem(STORAGE_USER_KEY);
  document.getElementById("user-pill").classList.add("hidden");
  renderArena();
}

// --- Arena Rendering ---
function renderArena() {
  const t = state.tournament;
  const emptyCard = document.getElementById("empty-songs-card");
  const joinCard = document.getElementById("join-card");
  const duelStage = document.getElementById("duel-stage");
  const winnerCard = document.getElementById("personal-winner-card");

  emptyCard.classList.add("hidden");
  joinCard.classList.add("hidden");
  duelStage.classList.add("hidden");
  winnerCard.classList.add("hidden");

  if (!t || t.bracket_size < 2) {
    emptyCard.classList.remove("hidden");
    return;
  }

  if (!state.participant) {
    const songCnt = t.real_song_count || t.bracket_size;
    document.getElementById("join-title").textContent = t.title;
    document.getElementById("join-badge-size").textContent = t.has_play_in
      ? `${songCnt} Songs (Quali + Top ${t.bracket_size / 2})`
      : `Top ${songCnt} Songs`;
    document.getElementById(
      "join-badge-participants"
    ).textContent = `${t.completed_participants} fertige Teilnehmer`;
    document.getElementById("join-badge-status").textContent =
      t.status === "open" ? "🟢 Abstimmung offen" : "🔴 Turnier beendet";
    document.getElementById("join-scan-info").textContent = t.last_scan_info || "";
    joinCard.classList.remove("hidden");
    return;
  }

  // Prüfen, ob ein aktives Duell offen ist (oder Nutzer gezielt eins bearbeitet)
  if (!state.currentMatch) {
    state.currentMatch = findNextUnpickedMatch();
  }

  const totalMatches = countPlayableMatchesForPicks(state.picks);
  const pickedCount = Object.keys(state.picks).length;
  const personalWinner = getWinnerSongFromPicks(state.picks);

  if (!state.currentMatch && pickedCount >= totalMatches && personalWinner) {
    renderPersonalWinner();
    winnerCard.classList.remove("hidden");
    return;
  }

  if (!state.currentMatch) {
    state.currentMatch = findNextUnpickedMatch();
  }
  if (!state.currentMatch) {
    // Falls jemand alle R64-Duelle geskippt hat, gibt es keinen Sieger -> Hinweis + zurück zum Baum
    toast("Du hast alle Duelle übersprungen — wähle mindestens einen Song im Turnierbaum!", "error");
    switchView("bracket");
    return;
  }

  duelStage.classList.remove("hidden");
  const m = state.currentMatch;
  const roundMeta = t.rounds[m.r];
  const pct = Math.min(100, Math.round((pickedCount / totalMatches) * 100));

  const { pos: displayPos, total: displayTotal } = getRealMatchPositionInRound(m.r, m.m);
  document.getElementById("round-label").textContent = roundMeta.name;
  document.getElementById("match-counter").textContent = `Duell ${displayPos} / ${displayTotal}`;
  document.getElementById("progress-fill").style.width = `${pct}%`;
  document.getElementById("progress-text").textContent = `${pickedCount} / ${totalMatches} (${pct}%)`;
  document.getElementById("btn-undo").disabled = state.history.length === 0;

  // Skip-Button nur in der Runde der 64 anzeigen!
  const skipBar = document.getElementById("r64-skip-bar");
  const skipBtn = document.getElementById("btn-skip-match");
  if (skipBar && skipBtn) {
    const canSkip = t.skip_allowed_round !== null && m.r === t.skip_allowed_round;
    skipBar.classList.toggle("hidden", !canSkip);
    const alreadySkipped = state.picks[m.matchId] === SKIP_PICK;
    skipBtn.classList.toggle("is-skipped", alreadySkipped);
    skipBtn.textContent = alreadySkipped
      ? "⏭️ Übersprungen (Klicken zum Bestätigen)"
      : "⏭️ Skip - (0 Punkte)";
  }

  destroyDuelPlayers();
  const gen = duelRenderGen;
  renderSongCard("card-left", m.songA, "left", state.picks[m.matchId] === m.songA.id, gen);
  renderSongCard("card-right", m.songB, "right", state.picks[m.matchId] === m.songB.id, gen);
}

function renderSongCard(containerId, song, side, isPicked, gen) {
  const el = document.getElementById(containerId);
  el.className = `song-card ${isPicked ? "picked" : ""}`;

  const spotifyUrl = getSpotifySearchUrl(song);
  const spotifyBtnLabel = song.spotify_id ? "🎧 In Spotify öffnen" : "🎧 Auf Spotify suchen";
  const youtubeBtnHtml = song.youtube_id
    ? `<a class="btn btn-secondary btn-sm" href="https://www.youtube.com/watch?v=${encodeURIComponent(
        song.youtube_id
      )}" target="_blank" rel="noopener noreferrer">↗ YouTube</a>`
    : "";

  const mountId = `spotify-mount-${side}-${gen}`;
  const dzId = extractDeezerId(song.url);
  const hasEmbed = Boolean(song.spotify_id || song.youtube_id || dzId);

  const isRandom = state.tournament?.draw_mode === "random";
  const leftTagHtml = isRandom
    ? `<span></span>`
    : `<span class="seed-tag">Seed #${song.seed}</span>`;

  el.innerHTML = `
    <div class="song-card-top">
      ${leftTagHtml}
      <span class="plays-tag">🔥 ${song.play_count}x gespielt</span>
    </div>
    <div class="song-body">
      <div>
        <h3 class="song-title">${esc(song.title)}</h3>
        <p class="song-artist">${esc(song.artist || "Unbekannter Künstler")}</p>
      </div>

      <!-- Hörproben-Player -->
      <div class="preview-player" id="preview-box-${side}">
        <div class="preview-cover" id="preview-cover-${side}">🎵</div>
        <button type="button" class="preview-play-btn" id="preview-btn-${side}" disabled title="Song abspielen">▶</button>
        <div class="preview-track">
          <div class="preview-status">
            <span id="preview-label-${side}">Lade...</span>
            <span id="preview-time-${side}">0:00 / 0:30</span>
          </div>
          <input type="range" class="preview-seek" id="preview-seek-${side}" min="0" max="100" value="0" disabled />
        </div>
      </div>

      <!-- Optionaler voller Spotify-/YouTube-Embed (automatisch sichtbar, falls keine 30s-Hörprobe existiert) -->
      <div class="song-player-box song-player-spotify hidden" id="embed-wrap-${side}">
        <div id="${mountId}"></div>
      </div>

      <div class="song-audio-row">
        <a class="btn btn-spotify btn-sm" href="${esc(spotifyUrl)}" target="_blank" rel="noopener noreferrer">${spotifyBtnLabel}</a>
        ${
          hasEmbed
            ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-toggle-embed-${side}">🎵 Spotify-Player</button>`
            : ""
        }
        ${youtubeBtnHtml}
      </div>

      <button type="button" class="btn btn-primary choose-btn" data-song-id="${song.id}">
        ${isPicked ? "✅ Gewählt (Klicken zum Bestätigen)" : `Diesen Song wählen (${side === "left" ? "1" : "2"})`}
      </button>
    </div>
  `;

  el.querySelector(".choose-btn").addEventListener("click", () => pickWinner(song.id));

  let embedMounted = false;
  const openEmbed = () => {
    const wrap = document.getElementById(`embed-wrap-${side}`);
    if (!wrap) return;
    wrap.classList.remove("hidden");
    const toggleBtn = document.getElementById(`btn-toggle-embed-${side}`);
    if (toggleBtn) toggleBtn.textContent = "▲ Spotify-Player ausblenden";
    if (!embedMounted) {
      embedMounted = true;
      if (song.spotify_id) {
        mountSpotifyController(side, mountId, song, gen);
      } else if (song.youtube_id) {
        wrap.className = "song-media";
        wrap.innerHTML = buildEmbedIframe(song, false);
        const iframe = wrap.querySelector("iframe.youtube-iframe");
        if (iframe) {
          duelPlayers[side] = { type: "youtube", controller: null, iframe, isPlaying: false };
          iframe.addEventListener("load", () => {
            try {
              iframe.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: side }), "*");
            } catch {}
          });
        }
      } else if (dzId) {
        wrap.innerHTML = buildEmbedIframe(song, false);
      }
    }
  };

  const toggleEmbedBtn = document.getElementById(`btn-toggle-embed-${side}`);
  if (toggleEmbedBtn) {
    toggleEmbedBtn.addEventListener("click", () => {
      const wrap = document.getElementById(`embed-wrap-${side}`);
      if (!wrap) return;
      if (wrap.classList.contains("hidden")) {
        openEmbed();
      } else {
        stopEmbedSide(side);
        wrap.classList.add("hidden");
        toggleEmbedBtn.textContent = "🎵 Spotify-Player";
      }
    });
  }

  // Hörprobe mit Lautstärkeregler asynchron laden
  loadAndBindPreview(side, song, gen, openEmbed);
}

function normPreviewWords(text) {
  const cleaned = String(text || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[\(\[][^)\]]*[\)\]]/g, " ")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
  return new Set(cleaned.split(/\s+/).filter((w) => w.length >= 2));
}

function previewMatchesClient(songArtist, songTitle, candArtist, candTitle) {
  const sa = normPreviewWords(songArtist);
  const st = normPreviewWords(songTitle);
  const ca = normPreviewWords(candArtist);
  const ct = normPreviewWords(candTitle);
  if (st.size > 0) {
    let hit = 0;
    st.forEach((w) => {
      if (ct.has(w)) hit += 1;
    });
    if (hit / st.size < 0.5) return false;
  }
  if (sa.size > 0) {
    let hit = 0;
    sa.forEach((w) => {
      if (ca.has(w)) hit += 1;
    });
    if (hit / sa.size < 0.5) return false;
  }
  return true;
}

// Direkter Browser-JSONP-Abruf bei Deezer (nutzt die eigene IP statt Render-Cloud-IP -> kein Rate-Limit!)
function fetchDeezerPreviewJsonp(song) {
  return new Promise((resolve) => {
    const query = `${song.artist || ""} ${song.title || ""}`.trim();
    if (!query) {
      resolve(null);
      return;
    }
    const cbName = `__dzCb_${Date.now()}_${Math.floor(Math.random() * 1e6)}`;
    const script = document.createElement("script");
    let finished = false;

    const cleanup = () => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      try {
        delete window[cbName];
      } catch {
        window[cbName] = undefined;
      }
      script.remove();
    };

    const timer = setTimeout(() => {
      cleanup();
      resolve(null);
    }, 4500);

    window[cbName] = (payload) => {
      cleanup();
      const list = payload?.data || [];
      for (const item of list) {
        if (!item?.preview) continue;
        const ca = item.artist?.name || "";
        const ct = item.title || "";
        if (previewMatchesClient(song.artist, song.title, ca, ct)) {
          resolve({
            preview_url: item.preview,
            fallback_preview_url: "",
            cover_url: item.album?.cover_medium || song.thumbnail || "",
          });
          return;
        }
      }
      resolve(null);
    };

    script.onerror = () => {
      cleanup();
      resolve(null);
    };
    script.src = `https://api.deezer.com/search?q=${encodeURIComponent(
      query
    )}&limit=5&output=jsonp&callback=${cbName}`;
    document.head.appendChild(script);
  });
}

async function resolveSongPreviewData(song, forceRefresh = false) {
  if (!forceRefresh) {
    const cached = previewCacheClient.get(song.id);
    if (cached && cached.preview_url && Date.now() - cached._fetchedAt < 240000) {
      return cached;
    }
  }

  // 1. Zuerst direkt vom Browser über Deezer JSONP (umgeht Render AWS Rate-Limits & funktioniert für alle 83 Songs!)
  let data = await fetchDeezerPreviewJsonp(song);

  // 2. Fallback: Server-API (Deezer + iTunes DE)
  if (!data || !data.preview_url) {
    try {
      const srv = await api(`/api/songs/${song.id}/preview${forceRefresh ? "?refresh=1" : ""}`);
      if (srv && (srv.preview_url || srv.fallback_preview_url)) {
        data = srv;
      }
    } catch {}
  }

  const finalData = data || { preview_url: "", fallback_preview_url: "", cover_url: song.thumbnail || "" };
  finalData._fetchedAt = Date.now();
  if (finalData.preview_url || finalData.fallback_preview_url) {
    previewCacheClient.set(song.id, finalData);
  }
  return finalData;
}

async function loadAndBindPreview(side, song, gen, fallbackOpenEmbed) {
  const boxEl = document.getElementById(`preview-box-${side}`);
  const coverEl = document.getElementById(`preview-cover-${side}`);
  const btnEl = document.getElementById(`preview-btn-${side}`);
  const labelEl = document.getElementById(`preview-label-${side}`);
  const timeEl = document.getElementById(`preview-time-${side}`);
  const seekEl = document.getElementById(`preview-seek-${side}`);
  if (!boxEl || !btnEl) return;

  let data = await resolveSongPreviewData(song, false);

  if (gen !== duelRenderGen) return;

  const coverUrl = data.cover_url || song.thumbnail;
  if (coverUrl && coverEl) {
    const img = document.createElement("img");
    img.src = coverUrl;
    img.alt = song.title;
    img.className = "preview-cover";
    coverEl.replaceWith(img);
  }

  if (!data.preview_url && !data.fallback_preview_url) {
    boxEl.classList.add("hidden");
    fallbackOpenEmbed();
    return;
  }

  const audio = new Audio();
  audio.src = data.preview_url || data.fallback_preview_url;
  audio.volume = state.volume;
  audio.preload = "none";

  previewAudios[side] = { audio, boxEl, btnEl, seekEl, timeEl };

  btnEl.disabled = false;
  seekEl.disabled = false;
  labelEl.textContent = "";

  let triedFallback = false;
  let triedRefresh = false;

  async function tryPlayWithRecovery() {
    pauseEverythingExcept(side, "preview");
    audio.volume = state.volume;
    try {
      await audio.play();
      return;
    } catch {
      // 1. Automatisch auf Backup-URL wechseln
      if (!triedFallback && data.fallback_preview_url && audio.src !== data.fallback_preview_url) {
        triedFallback = true;
        audio.src = data.fallback_preview_url;
        audio.load();
        try {
          await audio.play();
          return;
        } catch {}
      }
      // 2. Frische URL (JSONP + Server-Refresh) holen
      if (!triedRefresh) {
        triedRefresh = true;
        try {
          const fresh = await resolveSongPreviewData(song, true);
          const nextUrl = fresh.preview_url || fresh.fallback_preview_url;
          if (nextUrl) {
            audio.src = nextUrl;
            audio.load();
            await audio.play();
            return;
          }
        } catch {}
      }
      // 3. Letzter Fallback: Spotify-Player direkt aufklappen statt Fehlermeldung!
      boxEl.classList.add("hidden");
      fallbackOpenEmbed();
    }
  }

  btnEl.addEventListener("click", () => {
    if (audio.paused) {
      tryPlayWithRecovery();
    } else {
      audio.pause();
    }
  });

  audio.addEventListener("play", () => {
    if (gen !== duelRenderGen) {
      audio.pause();
      return;
    }
    pauseEverythingExcept(side, "preview");
    boxEl.classList.add("is-playing");
    btnEl.textContent = "⏸";
  });

  audio.addEventListener("pause", () => {
    boxEl.classList.remove("is-playing");
    btnEl.textContent = "▶";
  });

  audio.addEventListener("ended", () => {
    boxEl.classList.remove("is-playing");
    btnEl.textContent = "▶";
    seekEl.value = "0";
  });

  audio.addEventListener("timeupdate", () => {
    const dur = audio.duration || 30;
    const pct = Math.min(100, (audio.currentTime / dur) * 100);
    seekEl.value = String(pct);
    timeEl.textContent = `${formatSec(audio.currentTime)} / ${formatSec(dur)}`;
  });

  seekEl.addEventListener("input", () => {
    const dur = audio.duration || 30;
    audio.currentTime = (Number(seekEl.value) / 100) * dur;
  });
}

async function pickWinner(songId) {
  if (!state.currentMatch || !state.participant) return;
  if (state.tournament.status !== "open") {
    toast("Das Turnier ist bereits beendet.", "error");
    return;
  }

  const matchId = state.currentMatch.matchId;
  state.history.push(matchId);
  state.picks[matchId] = songId;
  state.picks = cleanPicksLocally(state.picks);

  // Nächstes offenes Match suchen
  state.currentMatch = findNextUnpickedMatch();
  renderArena();

  // Im Hintergrund auf Server speichern
  const ind = document.getElementById("save-indicator");
  if (ind) ind.textContent = "⏳ Speichere...";
  try {
    const res = await api(`/api/participants/${state.participant.id}/picks`, {
      method: "PUT",
      body: JSON.stringify({
        edit_token: state.participant.edit_token,
        picks: state.picks,
      }),
    });
    state.participant = res.participant;
    state.picks = res.participant.picks || {};
    if (ind) ind.textContent = "✅ Gespeichert";
    if (res.is_completed) {
      toast("🏆 Turnierbaum komplett! Dein Sieger wurde gespeichert!", "success");
      await loadTournament();
      renderArena();
    }
  } catch (err) {
    toast(`Fehler beim Speichern: ${err.message}`, "error");
    if (ind) ind.textContent = "⚠️ Speicherfehler";
  }
}

function undoLastPick() {
  if (!state.history.length) return;
  const lastMatchId = state.history.pop();
  const [rStr, mStr] = lastMatchId.replace("r", "").split("-m");
  const r = Number(rStr);
  const m = Number(mStr);
  delete state.picks[lastMatchId];
  state.picks = cleanPicksLocally(state.picks);
  const [songA, songB] = getMatchCompetitors(state.picks, r, m);
  if (songA && songB) {
    state.currentMatch = { r, m, matchId: lastMatchId, songA, songB };
  }
  renderArena();
}

function renderPersonalWinner() {
  const winner = getWinnerSongFromPicks(state.picks);
  if (!winner) return;
  document.getElementById("pw-title").textContent = winner.title;
  document.getElementById("pw-artist").textContent = winner.artist || "Unbekannter Künstler";
  document.getElementById("pw-meta").innerHTML = `
    <span class="badge badge-blurple">Seed #${winner.seed}</span>
    <span class="badge badge-pink">🔥 ${winner.play_count}x im Discord gespielt</span>
  `;
  const playerWrap = document.getElementById("pw-player");
  playerWrap.innerHTML = buildEmbedIframe(winner, false);
  refreshWinnerTopBanner();
}

// --- Bracket View ---
function renderBracket() {
  const t = state.tournament;
  const container = document.getElementById("bracket-tree");
  const heading = document.getElementById("bracket-heading");
  const sub = document.getElementById("bracket-subheading");
  const backMineBtn = document.getElementById("btn-bracket-back-mine");
  const continueBtn = document.getElementById("btn-bracket-continue");

  if (!t || t.bracket_size < 2) {
    container.innerHTML = `<p class="muted">Noch keine Songs geladen.</p>`;
    return;
  }

  let picksSource = state.picks;
  let slotsSource = getMySlots();
  let consensusLookup = null;
  let editable = Boolean(state.participant && t.status === "open");

  if (state.bracketMode === "consensus" && state.results?.consensus_bracket) {
    heading.textContent = "🌳 Community-Konsens-Turnierbaum";
    sub.textContent = `Basierend auf allen ${state.results.completed_participants} abgeschlossenen Turnierbäumen.`;
    picksSource = state.results.consensus_picks || {};
    slotsSource = t.slots;
    consensusLookup = {};
    for (const rnd of state.results.consensus_bracket) {
      for (const match of rnd.matches) {
        consensusLookup[match.match_id] = match;
      }
    }
    editable = false;
    backMineBtn.classList.remove("hidden");
    continueBtn.classList.add("hidden");
  } else if (state.bracketMode === "participant" && state.inspectParticipant) {
    heading.textContent = `🌳 Turnierbaum von ${state.inspectParticipant.username}`;
    sub.textContent = "Schreibgeschützte Ansicht dieses persönlichen Turnierbaums.";
    picksSource = state.inspectParticipant.picks || {};
    slotsSource = state.inspectParticipant.slots || t.slots;
    editable = false;
    backMineBtn.classList.remove("hidden");
    continueBtn.classList.add("hidden");
  } else {
    heading.textContent = state.participant
      ? `🌳 Dein Turnierbaum (${state.participant.username})`
      : "🌳 Turnierbaum (Vorschau)";
    sub.textContent = editable
      ? "Klicke auf ein beliebiges Duell, um direkt dort abzustimmen oder deine Wahl zu ändern."
      : "Starte zuerst in der Duell-Arena, um deinen eigenen Turnierbaum auszufüllen.";
    backMineBtn.classList.add("hidden");
    continueBtn.classList.remove("hidden");
  }

  const qualiBtn = document.getElementById("btn-bfilter-quali");
  if (qualiBtn) {
    if (t.has_play_in && t.rounds.length > 1) {
      qualiBtn.classList.remove("hidden");
      qualiBtn.textContent = `Qualifikation (${t.rounds[0].real_match_count})`;
    } else {
      qualiBtn.classList.add("hidden");
      if (state.bracketFilter === "quali") state.bracketFilter = "all";
    }
  }

  const filter = state.bracketFilter || "all";

  // Spezialansicht: Qualifikations-Duelle (nur echte Duelle, keine Freilose!)
  if (filter === "quali" && t.has_play_in) {
    const qRound = t.rounds[0];
    const cards = [];
    for (let m = 0; m < qRound.match_count; m++) {
      const [a, b] = getMatchCompetitors(picksSource, 0, m, slotsSource);
      if (!a || !b) continue;
      const key = `r0-m${m}`;
      const winnerId = picksSource[key];
      const cMatch = consensusLookup ? consensusLookup[key] : null;
      const isActive = editable && state.currentMatch && state.currentMatch.matchId === key;
      const renderSlot = (song, votes) => {
        const cls = winnerId != null ? (winnerId === song.id ? "winner" : "loser") : "";
        const meta = votes != null ? `${votes}` : `#${song.seed}`;
        return `
          <div class="b-slot ${cls}" title="${esc(songDisplayLabel(song))}">
            <span class="b-slot-name">${esc(song.title)}</span>
            <span class="b-slot-meta">${esc(meta)}</span>
          </div>
        `;
      };
      cards.push(`
        <div class="b-match ${isActive ? "active-target" : ""}" data-r="0" data-m="${m}">
          ${renderSlot(a, cMatch ? cMatch.votes_a : null)}
          ${renderSlot(b, cMatch ? cMatch.votes_b : null)}
        </div>
      `);
    }
    const byeCount = t.bracket_size - (t.real_song_count || t.bracket_size);
    container.style.display = "block";
    container.innerHTML = `
      <p class="quali-note">Top ${byeCount} haben ein Freilos für die Runde der ${t.bracket_size / 2}. Diese ${cards.length} Quali-Duelle entscheiden über die übrigen Plätze:</p>
      <div class="quali-grid">${cards.join("")}</div>
    `;
  } else {
    container.style.display = "";
    // Bei Play-In-Turnieren starten die 6 Hauptrunden ab Runde 1 (Runde der 64 -> Finale),
    // damit auf dem PC immer exakt 6 Spalten ohne Rechts-Scrollen passen!
    let roundsToRender = t.has_play_in ? t.rounds.slice(1) : t.rounds.slice();
    if (filter === "finals" && roundsToRender.length > 4) {
      roundsToRender = roundsToRender.slice(roundsToRender.length - 4);
    }

    container.style.setProperty("--round-cols", String(roundsToRender.length));

    let html = "";
    for (const round of roundsToRender) {
      let startM = 0;
      let endM = round.match_count;
      if ((filter === "top" || filter === "bottom") && round.match_count >= 2) {
        const half = Math.floor(round.match_count / 2);
        if (filter === "top") {
          endM = half;
        } else {
          startM = half;
        }
      }

      html += `<div class="bracket-round">`;
      html += `<div class="bracket-round-title">${esc(round.name)}</div>`;
      html += `<div class="bracket-matches">`;
      for (let m = startM; m < endM; m++) {
        const key = `r${round.round_idx}-m${m}`;
        const [a, b] = getMatchCompetitors(picksSource, round.round_idx, m, slotsSource);
        const pickedVal = key in picksSource ? Number(picksSource[key]) : null;
        const isSkippedMatch = pickedVal === SKIP_PICK;
        const autoWinnerId =
          !isSkippedMatch && (a === "SKIP" || b === "SKIP")
            ? isRealSong(a)
              ? a.id
              : isRealSong(b)
              ? b.id
              : null
            : pickedVal;
        const cMatch = consensusLookup ? consensusLookup[key] : null;
        const isActive =
          editable && state.currentMatch && state.currentMatch.matchId === key;

        const renderSlot = (song, votes) => {
          if (song === "SKIP") {
            return `<div class="b-slot empty"><span class="b-slot-name">Freilos (Skip)</span><span class="b-slot-meta">⏭️</span></div>`;
          }
          if (!song) {
            return `<div class="b-slot empty"><span class="b-slot-name">Offen...</span></div>`;
          }
          const cls = isSkippedMatch
            ? "skipped"
            : autoWinnerId != null && autoWinnerId > 0
            ? autoWinnerId === song.id
              ? "winner"
              : "loser"
            : "";
          const meta = isSkippedMatch
            ? "⏭️"
            : votes != null
            ? `${votes}`
            : `🔥${song.play_count}`;
          return `
            <div class="b-slot ${cls}" title="${esc(songDisplayLabel(song))}">
              <span class="b-slot-name">${esc(song.title)}</span>
              <span class="b-slot-meta">${esc(meta)}</span>
            </div>
          `;
        };

        html += `
          <div class="b-match ${isActive ? "active-target" : ""}" data-r="${round.round_idx}" data-m="${m}">
            ${renderSlot(a, cMatch ? cMatch.votes_a : null)}
            ${renderSlot(b, cMatch ? cMatch.votes_b : null)}
          </div>
        `;
      }
      html += `</div></div>`;
    }
    container.innerHTML = html;
  }

  if (editable) {
    container.querySelectorAll(".b-match").forEach((el) => {
      el.addEventListener("click", () => {
        const r = Number(el.dataset.r);
        const m = Number(el.dataset.m);
        const [a, b] = getMatchCompetitors(state.picks, r, m);
        if (!isRealSong(a) || !isRealSong(b)) {
          toast("Dieses Duell ist ein Freilos oder hat noch offene Vorgänger.", "info");
          return;
        }
        state.currentMatch = { r, m, matchId: `r${r}-m${m}`, songA: a, songB: b };
        switchView("arena");
      });
    });
  }
}

// --- Spoilerfreie Sieger-Leiste ganz oben ---
const WINNER_BANNER_DISMISS_KEY = "ko_winner_banner_dismissed_v1";

function renderWinnerTopBanner(res, isPreview = false) {
  const banner = document.getElementById("winner-top-banner");
  if (!banner) return;

  if (!res || res.locked || !res.overall_winner || !res.completed_participants) {
    banner.classList.add("hidden");
    return;
  }

  const dismissToken = `recap:${res.completed_participants}`;
  if (!isPreview && sessionStorage.getItem(WINNER_BANNER_DISMISS_KEY) === dismissToken) {
    banner.classList.add("hidden");
    return;
  }

  const pillEl = document.getElementById("winner-top-pill");
  const songEl = document.getElementById("winner-top-song");
  const metaEl = document.getElementById("winner-top-meta");
  const recapEl = document.getElementById("winner-top-recap");
  const resultsBtn = document.getElementById("winner-top-results");
  const closeBtn = document.getElementById("winner-top-close");

  const recapUrl = isPreview ? "/recap?demo=1" : "/recap";
  if (pillEl) {
    pillEl.textContent = "👑 Boon Song des Jahres 2026";
  }
  if (songEl) {
    songEl.textContent = "Die Auswertung ist da — schau dir jetzt den Top-10-Countdown an!";
    songEl.href = recapUrl;
  }
  if (metaEl) {
    metaEl.textContent = `(${res.completed_participants} ${res.completed_participants === 1 ? "Teilnehmer" : "Teilnehmer"} ausgewertet)`;
  }
  if (recapEl) {
    recapEl.href = recapUrl;
  }
  if (resultsBtn) {
    resultsBtn.onclick = () => switchView("results");
  }
  if (closeBtn) {
    closeBtn.onclick = () => {
      sessionStorage.setItem(WINNER_BANNER_DISMISS_KEY, dismissToken);
      banner.classList.add("hidden");
    };
  }

  banner.classList.remove("hidden");
}

async function refreshWinnerTopBanner() {
  const banner = document.getElementById("winner-top-banner");
  if (!banner) return;

  const params = new URLSearchParams(window.location.search);
  if (params.get("preview_winner") === "1") {
    const firstSong = (state.tournament?.songs_by_seed || [])[0];
    if (firstSong) {
      renderWinnerTopBanner(
        {
          locked: false,
          completed_participants: 10,
          overall_winner: { song: firstSong, points: 138, champion_votes: 4 },
        },
        true
      );
      return;
    }
  }

  try {
    const query = state.participant ? `?participant_id=${encodeURIComponent(state.participant.id)}` : "";
    const headers = state.adminPassword ? { "X-Admin-Password": state.adminPassword } : {};
    const res = await api(`/api/results${query}`, { headers });
    renderWinnerTopBanner(res, false);
  } catch {
    banner.classList.add("hidden");
  }
}

// --- Results View ---
async function loadAndRenderResults() {
  const lockedBox = document.getElementById("results-locked");
  const emptyBox = document.getElementById("results-empty");
  const contentBox = document.getElementById("results-content");

  lockedBox.classList.add("hidden");
  emptyBox.classList.add("hidden");
  contentBox.classList.add("hidden");

  try {
    const query = state.participant ? `?participant_id=${encodeURIComponent(state.participant.id)}` : "";
    const headers = state.adminPassword ? { "X-Admin-Password": state.adminPassword } : {};
    const res = await api(`/api/results${query}`, { headers });
    state.results = res;
    renderWinnerTopBanner(res, false);

    if (res.locked) {
      document.getElementById("results-lock-reason").textContent = res.lock_reason;
      document.getElementById(
        "results-lock-stats"
      ).textContent = `Aktuell haben ${res.completed_participants} von ${res.total_participants} Teilnehmern abgeschlossen.`;
      lockedBox.classList.remove("hidden");
      return;
    }

    if (!res.overall_winner || res.completed_participants === 0) {
      emptyBox.classList.remove("hidden");
      return;
    }

    contentBox.classList.remove("hidden");
    renderResultsContent(res);
  } catch (err) {
    toast(`Fehler beim Laden der Ergebnisse: ${err.message}`, "error");
  }
}

function renderResultsContent(res) {
  const w = res.overall_winner;
  const ws = w.song;

  document.getElementById("ow-title").textContent = ws.title;
  document.getElementById("ow-artist").textContent = ws.artist || "Unbekannter Künstler";
  document.getElementById("ow-stats").innerHTML = `
    <span class="badge badge-gold">🏆 ${w.points} Punkte (${w.score_pct}%)</span>
    <span class="badge badge-pink">👑 ${w.champion_votes}x auf Platz 1 gewählt</span>
    <span class="badge badge-blurple">🎯 ${w.win_rate}% Duell-Siegquote (${w.match_wins}W / ${w.match_losses}L)</span>
    <span class="badge">👥 ${res.completed_participants} Teilnehmer ausgewertet</span>
  `;
  document.getElementById("ow-player").innerHTML = buildEmbedIframe(ws, false);

  // Top 3 Podium
  const medals = ["🥇", "🥈", "🥉"];
  const podiumEl = document.getElementById("podium-grid");
  podiumEl.innerHTML = res.leaderboard
    .slice(0, 3)
    .map(
      (entry, i) => `
      <div class="podium-card">
        <div class="podium-rank">${medals[i]}</div>
        <div class="podium-title">${esc(entry.song.title)}</div>
        <div class="podium-artist">${esc(entry.song.artist || "—")}</div>
        <div class="status-row" style="margin-bottom:0">
          <span class="badge badge-gold">${entry.points} Pkt.</span>
          <span class="badge">👑 ${entry.champion_votes}x</span>
          <span class="badge">${entry.win_rate}%</span>
        </div>
      </div>
    `
    )
    .join("");

  renderLeaderboardTable(res.leaderboard, "");
  renderResultsAnalytics(res);
  const legendEl = document.getElementById("scoring-legend");
  if (legendEl && res.scoring?.formula_text) {
    legendEl.textContent = res.scoring.formula_text;
  }

  // Teilnehmer & ihre Sieger
  document.getElementById("voters-count").textContent = String(res.participant_winners.length);
  const votersGrid = document.getElementById("voters-grid");
  votersGrid.innerHTML = res.participant_winners
    .map((pv) => {
      const s = pv.winner_song;
      return `
        <div class="voter-card">
          <strong>👤 ${esc(pv.username)}</strong>
          <div class="tiny muted">Persönlicher Sieger:</div>
          <div>🏆 <strong>${esc(s ? songDisplayLabel(s) : "—")}</strong></div>
          <button class="btn btn-secondary btn-sm btn-inspect-voter" data-pid="${esc(
            pv.participant_id
          )}">🌳 Turnierbaum ansehen</button>
        </div>
      `;
    })
    .join("");

  votersGrid.querySelectorAll(".btn-inspect-voter").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const pData = await api(`/api/participants/${btn.dataset.pid}`);
        state.inspectParticipant = pData;
        state.bracketMode = "participant";
        switchView("bracket");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });
}

function renderLeaderboardTable(leaderboard, filter) {
  const q = (filter || "").trim().toLowerCase();
  const rows = leaderboard.filter((e) => {
    if (!q) return true;
    return `${e.song.artist} ${e.song.title}`.toLowerCase().includes(q);
  });

  const tbody = document.getElementById("leaderboard-tbody");
  const medals = { 1: "🥇", 2: "🥈", 3: "🥉" };
  tbody.innerHTML = rows
    .map((e) => {
      const s = e.song;
      const extUrl = getExternalListenUrl(s);
      const delta = s.seed - e.rank;
      const deltaHtml =
        delta > 0
          ? `<span class="delta-up">▲ +${delta}</span>`
          : delta < 0
          ? `<span class="delta-down">▼ ${delta}</span>`
          : `<span class="delta-flat">—</span>`;
      return `
        <tr>
          <td><strong>${medals[e.rank] || `#${e.rank}`}</strong></td>
          <td>
            <strong>${esc(s.title)}</strong>
            <div class="tiny muted">${esc(s.artist || "—")} · Seed #${s.seed}</div>
          </td>
          <td><strong>${e.points}</strong> <span class="tiny muted">(${e.score_pct}%)</span></td>
          <td>${e.champion_votes > 0 ? `👑 ${e.champion_votes}` : "—"}</td>
          <td>${e.win_rate}%</td>
          <td>${e.match_wins} / ${e.match_losses}</td>
          <td>${deltaHtml}</td>
          <td>🔥 ${s.play_count}x</td>
          <td><a class="btn btn-secondary btn-sm" href="${esc(extUrl)}" target="_blank" rel="noopener">▶</a></td>
        </tr>
      `;
    })
    .join("");
}

function renderResultsAnalytics(res) {
  const kpiEl = document.getElementById("results-kpi-strip");
  const wrap = document.getElementById("analytics-container");
  const an = res.analytics || {};
  const sum = an.summary;

  if (!sum) {
    if (kpiEl) kpiEl.innerHTML = "";
    if (wrap) wrap.innerHTML = `<p class="muted">Noch nicht genügend Daten für Analysen.</p>`;
    return;
  }

  if (kpiEl) {
    kpiEl.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-value">${sum.total_decisions}</div>
        <div class="kpi-label">Entschiedene Duelle gesamt</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-value">${sum.upset_rate}%</div>
        <div class="kpi-label">Überraschungs-Siege (Underdogs)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-value">${sum.avg_consensus_agreement}%</div>
        <div class="kpi-label">Durchschnittl. Server-Einigkeit</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-value">${sum.unique_champions}</div>
        <div class="kpi-label">Verschiedene Platz-1-Songs</div>
      </div>
    `;
  }

  if (!wrap) return;

  // 1. Awards & Highlights
  const awards = [];
  if (an.biggest_underdog) {
    const u = an.biggest_underdog;
    awards.push(`
      <div class="award-card accent-green">
        <div class="award-kicker">🚀 Größter Überraschungs-Hit (Underdog)</div>
        <div class="award-main">${esc(songDisplayLabel(u.song))}</div>
        <div class="award-sub">Von <strong>Seed #${u.song.seed}</strong> hoch auf <strong>Platz #${u.rank}</strong> (<span class="delta-up">+${u.seed_delta} Plätze</span> · ${u.points} Pkt.)</div>
      </div>
    `);
  }
  if (an.biggest_disappointment) {
    const d = an.biggest_disappointment;
    awards.push(`
      <div class="award-card accent-red">
        <div class="award-kicker">📉 Overhyped im Discord</div>
        <div class="award-main">${esc(songDisplayLabel(d.song))}</div>
        <div class="award-sub">Von <strong>Seed #${d.song.seed}</strong> runter auf <strong>Platz #${d.rank}</strong> (<span class="delta-down">${d.seed_delta} Plätze</span> · ${d.song.play_count}x im Discord)</div>
      </div>
    `);
  }
  if (an.most_polarizing) {
    const pol = an.most_polarizing;
    awards.push(`
      <div class="award-card accent-pink">
        <div class="award-kicker">🎭 Polarisierenster Song (Hassliebe)</div>
        <div class="award-main">${esc(songDisplayLabel(pol.song))}</div>
        <div class="award-sub">Alles von <strong>Runde ${pol.min_round}</strong> bis <strong>Runde ${pol.max_round}</strong> dabei (Streuung σ = ${pol.std_dev})</div>
      </div>
    `);
  }
  if (an.mainstream_voter) {
    const mv = an.mainstream_voter;
    awards.push(`
      <div class="award-card accent-gold">
        <div class="award-kicker">🤝 Mainstream-König</div>
        <div class="award-main">${esc(mv.username)}</div>
        <div class="award-sub"><strong>${mv.agreement_pct}%</strong> Geschmacks-Übereinstimmung mit dem Server-Ergebnis</div>
      </div>
    `);
  }
  if (an.hipster_voter) {
    const hv = an.hipster_voter;
    awards.push(`
      <div class="award-card accent-blurple">
        <div class="award-kicker">🦄 Hipster-Award (Einzigartigster Geschmack)</div>
        <div class="award-main">${esc(hv.username)}</div>
        <div class="award-sub">Nur <strong>${hv.agreement_pct}%</strong> Übereinstimmung mit dem Rest — komplett eigener Musikgeschmack!</div>
      </div>
    `);
  }
  if (an.soulmates) {
    const sm = an.soulmates;
    awards.push(`
      <div class="award-card accent-green">
        <div class="award-kicker">💞 Musik-Seelenverwandte</div>
        <div class="award-main">${esc(sm.user_a)} & ${esc(sm.user_b)}</div>
        <div class="award-sub"><strong>${sm.similarity_pct}%</strong> Geschmacks-Ähnlichkeit über alle Songs!</div>
      </div>
    `);
  }
  if (an.rivals) {
    const rv = an.rivals;
    awards.push(`
      <div class="award-card accent-red">
        <div class="award-kicker">⚔️ Größte Musik-Rivalen</div>
        <div class="award-main">${esc(rv.user_a)} vs. ${esc(rv.user_b)}</div>
        <div class="award-sub">Nur <strong>${rv.similarity_pct}%</strong> Geschmacks-Ähnlichkeit — komplett gegensätzliche Favoriten!</div>
      </div>
    `);
  }

  // 2. Verteilung der Platz-1-Stimmen
  const champBars = (an.champion_distribution || [])
    .map(
      (c) => `
      <div class="bar-item">
        <div class="bar-item-head">
          <span><strong>${esc(songDisplayLabel(c.song))}</strong></span>
          <span>👑 ${c.champion_votes}x (${c.share_pct}%)</span>
        </div>
        <div class="bar-track"><div class="bar-fill gold" style="width:${c.share_pct}%"></div></div>
      </div>
    `
    )
    .join("");

  // 3. Top-Künstler-Ranking
  const maxArtistPts = an.top_artists?.[0]?.total_points || 1;
  const artistBars = (an.top_artists || [])
    .slice(0, 8)
    .map((a) => {
      const pct = Math.max(6, Math.round((a.total_points / maxArtistPts) * 100));
      return `
        <div class="bar-item">
          <div class="bar-item-head">
            <span><strong>${esc(a.artist)}</strong> <span class="tiny muted">(${a.song_count} ${a.song_count === 1 ? "Song" : "Songs"} · ${a.win_rate}% Siege)</span></span>
            <span><strong>${a.total_points} Pkt.</strong></span>
          </div>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
        </div>
      `;
    })
    .join("");

  // 4. Knappste Duelle
  const renderDuelList = (duels, emptyText) => {
    if (!duels?.length) return `<p class="tiny muted">${emptyText}</p>`;
    return duels
      .map((d) => {
        const pctA = d.total_votes > 0 ? Math.round((d.votes_a / d.total_votes) * 100) : 50;
        const pctB = 100 - pctA;
        return `
          <div class="duel-stat-row">
            <div class="tiny muted" style="margin-bottom:4px">${esc(d.round_name)} · ${d.total_votes} direkte Stimmen</div>
            <div class="duel-stat-names">
              <span><strong>${esc(d.song_a.title)}</strong> (${d.votes_a})</span>
              <span>(${d.votes_b}) <strong>${esc(d.song_b.title)}</strong></span>
            </div>
            <div class="split-bar">
              <div class="split-a" style="width:${pctA}%"></div>
              <div class="split-b" style="width:${pctB}%"></div>
            </div>
          </div>
        `;
      })
      .join("");
  };

  // 5. Übereinstimmung aller Mitglieder mit Server-Konsens
  const agreementBars = (an.voter_agreement || [])
    .map(
      (v) => `
      <div class="bar-item">
        <div class="bar-item-head">
          <span><strong>${esc(v.username)}</strong></span>
          <span>${v.agreement_pct}%</span>
        </div>
        <div class="bar-track"><div class="bar-fill green" style="width:${v.agreement_pct}%"></div></div>
      </div>
    `
    )
    .join("");

  wrap.innerHTML = `
    <div>
      <h3 class="analytics-section-title">🏅 Community-Awards & Highlights</h3>
      <div class="awards-grid">${awards.join("")}</div>
    </div>

    <div class="analytics-two-col">
      <div class="analytics-panel">
        <h3 class="analytics-section-title">👑 Verteilung der Platz-1-Stimmen</h3>
        <div class="bar-list">${champBars || '<p class="tiny muted">Noch keine Daten.</p>'}</div>
      </div>
      <div class="analytics-panel">
        <h3 class="analytics-section-title">🎤 Erfolgreichste Künstler (Gesamtpunkte)</h3>
        <div class="bar-list">${artistBars || '<p class="tiny muted">Noch keine Daten.</p>'}</div>
      </div>
    </div>

    <div class="analytics-two-col">
      <div class="analytics-panel">
        <h3 class="analytics-section-title">⚡ Knappste & spannendste Duelle</h3>
        <div class="duel-stat-list">${renderDuelList(an.closest_duels, "Ab 2 Teilnehmern sichtbar.")}</div>
      </div>
      <div class="analytics-panel">
        <h3 class="analytics-section-title">🤝 Server-Übereinstimmung pro Mitglied</h3>
        <div class="bar-list">${agreementBars || '<p class="tiny muted">Noch keine Daten.</p>'}</div>
      </div>
    </div>
  `;
}

// --- Admin View ---
async function initAdminView() {
  const loginCard = document.getElementById("admin-login-card");
  const panel = document.getElementById("admin-panel");

  if (state.tournament && !state.tournament.admin_password_required) {
    loginCard.classList.add("hidden");
    panel.classList.remove("hidden");
    await loadAdminOverview();
    return;
  }

  if (state.adminPassword) {
    try {
      await api("/api/admin/auth", {
        method: "POST",
        headers: { "X-Admin-Password": state.adminPassword },
      });
      loginCard.classList.add("hidden");
      panel.classList.remove("hidden");
      await loadAdminOverview();
      return;
    } catch {
      state.adminPassword = "";
      sessionStorage.removeItem(STORAGE_ADMIN_KEY);
    }
  }

  loginCard.classList.remove("hidden");
  panel.classList.add("hidden");
}

async function loadAdminOverview() {
  const headers = { "X-Admin-Password": state.adminPassword };
  const data = await api("/api/admin/overview", { headers });

  document.getElementById("cfg-title").value = data.settings.tournament_title || "";
  document.getElementById("cfg-status").value = data.settings.status || "open";
  document.getElementById("cfg-reveal").value = data.settings.reveal_results || "1";
  document.getElementById("cfg-scoring").value = data.settings.scoring_mode || "gentle";
  const drawSel = document.getElementById("cfg-draw-mode");
  if (drawSel) drawSel.value = data.settings.draw_mode || "random";

  // Live-Schnellsteuerung (Voting & Auswertung unabhängig schaltbar)
  const isClosed = (data.settings.status || "open") === "closed";
  const revealVal = String(data.settings.reveal_results ?? "1");
  const isResultsPublic = revealVal === "2" || (revealVal === "1" && isClosed);
  const badgesEl = document.getElementById("admin-live-badges");
  if (badgesEl) {
    const votingBadge = isClosed
      ? `<span class="badge badge-pink">🔴 Voting geschlossen</span>`
      : `<span class="badge" style="color:#86efac;border-color:rgba(59,165,93,.5)">🟢 Voting offen</span>`;
    const revealBadge =
      revealVal === "0"
        ? `<span class="badge badge-gold">🔒 Auswertung gesperrt (nur Admin)</span>`
        : isResultsPublic
        ? `<span class="badge" style="color:#86efac;border-color:rgba(59,165,93,.5)">🌍 Auswertung & Recap für alle sichtbar</span>`
        : `<span class="badge badge-blurple">✅ Auswertung nach eigenem Abschluss sichtbar</span>`;
    badgesEl.innerHTML = `${votingBadge} ${revealBadge}`;
  }

  const btnVoting = document.getElementById("btn-toggle-voting");
  if (btnVoting) {
    btnVoting.dataset.nextStatus = isClosed ? "open" : "closed";
    btnVoting.textContent = isClosed ? "🟢 Voting wieder öffnen" : "🔴 Voting schließen";
    btnVoting.className = isClosed ? "btn btn-secondary" : "btn btn-danger";
  }

  const btnReveal = document.getElementById("btn-toggle-reveal");
  if (btnReveal) {
    const showUnlock = revealVal !== "2";
    btnReveal.dataset.nextReveal = showUnlock ? "2" : "0";
    btnReveal.textContent = showUnlock
      ? "🌍 Auswertung & Recap für alle anzeigen"
      : "🔒 Auswertung sperren (nur Admin)";
    btnReveal.className = showUnlock ? "btn btn-primary" : "btn btn-secondary";
  }

  const botConfigured = state.tournament?.discord_bot_configured;
  const dbLabel = data.db_backend ? ` · Datenbank: <strong>${esc(data.db_backend)}</strong>` : "";
  document.getElementById("discord-status-box").innerHTML = botConfigured
    ? `✅ <strong>Discord-Bot konfiguriert</strong>${dbLabel}<br><span class="tiny muted">${esc(
        data.settings.last_scan_info || "Noch kein Scan durchgeführt."
      )}</span>`
    : `🌐 <strong>Web-App Modus</strong>${dbLabel}<br><span class="tiny muted">${esc(
        data.settings.last_scan_info || "Lade deine gescannten Songs per JSON-Upload hoch oder teste mit Demo-Songs."
      )}</span>`;

  // Teilnehmer-Tabelle
  document.getElementById("admin-part-count").textContent = String(data.participants.length);
  const pBody = document.getElementById("admin-participants-tbody");
  const totalMatches = state.tournament?.total_matches || 63;
  pBody.innerHTML =
    data.participants
      .map((p) => {
        const count = Object.keys(p.picks || {}).length;
        return `
          <tr>
            <td><strong>${esc(p.username)}</strong></td>
            <td>${p.is_completed ? "✅ Abgeschlossen" : "⏳ Aktiv"}</td>
            <td>${count} / ${totalMatches}</td>
            <td><button class="btn btn-danger btn-sm btn-del-part" data-id="${esc(p.id)}">Löschen</button></td>
          </tr>
        `;
      })
      .join("") || `<tr><td colspan="4" class="muted">Noch keine Teilnehmer.</td></tr>`;

  pBody.querySelectorAll(".btn-del-part").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm("Diesen Teilnehmer wirklich löschen?")) return;
      try {
        await api(`/api/admin/participants/${btn.dataset.id}`, {
          method: "DELETE",
          headers,
        });
        toast("Teilnehmer gelöscht.", "success");
        await loadTournament();
        await loadAdminOverview();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  // Song-Tabelle
  document.getElementById("admin-songs-count").textContent = String(data.songs.length);
  const sBody = document.getElementById("admin-songs-tbody");
  sBody.innerHTML =
    data.songs
      .map(
        (s) => `
        <tr data-song-id="${s.id}">
          <td><strong>#${s.seed}</strong></td>
          <td><input class="input input-sm edit-artist" value="${esc(s.artist)}" /></td>
          <td><input class="input input-sm edit-title" value="${esc(s.title)}" /></td>
          <td><input class="input input-sm edit-plays" type="number" min="1" style="width:78px" value="${s.play_count}" /></td>
          <td><input class="input input-sm edit-url" value="${esc(s.url)}" placeholder="https://youtu.be/..." /></td>
          <td><button class="btn btn-secondary btn-sm btn-save-song">💾</button></td>
        </tr>
      `
      )
      .join("") || `<tr><td colspan="6" class="muted">Noch keine Songs geladen.</td></tr>`;

  sBody.querySelectorAll(".btn-save-song").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tr = btn.closest("tr");
      const songId = tr.dataset.songId;
      try {
        await api(`/api/admin/songs/${songId}`, {
          method: "PUT",
          headers,
          body: JSON.stringify({
            artist: tr.querySelector(".edit-artist").value,
            title: tr.querySelector(".edit-title").value,
            play_count: Number(tr.querySelector(".edit-plays").value) || 1,
            url: tr.querySelector(".edit-url").value,
          }),
        });
        toast("Song aktualisiert!", "success");
        await loadTournament();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });
}

// --- Event Listeners ---
function bindEvents() {
  document.getElementById("brand-home").addEventListener("click", () => switchView("arena"));
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.view === "bracket") {
        state.bracketMode = "mine";
      }
      switchView(btn.dataset.view);
    });
  });

  document.getElementById("btn-switch-user").addEventListener("click", clearActiveParticipant);
  document.getElementById("btn-go-admin-empty").addEventListener("click", () => switchView("admin"));
  document.getElementById("btn-undo").addEventListener("click", undoLastPick);
  document.getElementById("btn-skip-match")?.addEventListener("click", () => {
    toast("⏭️ Übersprungen — beide 0 Punkte, nächster Gegner erhält ein Freilos!", "info");
    pickWinner(SKIP_PICK);
  });

  // Globaler Lautstärkeregler (0–100 %, gemerkt in localStorage)
  const volSlider = document.getElementById("volume-slider");
  const muteBtn = document.getElementById("btn-mute-toggle");
  if (volSlider) {
    volSlider.addEventListener("input", () => {
      applyVolumeToAll(Number(volSlider.value) / 100);
    });
  }
  if (muteBtn) {
    muteBtn.addEventListener("click", () => {
      applyVolumeToAll(state.volume > 0 ? 0 : state.lastNonZeroVolume || 0.4);
    });
  }
  applyVolumeToAll(state.volume);
  document.getElementById("btn-open-bracket").addEventListener("click", () => {
    state.bracketMode = "mine";
    switchView("bracket");
  });

  document.getElementById("btn-goto-results").addEventListener("click", () => switchView("results"));
  document.getElementById("btn-review-my-bracket").addEventListener("click", () => {
    state.bracketMode = "mine";
    switchView("bracket");
  });
  document.getElementById("btn-bracket-back-mine").addEventListener("click", () => {
    state.bracketMode = "mine";
    renderBracket();
  });
  document.getElementById("btn-bracket-continue").addEventListener("click", () => switchView("arena"));
  document.getElementById("btn-back-to-arena").addEventListener("click", () => switchView("arena"));

  document.getElementById("btn-view-consensus-bracket").addEventListener("click", () => {
    state.bracketMode = "consensus";
    switchView("bracket");
  });

  document.getElementById("btn-copy-discord").addEventListener("click", async () => {
    if (!state.results?.discord_markdown) return;
    try {
      await navigator.clipboard.writeText(state.results.discord_markdown);
      toast("Ergebnis-Markdown für Discord kopiert! 📋", "success");
    } catch {
      toast("Konnte nicht kopieren — bitte Browser-Berechtigung prüfen.", "error");
    }
  });

  async function copySpotifyPlaylist(reverseOrder) {
    const lb = state.results?.leaderboard;
    if (!lb?.length) return;
    const ordered = reverseOrder ? lb.slice().reverse() : lb;
    const urls = [];
    const missing = [];
    for (const entry of ordered) {
      const s = entry.song;
      if (s.spotify_id) {
        urls.push(`https://open.spotify.com/track/${s.spotify_id}`);
      } else {
        missing.push(`#${entry.rank} ${songDisplayLabel(s)}`);
      }
    }
    if (!urls.length) {
      toast("Keine Spotify-Links vorhanden.", "error");
      return;
    }
    try {
      await navigator.clipboard.writeText(urls.join("\n"));
      const dirText = reverseOrder ? "Countdown (Ende → #1)" : "Platz #1 → Ende";
      const extra = missing.length ? ` (${missing.length} ohne Spotify-ID übersprungen)` : "";
      toast(
        `🎧 ${urls.length} Spotify-Links (${dirText}) kopiert${extra}! In Spotify Desktop eine neue Playlist öffnen & Strg+V drücken!`,
        "success"
      );
    } catch {
      toast("Konnte nicht kopieren — bitte Browser-Berechtigung prüfen.", "error");
    }
  }

  document.getElementById("btn-copy-spotify-top")?.addEventListener("click", () => copySpotifyPlaylist(false));
  document.getElementById("btn-copy-spotify-countdown")?.addEventListener("click", () => copySpotifyPlaylist(true));

  // Join Form
  document.getElementById("join-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = document.getElementById("username-input").value.trim();
    if (!name) return;
    try {
      const res = await api("/api/participants", {
        method: "POST",
        body: JSON.stringify({ username: name }),
      });
      if (res.status === "exists_readonly") {
        toast(res.message, "error");
        return;
      }
      setActiveParticipant(res.participant, res.slots || null);
      state.currentMatch = findNextUnpickedMatch();
      toast(`Willkommen, ${res.participant.username}! Dein persönlicher Zufalls-Baum ist bereit!`, "success");
      renderArena();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Bracket-Filter (Alle / Obere Hälfte / Untere Hälfte / Ab Achtelfinale)
  document.querySelectorAll("#bracket-filter-bar .subtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#bracket-filter-bar .subtab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.bracketFilter = btn.dataset.bfilter || "all";
      renderBracket();
    });
  });

  // Results Subtabs & Search
  document.querySelectorAll("#view-results .subtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#view-results .subtab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.resTab;
      document.getElementById("res-tab-leaderboard").classList.toggle("hidden", target !== "leaderboard");
      document.getElementById("res-tab-analytics").classList.toggle("hidden", target !== "analytics");
      document.getElementById("res-tab-voters").classList.toggle("hidden", target !== "voters");
    });
  });

  document.getElementById("leaderboard-search").addEventListener("input", (e) => {
    if (state.results?.leaderboard) {
      renderLeaderboardTable(state.results.leaderboard, e.target.value);
    }
  });

  // Admin Login
  document.getElementById("admin-login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pw = document.getElementById("admin-pw-input").value;
    try {
      await api("/api/admin/auth", {
        method: "POST",
        headers: { "X-Admin-Password": pw },
      });
      state.adminPassword = pw;
      sessionStorage.setItem(STORAGE_ADMIN_KEY, pw);
      toast("Admin eingeloggt!", "success");
      await initAdminView();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Admin Settings
  document.getElementById("admin-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/admin/settings", {
        method: "PUT",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify({
          tournament_title: document.getElementById("cfg-title").value,
          status: document.getElementById("cfg-status").value,
          reveal_results: document.getElementById("cfg-reveal").value,
          scoring_mode: document.getElementById("cfg-scoring").value,
          draw_mode: document.getElementById("cfg-draw-mode")?.value || "random",
        }),
      });
      toast("Einstellungen gespeichert!", "success");
      await loadTournament();
      await loadAdminOverview();
      refreshWinnerTopBanner();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // 1-Klick-Schnellschalter: Voting schließen / öffnen (ohne Auswertung automatisch freizuschalten!)
  document.getElementById("btn-toggle-voting")?.addEventListener("click", async (e) => {
    const nextStatus = e.currentTarget.dataset.nextStatus || "closed";
    try {
      const payload = { status: nextStatus };
      // Wenn der Admin das Voting schließt und bisher Modus "1" aktiv war, fragen/sicherstellen:
      // Falls noch "1" (nach Abschluss sichtbar), automatisch auf "0" (gesperrt) setzen, damit nichts ungewollt geleakt wird!
      const curReveal = document.getElementById("cfg-reveal")?.value;
      if (nextStatus === "closed" && curReveal === "1") {
        payload.reveal_results = "0";
      }
      await api("/api/admin/settings", {
        method: "PUT",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify(payload),
      });
      toast(
        nextStatus === "closed"
          ? "🔴 Voting geschlossen! Auswertung bleibt gesperrt, bis du sie freischaltest."
          : "🟢 Voting wieder geöffnet!",
        "success"
      );
      await loadTournament();
      await loadAdminOverview();
      refreshWinnerTopBanner();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // 1-Klick-Schnellschalter: Auswertung & Recap für alle anzeigen / sperren
  document.getElementById("btn-toggle-reveal")?.addEventListener("click", async (e) => {
    const nextReveal = e.currentTarget.dataset.nextReveal || "2";
    try {
      await api("/api/admin/settings", {
        method: "PUT",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify({ reveal_results: nextReveal }),
      });
      toast(
        nextReveal === "2"
          ? "🌍 Auswertung, Recap & Banner sind jetzt für alle freigeschaltet!"
          : "🔒 Auswertung & Recap gesperrt (nur noch für dich als Admin sichtbar).",
        "success"
      );
      await loadTournament();
      await loadAdminOverview();
      refreshWinnerTopBanner();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // JSON Export & Import (Lokal -> Render/Online)
  document.getElementById("btn-export-json").addEventListener("click", async () => {
    try {
      const data = await api("/api/admin/export-songs", {
        headers: { "X-Admin-Password": state.adminPassword },
      });
      if (!data.songs?.length) {
        toast("Keine Songs zum Exportieren vorhanden.", "error");
        return;
      }
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "discord_top_songs.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      toast(`⬇️ ${data.songs.length} Songs als JSON exportiert!`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  const jsonFileInput = document.getElementById("json-file-input");
  document.getElementById("btn-trigger-import-json").addEventListener("click", () => {
    jsonFileInput.value = "";
    jsonFileInput.click();
  });

  jsonFileInput.addEventListener("change", async () => {
    const file = jsonFileInput.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const songs = Array.isArray(parsed) ? parsed : parsed.songs;
      if (!Array.isArray(songs) || songs.length < 2) {
        toast("Ungültige JSON-Datei (mindestens 2 Songs benötigt).", "error");
        return;
      }
      const res = await api("/api/admin/import-json", {
        method: "POST",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify({
          songs,
          scan_info: parsed.scan_info || `JSON-Upload (${file.name})`,
          reset_participants: true,
          draw_mode: parsed.draw_mode || null,
          bracket_draw_seed: parsed.bracket_draw_seed || null,
        }),
      });
      clearActiveParticipant();
      await loadTournament();
      await loadAdminOverview();
      toast(`⬆️ ${res.bracket_size} Songs erfolgreich hochgeladen!`, "success");
    } catch (err) {
      toast(`Upload fehlgeschlagen: ${err.message}`, "error");
    }
  });

  // Turnierbaum neu zufällig auslosen (Quali bleibt unverändert)
  document.getElementById("btn-reshuffle")?.addEventListener("click", async () => {
    if (!confirm("Turnierbaum neu zufällig auslosen? (Bestehende Stimmen werden zurückgesetzt, Quali bleibt gleich)")) return;
    try {
      await api("/api/admin/reshuffle", {
        method: "POST",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify({ reset_participants: true }),
      });
      clearActiveParticipant();
      await loadTournament();
      await loadAdminOverview();
      toast("🎲 Turnierbaum wurde neu ausgelost!", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Demo laden
  document.getElementById("btn-load-demo").addEventListener("click", async () => {
    if (!confirm("64 Demo-Songs laden? (Bestehende Songs & Stimmen werden ersetzt)")) return;
    try {
      const res = await api("/api/admin/load-demo", {
        method: "POST",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify({ reset_participants: true }),
      });
      clearActiveParticipant();
      await loadTournament();
      await loadAdminOverview();
      toast(`🎵 Top ${res.bracket_size} Demo-Songs erfolgreich geladen!`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Stimmen zurücksetzen
  document.getElementById("btn-reset-votes").addEventListener("click", async () => {
    if (!confirm("Wirklich ALLE Teilnehmer und Stimmen löschen?")) return;
    try {
      const res = await api("/api/admin/reset-participants", {
        method: "POST",
        headers: { "X-Admin-Password": state.adminPassword },
      });
      clearActiveParticipant();
      await loadTournament();
      await loadAdminOverview();
      toast(`${res.deleted_count} Teilnehmer zurückgesetzt.`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Manueller Import
  document.getElementById("btn-manual-import").addEventListener("click", async () => {
    const raw = document.getElementById("manual-import-text").value;
    const reset = document.getElementById("manual-reset-votes").checked;
    try {
      const res = await api("/api/admin/import-manual", {
        method: "POST",
        headers: { "X-Admin-Password": state.adminPassword },
        body: JSON.stringify({ raw_text: raw, reset_participants: reset }),
      });
      if (reset) clearActiveParticipant();
      await loadTournament();
      await loadAdminOverview();
      toast(`✅ ${res.bracket_size} Songs erfolgreich importiert!`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Tastatur-Shortcuts in der Duell-Arena
  document.addEventListener("keydown", (e) => {
    if (state.activeView !== "arena" || !state.currentMatch || !state.participant) return;
    const tag = (e.target?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;

    if (e.key === "1" || e.key === "ArrowLeft") {
      e.preventDefault();
      pickWinner(state.currentMatch.songA.id);
    } else if (e.key === "2" || e.key === "ArrowRight") {
      e.preventDefault();
      pickWinner(state.currentMatch.songB.id);
    } else if (e.key.toLowerCase() === "z") {
      e.preventDefault();
      undoLastPick();
    }
  });
}

// --- Boot ---
(async function boot() {
  bindEvents();
  try {
    await loadTournament();
    refreshWinnerTopBanner();
    if (window.location.hash === "#results") {
      switchView("results");
    } else {
      renderArena();
    }
  } catch (err) {
    toast(`Startfehler: ${err.message}`, "error");
  }
})();
