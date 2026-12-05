// PixelOS: a pocket desktop for the phone app (Appearance › Mobile experience), run like macOS: a menu bar on top, a
// Today card, icons you can drag anywhere on a grid, a dock at the bottom with pinned apps and an icon for every open
// window, a Start menu laid out like Windows 11 (in glass), and windows with traffic-light buttons you can move,
// resize, minimise and zoom. PixelBro's own screens (Chats, Studio, People, Settings, Home) open in windows,
// and so do PixelBro's games and creations and apps you import (.html / .js).
//
// Imported apps are security-scanned by the server (code rules + the server's model, backend/pixelos.py) before they
// can open, and every app runs in a sandboxed frame with its own blank origin: it can't see PixelBro, this app, its
// storage or your login, whatever the scan said. Apps reach the internet only through PixelBro's server
// (backend/pixelnet.py checks every connection): this window relays their fetch()/XMLHttpRequest. Apps can be saved on
// the phone for offline use (pxhost.html runs them), and they only ever run here, on the PixelOS desktop.
import { h, invalidate, cls, haptic, pickFiles, ago, bytes } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { TABS, nav, push, openSheet, closeSheet, confirm, SheetFrame, Group, Row, Toggle, Field, Spinner, Orb, Img, Audio, Button } from "./ui.js";
import { setMode } from "./theme.js";
import { D, saveD, ensureSpace } from "./userspace.js";
import { MusicBody, current as musicCurrent, player as MP, toggle as musicToggle, next as musicNext, prev as musicPrev, musicNav, playUrl, setText } from "./music.js";

const CELL_W = 84, CELL_H = 94;           // the icon grid
// D: this person's desktop (icon positions [col, row], hidden icons, folders, background, preferences), kept in their
// userspace on PixelBro's server and on the phone (js/userspace.js)

// Windows live only while the app is open
const W = { list: [], z: 10, focus: null, start: false, startQ: "", startView: "home", menu: null, seq: 0, desk: { w: 360, h: 600 }, dragIcon: null, entered: false, mem: {} };

const TAB_TONES = { home: "brand", chats: "blue", gallery: "violet", life: "green", settings: "orange" };

// ------------------------------------------------------------------ what can be opened
function items() {
  const out = TABS.map((t) => ({ id: `tab:${t.id}`, label: t.title, ic: t.icon, tone: TAB_TONES[t.id] || "brand", group: "PixelBro",
    desk: true, open: () => openTab(t.id) }));
  // Every song PixelBro made, in one player (js/music.js)
  out.push({ id: "sys:music", label: "Music", ic: "music", tone: "violet", group: "PixelBro", desk: true, open: openMusicWindow });
  for (const c of S.creations || []) {
    if (!c.url) continue;
    const kind = c.kind === "game" ? "frame" : c.kind === "song" ? "audio" : ["gif", "art", "picture"].includes(c.kind) ? "image" : null;
    if (!kind) continue;
    out.push({ id: `gen:${c.id}`, label: c.title || "Untitled", ic: c.kind === "game" ? "game" : c.kind === "song" ? "music" : "image",
      tone: c.kind === "game" ? "pink" : "violet", poster: c.poster_url || (kind === "image" ? c.url : ""), group: "Made by PixelBro",
      desk: c.kind === "game", open: () => (kind === "audio" ? (playUrl(c.url, c.title), openMusicWindow()) : openCreation(c, kind)) });
  }
  if (St.canRemovePx()) {   // OP and admins only: the fixes PixelBro's coding model has proven
    out.push({ id: "sys:fixlib", label: "Fix Library", ic: "study", tone: "orange", group: "PixelBro", desk: true,
      open: () => openWindow({ key: "sys:fixlib", kind: "fixlib", title: "Fix Library", ic: "study", w: 520 }) });
  }
  for (const a of S.pxApps || []) {
    out.push({ id: `app:${a.app_id}`, label: a.name, ic: a.kind === "js" ? "code" : "globe", tone: "teal", group: "Imported apps",
      poster: a.icon || "", appIcon: !!a.icon,   // its own icon, drawn by PixelBro into the app's container
      desk: true, status: a.status, app: a, offline: !!OFF.meta[a.app_id], open: () => openApp(a) });
  }
  // Saved on this phone but not in the list (the server can't be reached): still there to open offline
  for (const m of Object.values(OFF.meta)) {
    if ((S.pxApps || []).some((a) => a.app_id === m.id)) continue;
    const a = { app_id: m.id, name: m.name, kind: m.kind, status: "safe", can_run: true, sha256: m.sha, offlineOnly: true, version_count: 0 };
    out.push({ id: `app:${m.id}`, label: m.name, ic: m.kind === "js" ? "code" : "globe", tone: "teal", group: "Imported apps",
      desk: true, status: "safe", app: a, offline: true, open: () => openApp(a) });
  }
  return out;
}
const inFolder = (id) => Object.keys(D.folders).find((f) => (D.folders[f].items || []).includes(id)) || "";
const folderItems = () => Object.entries(D.folders).map(([fid, f]) => ({ id: `folder:${fid}`, label: f.name || "Folder", ic: "folder",
  tone: "blue", desk: true, folder: fid, open: () => openFolder(fid) }));
const onDesktop = (it) => !inFolder(it.id) && (it.desk ? !D.hidden.includes(it.id) : D.hidden.includes(`+${it.id}`));
function setOnDesktop(it, show) {
  D.hidden = D.hidden.filter((x) => x !== it.id && x !== `+${it.id}`);
  if (it.desk && !show) D.hidden.push(it.id);
  if (!it.desk && show) D.hidden.push(`+${it.id}`);
  saveD(); invalidate();
}

// ------------------------------------------------------------------ windows
// ------------------------------------------------------------------ the display and fitting windows to it
const MARGIN = 6;
/** The desktop's real size right now (between the menu bar and the dock), read from the page itself so a window
 *  never opens bigger than the screen, even before the first measurement or right after rotating. */
function measureDesk() {
  const el = document.querySelector(".pxo-desk");
  const r = el ? el.getBoundingClientRect() : null;
  const vv = window.visualViewport;
  const w = r && r.width > 50 ? r.width : (vv ? vv.width : window.innerWidth);
  const h = r && r.height > 50 ? r.height : (vv ? vv.height : window.innerHeight) - 110;
  W.desk = { w: Math.round(w), h: Math.round(h) };
  return W.desk;
}
/** Default size for a new window: nearly the full width on a phone, a comfortable frame on a tablet or in landscape. */
function defaultSize(spec, d) {
  const phone = d.w < 600;
  let w = spec.w || (phone ? d.w - MARGIN * 2 : Math.min(760, Math.round(d.w * 0.62)));
  let h = spec.h || (phone ? Math.round(d.h * 0.72) : Math.round(d.h * 0.78));
  if (d.w > d.h && !phone) h = Math.round(d.h * 0.86);   // landscape: use the height, it's the short side
  return { w: Math.max(200, Math.min(w, d.w - MARGIN * 2)), h: Math.max(150, Math.min(h, d.h - MARGIN * 2)) };
}
/** Keeps a window on the display: never larger than it, and fully inside it. */
function fit(win, d = W.desk) {
  win.w = Math.max(Math.min(200, d.w), Math.min(win.w, d.w - MARGIN * 2));
  win.h = Math.max(Math.min(150, d.h), Math.min(win.h, d.h - MARGIN * 2));
  win.x = Math.max(MARGIN, Math.min(win.x, d.w - win.w - MARGIN));
  win.y = Math.max(MARGIN, Math.min(win.y, d.h - win.h - MARGIN));
}

function openWindow(spec) {
  W.start = false; W.menu = null;
  const d = measureDesk();
  const found = W.list.find((w) => w.key === spec.key);
  if (found) { found.min = false; fit(found, d); focus(found); return found; }
  const n = W.list.filter((w) => !w.min && !w.max).length;
  const { w: ww, h: wh } = defaultSize(spec, d);
  const win = { id: ++W.seq, z: ++W.z, min: false, ...spec, max: !!spec.max, w: ww, h: wh,
    x: Math.round((d.w - ww) / 2) + (n % 4) * 14, y: MARGIN + (n % 4) * 18 };
  fit(win, d);
  W.list.push(win);
  focus(win);
  haptic("soft");
  return win;
}
function focus(win) {
  win.z = ++W.z; W.focus = win.id;
  if (win.kind === "tab") nav.tab = win.tab;  // pushes and back buttons act on this window's screens
  invalidate(() => focusFrame(win));
}
const frameOf = (win) => document.querySelector(`.pxo-win[data-win="${win.id}"] iframe`);
/** A hardware keyboard's presses go straight to the app in the window in front. */
function focusFrame(win) {
  if (win?.kind !== "frame" || win.min) return;
  const f = frameOf(win);
  if (f && document.activeElement !== f && !document.activeElement?.matches?.("input, textarea, [contenteditable]")) { try { f.focus(); } catch {} }
}

// ------------------------------------------------------------------ keyboard for apps
// Keys reach an app as messages to its page's keyboard relay (backend/pixelos.KEY_BRIDGE), which turns them into real
// key events there: from the on-screen controls, the typing keyboard, or a hardware keyboard while PixelOS has focus.
const KEYS = {
  ArrowUp: ["ArrowUp", 38], ArrowDown: ["ArrowDown", 40], ArrowLeft: ["ArrowLeft", 37], ArrowRight: ["ArrowRight", 39],
  " ": ["Space", 32], Enter: ["Enter", 13], Escape: ["Escape", 27], Shift: ["ShiftLeft", 16], Backspace: ["Backspace", 8], Tab: ["Tab", 9],
  w: ["KeyW", 87], a: ["KeyA", 65], s: ["KeyS", 83], d: ["KeyD", 68],
};
function keyInfo(key) {
  if (KEYS[key]) return { key, code: KEYS[key][0], keyCode: KEYS[key][1] };
  if (/^[a-z]$/i.test(key)) return { key, code: `Key${key.toUpperCase()}`, keyCode: key.toUpperCase().charCodeAt(0), shift: key !== key.toLowerCase() };
  if (/^[0-9]$/.test(key)) return { key, code: `Digit${key}`, keyCode: 48 + Number(key) };
  return { key, code: "", keyCode: key.length === 1 ? key.toUpperCase().charCodeAt(0) : 0 };
}
function sendKey(win, type, key, extra = {}) {
  const f = frameOf(win);
  if (!f || !f.contentWindow) return;
  // The frame has its own blank origin, so "*" is the only target that reaches it; the message is just a key press
  f.contentWindow.postMessage({ pixelos: 1, t: "key", type, ...keyInfo(key), ...extra }, "*");
}
function tapKey(win, key, extra) { sendKey(win, "keydown", key, extra); setTimeout(() => sendKey(win, "keyup", key, extra), 40); }

// An app's saved data (localStorage) lives here, per app, on this device: app pages are sandboxed with no storage of
// their own, so their page (backend/pixelos.STORAGE_BRIDGE) posts changes to us and gets them back at the next launch in
// the frame URL's #pxs= part (a hash never reaches the server).
const storeKey = (winKey) => `pixelbro.pxs.${winKey}`;
function withSaved(src, winKey) {
  let saved = "";
  try { saved = localStorage.getItem(storeKey(winKey)) || ""; } catch {}
  return saved && saved.length <= 100000 ? `${src}#pxs=${encodeURIComponent(saved)}` : src;
}
function keepSaved(winKey, data) {
  if (typeof data !== "string" || data.length > 100000) return;
  try { JSON.parse(data); localStorage.setItem(storeKey(winKey), data); } catch {}
}

// Errors from an app's page (its crash reporter, backend/pixelos.ERROR_BRIDGE) go to the server's error log. Only messages
// from a frame we opened count, only the error fields are kept, and each window sends at most 20.
let errListening = false;
function listenErrors() {
  if (errListening) return;
  errListening = true;
  window.addEventListener("message", (e) => {
    const d = e.data;
    if (!d || d.pixelos !== 1 || !["error", "store", "net", "db", "mem", "pxhost-ready", "link"].includes(d.t)) return;
    const win = W.list.find((w) => w.kind === "frame" && frameOf(w)?.contentWindow === e.source);
    if (!win) return;
    if (d.t === "store") { if (win.key.startsWith("app:") || win.key.startsWith("gen:")) keepSaved(win.key, d.data); return; }
    if (d.t === "net" || d.t === "db") { relayNet(win, e.source, d); return; }
    if (d.t === "link") { openLink(win, d); return; }
    if (d.t === "mem") {
      W.mem[win.id] = { heap: +d.heap || 0, nodes: +d.nodes || 0, canvas: +d.canvas || 0, img: +d.img || 0, fps: +d.fps || 0, at: Date.now() };
      return;
    }
    if (d.t === "pxhost-ready") {   // an offline copy's host page is ready: hand it the saved app
      if (win.offline) offlineHtml(win.offline).then((html) => { try { e.source.postMessage({ pxhost: 1, html }, "*"); } catch {} });
      return;
    }
    if (!win.key.startsWith("app:")) return;
    win.errs = (win.errs || 0) + 1;
    if (win.errs > 20) return;
    St.reportPxError(win.key.slice(4), { kind: String(d.kind || "error").slice(0, 16), message: String(d.message || "").slice(0, 400),
      line: Math.max(0, Number(d.line) || 0), col: Math.max(0, Number(d.col) || 0) });
  });
}

// A hardware keyboard while PixelOS itself has focus (after tapping a title bar or the desktop): forward to the front app
let keyListening = false;
function listenKeys() {
  if (keyListening) return;
  keyListening = true;
  for (const type of ["keydown", "keyup"]) {
    window.addEventListener(type, (e) => {
      if (document.documentElement.dataset.mode !== "pixelos" || e.target?.matches?.("input, textarea, [contenteditable]")) return;
      const win = focused();
      if (!win || win.kind !== "frame" || e.metaKey || e.ctrlKey) return;
      sendKey(win, type, e.key, { code: e.code || keyInfo(e.key).code, keyCode: e.keyCode || keyInfo(e.key).keyCode, shift: e.shiftKey, repeat: e.repeat });
      if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", " ", "Tab"].includes(e.key)) e.preventDefault();
    });
  }
}

const HELD = {};  // "windowId:button" -> the key it sent down
const touchFirst = () => !!window.matchMedia?.("(pointer: coarse)").matches;

