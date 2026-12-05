/* PixelBro's music player (2026-12-03, the user's request: "a music player for audio PixelBro has made").
 *
 * Every song PixelBro made that this person may hear - the ones asked for in chats (the Studio's Songs) and the ones he
 * made in his free time (AI-Gen) - in one library, played by ONE audio element that lives outside the screens, so the
 * music keeps going while you move around the app, in both layouts. Queue (Up Next, play next), shuffle, repeat all /
 * one, the lock screen's and Control Center's controls (Media Session), a mini player above the tab bar, the Music
 * screen (in PixelOS: the Music window, a dock icon and a menu-bar menu), a Home tile, and every song shown in a chat
 * or the Studio plays through it (ui.js Audio), so only one song ever plays at a time.
 */
import { h, invalidate, cls, haptic, ago, inShell, call } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { push, Img, Empty, Spinner, confirm, openSheet, SheetFrame, Field, audioHook } from "./ui.js";
import { mode } from "./theme.js";

// ------------------------------------------------------------------ the library
/** Every song PixelBro made that this person may hear (the server filters both lists), newest first. */
export function library() {
  const out = [], seen = new Set();
  for (const t of S.tracks || []) {
    if (!t.url || seen.has(t.url)) continue;
    seen.add(t.url);
    out.push({ key: `t:${t.track_id}`, url: t.url, title: t.title || "Untitled song", by: t.profile_name ? `Made for ${t.profile_name}` : "Made by PixelBro",
      where: t.chat_title || "", poster: "", lyrics: t.lyrics || "", about: t.caption || "", dur: Number(t.duration_sec) || 0,
      at: Number(t.created_at) || 0, find: t.chat_title ? { kind: "music", id: t.track_id } : null });
  }
  for (const c of S.creations || []) {
    if (c.kind !== "song" || !c.url || seen.has(c.url)) continue;
    seen.add(c.url);
    out.push({ key: `g:${c.id}`, url: c.url, title: c.title || "Untitled song", by: "PixelBro's own", where: "Made in his free time",
      poster: c.poster_url || "", lyrics: c.lyrics || "", about: c.note || c.idea || "", dur: Number(c.duration_sec) || 0,
      at: Number(c.created_at) || 0, find: null });
  }
  return out.sort((a, b) => b.at - a.at);
}