/** On-screen controls under an app: a D-pad (arrows, or W A S D), A = Space, B = Enter, Esc, Shift, and a typing keyboard. */
function KeyPad(win) {
  const hold = (key, label, cls_ = "") => {
    const k = win.wasd && KEYS[key] && { ArrowUp: "w", ArrowLeft: "a", ArrowDown: "s", ArrowRight: "d" }[key] || key;
    // Which keys are held lives outside the render (live events re-render mid-press), so a key can't get stuck down
    const id = `${win.id}:${key}`;
    const up = () => { const held = HELD[id]; if (held) { delete HELD[id]; sendKey(win, "keyup", held); invalidate(); } };
    return h("button", { class: cls("pxo-key", cls_, HELD[id] && "held"), "aria-label": label,
      onPointerdown: (e) => { e.preventDefault(); capture(e); if (!HELD[id]) { HELD[id] = k; haptic("soft"); sendKey(win, "keydown", k); invalidate(); } },
      onPointerup: up, onPointercancel: up, onLostpointercapture: up, onContextmenu: (e) => e.preventDefault() }, label);
  };
  const typer = () => {
    const inp = document.querySelector(`.pxo-win[data-win="${win.id}"] .pxo-typer`);
    if (inp) { inp.value = ""; inp.focus(); }
  };
  return h("div", { class: "pxo-pad", onPointerdown: (e) => e.stopPropagation() },
    h("div", { class: "pxo-dpad" },
      hold("ArrowUp", win.wasd ? "W" : "▲", "up"), hold("ArrowLeft", win.wasd ? "A" : "◀", "left"),
      hold("ArrowRight", win.wasd ? "D" : "▶", "right"), hold("ArrowDown", win.wasd ? "S" : "▼", "down")),
    h("div", { class: "pxo-pad-mid" },
      h("div", { class: "pxo-pad-row" }, hold("Escape", "Esc", "small"), hold("Shift", "Shift", "small")),
      h("div", { class: "pxo-pad-row" },
        h("button", { class: cls("pxo-key small", win.wasd && "on"), onClick: () => { win.wasd = !win.wasd; haptic("tap"); invalidate(); } }, "WASD"),
        h("button", { class: "pxo-key small", "aria-label": "Typing keyboard", onClick: typer }, "Abc"))),
    h("div", { class: "pxo-ab" }, hold("Enter", "B", "b"), hold(" ", "A", "a")),
    // The phone's own keyboard, for typing into the app: every character goes over as a key press
    h("input", { class: "pxo-typer", type: "text", autocapitalize: "off", autocomplete: "off", autocorrect: "off", spellcheck: "false",
      "aria-label": "Type into the app", enterkeyhint: "send",
      onInput: (e) => {
        const t = e.target, data = e.data ?? t.value;
        if (e.inputType === "deleteContentBackward") tapKey(win, "Backspace", { edit: true });
        else for (const ch of String(data || "")) tapKey(win, ch, { edit: true });
        t.value = "";
      },
      onKeydown: (e) => {
        if (e.key === "Enter") { e.preventDefault(); tapKey(win, "Enter", { edit: true }); }
        else if (e.key === "Backspace" && !e.target.value) { e.preventDefault(); tapKey(win, "Backspace", { edit: true }); }
        else if (e.key.startsWith("Arrow") || e.key === "Escape" || e.key === "Tab") { e.preventDefault(); tapKey(win, e.key); }
      } }));
}
// ------------------------------------------------------------------ internet for apps (relayed to PixelBro's server)
// An app's fetch()/XMLHttpRequest arrive here (backend/pixelos.NET_BRIDGE). Only its own page's token is accepted, only
// PixelBro's filtered connection is ever called, and what comes back goes to that app's frame alone.
const b64 = (buf) => { let s = ""; const u = new Uint8Array(buf); for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000)); return btoa(s); };
async function relayNet(win, src, d) {
  const reply = (o) => { try { src.postMessage({ pixelos: 1, t: "net-r", id: d.id, ...o }, "*", o.body ? [o.body] : []); } catch {} };
  if (!win.key.startsWith("app:")) return reply({ error: "Not allowed" });
  if (win.offline || navigator.onLine === false) return reply({ error: "You're offline" });
  const tok = String(d.token || "");
  if (!/^app_[0-9a-f]{16}~[\w-]{1,60}~\d{1,12}~[0-9a-f]{32}$/.test(tok) || tok.slice(0, 20) !== win.key.slice(4)) return reply({ error: "Not allowed" });
  win.net = (win.net || 0) + 1;
  const url = String(d.url || "").slice(0, 4000), method = String(d.method || "GET").toUpperCase().slice(0, 8);
  const hdrs = {};
  for (const [k, v] of Object.entries(d.headers && typeof d.headers === "object" ? d.headers : {}).slice(0, 30)) hdrs[String(k).slice(0, 60)] = String(v).slice(0, 2000);
  const base = `/api/v1/pixelos/net/${encodeURIComponent(tok)}`;
  if (d.t === "db") {   // PixelOS.db: the app's own database on the server
    try {
      const r = await fetch(`${base}/db`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ op: String(d.op || ""), key: String(d.key || "").slice(0, 120), value: d.value ?? null, shared: !!d.shared }) });
      const j = await r.json().catch(() => ({}));
      return reply(r.ok ? { result: j } : { error: j.detail || `error ${r.status}` });
    } catch { return reply({ error: "offline" }); }
  }
  if (url.startsWith("asset:")) {   // one of the app's own files
    try {
      const r = await fetch(`${base}/asset/${encodeURIComponent(url.slice(6, 80))}`);
      const buf = await r.arrayBuffer();
      return reply({ status: r.status, statusText: r.statusText, type: r.headers.get("content-type") || "", body: buf });
    } catch { return reply({ error: "Failed to fetch" }); }
  }
  const body = d.body instanceof ArrayBuffer ? d.body : typeof d.body === "string" ? new TextEncoder().encode(d.body).buffer : null;
  try {
    const r = (method === "GET" || method === "HEAD") && !body
      ? await fetch(`${base}?u=${encodeURIComponent(url)}&h=${encodeURIComponent(JSON.stringify(hdrs))}`)
      : await fetch(base, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ u: url, m: method, h: hdrs, b: body ? b64(body) : null }) });
    const buf = await r.arrayBuffer();
    reply({ status: r.status, statusText: r.statusText, type: r.headers.get("content-type") || "", body: buf });
  } catch { reply({ error: "Failed to fetch" }); }
}

// ------------------------------------------------------------------ links: a protected web window (2026-11-30)
/** A web link an app opened: shown in its own PixelOS window through PixelBro's protected reader (the server fetches
 *  the page with every check, the app's firewall included, and sends it back rebuilt without scripts). */
function openLink(win, d) {
  if (!win.key.startsWith("app:") || win.offline) return;
  const tok = String(d.token || ""), url = String(d.url || "").slice(0, 4000);
  if (!/^app_[0-9a-f]{16}~[\w-]{1,60}~\d{1,12}~[0-9a-f]{32}$/.test(tok) || tok.slice(0, 20) !== win.key.slice(4) || !/^https?:\/\//i.test(url)) return;
  const app = S.pxApps.find((x) => `app:${x.app_id}` === win.key);
  if (app && app.net_allowed === false) { St.toast(`Internet access is off for “${app.name}” (its details › Allow internet access)`, { tone: "warn", icon: "globe" }); return; }
  let host = url;
  try { host = new URL(url).hostname; } catch {}
  win.links = (win.links || 0) + 1;
  if (win.links > 30) return;   // an app can't flood the desktop with windows
  openWindow({ key: `web:${win.key.slice(4)}:${url}`, kind: "web", title: host, ic: "link", app: win.key.slice(4),
    src: `/api/v1/pixelos/net/${encodeURIComponent(tok)}/page?u=${encodeURIComponent(url)}` });
}

// ------------------------------------------------------------------ offline copies (saved on this phone, IndexedDB)
const OFF = { meta: {}, loaded: false };   // app id -> {id, sha, name, kind, size, at}
function idb() {
  return new Promise((ok, no) => {
    try {
      const r = indexedDB.open("pixelos", 1);
      r.onupgradeneeded = () => r.result.createObjectStore("offline", { keyPath: "id" });
      r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error);
    } catch (e) { no(e); }
  });
}
async function offTx(mode, fn) {
  const db = await idb();
  return new Promise((ok, no) => {
    const t = db.transaction("offline", mode), req = fn(t.objectStore("offline"));
    t.oncomplete = () => ok(req && req.result); t.onerror = () => no(t.error); t.onabort = () => no(t.error);
  });
}
async function loadOffline() {
  if (OFF.loaded) return;
  OFF.loaded = true;
  try {
    for (const r of (await offTx("readonly", (st) => st.getAll())) || []) OFF.meta[r.id] = { id: r.id, sha: r.sha, name: r.name, kind: r.kind, size: r.size, at: r.at };
    invalidate();
  } catch {}
}
async function saveOffline(a, quiet) {
  try {
    const r = await fetch(`${versioned(a)}&offline=1`);   // with the app's own files inline
    if (!r.ok) throw new Error(`the server said ${r.status}`);
    const html = await r.text();
    const meta = { id: a.app_id, sha: a.sha256 || "", name: a.name, kind: a.kind, size: html.length, at: Date.now() };
    await offTx("readwrite", (st) => st.put({ ...meta, html }));
    OFF.meta[a.app_id] = meta;
    if (!quiet) St.toast(`“${a.name}” is saved on this phone: it opens even without a connection`, { icon: "download" });
  } catch (e) {
    if (!quiet) St.toast(`Couldn't save “${a.name}” for offline use (${e.message || e})`, { tone: "warn", icon: "warn" });
  }
  invalidate();
}
async function removeOffline(id) {
  try { await offTx("readwrite", (st) => st.delete(id)); } catch {}
  delete OFF.meta[id]; invalidate();
}
async function offlineHtml(id) { try { return (await offTx("readonly", (st) => st.get(id)))?.html || ""; } catch { return ""; } }
const isOffline = () => navigator.onLine === false || !S.connected;
/** Saved copies follow the app: a changed app is saved again in the background (while online). */
function refreshOffline() {
  if (isOffline()) return;
  for (const a of S.pxApps || []) {
    const m = OFF.meta[a.app_id];
    if (m && a.sha256 && m.sha !== a.sha256 && !m.updating && a.can_run) { m.updating = true; saveOffline(a, true); }
  }
}

// ------------------------------------------------------------------ Task Manager
const mb = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(0.1, b / 1e6).toFixed(b >= 1e8 ? 0 : 1)} MB`);
function estimate(win) {
  if (win.kind === "frame") {
    const m = W.mem[win.id];
    if (!m) return null;
    return { bytes: (m.heap || 2.5e6 + m.nodes * 1200) + m.canvas + m.img, m, exact: !!m.heap };
  }
  if (win.kind === "audio") return { bytes: 1.5e6 };
  const el = document.querySelector(`.pxo-win[data-win="${win.id}"] .pxo-win-body`);
  let n = 0, im = 0;
  if (el) { n = el.getElementsByTagName("*").length; for (const i of el.getElementsByTagName("img")) im += (i.naturalWidth || 0) * (i.naturalHeight || 0) * 4; }
  return { bytes: n * 1200 + im + 3e5 };
}
const kindLabel = (w) => (w.key.startsWith("app:") ? (w.offline ? "app (offline copy)" : "app") : w.key.startsWith("gen:") ? "PixelBro creation"
  : w.kind === "tab" ? "PixelBro screen" : w.kind === "folder" ? "folder" : w.kind === "image" ? "picture" : w.kind === "audio" ? "song" : "window");
/** Task Manager (Start, the PixelOS menu): every open window with roughly how much memory it holds, its
 *  frame rate and connections; tap to bring one to the front, End to close it. Redraws every 2 s while it's open. */
function windowsSheet() {
  W.start = false;
  openSheet((st) => {
    if (!st.timer) st.timer = setInterval(() => { if (!document.querySelector(".pxo-tasks")) { clearInterval(st.timer); return; } invalidate(); }, 2000);
    const rows = W.list.map((w) => ({ w, e: estimate(w) }));
    const total = rows.reduce((t, r) => t + (r.e?.bytes || 0), 0);
    const pm = performance.memory;
    return SheetFrame({ title: "Task Manager", cancel: "Done", children: h("div", { class: "pad stack pxo-tasks" },
      rows.length ? h("div", { class: "pxo-tm-head" }, h("b", null, mb(total)), ` in use by ${rows.length} window${rows.length === 1 ? "" : "s"}`,
        navigator.deviceMemory ? h("span", { class: "muted" }, ` · this phone has about ${navigator.deviceMemory} GB`) : null) : null,
      pm && rows.length ? h("div", { class: "muted small" }, `PixelBro's whole page: ${mb(pm.usedJSHeapSize)} of JavaScript memory`) : null,
      rows.length ? rows.sort((x, y) => (y.e?.bytes || 0) - (x.e?.bytes || 0)).map(({ w, e }) => h("div", { key: `tm${w.id}`, class: "pxo-tm-row tappable",
        onClick: () => { closeSheet(); w.min = false; focus(w); } },
        h("span", { class: "pxo-tm-ico" }, icon(w.ic || "game", 15)),
        h("div", { class: "pxo-tm-main" },
          h("div", { class: "pxo-tm-title" }, w.title),
          h("div", { class: "pxo-tm-bar" }, h("i", { style: { width: `${Math.max(2, Math.min(100, Math.round(((e?.bytes || 0) / Math.max(total, 1)) * 100)))}%` } })),
          h("div", { class: "muted small" }, [kindLabel(w), w.min ? "minimised" : w.id === W.focus ? "in front" : "open",
            e?.m ? `${e.m.fps} fps` : null, e && !e.exact ? "estimated" : null, w.net ? `${w.net} connection${w.net === 1 ? "" : "s"}` : null].filter(Boolean).join(" · "))),
        h("span", { class: "pxo-tm-mem" }, e ? mb(e.bytes) : "…"),
        h("button", { class: "pxo-tm-end", onClick: (ev) => { ev.stopPropagation(); haptic("tap"); closeWindow(w); } }, "End")))
        : h("div", { class: "muted center pad" }, "No windows open."),
      rows.length ? Button({ label: "Close all", kind: "glass", full: true, onClick: () => { W.list = []; W.focus = null; W.mem = {}; closeSheet(); } }) : null,
      rows.length ? h("div", { class: "muted small pxo-tm-foot" }, "Apps report their own memory where the phone allows it (Android); otherwise it's an estimate.") : null) });
  });
}