// ------------------------------------------------------------------ the player
// queue: the songs it was started with (plus any added); order: the play order (indexes into queue); pos: where in it
const P = { el: null, queue: [], order: [], pos: -1, playing: false, loading: false, error: "", shuffle: false, repeat: "off", drag: null };
export const player = P;
export const current = () => (P.pos >= 0 && P.pos < P.order.length ? P.queue[P.order[P.pos]] || null : null);
export const upNext = () => P.order.slice(P.pos + 1).map((i) => P.queue[i]).filter(Boolean);
const fmt = (s) => { s = Math.max(0, Math.floor(Number(s) || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const dur = () => (P.el && isFinite(P.el.duration) && P.el.duration > 0 ? P.el.duration : current()?.dur || 0);
const now = () => (P.drag != null ? P.drag * dur() : P.el ? P.el.currentTime || 0 : 0);
const pct = () => { const d = dur(); return d ? `${Math.min(100, (now() / d) * 100).toFixed(2)}%` : "0%"; };

function audio() {
  if (P.el) return P.el;
  const a = document.createElement("audio");
  a.preload = "auto";
  a.setAttribute("playsinline", "");
  a.setAttribute("webkit-playsinline", "");
  a.style.display = "none";
  document.body.appendChild(a);
  a.addEventListener("timeupdate", paint);
  a.addEventListener("durationchange", () => { paint(); invalidate(); });
  a.addEventListener("play", () => { P.playing = true; P.error = ""; invalidate(); session(); });
  a.addEventListener("pause", () => { P.playing = false; invalidate(); session(); });
  a.addEventListener("waiting", () => { P.loading = true; invalidate(); });
  a.addEventListener("playing", () => { P.loading = false; invalidate(); });
  a.addEventListener("canplay", () => { if (P.loading) { P.loading = false; invalidate(); } });
  a.addEventListener("ended", ended);
  a.addEventListener("error", () => { if (!a.getAttribute("src")) return; P.loading = false; P.playing = false; P.error = "This song couldn't be played"; invalidate(); });
  P.el = a;
  return a;
}

/** The progress bars and times, straight on the page (four times a second, without redrawing the app). */
// Text goes into the page's own text node: replacing it would leave the renderer patching a detached node, which it
// then puts back next to the new one (the time shown twice)
export function setText(el, t) { const n = el.firstChild; if (n && n.nodeType === 3 && !n.nextSibling) n.nodeValue = t; else el.textContent = t; }
function paint() {
  const p = pct(), t = fmt(now()), d = fmt(dur());
  for (const el of document.querySelectorAll("[data-mp-p]")) el.style.setProperty("--p", p);
  for (const el of document.querySelectorAll("[data-mp-t]")) setText(el, t);
  for (const el of document.querySelectorAll("[data-mp-d]")) setText(el, d);
  const ms = navigator.mediaSession;
  if (ms && ms.setPositionState && dur() && P.el && !P.el.paused) {
    try { ms.setPositionState({ duration: dur(), position: Math.min(dur(), now()), playbackRate: 1 }); } catch {}
  }
}

function load(autoplay = true) {
  const s = current(), a = audio();
  if (!s) { stop(); return; }
  if (a.dataset.key !== s.key) { a.dataset.key = s.key; a.src = s.url; P.loading = true; P.error = ""; }
  if (autoplay) {
    const pr = a.play();
    if (pr && pr.catch) pr.catch((e) => { P.loading = false; P.playing = false; if (e && e.name !== "AbortError") P.error = "Tap play to start"; invalidate(); });
  }
  invalidate();
  session();
}

function shuffled(n, first) {
  const idx = [...Array(n).keys()].filter((i) => i !== first);
  for (let i = idx.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [idx[i], idx[j]] = [idx[j], idx[i]]; }
  return first == null || first < 0 ? idx : [first, ...idx];
}

/** Plays `list` from `start` (-1 with shuffle: anywhere). */
export function playList(list, start = 0, { shuffle } = {}) {
  if (!list || !list.length) return;
  P.queue = list.slice();
  if (shuffle != null) P.shuffle = !!shuffle;
  const first = start < 0 ? Math.floor(Math.random() * list.length) : Math.min(start, list.length - 1);
  P.order = P.shuffle ? shuffled(list.length, first) : [...list.keys()];
  P.pos = P.shuffle ? 0 : first;
  haptic("tap");
  load(true);
}
/** A song shown somewhere else (a chat, the Studio, a PixelOS icon): played within the library when it's in it. */
export function playUrl(url, title) {
  const lib = library(), i = lib.findIndex((x) => x.url === url);
  if (i >= 0) playList(lib, i);
  else playList([{ key: `u:${url}`, url, title: title || "Song", by: "PixelBro", where: "", poster: "", lyrics: "", about: "", dur: 0, at: 0, find: null }], 0);
}
export function toggle() {
  if (!current()) { const lib = library(); if (lib.length) playList(lib, 0); return; }
  const a = audio();
  haptic("tap");
  if (a.paused) { if (!a.getAttribute("src")) load(true); else a.play().catch(() => {}); } else a.pause();
}
export function next(auto = false) {
  if (!P.order.length) return;
  if (P.pos < P.order.length - 1) P.pos++;
  else if (P.repeat === "all" || !auto) { P.pos = 0; if (P.shuffle && P.order.length > 2) P.order = shuffled(P.queue.length, -1); }
  else { const a = audio(); a.pause(); a.currentTime = 0; invalidate(); return; }   // the end of the list
  load(true);
}
export function prev() {
  const a = audio();
  if ((a.currentTime || 0) > 3 || P.pos <= 0) { a.currentTime = 0; if (a.paused) a.play().catch(() => {}); paint(); return; }
  P.pos--;
  load(true);
}
function ended() {
  if (P.repeat === "one") { const a = audio(); a.currentTime = 0; a.play().catch(() => {}); return; }
  next(true);
}
export function seek(frac) {
  const a = audio(), d = dur();
  if (d) a.currentTime = Math.max(0, Math.min(d - 0.2, frac * d));
  paint();
}
export function setShuffle(on) {
  const at = P.order[P.pos];
  P.shuffle = !!on;
  if (P.queue.length) { P.order = on ? shuffled(P.queue.length, at) : [...P.queue.keys()]; P.pos = on ? 0 : Math.max(0, at); }
  haptic("tap"); invalidate();
}
export function cycleRepeat() { P.repeat = P.repeat === "off" ? "all" : P.repeat === "all" ? "one" : "off"; haptic("tap"); invalidate(); }
export function playNext(s) {
  if (!current()) { playList([s], 0); return; }
  P.queue.push(s); P.order.splice(P.pos + 1, 0, P.queue.length - 1);
  St.toast(`“${s.title}” plays next`, { icon: "music" }); invalidate();
}
export function addToQueue(s) {
  if (!current()) { playList([s], 0); return; }
  P.queue.push(s); P.order.push(P.queue.length - 1);
  St.toast(`Added “${s.title}” to Up Next`, { icon: "music" }); invalidate();
}
export function stop() {
  const a = audio();
  a.pause(); P.queue = []; P.order = []; P.pos = -1; P.playing = false; P.loading = false; P.error = "";
  a.removeAttribute("src"); delete a.dataset.key;
  try { a.load(); } catch {}
  invalidate(); session();
}

// The lock screen, Control Center and headphone buttons (and the iPhone app's background audio, shell 7: the shell
// is told while a song plays, so it doesn't restart the page for an update meanwhile)
let msKey = "", msReady = false, shellSaid = null;
function session() {
  if (inShell && shellSaid !== P.playing) { shellSaid = P.playing; call("shell.audio", { playing: P.playing }).catch(() => {}); }
  const ms = navigator.mediaSession;
  if (!ms) return;
  const s = current();
  try {
    if (!s) { ms.metadata = null; ms.playbackState = "none"; msKey = ""; return; }
    if (msKey !== s.key && typeof MediaMetadata !== "undefined") {
      msKey = s.key;
      ms.metadata = new MediaMetadata({ title: s.title, artist: "PixelBro", album: s.where || "PixelBro's songs",
        artwork: s.poster ? [{ src: new URL(s.poster, location.href).href, sizes: "512x512" }] : [] });
    }
    ms.playbackState = P.playing ? "playing" : "paused";
    if (!msReady) {
      msReady = true;
      const on = (k, f) => { try { ms.setActionHandler(k, f); } catch {} };
      on("play", () => { const a = audio(); if (a.getAttribute("src")) a.play().catch(() => {}); });
      on("pause", () => audio().pause());
      on("previoustrack", () => prev());
      on("nexttrack", () => next());
      on("seekto", (d) => { if (d && d.seekTime != null) { audio().currentTime = d.seekTime; paint(); } });
    }
  } catch {}
}

// ------------------------------------------------------------------ opening the player
export const musicNav = { pxo: null };   // PixelOS opens its Music window instead of a screen (js/pixelos.js)
export function openMusic() {
  haptic("tap");
  if (mode() === "pixelos" && musicNav.pxo) musicNav.pxo();
  else push("music");
}

// ------------------------------------------------------------------ pieces
function hue(t) { let x = 7; for (const ch of t || "") x = (x * 31 + ch.charCodeAt(0)) >>> 0; return x % 360; }
/** A song's art: its poster, or a gradient made from its title with a note on it. */
export function Art(s, size = 48, extra = "") {
  return h("span", { class: cls("mp-art", extra, s?.poster && "has-img"), style: { "--h": String(hue(s?.title)), width: `${size}px`, height: `${size}px` } },
    icon("music", Math.round(size * 0.42), { weight: 2 }), s?.poster ? Img({ src: s.poster }) : null);
}

function SeekBar() {
  const s = current();
  const at = (e) => { const r = e.currentTarget.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width))); };
  return h("div", { class: cls("mp-seek", P.drag != null && "dragging"), "data-mp-p": "", style: { "--p": pct() },
    onPointerdown: (e) => { if (!s) return; try { e.currentTarget.setPointerCapture(e.pointerId); } catch {} P.drag = at(e); paint(); },
    onPointermove: (e) => { if (P.drag != null) { P.drag = at(e); paint(); } },
    onPointerup: (e) => { if (P.drag == null) return; const f = at(e); P.drag = null; seek(f); },
    onPointercancel: () => { P.drag = null; paint(); } },
  h("div", { class: "mp-seek-track" }, h("i", { class: "mp-seek-fill" }), h("i", { class: "mp-seek-knob" })));
}