// ------------------------------------------------------------------ folders and the desktop's own menu
function newFolder(withItem) {
  const fid = `f${Date.now().toString(36)}`;
  const n = Object.keys(D.folders).length + 1;
  D.folders[fid] = { name: n === 1 ? "Folder" : `Folder ${n}`, items: withItem ? [withItem] : [] };
  saveD(); invalidate();
  return fid;
}
function moveToFolder(id, fid) {
  for (const f of Object.values(D.folders)) f.items = (f.items || []).filter((x) => x !== id);
  if (fid && D.folders[fid]) D.folders[fid].items.push(id);
  saveD(); haptic("tap"); invalidate();
}
function folderPicker(it) {
  const cur = inFolder(it.id);
  confirm({ title: `Move “${it.label}”`, actions: [
    ...Object.entries(D.folders).filter(([fid]) => fid !== cur).map(([fid, f]) => ({ label: `To ${f.name}`, run: () => moveToFolder(it.id, fid) })),
    { label: "To a new folder", run: () => newFolder(it.id) },
    cur ? { label: "Back to the desktop", run: () => moveToFolder(it.id, "") } : null,
  ].filter(Boolean) });
}
function openFolder(fid) {
  const f = D.folders[fid];
  if (f) openWindow({ key: `folder:${fid}`, kind: "folder", folder: fid, title: f.name, ic: "folder", w: 360, h: 360 });
}
function FolderView(win) {
  const f = D.folders[win.folder];
  if (!f) return h("div", { class: "muted center pad" }, "This folder was deleted.");
  win.title = f.name;
  const all = items();
  const list = (f.items || []).map((id) => all.find((x) => x.id === id)).filter(Boolean);
  return h("div", { class: "pxo-folder" }, list.length ? list.map((it) => h("div", { key: it.id, class: "pxo-icon in-folder",
    ...dragger(`fold${win.folder}${it.id}`, () => {}, () => {}, { threshold: 10, onTap: () => { haptic("tap"); it.open(); }, onLong: () => longPress(it) }) },
  h("div", { class: cls("pxo-icon-art", `pxo-t-${it.tone}`) }, artOf(it, 26)),
  h("div", { class: "pxo-icon-label" }, it.label)))
    : h("div", { class: "muted center pad" }, "Empty. Drag an icon onto this folder on the desktop, or long-press an icon › Move to folder."));
}
function folderMenu(fid) {
  const f = D.folders[fid];
  if (!f) return;
  confirm({ title: f.name, message: `${(f.items || []).length} item${(f.items || []).length === 1 ? "" : "s"}`, actions: [
    { label: "Open", run: () => openFolder(fid) },
    { label: "Rename", run: () => promptName(f.name, (v) => { f.name = v.slice(0, 40); saveD(); invalidate(); }) },
    { label: "Delete folder", tone: "danger", run: () => confirm({ title: `Delete “${f.name}”?`, message: "What's in it goes back on the desktop.",
      actions: [{ label: "Delete folder", tone: "danger", run: () => {
        delete D.folders[fid]; delete D.pos[`folder:${fid}`]; W.list.filter((w) => w.key === `folder:${fid}`).forEach(closeWindow); saveD(); invalidate();
      } }] }) },
  ] });
}
function promptName(value, run, o = {}) {
  openSheet((st) => SheetFrame({ title: o.title || "Rename folder", done: o.done || "Save", doneDisabled: !st.v.trim(),
    onDone: () => { closeSheet(); run(st.v.trim()); },
    children: h("div", { class: "pad" }, Field({ value: st.v, placeholder: o.placeholder || "Folder name", autofocus: true, onInput: (v) => { st.v = v; invalidate(); },
      onEnter: () => { if (st.v.trim()) { closeSheet(); run(st.v.trim()); } } })) }), { state: { v: value } });
}
/** Any picture in PixelBro's shared database as the desktop background: the gallery, pictures PixelBro made (and the
 *  posters of his games and songs), and pictures in the shared file library (only those this person may see; the server
 *  filters each list). Kept in this person's userspace. */
function backgroundSheet() {
  if (!S.galleryLoaded) St.loadGallery();
  openSheet(() => {
    const seen = new Set();
    const uniq = (list) => list.filter((p) => p.url && !seen.has(p.url) && seen.add(p.url));
    const groups = [
      ["Gallery", uniq((Array.isArray(S.images) ? S.images : []).map((i) => ({ id: i.image_id, url: i.url, alt: i.description || i.prompt || "Picture" })))],
      ["Made by PixelBro", uniq((S.creations || []).map((c) => ({ id: c.id, alt: c.title || "Picture",
        url: ["picture", "art", "gif"].includes(c.kind) ? c.url : c.poster_url }))) ],
      ["Files", uniq((S.files || []).filter((f) => f.media === "image").map((f) => ({ id: f.file_id, url: f.url, alt: f.filename || "Picture" })))],
    ].filter(([, list]) => list.length);
    // a picture opens the crop editor first (move and scale it, or show it whole); Set there makes it the background
    const pick = (u) => { closeSheet(); if (u) cropBackground(u); else setBackground(""); };
    return SheetFrame({ title: "Background", cancel: "Close", children: h("div", { class: "pad stack" },
      D.bg ? Button({ label: "Crop and resize this background", icon: "crop", kind: "glass", full: true, onClick: () => { closeSheet(); cropBackground(D.bg); } }) : null,
      D.bg ? Button({ label: "Use the default background", kind: "glass", full: true, onClick: () => pick("") }) : null,
      !S.galleryLoaded && !groups.length ? Row({ title: "Loading pictures…", right: Spinner(true) })
        : groups.length ? groups.map(([title, list]) => [h("div", { key: `h${title}`, class: "pxo-bg-head muted small" }, `${title} · ${list.length}`),
            h("div", { key: `g${title}`, class: "grid pxo-bg-grid" }, list.map((p) => h("div", { key: p.url, class: cls("grid-cell", D.bg === p.url && "picked"), onClick: () => pick(p.url) },
              Img({ src: p.url, alt: p.alt }))))])
        : h("div", { class: "muted center pad" }, "No pictures yet. Ask PixelBro to draw one, or add one to your files, then pick it here."),
      h("div", { class: "muted small" }, "Any picture you can see in PixelBro can be your background: tap one, then move and scale it. It's part of your own desktop, on every device you use.")) });
  }, { tall: true });
}

// ------------------------------------------------------------------ the background: crop and resize (2026-12-03, the user's request)
// Kept in this person's userspace as D.bg (the picture) and D.prefs.bgCrop = {u, iw, ih, cx, cy, z}: the picture point
// at the middle of the screen (fractions) and the zoom, 1 = just filling the screen. It's worked out again for each
// screen, so the same choice suits a phone, a tablet and either way round.
function setBackground(url, crop) {
  D.bg = url || "";
  const prefs = { ...(D.prefs || {}) };
  if (url && crop) prefs.bgCrop = { u: url, iw: crop.iw, ih: crop.ih, cx: +crop.cx.toFixed(4), cy: +crop.cy.toFixed(4), z: +crop.z.toFixed(4) };
  else delete prefs.bgCrop;
  D.prefs = prefs;
  saveD(); haptic("success"); invalidate();
}
const bgCrop = () => { const c = D.prefs?.bgCrop; return c && c.u === D.bg && c.iw > 0 && c.ih > 0 ? c : null; };
const screenSize = () => {
  const r = document.querySelector(".pxo")?.getBoundingClientRect();
  return r && r.width > 40 && r.height > 40 ? { sw: r.width, sh: r.height, ox: r.left, oy: r.top }
    : { sw: window.innerWidth || 390, sh: window.innerHeight || 800, ox: 0, oy: 0 };
};
/** Where the picture goes on a screen sw x sh: its drawn size and corner, kept so it covers the screen in every direction
 *  it's big enough for (and centred in any it isn't). */
function bgBox(c, sw, sh) {
  const cover = Math.max(sw / c.iw, sh / c.ih), sc = cover * (c.z || 1), dw = c.iw * sc, dh = c.ih * sc;
  let left = sw / 2 - (c.cx ?? 0.5) * dw, top = sh / 2 - (c.cy ?? 0.5) * dh;
  left = dw >= sw ? Math.min(0, Math.max(sw - dw, left)) : (sw - dw) / 2;
  top = dh >= sh ? Math.min(0, Math.max(sh - dh, top)) : (sh - dh) / 2;
  return { dw, dh, left, top, gap: dw < sw - 0.5 || dh < sh - 0.5 };
}
const cssUrl = (u) => `url("${String(u).replace(/["\\]/g, "")}")`;
function Wall() {
  if (!D.bg) return null;
  const c = bgCrop();
  if (!c) return h("div", { class: "pxo-wall", style: { "background-image": cssUrl(D.bg) } });   // fills the screen, centred
  const { sw, sh } = screenSize(), b = bgBox(c, sw, sh);
  return h("div", { class: "pxo-wall cropped" },
    b.gap ? h("i", { class: "pxo-wall-fill", style: { "background-image": cssUrl(D.bg) } }) : null,
    h("i", { class: "pxo-wall-pic", style: { "background-image": cssUrl(D.bg), left: `${b.left}px`, top: `${b.top}px`, width: `${b.dw}px`, height: `${b.dh}px` } }));
}

const CROP = { pts: new Map(), last: null };
function cropBackground(url) {
  if (!url) return;
  const c0 = D.prefs?.bgCrop?.u === url ? D.prefs.bgCrop : null;
  W.crop = { url, iw: 0, ih: 0, cx: c0?.cx ?? 0.5, cy: c0?.cy ?? 0.5, z: c0?.z ?? 1 };
  W.start = false; W.menu = null; CROP.pts.clear(); CROP.last = null;
  const img = new Image();
  img.onload = () => { if (W.crop?.url !== url) return; W.crop.iw = img.naturalWidth; W.crop.ih = img.naturalHeight; invalidate(); };
  img.onerror = () => { if (W.crop?.url !== url) return; W.crop = null; St.toast("That picture couldn't be loaded", { tone: "warn", icon: "warn" }); invalidate(); };
  img.src = url;
  invalidate();
}
const cropLimits = (c, sw, sh) => {
  const fit = Math.min(sw / c.iw, sh / c.ih) / Math.max(sw / c.iw, sh / c.ih);   // the zoom that shows the whole picture
  return { fit, min: Math.max(0.15, fit * 0.5), max: 5 };
};
/** Moves/zooms the picture in the editor: pan by dx, dy; zoom to z around the screen point (ax, ay). */
function cropMove(dx, dy, z, ax, ay) {
  const c = W.crop;
  if (!c || !c.iw) return;
  const { sw, sh } = screenSize(), lim = cropLimits(c, sw, sh), b = bgBox(c, sw, sh);
  const nz = Math.max(lim.min, Math.min(lim.max, z ?? c.z));
  const px = ((ax ?? sw / 2) - b.left) / b.dw, py = ((ay ?? sh / 2) - b.top) / b.dh;   // the picture point under the anchor
  const sc = Math.max(sw / c.iw, sh / c.ih) * nz, dw = c.iw * sc, dh = c.ih * sc;
  const left = (ax ?? sw / 2) - px * dw + dx, top = (ay ?? sh / 2) - py * dh + dy;
  c.z = nz; c.cx = (sw / 2 - left) / dw; c.cy = (sh / 2 - top) / dh;
  const nb = bgBox(c, sw, sh);   // clamped: keep the state where the picture really is
  c.cx = (sw / 2 - nb.left) / nb.dw; c.cy = (sh / 2 - nb.top) / nb.dh;
  paintCrop();
}
/** The editor's picture and slider straight on the page while dragging (no redraw of the whole desktop). */
function paintCrop() {
  const c = W.crop, el = document.querySelector(".pxo-crop-pic");
  if (!c || !el) return;
  const { sw, sh } = screenSize(), b = bgBox(c, sw, sh), lim = cropLimits(c, sw, sh);
  Object.assign(el.style, { left: `${b.left}px`, top: `${b.top}px`, width: `${b.dw}px`, height: `${b.dh}px` });
  const fill = document.querySelector(".pxo-crop-fill");
  if (fill) fill.style.opacity = b.gap ? "1" : "0";
  const range = document.querySelector(".pxo-crop-zoom");
  if (range) range.value = String(Math.round(1000 * Math.log(c.z / lim.min) / Math.log(lim.max / lim.min)));
  const pc = document.querySelector(".pxo-crop-pct");
  if (pc) setText(pc, `${Math.round(c.z * 100)}%`);
}
function cropGesture() {
  const p = [...CROP.pts.values()];
  if (!p.length) return null;
  if (p.length === 1) return { x: p[0].x, y: p[0].y, d: 0 };
  return { x: (p[0].x + p[1].x) / 2, y: (p[0].y + p[1].y) / 2, d: Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) };
}
function CropEditor() {
  const c = W.crop;
  if (!c) return null;
  const close = () => { W.crop = null; CROP.pts.clear(); invalidate(); };
  if (!c.iw) return h("div", { class: "pxo-crop" }, h("div", { class: "pxo-crop-loading" }, Spinner(), h("button", { class: "pxo-crop-btn", onClick: close }, "Cancel")));
  const { sw, sh } = screenSize(), b = bgBox(c, sw, sh), lim = cropLimits(c, sw, sh);
  const url = cssUrl(c.url);
  const at = (e) => { const o = screenSize(); return { x: e.clientX - o.ox, y: e.clientY - o.oy }; };
  const down = (e) => { try { e.currentTarget.setPointerCapture(e.pointerId); } catch {} CROP.pts.set(e.pointerId, at(e)); CROP.last = cropGesture(); };
  const move = (e) => {
    if (!CROP.pts.has(e.pointerId)) return;
    CROP.pts.set(e.pointerId, at(e));
    const g = cropGesture(), l = CROP.last;
    if (g && l) cropMove(g.x - l.x, g.y - l.y, l.d && g.d ? c.z * (g.d / l.d) : null, l.x, l.y);
    CROP.last = g;
  };
  const up = (e) => { CROP.pts.delete(e.pointerId); CROP.last = cropGesture(); };
  return h("div", { class: "pxo-crop" },
    h("div", { class: "pxo-crop-stage", onPointerdown: down, onPointermove: move, onPointerup: up, onPointercancel: up,
      onWheel: (e) => { e.preventDefault(); const p = at(e); cropMove(0, 0, c.z * Math.exp(-e.deltaY * 0.0015), p.x, p.y); } },
      h("i", { class: "pxo-crop-fill", style: { "background-image": url, opacity: b.gap ? "1" : "0" } }),
      h("i", { class: "pxo-crop-pic", style: { "background-image": url, left: `${b.left}px`, top: `${b.top}px`, width: `${b.dw}px`, height: `${b.dh}px` } }),
      h("div", { class: "pxo-crop-guide" }, h("i"), h("i"))),
    h("div", { class: "pxo-crop-top glass" }, h("b", null, "Move and scale"), h("span", null, "Drag to move · pinch or slide to resize")),
    h("div", { class: "pxo-crop-bar glass" },
      h("div", { class: "pxo-crop-row" },
        icon("image", 14),
        h("input", { class: "pxo-crop-zoom", type: "range", min: "0", max: "1000", step: "1",
          value: String(Math.round(1000 * Math.log(c.z / lim.min) / Math.log(lim.max / lim.min))),
          onInput: (e) => cropMove(0, 0, lim.min * Math.pow(lim.max / lim.min, Number(e.target.value) / 1000)) }),
        icon("image", 20),
        h("span", { class: "pxo-crop-pct" }, `${Math.round(c.z * 100)}%`)),
      h("div", { class: "pxo-crop-row" },
        h("button", { class: cls("pxo-crop-btn", Math.abs(c.z - 1) < 0.005 && "on"), onClick: () => { c.cx = 0.5; c.cy = 0.5; c.z = 1; haptic("tap"); invalidate(); } }, "Fill the screen"),
        h("button", { class: cls("pxo-crop-btn", Math.abs(c.z - lim.fit) < 0.005 && "on"), onClick: () => { c.cx = 0.5; c.cy = 0.5; c.z = lim.fit; haptic("tap"); invalidate(); } }, "Whole picture")),
      h("div", { class: "pxo-crop-row" },
        h("button", { class: "pxo-crop-btn", onClick: close }, "Cancel"),
        h("button", { class: "pxo-crop-btn primary", onClick: () => { const done = { ...c }; W.crop = null; setBackground(done.url, done); } }, "Set background"))));
}

/** Every icon on the desktop packed into the grid in reading order, with no gaps. */
function alignIcons() {
  const cols = Math.max(3, Math.floor((W.desk.w - 8) / CELL_W));
  const list = [...folderItems(), ...items()].filter(onDesktop);
  const placed = layout(list, cols).sort((a, b) => a.r - b.r || a.c - b.c);
  placed.forEach((p, i) => { D.pos[p.it.id] = [i % cols, Math.floor(i / cols)]; });
  saveD(); haptic("success"); invalidate();
}
function desktopMenu() {
  confirm({ title: "Desktop", actions: [
    { label: "New folder", run: () => { const fid = newFolder(); promptName(D.folders[fid].name, (v) => { D.folders[fid].name = v.slice(0, 40); saveD(); invalidate(); }); } },
    { label: "Align icons to grid", run: alignIcons },
    { label: "Change background…", run: backgroundSheet },
    D.bg ? { label: "Crop and resize background…", run: () => cropBackground(D.bg) } : null,
    D.bg ? { label: "Default background", run: () => setBackground("") } : null,
  ].filter(Boolean) });
}
// Long-pressing an empty part of the desktop (not an icon) opens its menu. Module-level, so re-renders don't lose it.
const deskPress = (() => {
  let t = null, start = null;
  const stop = () => { clearTimeout(t); start = null; };
  return {
    onPointerdown: (e) => {
      if (e.button > 0 || e.target.closest(".pxo-icon")) return;
      start = { x: e.clientX, y: e.clientY }; clearTimeout(t);
      t = setTimeout(() => { if (start) { start = null; haptic("soft"); desktopMenu(); } }, 550);
    },
    onPointermove: (e) => { if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > 10) stop(); },
    onPointerup: stop, onPointercancel: stop,
  };
})();

function closeWindow(win) {
  for (const id of Object.keys(HELD)) if (id.startsWith(`${win.id}:`)) delete HELD[id];
  delete W.mem[win.id];
  W.list = W.list.filter((w) => w !== win);
  if (W.focus === win.id) { const next = topWindow(); W.focus = next ? next.id : null; if (next?.kind === "tab") nav.tab = next.tab; }
  invalidate();
}
function minimize(win) {
  win.min = true;
  const next = topWindow(); W.focus = next ? next.id : null;
  if (next?.kind === "tab") nav.tab = next.tab;
  invalidate();
}
const topWindow = () => W.list.filter((w) => !w.min).sort((a, b) => b.z - a.z)[0] || null;
const focused = () => W.list.find((w) => w.id === W.focus && !w.min) || null;

function openTab(id) {
  const t = TABS.find((x) => x.id === id);
  if (!t) return;
  openWindow({ key: `tab:${id}`, kind: "tab", tab: id, title: t.title, ic: t.icon, max: true });
}
/** An item's picture: its poster, or its glyph. An app's own icon keeps the glyph underneath while it loads. */
function artOf(it, size) {
  const glyph = icon(it?.ic || "grid", size, { weight: 2 });
  if (!it?.poster) return glyph;
  return it.appIcon ? [glyph, Img({ src: it.poster, class: "over" })] : Img({ src: it.poster });
}
function openMusicWindow() {
  openWindow({ key: "sys:music", kind: "music", title: "Music", ic: "music", w: 420, h: 640 });
}
musicNav.pxo = openMusicWindow;
function openCreation(c, kind) {
  openWindow({ key: `gen:${c.id}`, kind, title: c.title || "PixelBro made this", ic: kind === "audio" ? "music" : kind === "image" ? "image" : "game",
    // games: the PixelOS play page (the same game plus the keyboard relay); pictures and songs: the file itself
    src: kind === "frame" ? withSaved(`/api/v1/pixelos/creations/${encodeURIComponent(c.id)}/run`, `gen:${c.id}`) : c.url,
    poster: c.poster_url, w: kind === "audio" ? 360 : 520, h: kind === "audio" ? 300 : undefined });
}
// ?pxos=1: the server only serves an app's page to the PixelOS desktop (apps never run outside it)
const versioned = (a) => `${a.run_url || `/api/v1/pixelos/apps/${a.app_id}/run`}?pxos=1${a.sha256 ? `&v=${a.sha256.slice(0, 10)}` : ""}`;
function openApp(a) {
  if (document.documentElement.dataset.mode && document.documentElement.dataset.mode !== "pixelos") return;   // PixelOS only
  const key = `app:${a.app_id}`;
  if (!a.offlineOnly && (a.editing || a.improve?.status === "working")) {
    St.toast(`PixelBro is changing “${a.name}” right now; it opens again as soon as that's done`, { tone: "warn", icon: "wand" });
    return;
  }
  if (a.status === "pending" && !a.offlineOnly) { St.toast(`“${a.name}” is still being security-checked by PixelBro's server`, { tone: "warn", icon: "shield" }); return; }
  if (OFF.meta[a.app_id] && (isOffline() || a.offlineOnly)) {   // no connection: the copy saved on this phone
    openWindow({ key, kind: "frame", title: a.name, ic: a.kind === "js" ? "code" : "globe", offline: a.app_id, src: withSaved("pxhost.html", key) });
    return;
  }
  if (a.status === "pending") { St.toast(`“${a.name}” is still being security-checked by PixelBro's server`, { tone: "warn", icon: "shield" }); return; }
  if (!a.can_run) { appInfo(a); return; }
  const go = () => openWindow({ key, kind: "frame", title: a.name, ic: a.kind === "js" ? "code" : "globe", sha: a.sha256 || "",
    src: withSaved(versioned(a), key) });
  if (a.status === "failed") {
    confirm({ title: `Open “${a.name}”?`, message: "It didn't pass the code check, so it may not work. It still runs locked in, with no access to PixelBro and the internet only through PixelBro's filtered connection.",
      actions: [{ label: "Open anyway", run: go }, { label: "Details", run: () => appInfo(a) }] });
    return;
  }
  if (a.status === "warning") {
    confirm({ title: `Open “${a.name}”?`, message: `${a.model_summary || "The security check found something worth a look."} It still runs locked in, with no access to PixelBro and the internet only through PixelBro's filtered connection.`,
      actions: [{ label: "Open anyway", run: go }, { label: "Details", run: () => appInfo(a) }] });
    return;
  }
  go();
}

// ------------------------------------------------------------------ dragging (pointer events, captured so frames can't steal them)
// The state lives outside the render (keyed), because live events re-render the app every few seconds mid-drag.
const DRAGS = {};
/** Keeps a press's pointer on this element (never fatal: some pointers can't be captured). */
const capture = (e) => { try { e.currentTarget.setPointerCapture(e.pointerId); } catch {} };
function dragger(key, onMove, onEnd, { threshold = 0, onTap, onLong } = {}) {
  const s = DRAGS[key] || (DRAGS[key] = { start: null, moved: false, timer: null, long: false, base: null });
  Object.assign(s, { onMove, onEnd, onTap, onLong, threshold });
  const reset = () => { clearTimeout(s.timer); s.start = null; s.base = null; document.documentElement.classList.remove("pxo-dragging"); };
  return {
    onPointerdown: (e) => {
      if (e.button > 0) return;
      s.start = { x: e.clientX, y: e.clientY }; s.base = null; s.long = false;
      s.moved = s.threshold === 0;
      capture(e);
      if (s.onLong) s.timer = setTimeout(() => { if (!s.moved && s.start) { s.long = true; haptic("soft"); s.onLong(); } }, 550);
      if (s.moved) document.documentElement.classList.add("pxo-dragging");
    },
    onPointermove: (e) => {
      if (!s.start || s.long) return;
      const dx = e.clientX - s.start.x, dy = e.clientY - s.start.y;
      if (!s.moved && Math.hypot(dx, dy) > s.threshold) { s.moved = true; clearTimeout(s.timer); document.documentElement.classList.add("pxo-dragging"); }
      if (s.moved) s.onMove(dx, dy, e, s);
    },
    onPointerup: (e) => {
      if (!s.start) return;
      const moved = s.moved, long = s.long;
      reset();
      if (long) return;
      if (moved) s.onEnd(e, s); else if (s.onTap) s.onTap(e);
    },
    onPointercancel: () => { reset(); W.dragIcon = null; invalidate(); },
  };
}

function Window(win, renderTab) {
  let body;
  if (win.kind === "tab") body = renderTab(win.tab);
  else if (win.kind === "frame") {
    // Sandboxed, blank origin: the page can't reach this app, the bridge or PixelBro's login; the server adds a
    // no-network policy to imported apps (and the app shells sandbox every page PixelBro serves)
    win.pad ??= touchFirst();
    const live = win.key?.startsWith("app:") && !win.offline ? S.pxApps.find((x) => `app:${x.app_id}` === win.key) : null;
    if (live && (live.editing || live.improve?.status === "working")) {
      // Being changed (by anyone): nobody uses it until it's done; it reloads with the new version afterwards
      const pr = iconProgress({ app: live });
      return WindowShell(win, renderTab, h("div", { class: "pxo-changing" },
        h("div", { class: "pxo-changing-ring" }, pr?.p == null ? h("i", { class: "pxo-prog-spin" })
          : h("i", { class: "pxo-prog-pie", style: { "--p": `${Math.round(pr.p * 1000) / 10}%` } })),
        h("div", { class: "pxo-changing-title" }, live.improve?.status === "working" ? "PixelBro is fixing this app" : "PixelBro is changing this app"),
        h("div", { class: "muted small" }, pr?.p == null ? "Working on it…" : `${Math.round(pr.p * 100)}% · it opens again with the new version as soon as it's done`)));
    }
    // Changed by PixelBro (or undone) while open: load the new version
    const app = win.key?.startsWith("app:") && !win.offline ? S.pxApps.find((x) => `app:${x.app_id}` === win.key) : null;
    if (app && app.sha256 && win.sha && app.sha256 !== win.sha) { win.sha = app.sha256; win.src = withSaved(versioned(app), win.key); win.title = app.name; }
    body = [h("iframe", { key: `f${win.id}`, class: "pxo-frame", src: win.src, sandbox: "allow-scripts allow-pointer-lock",
      referrerpolicy: "no-referrer", allow: "autoplay", title: win.title, onLoad: () => { if (W.focus === win.id) focusFrame(win); } }),
      win.pad ? KeyPad(win) : null];
  } else if (win.kind === "web") {
    // No scripts at all (sandbox without allow-scripts): following links inside it stays in the protected reader
    body = h("iframe", { key: `f${win.id}`, class: "pxo-frame pxo-web", src: win.src, sandbox: "", referrerpolicy: "no-referrer",
      allow: "autoplay", title: win.title });
  } else if (win.kind === "fixlib") body = FixLibView(win);
  else if (win.kind === "music") body = h("div", { class: "pxo-music" }, h("div", { class: "content" }, MusicBody(win.st || (win.st = {}))));
  else if (win.kind === "folder") body = FolderView(win);
  else if (win.kind === "image") body = h("div", { class: "pxo-media" }, Img({ src: win.src, fit: "contain" }));
  else body = h("div", { class: "pxo-media pad" }, win.poster ? Img({ src: win.poster, class: "rounded-img" }) : null, Audio({ src: win.src, title: win.title }));
  return WindowShell(win, renderTab, body);
}

function WindowShell(win, renderTab, body) {
  const d = W.desk, isFocus = W.focus === win.id;
  const box = win.max ? { left: "0px", top: "0px", width: `${d.w}px`, height: `${d.h}px` }
    : { left: `${win.x}px`, top: `${win.y}px`, width: `${win.w}px`, height: `${win.h}px` };
  const move = dragger(`move${win.id}`, (dx, dy, e, s) => {
    if (win.max) return;
    s.base ??= { x: win.x, y: win.y };
    win.x = Math.max(0, Math.min(d.w - win.w, s.base.x + dx));
    win.y = Math.max(0, Math.min(d.h - win.h, s.base.y + dy));
    const el = e.currentTarget.closest(".pxo-win");
    if (el) { el.style.left = `${win.x}px`; el.style.top = `${win.y}px`; }
  }, () => invalidate(), { threshold: 4, onTap: () => {} });
  const resize = dragger(`size${win.id}`, (dx, dy, e, s) => {
    s.base ??= { w: win.w, h: win.h };
    win.w = Math.max(Math.min(200, d.w), Math.min(d.w - win.x, s.base.w + dx));
    win.h = Math.max(Math.min(150, d.h), Math.min(d.h - win.y, s.base.h + dy));
    const el = e.currentTarget.closest(".pxo-win");
    if (el) { el.style.width = `${win.w}px`; el.style.height = `${win.h}px`; }
  }, () => invalidate());
  return h("div", { key: `w${win.id}`, "data-win": String(win.id), class: cls("pxo-win", isFocus && "focus", win.max && "max", win.min && "min", `kind-${win.kind}`, win.pad && "with-pad"),
    style: { ...box, "z-index": String(win.z), display: win.min ? "none" : "flex" },
    onPointerdown: () => { if (W.focus !== win.id || nav.tab !== win.tab) focus(win); } },
  // macOS-style title bar: close, minimise and zoom lights on the left, the title in the middle, the keypad toggle on the right
  h("div", { class: "pxo-titlebar", ...move, onDblclick: () => { win.max = !win.max; invalidate(); } },
    h("div", { class: "pxo-lights", onPointerdown: (e) => e.stopPropagation() },
      h("button", { class: "pxo-light close", "aria-label": "Close", onClick: (e) => { e.stopPropagation(); haptic("tap"); closeWindow(win); } }, h("i")),
      h("button", { class: "pxo-light min", "aria-label": "Minimise", onClick: (e) => { e.stopPropagation(); haptic("tap"); minimize(win); } }, h("i")),
      h("button", { class: "pxo-light zoom", "aria-label": win.max ? "Restore" : "Zoom", onClick: (e) => { e.stopPropagation(); haptic("tap"); win.max = !win.max; invalidate(); } }, h("i"))),
    h("span", { class: "pxo-tb-title" }, h("span", { class: "pxo-tb-ico" }, icon(win.ic || "game", 13, { weight: 2.2 })), h("span", { class: "pxo-tb-text" }, win.title)),
    h("div", { class: "pxo-tb-right" },
      win.kind === "frame" ? h("button", { class: cls("pxo-tb-btn", win.pad && "on"), "aria-label": win.pad ? "Hide controls" : "Show controls",
        onPointerdown: (e) => e.stopPropagation(), onClick: (e) => { e.stopPropagation(); win.pad = !win.pad; haptic("tap"); invalidate(() => focusFrame(win)); } }, h("i", { class: "pxo-glyph-pad" })) : null)),
  h("div", { class: "pxo-win-body" }, body),
  win.max ? null : h("div", { class: "pxo-resize", ...resize }));
}