function Controls() {
  return h("div", { class: "mp-controls" },
    h("button", { class: cls("mp-ctl", P.shuffle && "on"), "aria-label": P.shuffle ? "Shuffle is on" : "Shuffle", onClick: () => setShuffle(!P.shuffle) }, icon("shuffle", 21)),
    h("button", { class: "mp-ctl", "aria-label": "Previous", onClick: prev }, icon("skipPrev", 28, { fill: true })),
    h("button", { class: "mp-ctl mp-play", "aria-label": P.playing ? "Pause" : "Play", onClick: toggle },
      P.loading && P.playing ? Spinner(true) : icon(P.playing ? "pause" : "play", 30, { fill: true })),
    h("button", { class: "mp-ctl", "aria-label": "Next", onClick: () => next() }, icon("skipNext", 28, { fill: true })),
    h("button", { class: cls("mp-ctl", P.repeat !== "off" && "on"), "aria-label": P.repeat === "one" ? "Repeat this song" : P.repeat === "all" ? "Repeat all" : "Repeat",
      onClick: cycleRepeat }, icon(P.repeat === "one" ? "repeatOne" : "repeat", 21)));
}

function NowPlaying() {
  const s = current();
  if (!s) return null;
  return h("div", { class: "mp-now glass" },
    h("div", { class: "mp-now-art" }, Art(s, 210, "big")),
    h("div", { class: "mp-now-title" }, s.title),
    h("div", { class: "mp-now-sub" }, [s.by, s.where].filter(Boolean).join(" · ")),
    SeekBar(),
    h("div", { class: "mp-times" }, h("span", { "data-mp-t": "" }, fmt(now())), h("span", { "data-mp-d": "" }, fmt(dur()))),
    Controls(),
    P.error ? h("div", { class: "mp-error small" }, P.error) : null,
    s.lyrics ? h("details", { class: "lyrics" }, h("summary", null, "Lyrics"), h("div", { class: "pre" }, s.lyrics)) : null);
}

function lyricsSheet(s) {
  openSheet(() => SheetFrame({ title: s.title, cancel: "Done", children: h("div", { class: "pad stack" },
    s.about ? h("div", { class: "muted" }, s.about) : null, h("div", { class: "pre" }, s.lyrics || "No lyrics: it's an instrumental.")) }), { tall: true });
}
async function findInChat(s) {
  const d = await St.findInChat(s.find.kind, s.find.id);
  if (d) push("chat", { id: d.chat_id, find: d.message_id || d.result_id });
}
function songMenu(s) {
  confirm({ title: s.title, actions: [
    { label: "Play next", run: () => playNext(s) },
    { label: "Add to Up Next", run: () => addToQueue(s) },
    s.lyrics || s.about ? { label: s.lyrics ? "Lyrics" : "About this song", run: () => lyricsSheet(s) } : null,
    s.find && mode() !== "pixelos" ? { label: "Find in chat", run: () => findInChat(s) } : null,
  ].filter(Boolean) });
}

function Bars() { return h("span", { class: cls("mp-bars", P.playing && "on") }, h("i"), h("i"), h("i")); }

/** One song in a list: tap plays the list from it (tap the playing one to pause). */
export function SongRow(s, list, i) {
  const cur = current()?.key === s.key;
  return h("div", { key: s.key, class: cls("mp-row", cur && "cur"), onClick: () => (cur ? toggle() : playList(list, i)) },
    h("span", { class: "mp-row-art" }, Art(s, 44), cur ? Bars() : null),
    h("div", { class: "mp-row-main" },
      h("div", { class: "mp-row-title" }, s.title),
      h("div", { class: "mp-row-sub" }, [s.where || s.by, s.dur ? fmt(s.dur) : null, s.at ? ago(s.at) : null].filter(Boolean).join(" · "))),
    h("button", { class: "mp-more", "aria-label": `More for ${s.title}`, onClick: (e) => { e.stopPropagation(); songMenu(s); } }, icon("more", 20, { weight: 2.8 })));
}

function UpRow(s, k) {
  return h("div", { key: `u${k}${s.key}`, class: "mp-row", onClick: () => { P.pos = P.pos + 1 + k; load(true); } },
    h("span", { class: "mp-row-art" }, Art(s, 36)),
    h("div", { class: "mp-row-main" }, h("div", { class: "mp-row-title" }, s.title), h("div", { class: "mp-row-sub" }, s.where || s.by)),
    h("span", { class: "mp-row-num muted small" }, String(k + 1)));
}

/** The whole player: what's playing, Up Next, and every song (the Music screen and the PixelOS Music window). */
export function MusicBody(st) {
  if (!S.galleryLoaded && !st.asked) { st.asked = true; St.loadGallery(); }
  const lib = library();
  const q = (st.q || "").trim().toLowerCase();
  const list = q ? lib.filter((s) => `${s.title} ${s.where} ${s.by} ${s.about}`.toLowerCase().includes(q)) : lib;
  const nextUp = current() ? upNext().slice(0, 8) : [];
  return [
    NowPlaying(),
    lib.length ? h("div", { class: "mp-actions" },
      h("button", { class: "mp-action glass", onClick: () => playList(list, 0, { shuffle: false }) }, icon("play", 16, { fill: true }), "Play"),
      h("button", { class: "mp-action glass", onClick: () => playList(list, -1, { shuffle: true }) }, icon("shuffle", 17), "Shuffle")) : null,
    lib.length > 8 ? Field({ value: st.q || "", placeholder: "Search songs", onInput: (v) => { st.q = v; invalidate(); } }) : null,
    nextUp.length && !q ? [h("div", { key: "uh", class: "mp-head" }, "Up Next"), h("div", { key: "ul", class: "mp-list glass" }, nextUp.map(UpRow))] : null,
    h("div", { class: "mp-head" }, q ? `${list.length} found` : `All songs · ${lib.length}`),
    !S.galleryLoaded && !lib.length ? h("div", { class: "center pad" }, Spinner())
      : list.length ? h("div", { class: "mp-list glass" }, list.map((s, i) => SongRow(s, list, i)))
      : Empty("music", q ? "No songs match that" : "No songs yet. Ask PixelBro for one in any chat, or tap Song on Home."),
  ];
}