// ------------------------------------------------------------------ desktop icons
function layout(list, cols) {
  const taken = new Map(), placed = [];
  const free = () => { for (let i = 0; ; i++) { const c = i % cols, r = Math.floor(i / cols); if (!taken.has(`${c},${r}`)) return [c, r]; } };
  let changed = false;
  for (const it of list) {
    let p = D.pos[it.id];
    if (!Array.isArray(p) || p[0] >= cols || p[0] < 0 || p[1] < 0 || taken.has(`${p[0]},${p[1]}`)) { p = free(); D.pos[it.id] = p; changed = true; }
    taken.set(`${p[0]},${p[1]}`, it.id);
    placed.push({ it, c: p[0], r: p[1] });
  }
  if (changed) saveD(true);   // placing new icons is the phone's own bookkeeping, not a change to sync
  return placed;
}

// ------------------------------------------------------------------ progress on icons (like iOS while an app installs)
/** How far a job has got: its reported progress (part X of Y) or, between updates, its estimate moving with the clock. */
function jobProgress(j) {
  if (!j) return null;
  if (j.eta && j.status === "working" && j.estimate_sec) {   // the server's time-left runner: same numbers as the countdown
    const since = j._got ? (Date.now() - j._got) / 1000 : 0;
    return Math.min(0.99, ((j.elapsed_sec || 0) + since) / j.estimate_sec);
  }
  if (j.fraction != null) {   // the last real milestone, moving toward the next at this job's own pace, never past it
    const since = j._got ? (Date.now() - j._got) / 1000 : 0;
    const to = j.fraction_to ?? j.fraction, est = j.step_sec || 30;
    return j.fraction + (to - j.fraction) * Math.min(0.92, Math.max(0, ((j.step_elapsed || 0) + since) / est));
  }
  const since = j._got ? (Date.now() - j._got) / 1000 : 0;
  return j.status === "working" && j.estimate_sec ? Math.min(0.97, ((j.elapsed_sec || 0) + since) / j.estimate_sec) : j.progress ?? null;
}
/** {label, p (0..1, or null while it can't be measured)} for an icon whose app is being built, changed, fixed or checked. */
function iconProgress(it) {
  if (it.building) return { label: "Building…", p: jobProgress(it.job) };
  const a = it.app;
  if (!a || a.offlineOnly) return null;
  const job = a.job_id ? (S.jobs || []).find((j) => j.id === a.job_id) : null;
  if (a.editing || a.improve?.status === "working") return { label: a.improve?.status === "working" ? "Fixing…" : "Changing…", p: jobProgress(job) };
  if (a.status === "pending") return { label: "Checking…", p: null };
  return null;
}
/** Apps this person is building right now, as placeholder icons until the app itself arrives. */
function buildingItems() {
  const me = S.session?.profile_id;
  return (S.jobs || []).filter((j) => j.kind === "pixelos" && /^Building /.test(j.title || "") && (j.status === "working" || j.status === "queued")
    && (!me || j.profile_id === me)).map((j) => ({ id: `build:${j.id}`, label: j.title.replace(/^Building /, "") || "New app", ic: "wand",
    tone: "violet", desk: true, building: true, job: j, open: () => St.toast(`PixelBro is still building “${j.title.replace(/^Building /, "")}”: ${j.stage || "working on it"}`, { icon: "wand" }) }));
}

function DeskIcon({ it, c, r, cols, area }) {
  const dragging = W.dragIcon && W.dragIcon.id === it.id;
  const style = { left: `${c * CELL_W}px`, top: `${r * CELL_H}px` };
  if (dragging) { style.transform = `translate(${W.dragIcon.dx}px, ${W.dragIcon.dy}px) scale(1.08)`; style["z-index"] = "5"; }
  const drag = dragger(`icon${it.id}`, (dx, dy, e) => {
    W.dragIcon = { id: it.id, dx, dy };
    const el = e.currentTarget;
    el.style.transform = `translate(${dx}px, ${dy}px) scale(1.08)`; el.style.zIndex = "5"; el.classList.add("lifted");
  }, (e) => {
    const box = area().getBoundingClientRect(), sc = area().scrollTop;
    const nc = Math.max(0, Math.min(cols - 1, Math.floor((e.clientX - box.left) / CELL_W)));
    const nr = Math.max(0, Math.floor((e.clientY - box.top + sc) / CELL_H));
    const other = Object.entries(D.pos).find(([id, p]) => id !== it.id && p[0] === nc && p[1] === nr);
    if (other && other[0].startsWith("folder:") && !it.folder && D.folders[other[0].slice(7)]) {   // dropped on a folder: in it goes
      W.dragIcon = null; moveToFolder(it.id, other[0].slice(7)); return;
    }
    if (other) D.pos[other[0]] = [c, r];  // swap with whatever was there
    D.pos[it.id] = [nc, nr];
    W.dragIcon = null; saveD(); haptic("tap"); invalidate();
  }, { threshold: 8, onTap: () => { haptic("tap"); it.open(); }, onLong: () => (it.folder ? folderMenu(it.folder) : longPress(it)) });
  const prog = iconProgress(it);
  const badge = prog ? null : it.status === "pending" ? h("span", { class: "pxo-badge wait" }, Spinner(true))
    : it.status === "warning" ? h("span", { class: "pxo-badge warn" }, "!") : it.status === "blocked" ? h("span", { class: "pxo-badge bad" }, icon("x", 10, { weight: 3 }))
    : it.status === "error" ? h("span", { class: "pxo-badge warn" }, "?") : it.status === "failed" ? h("span", { class: "pxo-badge bad" }, "!")
    : it.app?.improve?.status === "working" || it.app?.editing ? h("span", { class: "pxo-badge wait" }, Spinner(true)) : null;
  return h("div", { key: it.id, class: cls("pxo-icon", dragging && "lifted", prog && "busy"), style, ...drag },
    h("div", { class: cls("pxo-icon-art", `pxo-t-${it.tone}`) }, artOf(it, 26), badge,
      it.offline && !prog ? h("span", { class: "pxo-badge off", title: "Saved for offline use" }, icon("download", 9, { weight: 3 })) : null,
      prog ? h("span", { class: "pxo-prog" }, prog.p == null ? h("i", { class: "pxo-prog-spin" })
        : h("i", { class: "pxo-prog-pie", style: { "--p": `${Math.round(prog.p * 1000) / 10}%` } })) : null),
    h("div", { class: "pxo-icon-label" }, prog ? prog.label : it.label));
}

function Today() {
  const now = new Date();
  const open = (S.tasks || []).filter((t) => !t.completed).length;
  const busy = (S.jobs || []).filter((j) => j.status === "working" || j.status === "queued").length;
  return h("div", { class: "pxo-today" },
    h("div", { class: "pxo-today-time" }, now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })),
    h("div", { class: "pxo-today-side" },
      h("div", { class: "pxo-today-date" }, now.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" })),
      h("div", { class: "pxo-today-row" }, h("i", { class: cls("pxo-dot", S.connected ? "on" : "off") }), S.connected ? "PixelBro online" : "Reconnecting…"),
      h("div", { class: "pxo-today-row muted" }, `${open} open task${open === 1 ? "" : "s"}${busy ? ` · ${busy} job${busy === 1 ? "" : "s"} running` : ""}`)));
}

// ------------------------------------------------------------------ Start menu (laid out like Windows 11, in glass)
// Search on top, pinned apps in a grid, recent chats and creations under "Recommended", the person and power at the
// bottom. "All apps" lists everything A to Z. It opens above the dock's Start button and closes on any outside tap.
function closeStart() { W.start = false; W.startQ = ""; W.startView = "home"; }
function openAppearance() { closeStart(); openTab("settings"); push("appearance"); }   // openTab points nav at that window
function openChatWindow(id) { closeStart(); openTab("chats"); push("chat", { id }); }
function showDesktop() { W.list.forEach((w) => (w.min = true)); W.focus = null; closeStart(); W.menu = null; invalidate(); }
function leavePixelOS() {
  confirm({ title: "Leave PixelOS?", message: "The app goes back to its usual tabs. Your desktop stays as you left it.",
    actions: [{ label: "Use the standard layout", run: () => { closeStart(); setMode("standard"); } }] });
}
/** Start's own entries (not apps): what the old honeycomb's System group had, plus import and build. */
function startExtras() {
  return [
    { id: "x:import", label: "Import app", ic: "plus", tone: "teal", group: "Tools", open: () => { closeStart(); importSheet(); } },
    { id: "x:build", label: "Build an app", ic: "wand", tone: "violet", group: "Tools", open: () => { closeStart(); buildSheet(); } },
    { id: "x:taskman", label: "Task Manager", ic: "activity", tone: "green", group: "Tools", open: () => { closeStart(); windowsSheet(); } },
    { id: "x:appearance", label: "Appearance", ic: "eye", tone: "orange", group: "Tools", open: openAppearance },
  ];
}
function startArt(it, size = 22) {
  return h("span", { class: cls("pxo-sm-art", `pxo-t-${it.tone || "blue"}`) }, artOf(it, size),
    it.status && it.status !== "safe" ? h("span", { class: cls("pxo-badge", it.status === "blocked" || it.status === "failed" ? "bad" : "warn") },
      it.status === "blocked" ? "×" : it.status === "pending" ? "…" : "!") : null);
}
function startRecent() {
  const chats = [...(S.chats || [])].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0)).slice(0, 4)
    .map((c) => ({ key: `c${c.chat_id}`, t: c.updated_at || 0, title: c.title || "Chat", sub: ago(c.updated_at) || "Chat",
      art: h("span", { class: "pxo-sm-art pxo-sm-emoji" }, c.icon || "💬"), open: () => openChatWindow(c.chat_id) }));
  const made = items().filter((it) => it.id.startsWith("gen:")).slice(0, 3).map((it) => {
    const c = (S.creations || []).find((x) => `gen:${x.id}` === it.id) || {};
    return { key: it.id, t: c.created_at || 0, title: it.label, sub: c.created_at ? `Made ${ago(c.created_at)}` : "Made by PixelBro", art: startArt(it, 18),
      open: () => { closeStart(); it.open(); } };
  });
  return [...chats, ...made].sort((x, y) => y.t - x.t).slice(0, 6);
}
function StartMenu() {
  const all = items(), extras = startExtras();
  const q = (W.startQ || "").trim().toLowerCase();
  const tap = (it) => () => { haptic("tap"); const run = it.open; closeStart(); invalidate(); run(); };
  const tile = (it) => h("button", { key: `p${it.id}`, class: "pxo-sm-tile",
    ...dragger(`sm${it.id}`, () => {}, () => {}, { threshold: 10, onTap: tap(it), onLong: it.id.startsWith("x:") ? undefined : () => longPress(it) }) },
  startArt(it), h("span", { class: "pxo-sm-label" }, it.label));
  const row = (key, art, title, sub, run, onLong) => h("button", { key, class: "pxo-sm-row",
    ...dragger(`smr${key}`, () => {}, () => {}, { threshold: 10, onTap: () => { haptic("tap"); run(); invalidate(); }, onLong }) },
  art, h("span", { class: "pxo-sm-row-main" }, h("span", { class: "pxo-sm-row-title" }, title), sub ? h("span", { class: "pxo-sm-row-sub" }, sub) : null));
  let body, best = null;
  if (q) {   // search: apps, Start's tools and chats
    const hit = (t) => String(t || "").toLowerCase().includes(q);
    const apps = [...all, ...extras].filter((it) => hit(it.label));
    const chats = (S.chats || []).filter((c) => hit(c.title)).slice(0, 8);
    best = apps[0] ? () => { closeStart(); apps[0].open(); } : chats[0] ? () => openChatWindow(chats[0].chat_id) : null;
    body = h("div", { class: "pxo-sm-section" },
      h("div", { class: "pxo-sm-head" }, h("span", null, apps.length || chats.length ? "Best matches" : `Nothing found for “${W.startQ.trim()}”`)),
      h("div", { class: "pxo-sm-list" },
        apps.slice(0, 12).map((it) => row(`s${it.id}`, startArt(it, 18), it.label, it.group || "", () => { closeStart(); it.open(); })),
        chats.map((c) => row(`sc${c.chat_id}`, h("span", { class: "pxo-sm-art pxo-sm-emoji" }, c.icon || "💬"), c.title || "Chat", "Chat", () => openChatWindow(c.chat_id)))));
  } else if (W.startView === "all") {   // every app, A to Z
    const list = [...all, ...extras].sort((x, y) => x.label.localeCompare(y.label, undefined, { sensitivity: "base" }));
    let letter = "";
    body = h("div", { class: "pxo-sm-section" },
      h("div", { class: "pxo-sm-head" }, h("span", null, "All apps"),
        h("button", { class: "pxo-sm-more", onClick: () => { W.startView = "home"; invalidate(); } }, icon("back", 13, { weight: 2.6 }), "Back")),
      h("div", { class: "pxo-sm-list" }, list.map((it) => {
        const L = (it.label[0] || "#").toUpperCase(), head = L !== letter ? (letter = L, h("div", { key: `L${L}`, class: "pxo-sm-letter" }, L)) : null;
        return [head, row(`a${it.id}`, startArt(it, 18), it.label, it.group || "", () => { closeStart(); it.open(); }, it.id.startsWith("x:") ? undefined : () => longPress(it))];
      })));
  } else {
    const pinned = [...all.filter((it) => it.desk), ...extras.slice(0, 2)];
    const recent = startRecent();
    body = [
      h("div", { key: "pin", class: "pxo-sm-section" },
        h("div", { class: "pxo-sm-head" }, h("span", null, "Pinned"),
          h("button", { class: "pxo-sm-more", onClick: () => { W.startView = "all"; invalidate(); } }, "All apps", icon("next", 13, { weight: 2.6 }))),
        h("div", { class: "pxo-sm-grid" }, pinned.map(tile))),
      h("div", { key: "rec", class: "pxo-sm-section" },
        h("div", { class: "pxo-sm-head" }, h("span", null, "Recommended")),
        recent.length ? h("div", { class: "pxo-sm-rec" }, recent.map((r) => row(r.key, r.art, r.title, r.sub, r.open)))
          : h("div", { class: "pxo-sm-empty" }, "Your recent chats and things PixelBro makes show up here.")),
    ];
  }
  const me = S.session?.active_profile?.display_name || S.session?.device_name || "You";
  return h("div", { class: "pxo-start", onClick: (e) => { if (e.target.classList.contains("pxo-start")) { closeStart(); invalidate(); } } },
    h("div", { class: "pxo-start-panel", role: "dialog", "aria-label": "Start" },
      h("div", { class: "pxo-sm-search" }, icon("search", 16, { weight: 2.4 }),
        h("input", { class: "pxo-sm-input", type: "search", value: W.startQ || "", placeholder: "Search apps, chats and settings", autocapitalize: "off",
          onInput: (e) => { W.startQ = e.target.value; invalidate(); },
          onKeydown: (e) => {
            if (e.key === "Escape") { closeStart(); invalidate(); }
            if (e.key === "Enter" && best) { e.preventDefault(); haptic("tap"); best(); invalidate(); }
          } })),
      h("div", { class: "pxo-start-scroll" }, body),
      h("div", { class: "pxo-sm-foot" },
        h("button", { class: "pxo-sm-me", onClick: () => { closeStart(); openTab("settings"); } },
          h("span", { class: "pxo-sm-avatar" }, (me.trim()[0] || "?").toUpperCase()), h("span", { class: "pxo-sm-me-name" }, me)),
        h("span", { class: "grow" }),
        h("button", { class: "pxo-sm-icon", "aria-label": "Settings", title: "Settings", onClick: () => { closeStart(); openTab("settings"); } }, icon("dial", 18, { weight: 2.1 })),
        h("button", { class: "pxo-sm-icon", "aria-label": "Leave PixelOS", title: "Leave PixelOS", onClick: () => leavePixelOS() }, icon("power", 18, { weight: 2.2 })))));
}

// ------------------------------------------------------------------ menu bar (macOS): PixelBro menu, the front app's menu, status, clock
function toggleMenu(which) { haptic("tap"); W.menu = W.menu === which ? null : which; closeStart(); invalidate(); }
function MenuDrop(f) {
  const item = (label, run, o = {}) => h("button", { key: label, class: cls("pxo-md-item", o.danger && "danger"), disabled: o.disabled,
    onClick: () => { haptic("tap"); W.menu = null; invalidate(); run(); } }, h("span", null, label), o.hint ? h("span", { class: "pxo-md-hint" }, o.hint) : null);
  const sep = (k) => h("div", { key: k, class: "pxo-md-sep" });
  let list;
  if (W.menu === "app" && f) {
    const app = f.key.startsWith("app:") ? (S.pxApps || []).find((x) => `app:${x.app_id}` === f.key) : null;
    list = [
      h("div", { key: "t", class: "pxo-md-title" }, f.title),
      item("Minimise", () => minimize(f)),
      item(f.max ? "Restore size" : "Zoom to fill", () => { f.max = !f.max; focus(f); }),
      f.kind === "frame" ? item(f.pad ? "Hide game controls" : "Show game controls", () => { f.pad = !f.pad; invalidate(() => focusFrame(f)); }) : null,
      app ? item("App details…", () => appInfo(app)) : null,
      sep("s1"),
      item("Close window", () => closeWindow(f), { danger: true }),
    ];
  } else if (W.menu === "music") {
    const song = musicCurrent();
    list = [
      h("div", { key: "t", class: "pxo-md-title" }, song ? song.title : "Music"),
      song ? item(MP.playing ? "Pause" : "Play", musicToggle) : null,
      song ? item("Next song", () => musicNext()) : null,
      song ? item("Previous song", musicPrev) : null,
      song ? sep("s1") : null,
      item("Open Music", openMusicWindow),
    ];
  } else {
    list = [
      h("div", { key: "t", class: "pxo-md-title" }, "PixelOS"),
      item("Show desktop", showDesktop),
      item("Task Manager…", windowsSheet, { hint: W.list.length ? `${W.list.length} open` : "" }),
      item("Align icons", alignIcons),
      item("Change background…", backgroundSheet),
      D.bg ? item("Crop and resize background…", () => cropBackground(D.bg)) : null,
      item("Appearance…", openAppearance),
      sep("s1"),
      item("Leave PixelOS…", leavePixelOS),
    ];
  }
  return [h("div", { key: "catch", class: "pxo-menu-catch", onPointerdown: () => { W.menu = null; invalidate(); } }),
    h("div", { key: "drop", class: cls("pxo-menu-drop", W.menu === "app" && "for-app", W.menu === "music" && "for-music") }, list)];
}
function MenuBar() {
  const f = focused(), now = new Date();
  const busy = (S.jobs || []).filter((j) => j.status === "working" || j.status === "queued").length;
  return h("header", { class: "pxo-menubar" },
    h("button", { class: cls("pxo-mb-logo", W.menu === "sys" && "on"), "aria-label": "PixelOS menu", onClick: () => toggleMenu("sys") }, Orb({ size: 18 })),
    h("button", { class: cls("pxo-mb-app", W.menu === "app" && "on"), onClick: () => toggleMenu(f ? "app" : "sys") }, f ? f.title : "Desktop"),
    h("span", { class: "grow" }),
    musicCurrent() ? h("button", { class: cls("pxo-mb-music", W.menu === "music" && "on", MP.playing && "playing"), "aria-label": `Music: ${musicCurrent().title}`,
      onClick: () => toggleMenu("music") }, icon("music", 13, { weight: 2.3 }), h("span", { class: "pxo-mb-music-title" }, musicCurrent().title)) : null,
    busy ? h("span", { class: "pxo-mb-status", title: `${busy} job${busy === 1 ? "" : "s"} running` }, Spinner(true), h("span", null, String(busy))) : null,
    h("span", { class: cls("pxo-mb-net", S.connected ? "on" : "off"), title: S.connected ? "PixelBro online" : "Reconnecting…" },
      icon(S.connected ? "globe" : "offline", 14, { weight: 2.2 })),
    h("span", { class: "pxo-mb-clock" }, `${now.toLocaleDateString([], { weekday: "short" })} ${now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`),
    W.menu ? MenuDrop(f) : null);
}

// ------------------------------------------------------------------ the dock (macOS): pinned apps and every open window, Start on its left
const DOCK_DEFAULT = [...TABS.map((t) => `tab:${t.id}`), "sys:music"];
const dockPins = () => (Array.isArray(D.prefs?.dock) ? D.prefs.dock.filter((x) => typeof x === "string") : DOCK_DEFAULT);
const isPinned = (id) => dockPins().includes(id);
function setPinned(id, on) {
  const list = dockPins().filter((x) => x !== id);
  if (on) list.push(id);
  D.prefs = { ...(D.prefs || {}), dock: list.slice(0, 20) };
  saveD(); haptic("tap"); invalidate();
}
/** The dock's spots: pinned apps first (with their window when open), then every other open window. */
function dockEntries() {
  const byId = new Map([...folderItems(), ...items()].map((it) => [it.id, it]));
  const out = dockPins().map((id) => byId.get(id)).filter(Boolean).map((it) => ({ id: it.id, it, w: W.list.find((w) => w.key === it.id) || null }));
  for (const w of W.list) if (!out.some((e) => e.id === w.key)) out.push({ id: w.key, it: byId.get(w.key) || null, w, extra: true });
  return out;
}
function dockTap(e) {
  const w = e.w;
  if (!w) { e.it && e.it.open(); return; }
  if (w.min) { w.min = false; fit(w, measureDesk()); focus(w); return; }
  if (W.focus === w.id) { minimize(w); return; }   // tapping the app in front tucks it away, like a taskbar
  focus(w);
}
function dockMenu(e) {
  const w = e.w, title = e.it?.label || w?.title || "App";
  confirm({ title, actions: [
    !w && e.it ? { label: "Open", run: () => e.it.open() } : null,
    w && w.min ? { label: "Show", run: () => { w.min = false; fit(w, measureDesk()); focus(w); } } : null,
    w && !w.min ? { label: "Minimise", run: () => minimize(w) } : null,
    w ? { label: w.max ? "Restore size" : "Zoom to fill", run: () => { w.min = false; w.max = !w.max; focus(w); } } : null,
    e.it ? (isPinned(e.id) ? { label: "Remove from Dock", run: () => setPinned(e.id, false) } : { label: "Keep in Dock", run: () => setPinned(e.id, true) }) : null,
    w ? { label: "Close window", tone: "danger", run: () => closeWindow(w) } : null,
  ].filter(Boolean) });
}
function Dock() {
  const entries = dockEntries();
  const pinned = entries.filter((e) => !e.extra), extra = entries.filter((e) => e.extra);
  const tile = (e) => {
    const w = e.w, front = !!w && !w.min && W.focus === w.id, label = e.it?.label || w?.title || "App";
    const tone = e.it?.tone || (w?.kind === "web" ? "blue" : "teal");
    return h("button", { key: `d${e.id}`, class: cls("pxo-dock-item", w && "open", front && "front", w?.min && "minimised"), title: label, "aria-label": label,
      ...dragger(`dock${e.id}`, () => {}, () => {}, { threshold: 12, onTap: () => { haptic("tap"); closeStart(); W.menu = null; dockTap(e); }, onLong: () => dockMenu(e) }) },
    h("span", { class: cls("pxo-dock-art", `pxo-t-${tone}`) }, artOf(e.it || { ic: w?.ic }, 21)),
    h("i", { class: "pxo-dock-dot" }));
  };
  // Like macOS, the icons shrink as more windows open so the whole dock stays on screen (it scrolls only past that)
  const room = Math.min(window.innerWidth || 390, 760) - 16 - 128 - (extra.length ? 8 : 0);
  const size = Math.max(34, Math.min(46, Math.floor((room + 2) / Math.max(1, entries.length)) - 2));
  return h("footer", { class: "pxo-dockbar" },
    h("nav", { class: "pxo-dock", "aria-label": "Dock", style: { "--dock-item": `${size}px` } },
      h("button", { class: cls("pxo-dock-item pxo-start-btn", W.start && "front"), "aria-label": "Start", title: "Start",
        onClick: () => { haptic("tap"); W.menu = null; const was = W.start; closeStart(); W.start = !was; invalidate(); } }, Orb({ size: 30 })),
      h("span", { class: "pxo-dock-sep" }),
      h("div", { class: "pxo-dock-apps" }, pinned.map(tile), extra.length ? h("span", { key: "sepx", class: "pxo-dock-sep" }) : null, extra.map(tile)),
      h("span", { class: "pxo-dock-sep" }),
      h("button", { class: "pxo-dock-item pxo-desk-btn", "aria-label": "Show desktop", title: "Show desktop", onClick: () => { haptic("tap"); showDesktop(); } },
        h("span", { class: "pxo-dock-art plain" }, icon("monitor", 20, { weight: 2 })))));
}
// ------------------------------------------------------------------ sheets: info, import, windows
const STATUS = { pending: ["Being checked", "orange", "PixelBro's server is checking this app; it installs for everyone once it passes. You can leave the app meanwhile."],
  safe: ["Passed: installed for everyone", "green", ""], warning: ["Installed, with a security warning", "orange", ""],
  blocked: ["Blocked", "red", "The security check blocked this app, so it can't be opened."],
  failed: ["Didn't pass the code check", "red", "It probably won't run, so it wasn't installed for everyone. Its maker can still open it."],
  error: ["Not checked yet", "orange", "The server's model couldn't check it yet. Try again in a while."] };
const mine = (a) => St.isHost() || a.profile_id === S.session?.profile_id;

/** Long press on an icon. PixelOS apps get a short menu (open, undo, revisions, folder, details); saving for offline use
 *  and Change with PixelBro live in App details. Other items get open / folder / details. */
function longPress(it) {
  const a = it.app && (S.pxApps.find((x) => x.app_id === it.app.app_id) || it.app);
  const dock = it.id.startsWith("build:") ? null : isPinned(it.id) ? { label: "Remove from Dock", run: () => setPinned(it.id, false) }
    : { label: "Keep in Dock", run: () => setPinned(it.id, true) };
  if (!a) {
    confirm({ title: it.label, actions: [{ label: "Open", run: () => it.open() }, dock, { label: "Move to folder…", run: () => folderPicker(it) },
      { label: "Details", run: () => itemInfo(it) }].filter(Boolean) });
    return;
  }
  haptic("soft");
  if (a.offlineOnly) {
    confirm({ title: a.name, message: "Saved on this phone. PixelBro's server can't be reached right now.", actions: [
      { label: "Open offline copy", run: () => openApp(a) }, { label: "Remove offline copy", tone: "danger", run: () => removeOffline(a.app_id) }] });
    return;
  }
  confirm({ title: a.name, message: a.editing ? "PixelBro is changing this app right now." : OFF.meta[a.app_id] ? "Saved on this phone for offline use." : undefined, actions: [
    a.can_run && !a.editing && a.improve?.status !== "working" && a.status !== "pending" ? { label: "Open", run: () => openApp(a) } : null,
    dock,
    { label: "Move to folder…", run: () => folderPicker(it) },
    { label: "App details", run: () => appInfo(a) },   // Undo last change and Revisions live in App details
  ].filter(Boolean) });
}

function undoChange(a) {
  confirm({ title: `Undo the last change to “${a.name}”?`, message: "The version from before PixelBro's last change comes back, with the check results it had.",
    actions: [{ label: "Undo last change", run: async () => { if (await St.undoPxApp(a)) St.toast(`The previous version of “${a.name}” is back`, { icon: "refresh" }); } }] });
}

/** The last three versions of an app: go back to any of them (the version it replaces is kept, so that can be undone too). */
function revisionsSheet(a0) {
  openSheet((st) => {
    const a = S.pxApps.find((x) => x.app_id === a0.app_id) || a0;
    if (!st.loaded) { st.loaded = true; St.loadPxVersions(a).then((v) => { st.vers = v; invalidate(); }); }
    const back = (v) => confirm({ title: `Go back to the version from ${ago(v.at)}?`,
      message: `It replaces the current version of “${a.name}” on everyone's PixelOS. The current one is kept, so you can come back to it.`,
      actions: [{ label: "Use this version", run: async () => {
        if (await St.restorePxApp(a, v.id)) { St.toast(`“${a.name}” is back to the version from ${ago(v.at)}`, { icon: "refresh" }); closeSheet(); }
      } }] });
    return SheetFrame({ title: "Revisions", cancel: "Done", children: h("div", { class: "pad stack" },
      Group({ title: a.name, footer: "PixelBro keeps the last three versions of every app. Going back replaces the current version for everyone; the one it replaces is kept too.",
        children: !st.vers ? Row({ title: "Loading…", right: Spinner(true) })
          : st.vers.length ? st.vers.map((v, i) => Row({ key: v.id, icon: "refresh", tone: i ? "blue" : "orange", class: "pxo-wrap", chevron: !a.editing,
              title: `${i ? "Older version" : "Previous version"} · ${v.lines.toLocaleString()} lines`,
              sub: [`Replaced ${ago(v.at)}${v.by_name ? ` by ${v.by_name}` : ""}`, v.note ? `New version: ${v.note}` : null].filter(Boolean).join(" · "),
              onClick: a.editing ? null : () => back(v) }))
          : Row({ icon: "checkCircle", tone: "green", title: "No earlier versions yet" }) }),
      S.error ? h("div", { class: "fg-brand small" }, S.error) : null) });
  }, { tall: true });
}

const CHANGE_IDEAS = [["Start menu", "Change the setup of the start menu: "], ["Controls", "Make the controls easier on a phone: "],
  ["Look", "Change the look: "], ["Difficulty", "Change the difficulty: "]];