export function musicScreen(_, st) {
  return { title: "Music", large: true, onEnter: () => St.loadGallery(), refresh: () => St.loadGallery(), body: MusicBody(st) };
}

/** The bar above the tab bar while a song is loaded: tap it for the player. */
export function MiniPlayer() {
  const s = current();
  if (!s) return null;
  return h("div", { class: "mini-player", onClick: openMusic },
    h("div", { class: "mini-player-in" },
      Art(s, 38),
      h("div", { class: "mp-mini-text" },
        h("div", { class: "mp-mini-title" }, s.title),
        h("div", { class: "mp-mini-sub" }, P.error || (P.loading && P.playing ? "Loading…" : s.where || s.by))),
      h("button", { class: "mp-btn", "aria-label": P.playing ? "Pause" : "Play", onClick: (e) => { e.stopPropagation(); toggle(); } },
        icon(P.playing ? "pause" : "play", 22, { fill: true })),
      P.playing || P.loading
        ? h("button", { class: "mp-btn", "aria-label": "Next", onClick: (e) => { e.stopPropagation(); next(); } }, icon("skipNext", 21, { fill: true }))
        : h("button", { class: "mp-btn", "aria-label": "Close the player", onClick: (e) => { e.stopPropagation(); stop(); } }, icon("x", 18, { weight: 2.4 })),
      h("div", { class: "mp-mini-line", "data-mp-p": "", style: { "--p": pct() } }, h("i"))));
}

/** Home's Music tile: what's playing (with play/pause), or how many songs there are. */
export function MusicTile() {
  const s = current(), n = library().length;
  return h("div", { class: "home-tile glass music-tile tappable", onClick: openMusic },
    s ? Art(s, 44) : h("span", { class: "home-tile-ico grad-violet" }, icon("music", 18, { weight: 2.2 })),
    h("div", { class: "music-tile-text" },
      h("div", { class: "home-tile-label" }, s ? s.title : "Music"),
      h("div", { class: "home-tile-sub" }, s ? (P.playing ? "Playing now" : "Paused") : n ? `${n} song${n === 1 ? "" : "s"} by PixelBro` : "PixelBro's songs, all in one place")),
    h("button", { class: "mp-btn", "aria-label": s && P.playing ? "Pause" : "Play", onClick: (e) => { e.stopPropagation(); toggle(); } },
      icon(s && P.playing ? "pause" : "play", 20, { fill: true })));
}

/** Every song shown anywhere else (chats, the Studio, a PixelOS window) is a button for this player. */
function SongChip({ src, title }) {
  const s = current(), cur = !!s && s.url === src;
  const known = library().find((x) => x.url === src);
  const name = title || known?.title || "Song";
  return h("div", { class: cls("audio glass song-chip", cur && "cur") },
    h("button", { class: "song-chip-play", "aria-label": cur && P.playing ? "Pause" : `Play ${name}`, onClick: (e) => { e.stopPropagation(); cur ? toggle() : playUrl(src, name); } },
      cur && P.loading && P.playing ? Spinner(true) : icon(cur && P.playing ? "pause" : "play", 18, { fill: true })),
    h("div", { class: "song-chip-main", onClick: (e) => { e.stopPropagation(); if (!cur) playUrl(src, name); openMusic(); } },
      h("div", { class: "audio-title" }, name),
      cur ? h("div", { class: "song-chip-line", "data-mp-p": "", style: { "--p": pct() } }, h("i"))
        : h("div", { class: "muted small" }, known?.dur ? `${fmt(known.dur)} · tap to open the player` : "Tap to open the player")),
    h("span", { class: "song-chip-ico" }, cur && P.playing ? Bars() : icon("music", 16)));
}
audioHook.render = SongChip;