/** Change with PixelBro: describe the change; the coding model rewrites just the parts it touches, on the server. */
function changeSheet(a0) {
  openSheet((st) => {
    const a = S.pxApps.find((x) => x.app_id === a0.app_id) || a0;
    st.req ??= "";
    const job = (S.jobs || []).find((j) => j.kind === "pixelos" && j.title === `Editing ${a.name}` && (j.status === "working" || j.status === "queued"));
    const go = async () => {
      st.busy = true; invalidate();
      const r = await St.editPxApp(a, st.req.trim());
      st.busy = false;
      if (r) { closeSheet(); St.toast(r.message || "PixelBro is changing it. He'll message you.", { icon: "wand" }); }
      invalidate();
    };
    const ideas = [...(a.error_count ? [["Fix errors", "Fix the errors phones reported"]] : []), ...CHANGE_IDEAS];
    return SheetFrame({ title: "Change with PixelBro", cancel: "Close", done: "Send", busy: st.busy,
      doneDisabled: st.req.trim().length < 3 || a.editing, onDone: go,
      children: h("div", { class: "pad stack" },
        Group({ children: [Row({ icon: a.kind === "js" ? "code" : "globe", tone: "violet", title: a.name, class: "pxo-wrap",
          sub: "Only the parts of the code your request touches are rewritten. The new version replaces this one for everyone once it passes the security check and code review; the last three versions are kept to go back to." })] }),
        a.editing ? Group({ title: "Being changed now", children: [Row({ icon: "wand", tone: "violet", title: job?.stage || "PixelBro is working on it",
          sub: "Send the next change once he's done.", right: Spinner(true), class: "pxo-wrap" })] }) : null,
        Group({ title: "What should change?", footer: "Say what to change, add, remove or fix. PixelBro's coding model reads the app, changes just the parts your request touches, and the errors phones reported go along automatically. You can leave the app: the result comes in your PixelOS apps chat.",
          children: [h("div", { class: "row" }, Field({ value: st.req, multiline: true, rows: 6, autofocus: true,
            placeholder: "Change the setup of the start menu: put a level picker above Start and show the high score…",
            onInput: (v) => { st.req = v; invalidate(); } })),
          h("div", { class: "pxo-ideas" }, ideas.map(([label, text]) => h("button", { key: label, class: "pxo-idea",
            onClick: () => { st.req = st.req.trim() ? `${st.req.trim()}\n${text}` : text; haptic("tap"); invalidate(); } }, label)))] }),
        S.error ? h("div", { class: "fg-brand small" }, S.error) : null) });
  }, { tall: true });
}

function itemInfo(it) {
  if (it.app) { appInfo(it.app); return; }
  openSheet((st) => SheetFrame({ title: it.label, cancel: "Done", children: h("div", { class: "pad stack" },
    Group({ children: [
      Row({ icon: it.ic, tone: it.tone, title: "Open", chevron: true, onClick: () => { closeSheet(); it.open(); } }),
      Row({ icon: "home", tone: "blue", title: "Show on desktop", right: Toggle({ on: onDesktop(it), onChange: (v) => { setOnDesktop(it, v); invalidate(); } }) }),
    ] })) }));
}

function appInfo(a0) {
  openSheet((st) => {
    const a = S.pxApps.find((x) => x.app_id === a0.app_id) || a0;
    const it = { id: `app:${a.app_id}`, desk: true };
    const own = mine(a);
    st.name ??= a.name;
    if (own && !st.errLoaded) { st.errLoaded = true; St.loadPxErrors(a).then((list) => { st.errors = list; invalidate(); }); }
    const [label, tone, note] = STATUS[a.status] || STATUS.pending;
    const findings = (a.findings || []).filter((f) => f.id !== "model");
    const problems = a.review?.problems || [];
    const imp = a.improve || {};
    const impRow = imp.status === "working"
      ? Row({ icon: "wand", tone: "violet", title: imp.stage === "fix" ? "The coding model is checking and fixing…" : "The coding model is reviewing the code…",
          sub: "You can leave the app: PixelBro will message you when the fixed version is in place.", right: Spinner(true), class: "pxo-wrap" })
      : Row({ icon: "wand", tone: "violet", title: "Fix with PixelBro", class: "pxo-wrap",
          sub: imp.status === "done" ? `Last time: ${imp.summary || "fixed"}${imp.lines ? ` (${imp.lines.changed} lines changed)` : ""}`
            : imp.status === "failed" ? `Last time it didn't work: ${imp.error || ""}`
            : "PixelBro's coding model reviews the code and fixes just the parts that need it, in place.",
          chevron: a.status !== "blocked", onClick: a.status === "blocked" ? null : async () => {
            const r = await St.improvePxApp(a);
            if (r) St.toast(r.message || "PixelBro is on it. You can leave the app; he'll message you.", { icon: "wand" });
          } });
    return SheetFrame({ title: "App", cancel: "Done", done: own && st.name.trim() && st.name.trim() !== a.name ? "Save" : null,
      onDone: async () => { await St.renamePxApp(a, st.name.trim()); invalidate(); },
      children: h("div", { class: "pad stack" },
        own ? Group({ children: [h("div", { class: "row" }, Field({ value: st.name, placeholder: "App name", onInput: (v) => { st.name = v; invalidate(); } }))] })
          : Group({ children: [Row({ icon: a.kind === "js" ? "code" : "globe", tone: "teal", title: a.name, sub: `Added by ${a.owner_name || "someone"} · installed for everyone` })] }),
        a.offlineOnly || a.status === "blocked" ? null : Group({ children: [Row({ icon: "image", tone: "pink", class: "pxo-wrap",
          title: a.drawing_icon ? "Drawing its icon…" : a.icon ? "Draw a new icon" : "Draw an icon",
          sub: a.drawing_icon ? "PixelBro's image model is on it; it shows everywhere as soon as it's done."
            : "PixelBro's image model draws one for this app; it's kept in the app's own container.",
          right: a.drawing_icon ? Spinner(true) : a.icon ? h("span", { class: "pxo-info-icon" }, Img({ src: a.icon })) : null,
          onClick: a.drawing_icon ? null : async () => { const r = await St.drawPxIcon(a); if (r) St.toast(`PixelBro is drawing an icon for “${a.name}”`, { icon: "image" }); } })] }),
        Group({ title: "Checks", footer: "Whatever the checks say, apps run locked in: their own blank origin, no network, and no access to PixelBro, this app or your login.",
          children: [
            Row({ icon: "shield", tone, title: label, sub: a.model_summary || note || null, class: "pxo-wrap" }),
            ...problems.map((p, i) => Row({ key: `p${i}`, icon: "warn", tone: "red", title: p, class: "pxo-wrap" })),
            ...findings.map((f, i) => Row({ key: `f${i}`, icon: f.severity === "high" ? "warn" : "flag", tone: f.severity === "high" ? "red" : f.severity === "medium" ? "orange" : "blue",
              title: f.what, sub: f.line ? `Line ${f.line}${f.count > 1 ? ` · ${f.count} places` : ""}` : null, class: "pxo-wrap" })),
          ] }),
        Group({ children: [
          a.can_run ? Row({ icon: "play", tone: "green", title: "Open", chevron: true, onClick: () => { closeSheet(); openApp(a); } }) : null,
          a.status !== "blocked" ? Row({ icon: "pencil", tone: "violet", title: "Change with PixelBro", class: "pxo-wrap",
            sub: a.editing ? "PixelBro is changing it now…" : "Describe what to change; his coding model rewrites just those parts.",
            right: a.editing ? Spinner(true) : null, chevron: !a.editing, onClick: () => changeSheet(a) }) : null,
          a.version_count ? Row({ icon: "refresh", tone: "orange", title: "Undo last change", disabled: a.editing,
            onClick: a.editing ? null : () => undoChange(a) }) : null,
          a.version_count ? Row({ icon: "list", tone: "blue", title: "Revisions", chevron: true,
            sub: `${a.version_count} earlier version${a.version_count === 1 ? "" : "s"} kept`, onClick: () => revisionsSheet(a) }) : null,
          impRow,
          a.can_run ? Row({ icon: "download", tone: "green", title: "Available offline", class: "pxo-wrap",
            sub: OFF.meta[a.app_id] ? `Saved on this phone (${bytes(OFF.meta[a.app_id].size)}); it opens even without a connection` : "Keep a copy on this phone so it opens without a connection",
            right: Toggle({ on: !!OFF.meta[a.app_id], onChange: (v) => (v ? saveOffline(a) : removeOffline(a.app_id)) }) }) : null,
          Row({ icon: "home", tone: "blue", title: "Show on my desktop", right: Toggle({ on: onDesktop(it), onChange: (v) => setOnDesktop(it, v) }) }),
          own ? Row({ icon: "refresh", tone: "violet", title: a.status === "pending" ? "Checking…" : "Check again", right: a.status === "pending" ? Spinner(true) : null,
            onClick: a.status === "pending" ? null : () => St.rescanPxApp(a) }) : null,
          St.canRemovePx() ? Row({ icon: "trash", tone: "red", title: a.shared ? "Delete for everyone" : "Delete app", danger: true, onClick: () => confirm({ title: `Delete “${a.name}”?`,
            message: a.shared ? "It's removed from everyone's PixelOS." : undefined,
            actions: [{ label: "Delete", tone: "danger", run: async () => { W.list.filter((w) => w.key === `app:${a.app_id}`).forEach(closeWindow); await St.deletePxApp(a); closeSheet(); } }] }) }) : null,
        ] }),
        FilesGroup(a, st),
        NetGroup(a, st),
        own ? Group({ title: `Error log${a.error_count ? ` (${a.error_count})` : ""}`, footer: "Errors and crashes from every phone that ran it. PixelBro messages you in your PixelOS apps chat about each new one.",
          children: !st.errors ? Row({ title: "Loading…", right: Spinner(true) })
            : st.errors.length ? st.errors.slice(0, 30).map((e, i) => Row({ key: `e${i}`, icon: e.kind === "rejection" ? "flag" : "warn", tone: "orange", class: "pxo-wrap",
                title: e.message, sub: [e.line ? `line ${e.line}${e.col ? `:${e.col}` : ""}` : null, e.device, ago(e.at)].filter(Boolean).join(" · ") }))
            : Row({ icon: "checkCircle", tone: "green", title: "No errors reported" }) }) : null,
        h("div", { class: "muted small" }, [a.filename, bytes(a.size_bytes), a.source === "improved" ? "fixed by PixelBro" : a.source === "library" ? "from your files" : "imported", ago(a.created_at)].filter(Boolean).join(" · ")),
        S.error ? h("div", { class: "fg-brand small" }, S.error) : null) });
  }, { tall: true });
}

/** The app's own container: pictures and data files PixelBro made for it, and its database. */
function FilesGroup(a, st) {
  if (a.offlineOnly) return null;
  if (!st.filesLoaded) { st.filesLoaded = true; St.loadPxFiles(a).then((f) => { st.files = f; invalidate(); }); }
  const f = st.files;
  const db = f?.db || {};
  return Group({ title: "Its files", footer: "Each app has its own container on PixelBro's server: pictures his image model drew for it, data files his coding model wrote, and the app's own database. Ask Change with PixelBro to add or redo any of them.",
    children: !f ? Row({ title: "Loading…", right: Spinner(true) })
      : [...(f.files || []).map((x) => Row({ key: x.name, class: "pxo-wrap", title: x.name,
          icon: /\.(png|jpe?g|webp)$/.test(x.name) ? undefined : "file", tone: "blue",
          right: /\.(png|jpe?g|webp)$/.test(x.name) ? Img({ src: `/api/v1/pixelos/apps/${a.app_id}/files/${encodeURIComponent(x.name)}`, class: "pxo-file-thumb" }) : undefined,
          sub: [x.kind, x.width ? `${x.width}×${x.height}` : null, bytes(x.size), x.prompt ? `“${x.prompt.slice(0, 80)}”` : null].filter(Boolean).join(" · ") })),
        Row({ key: "db", icon: "server", tone: "violet", title: "Database", class: "pxo-wrap",
          sub: db.keys ? `${db.keys} entr${db.keys === 1 ? "y" : "ies"} · ${bytes(db.bytes || 0)} · ${db.people || 0} owner${db.people === 1 ? "" : "s"}` : "Empty" })] });
}

/** The app's internet: the switch (anyone), its connections, and its own firewall (anyone can block or unblock a site
 *  for this app); admins can also allow or block a site for every app. */
function NetGroup(a, st) {
  if (a.offlineOnly) return null;
  if (!st.netLoaded) { st.netLoaded = true; St.loadPxNetwork(a).then((n) => { st.net = n; invalidate(); }); }
  const n = st.net;
  const reload = () => { st.netLoaded = false; invalidate(); };
  const fw = n?.firewall || [];
  const blockedHere = (host) => fw.some((r) => host === r.host || host.endsWith(`.${r.host}`));
  const decide = (host) => {
    const here = blockedHere(host);
    const actions = [here
      ? { label: "Unblock in this app", run: async () => { await St.setPxFirewall(a, fw.find((r) => host === r.host || host.endsWith(`.${r.host}`))?.host || host, false); reload(); } }
      : { label: "Block in this app", tone: "danger", run: async () => { await St.setPxFirewall(a, host, true); reload(); } }];
    if (n.can_override) {
      actions.push({ label: "Always allow (every app)", run: async () => { await St.setPxNetHost(host, "allow"); reload(); } },
        { label: "Always block (every app)", tone: "danger", run: async () => { await St.setPxNetHost(host, "block"); reload(); } });
    }
    confirm({ title: host, message: here ? "Blocked in this app's firewall: the app can't reach it." : "Block it and this app can't reach it any more (for everyone who uses it).", actions });
  };
  const on = a.net_allowed !== false;
  const hostRows = (n?.hosts || []).slice(0, 25).map((x) => {
    const here = x.firewalled || blockedHere(x.host);
    return Row({ key: x.host, icon: here || x.verdict === "block" || x.blocked ? "shield" : "globe",
      tone: here ? "red" : x.verdict === "block" ? "red" : x.blocked ? "orange" : "teal", class: "pxo-wrap", title: x.host,
      sub: [here ? "blocked in this app's firewall" : null, `${x.n} connection${x.n === 1 ? "" : "s"}`, x.blocked ? `${x.blocked} stopped` : null,
        x.verdict === "block" ? `blocked by PixelBro: ${x.why || "looks harmful"}` : x.source === "unjudged" ? "allowed, not judged yet" : x.verdict && !here ? "allowed" : null,
        x.source === "admin" ? "set by an admin" : null, ago(x.last)].filter(Boolean).join(" · "),
      right: x.verdict === "block" && !n.can_override ? null : h("span", { class: here ? "fg-ok small" : "fg-brand small" }, here ? "Unblock" : "Block"),
      onClick: x.verdict === "block" && !n.can_override ? null : () => decide(x.host) });
  });
  const extra = fw.filter((r) => !(n?.hosts || []).some((x) => x.host === r.host || x.host.endsWith(`.${r.host}`))).map((r) =>
    Row({ key: `fw:${r.host}`, icon: "shield", tone: "red", title: r.host, class: "pxo-wrap",
      sub: `blocked in this app's firewall${r.by_name ? ` by ${r.by_name}` : ""} · ${ago(r.at)}`,
      right: h("span", { class: "fg-ok small" }, "Unblock"), onClick: async () => { await St.setPxFirewall(a, r.host, false); reload(); } }));
  return [
    Group({ title: "Internet", footer: "On: the app can use the internet, play radio, music and video streams, and open links, all through PixelBro's protected connection (it checks every website, blocks harmful ones and never passes on cookies or your login). Off: no internet at all for this app, for everyone; its own files and database still work.",
      children: [Row({ icon: "globe", tone: on ? "teal" : "orange", title: "Allow internet access", class: "pxo-wrap",
        sub: on ? "Protected: every connection and link goes through PixelBro" : "Off for everyone who uses this app",
        right: Toggle({ on, onChange: async (v) => { await St.setPxInternet(a, v); reload(); } }) })] }),
    Group({ title: "Firewall", footer: "Every website this app has reached. Tap one to block or unblock it for this app. Anyone who uses the app can change this; PixelBro's own blocks of harmful sites stay in place.",
      children: !n ? [Row({ title: "Loading…", right: Spinner(true) })]
        : [...hostRows, ...extra, ...(hostRows.length || extra.length ? [] : [Row({ icon: "globe", tone: "teal", title: "No internet connections yet" })]),
          Row({ key: "add", icon: "plus", tone: "blue", title: "Block a website…", onClick: () => promptName("", async (v) => {
            const host = v.trim().replace(/^https?:\/\//i, "").split(/[/?#]/)[0];
            if (host) { await St.setPxFirewall(a, host, true); reload(); }
          }, { title: "Block a website", placeholder: "example.com", done: "Block" }) })] }),
  ];
}

// ------------------------------------------------------------------ the Fix Library (OP and admins)
/** Proven fixes and plans PixelBro's coding model learned (plans that worked, lessons from the web, or added here). */
const FX = { q: "", data: null, loading: false, at: 0 };
function loadFixLib(force) {
  if (FX.loading || (!force && FX.data && Date.now() - FX.at < 30000)) return;
  FX.loading = true;
  St.loadFixes(FX.q).then((d) => { FX.data = d; FX.at = Date.now(); FX.loading = false; invalidate(); });
}
function FixLibView(win) {
  if (!St.canRemovePx()) return h("div", { class: "pad muted" }, "The fix library is for OP and admins.");
  loadFixLib();
  const d = FX.data, st = d?.stats || {};
  return h("div", { class: "pxo-fixlib pad stack" },
    h("div", { class: "muted small" }, d ? `${st.entries || 0} fixes · proven ${st.verified || 0} times · handed to the coding model ${st.uses || 0} times` : "Loading…"),
    Group({ children: [h("div", { class: "row" }, Field({ value: FX.q, placeholder: "Search problems, fixes, tags", onInput: (v) => { FX.q = v; clearTimeout(FX.t); FX.t = setTimeout(() => loadFixLib(true), 350); invalidate(); } }))] }),
    Group({ children: [Row({ icon: "plus", tone: "green", title: "Add a fix", chevron: true, onClick: () => fixSheet(null) })] }),
    d?.error ? h("div", { class: "fg-brand small" }, d.error) : null,
    !d ? Spinner() : (d.fixes || []).length ? Group({ title: FX.q ? "Matches" : "Latest", children: d.fixes.map((f) => Row({ key: f.id,
      icon: f.origin === "manual" ? "pencil" : f.origin === "plan" ? "wand" : "globe", tone: f.enabled ? (f.verified ? "green" : "blue") : "orange", class: "pxo-wrap",
      title: f.problem, sub: [f.enabled ? null : "switched off", f.verified ? `proven ${f.verified}×` : "not proven yet", f.uses ? `used ${f.uses}×` : null,
        f.tags || null, f.origin === "manual" ? `added by ${f.edited_by || "an admin"}` : f.origin === "plan" ? "a plan that worked" : "learned online", ago(f.updated_at)].filter(Boolean).join(" · "),
      chevron: true, onClick: () => fixSheet(f) })) })
      : h("div", { class: "muted pad" }, FX.q ? "Nothing matches." : "Empty so far: PixelBro adds an entry each time a change or fix he planned (and researched) passes every check."));
}
function fixSheet(f0) {
  openSheet((st) => {
    st.v ??= { problem: f0?.problem || "", fix: f0?.fix || "", code: f0?.code || "", tags: f0?.tags || "", enabled: f0 ? f0.enabled : true };
    const v = st.v, ok = v.problem.trim() && v.fix.trim();
    const area = (k, ph, rows) => h("textarea", { class: "field pxo-fix-area", rows, placeholder: ph, value: v[k], onInput: (e) => { v[k] = e.target.value; invalidate(); } });
    return SheetFrame({ title: f0 ? "Fix" : "New fix", cancel: "Cancel", done: ok ? "Save" : null,
      onDone: async () => { const r = await St.saveFix(f0?.id, v); if (r) { closeSheet(); loadFixLib(true); } },
      children: h("div", { class: "pad stack" },
        Group({ title: "Problem", footer: "In general terms: the error text, the symptom, the API involved. The coding model finds fixes by these words.", children: [h("div", { class: "row" }, area("problem", "e.g. TypeError: cannot read properties of null (reading 'addEventListener')", 3))] }),
        Group({ title: "Fix", children: [h("div", { class: "row" }, area("fix", "How to fix it, in a few sentences", 4))] }),
        Group({ title: "Example code", children: [h("div", { class: "row" }, area("code", "A short example (optional)", 8))] }),
        Group({ children: [h("div", { class: "row" }, Field({ value: v.tags, placeholder: "Tags (comma-separated)", onInput: (x) => { v.tags = x; invalidate(); } })),
          Row({ icon: "checkCircle", tone: "green", title: "Use this fix", sub: "Switched off, the coding model never sees it", right: Toggle({ on: v.enabled, onChange: (x) => { v.enabled = x; invalidate(); } }) })] }),
        f0?.sources?.length ? Group({ title: "Learned from", children: f0.sources.map((u) => Row({ key: u, icon: "link", tone: "blue", title: u, class: "pxo-wrap" })) }) : null,
        f0 ? h("div", { class: "muted small" }, [f0.verified ? `Proven ${f0.verified}×` : "Not proven yet", f0.uses ? `used ${f0.uses}×` : null, f0.last_app ? `last on ${f0.last_app}` : null, `added ${ago(f0.created_at)}`].filter(Boolean).join(" · ")) : null,
        f0 ? Group({ children: [Row({ icon: "trash", tone: "red", title: "Delete this fix", danger: true, onClick: () => confirm({ title: "Delete this fix?",
          message: "PixelBro's coding model won't use it again.", actions: [{ label: "Delete", tone: "danger", run: async () => { await St.deleteFix(f0.id); closeSheet(); loadFixLib(true); } }] }) })] }) : null,
        S.error ? h("div", { class: "fg-brand small" }, S.error) : null) });
  }, { tall: true });
}

function importSheet() {
  W.start = false;
  openSheet((st) => {
    const lib = (S.files || []).filter((f) => /\.(html?|m?js)$/i.test(f.filename || ""));
    const pick = () => pickFiles({ accept: ".html,.htm,.js,.mjs,.css,text/html,text/javascript,application/javascript,text/css", multiple: true }, async (files) => {
      st.busy = true; st.err = ""; invalidate();
      try {
        const a = await St.importPxApp(files);
        closeSheet();
        St.toast(`“${a.name}” uploaded. You can leave the app: it installs for everyone once it passes, and PixelBro messages you if it doesn't.`, { icon: "shield" });
      } catch (e) { st.err = e.message; }
      st.busy = false; invalidate();
    });
    return SheetFrame({ title: "Import an app", cancel: "Close", children: h("div", { class: "pad stack" },
      Group({ footer: "One .html or .js file, or an .html file with its own .js and .css files (pick them together), up to 1.5 MB each. PixelBro's server checks it (security and a quick code review), then installs it on everyone's PixelOS. You can leave the app once it's uploaded. Apps always run locked in, with no access to PixelBro or your login, and the internet only through PixelBro's filtered connection.",
        children: Row({ icon: "plus", tone: "teal", title: st.busy ? "Importing…" : "Choose a file", right: st.busy ? Spinner(true) : null, onClick: st.busy ? null : pick }) }),
      lib.length ? Group({ title: "From your files", footer: "Pages and scripts in your library, like games PixelBro wrote for you in a chat.",
        children: lib.slice(0, 30).map((f) => Row({ key: f.file_id, icon: /\.m?js$/i.test(f.filename) ? "code" : "globe", tone: "teal", title: f.filename,
          sub: f.source === "pixelbro" ? "Written by PixelBro" : "Uploaded", chevron: true, onClick: async () => {
            st.err = "";
            try { const a = await St.importPxFromLibrary(f.file_id); closeSheet(); St.toast(`“${a.name}” added. PixelBro's server is checking it…`, { icon: "shield" }); }
            catch (e) { st.err = e.message; invalidate(); }
          } })) }) : null,
      st.err ? h("div", { class: "fg-brand small" }, st.err) : null) });
  });
}

/** Build an app: describe it, PixelBro's coding model writes it part by part on the server (as long as it takes), the main
 *  model checks the finished app, and it installs for everyone once it passes. The result comes as a chat message. */
function buildSheet() {
  W.start = false;
  openSheet((st) => {
    st.req ??= ""; st.name ??= "";
    const jobs = (S.jobs || []).filter((j) => j.kind === "pixelos" && (j.status === "working" || j.status === "queued"));
    const go = async () => {
      st.busy = true; invalidate();
      const ok = await St.buildPxApp(st.req.trim(), st.name.trim());
      st.busy = false;
      if (ok) { closeSheet(); St.toast("PixelBro is building it, part by part. You can leave the app; he'll message you.", { icon: "wand" }); }
      invalidate();
    };
    return SheetFrame({ title: "Build an app", cancel: "Close", done: "Build", busy: st.busy, doneDisabled: st.req.trim().length < 10, onDone: go,
      children: h("div", { class: "pad stack" },
        Group({ title: "What should it be?", footer: "Describe the game or tool: how it plays or works, the controls, the look. Big apps are fine: PixelBro's coding model plans it, writes it a part at a time and then checks the finished app. It can take a while; you can leave the app.",
          children: [h("div", { class: "row" }, Field({ value: st.req, multiline: true, rows: 6, placeholder: "A space shooter with waves of enemies, power-ups, a boss every fifth wave, high scores, and touch and keyboard controls…",
            onInput: (v) => { st.req = v; invalidate(); } }))] }),
        Group({ children: [h("div", { class: "row" }, Field({ value: st.name, placeholder: "Name (optional)", onInput: (v) => { st.name = v; invalidate(); } }))] }),
        jobs.length ? Group({ title: "Being made now", children: jobs.map((j) => Row({ key: j.id, icon: "wand", tone: "violet", title: j.title || "An app", sub: j.stage || "", right: Spinner(true), class: "pxo-wrap" })) }) : null,
        S.error ? h("div", { class: "fg-brand small" }, S.error) : null) });
  }, { tall: true });
}

// ------------------------------------------------------------------ the whole desktop
let clockTimer = null;
function deskChanged() {
  const before = W.desk;
  const d = measureDesk();
  if (Math.abs(d.w - before.w) > 1 || Math.abs(d.h - before.h) > 1) { W.list.forEach((w) => fit(w, d)); invalidate(); }
}
window.addEventListener("orientationchange", () => setTimeout(deskChanged, 250));
window.visualViewport?.addEventListener("resize", () => deskChanged());
export function pixelosBack() {
  if (W.crop) { W.crop = null; invalidate(); return true; }
  if (W.menu) { W.menu = null; invalidate(); return true; }
  if (W.start) { closeStart(); invalidate(); return true; }
  const f = focused();
  if (!f) return false;
  if (f.kind === "tab" && nav.stacks[f.tab].length > 1) { nav.tab = f.tab; nav.stacks[f.tab].pop(); nav.dir = "pop"; invalidate(); return true; }
  minimize(f); return true;
}

export function PixelOS({ renderTab }) {
  if (!W.entered) {
    W.entered = true;
    St.loadPxApps(); if (!S.galleryLoaded) St.loadGallery();
    clockTimer = clockTimer || setInterval(() => invalidate(), 20000);
  }
  nav.onSelect = (id) => { openTab(id); return true; };
  listenKeys();
  listenErrors();  // anything that switches tabs opens that app's window instead
  ensureSpace(); loadOffline(); refreshOffline();
  let areaEl = null;
  const all = [...folderItems(), ...items(), ...buildingItems()].filter(onDesktop);
  // Progress on icons moves smoothly: redraw every second while any is showing
  const busy = all.some((it) => iconProgress(it));
  if (busy && !W.progTimer) W.progTimer = setInterval(() => invalidate(), 1000);
  if (!busy && W.progTimer) { clearInterval(W.progTimer); W.progTimer = null; }
  // placeholders for finished builds leave no positions behind
  const stale = Object.keys(D.pos).filter((k) => k.startsWith("build:") && !all.some((it) => it.id === k));
  if (stale.length) { stale.forEach((k) => delete D.pos[k]); saveD(true); }
  const cols = Math.max(3, Math.floor((W.desk.w - 8) / CELL_W));
  const placed = layout(all, cols);
  const rows = placed.reduce((m, p) => Math.max(m, p.r + 1), 0);
  return h("div", { class: cls("pxo", D.bg && "has-bg") },
    Wall(),
    MenuBar(),
    h("div", { class: "pxo-desk", ref: (el) => {
      if (!el.__pxoRO && window.ResizeObserver) { el.__pxoRO = new ResizeObserver(() => deskChanged()); el.__pxoRO.observe(el); }
      deskChanged();
    }, refAlways: true },
      Today(),
      h("div", { class: "pxo-icons", ref: (el) => (areaEl = el), refAlways: true, ...deskPress },
        h("div", { class: "pxo-icons-grid", style: { width: `${cols * CELL_W}px`, height: `${rows * CELL_H + 20}px` } },
          placed.map((p) => DeskIcon({ ...p, cols, area: () => areaEl })))),
      W.list.map((w) => Window(w, renderTab))),
    Dock(),
    W.start ? StartMenu() : null,
    W.crop ? CropEditor() : null);
}

/** The window in front, for the Ask AI bubble: {title, kind, appId, el} (null on the bare desktop). */
export function pixelosFocused() {
  const f = focused();
  if (!f) return null;
  return { title: f.title, kind: f.kind, appId: f.key.startsWith("app:") ? f.key.slice(4) : "",
    el: document.querySelector(`.pxo-win[data-win="${f.id}"] .pxo-win-body`) };
}

/** Leaving PixelOS: tabs work as tabs again, and every app and game window is closed (they only run on PixelOS). */
export function pixelosOff() {
  W.list = W.list.filter((w) => w.kind !== "frame");
  if (!W.list.some((w) => w.id === W.focus)) W.focus = null;
  for (const id of Object.keys(HELD)) delete HELD[id];
  W.mem = {};
  nav.onSelect = null;
  closeStart(); W.menu = null;
  W.entered = false;
  if (clockTimer) { clearInterval(clockTimer); clockTimer = null; }
}
