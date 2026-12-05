import { api, call, on, invalidate, inShell, ApiError, haptic } from "./core.js";

// Everything the app shows, kept current from PixelBro's API and its live events (forwarded by the shell).
export const S = {
  ready: false,
  paired: false,
  signedOutReason: "",
  connected: false,
  local: false,             // last request went to a home-network address
  shell: {},                // shell.info: versions, update state, device facts
  session: null,
  error: "",
  toast: null,
  opBusy: false,

  chats: [], messages: {}, streaming: {}, steps: {}, sending: {}, jobs: [], replying: [],
  images: [], tracks: [], videos: [], creations: [], files: [], galleryLoaded: false,
  pxApps: [], pxLoaded: false,   // PixelOS: apps this person imported (each security-scanned on the server)
  tasks: [], memories: [], briefing: "", dossiers: [], facts: {}, telemetry: null,
  history: { cpu: [], mem: [], gpu: [], vram: [], srv: [], srvmem: [] },   // last ~2 minutes of readings, for the live graphs
  hardware: null, hwHistory: { cores: [], net: [], dev: {} },
  localChats: [],
  ai: { available: false, status: "" },
  images: null,             // shell v3+: picture models on this iPhone (PhoneImages.swift)
  worker: { enabled: true, accepted: false, jobsDone: 0, current: "" },
  prefs: { answerOnPhone: true, processPhotos: true },

  admin: {
    code: null, codeExpires: 0, codeError: "",
    devices: [], profiles: [], guestCodes: [], freshGuestCodes: [],
    gate: null, auditLogs: [], eventTypes: [], logFilter: "",
    settings: null, installedModels: [], sanityLogs: [], storage: {}, checking: false, verify: null,
    studio: null, elevation: null, preferences: null,
    legion: null, legionUpdate: null, legionUpdating: false, network: null,
    appUpdate: null, publishing: false,
    error: "",
  },
};

// ------------------------------------------------------------------ roles
export const isHost = () => !!S.session?.is_host;
export const opActive = () => !!S.session?.op_mode;
export const canOp = () => !!S.session?.can_op;
export const canAdmin = () => !!S.session?.can_access_admin || isHost();
export const canShowCode = () => !!S.session?.can_show_code || canAdmin();
export const profileName = () => S.session?.active_profile?.display_name || "there";
export const roleTitle = () => opActive() ? "OP mode" : isHost() ? "Host" : S.session?.can_access_admin ? "Admin"
  : S.session?.can_show_code ? "Code keeper" : "Companion";
export const roleIcon = () => opActive() ? "crown" : S.session?.can_access_admin ? "shield" : S.session?.can_show_code ? "key" : "user";
export const accent = () => opActive() ? "op" : "brand";

// ------------------------------------------------------------------ feedback
let scheduleTimer = 0;
let toastTimer = 0;
export function toast(text, { tone = "ok", icon = "checkCircle" } = {}) {
  S.toast = { text, tone, icon, id: Date.now() };
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { S.toast = null; invalidate(); }, 2800);
  invalidate();
}

function msg(e) { return e instanceof ApiError || e instanceof Error ? e.message : String(e); }

/** Runs an API call; failures land in S.error (or `into.error`) instead of throwing. */
// Platform words: the same screens run in the iPhone app and the Android app
export const isAndroid = () => S.shell.platform === "android";
/** "iPhone" or "phone"; `cap` for the start of a sentence ("iPhone" / "Phone") */
export const ph = (cap = false) => (isAndroid() ? (cap ? "Phone" : "phone") : "iPhone");
/** The phone's own on-device model: Apple's on iPhone, Gemini Nano on Android phones that have it */
export const aiName = () => S.ai?.name || "Apple's on-device model";
export const bioName = () => (isAndroid() ? "your fingerprint or face" : "Face ID");

export async function run(work, into = S) {
  try { const v = await work(); into.error = ""; cacheSoon(); return v ?? true; }
  catch (e) {
    into.error = e instanceof ApiError && (e.status === 401) ? `The Mac doesn't recognise this ${ph()} any more.` : msg(e);
    return false;
  } finally { invalidate(); }
}

// ------------------------------------------------------------------ the copy kept on the phone (2026-12-01)
// The person's own things (who they are, their chats and recent messages, gallery, PixelOS apps, tasks, notes, people)
// are kept on the phone, so the app shows them the moment it opens instead of waiting for PixelBro to answer; fresh
// data replaces them as soon as the server does. Only this device's signed-in person's data, never admin data; it's
// wiped when the phone is signed out, and set aside if the server says a different person is signed in here.
const CACHE_KEY = "pixelbro.cache.v1";
const CACHE_MAX = 1_500_000;          // characters: well inside what WebKit and Android keep per app (shared with drafts, the desktop)
const CACHE_LISTS = ["images", "tracks", "videos", "creations", "files", "pxApps", "tasks", "memories", "dossiers"];
let cacheTimer = 0, cacheFirst = 0, cacheOwner = "";
export const cached = new Set();      // what the screens are showing from the phone's copy, until the server's arrives

function cacheSnapshot(msgsPer, listMax) {
  const recent = [...S.chats].sort((a, b) => String(b.updated_at || b.last_message_at || "").localeCompare(String(a.updated_at || a.last_message_at || ""))).slice(0, 24);
  const messages = {};
  for (const c of recent) { const m = S.messages[c.chat_id]; if (Array.isArray(m) && m.length) messages[c.chat_id] = m.slice(-msgsPer); }
  if (S.quickChat && Array.isArray(S.messages[S.quickChat])) messages[S.quickChat] = S.messages[S.quickChat].slice(-msgsPer);
  const lists = {};
  for (const k of CACHE_LISTS) if (Array.isArray(S[k]) && S[k].length) lists[k] = S[k].slice(0, listMax);
  return { v: 1, at: Date.now(), profile_id: S.session?.profile_id || "", device_id: S.session?.device_id || "",
    session: S.session, chats: S.chats, messages, lists, briefing: S.briefing || "", schedule: S.schedule || null,
    quickChat: S.quickChat || "", galleryLoaded: !!S.galleryLoaded, pxLoaded: !!S.pxLoaded };
}
function cacheWrite() {
  cacheTimer = 0; cacheFirst = 0;
  if (!S.paired || !S.session?.profile_id || (cacheOwner && cacheOwner !== S.session.profile_id)) return;
  for (const [per, max] of [[40, 80], [15, 40], [5, 15]]) {   // smaller until it fits
    const text = JSON.stringify(cacheSnapshot(per, max));
    if (text.length > CACHE_MAX) continue;
    try { localStorage.setItem(CACHE_KEY, text); cacheOwner = S.session.profile_id; return; } catch { /* full: try smaller */ }
  }
}
/** Something changed: the phone's copy is rewritten a moment later (a burst of changes, e.g. a reply streaming in, is
 *  written once it settles, and at least every 10 s). */
export function cacheSoon() {
  if (!S.paired || !S.session?.profile_id) return;
  const now = Date.now();
  if (!cacheFirst) cacheFirst = now;
  clearTimeout(cacheTimer);
  cacheTimer = setTimeout(cacheWrite, now - cacheFirst > 10000 ? 0 : 1500);
}
/** At launch, before the first screen: the person's things from the phone's copy (false when there's none). */
export function restoreCache() {
  let c = null;
  try { c = JSON.parse(localStorage.getItem(CACHE_KEY) || "null"); } catch {}
  if (!c || c.v !== 1 || !c.session?.profile_id) return false;
  cacheOwner = c.profile_id;
  S.session = c.session;
  S.chats = Array.isArray(c.chats) ? c.chats : [];
  for (const [id, m] of Object.entries(c.messages || {})) if (Array.isArray(m)) S.messages[id] = m;
  for (const [k, v] of Object.entries(c.lists || {})) if (CACHE_LISTS.includes(k) && Array.isArray(v)) { S[k] = v; cached.add(k); }
  if (c.briefing) S.briefing = c.briefing;
  if (c.schedule) S.schedule = c.schedule;
  if (c.quickChat) S.quickChat = c.quickChat;
  if (c.galleryLoaded) { S.galleryLoaded = true; cached.add("gallery"); }
  if (c.pxLoaded) { S.pxLoaded = true; cached.add("px"); }
  cached.add("session"); cached.add("chats");
  S.cachedAt = c.at || 0;
  console.log("cache: restored", S.chats.length, "chats from", new Date(S.cachedAt).toISOString());
  return true;
}
export function clearCache() {
  clearTimeout(cacheTimer); cacheTimer = 0; cacheOwner = "";
  cached.clear();
  try { localStorage.removeItem(CACHE_KEY); } catch {}
}
/** The server says who is signed in here: a copy that belonged to someone else is thrown away at once. */
function checkCacheOwner() {
  const pid = S.session?.profile_id;
  if (!pid || !cacheOwner || cacheOwner === pid) { if (pid) cacheOwner = pid; return; }
  console.log("cache: another person is signed in here now; dropping the phone's copy");
  clearCache();
  S.messages = {}; S.quickChat = "";
  for (const k of CACHE_LISTS) S[k] = [];
  S.briefing = ""; S.schedule = null; S.galleryLoaded = false; S.pxLoaded = false;
  cacheOwner = pid;
  invalidate();
}

// ------------------------------------------------------------------ loading
export async function loadSession() {
  await run(async () => {
    const before = S.session?.profile_id;
    S.session = await api("/api/v1/session-context");
    cached.delete("session");
    checkCacheOwner();
    if (S.session.host_verification) absorbCode(S.session.host_verification);
    // Signed in as someone else (a merge, or the host moved this device): their dossier may not be in the list yet
    if (before && S.session.profile_id !== before) loadDossiers();
  });
}

export async function loadChats() {
  await run(async () => { S.chats = (await api("/api/v1/chats")).chats || []; cached.delete("chats"); });
  pruneHiddenChats();
}

/** Forgets cached messages of chats the Mac no longer lists for this device (left OP mode, permissions changed). */
export function pruneHiddenChats() {
  const visible = new Set(S.chats.map((c) => c.chat_id));
  for (const store of [S.messages, S.streaming, S.steps]) for (const id of Object.keys(store)) if (!visible.has(id)) delete store[id];
  window.dispatchEvent(new Event("pb-chats"));
  invalidate();
}

export async function accessChanged() {
  await loadSession();
  await Promise.all([loadChats(), loadDossiers()]);
  if (S.galleryLoaded) await loadGallery();
  if (!canAdmin()) clearAdmin();
}

const stampJobs = (list) => { const now = Date.now(); for (const j of list || []) j._got = now; return list || []; };
export const loadJobs = () => run(async () => { const r = await api("/api/v1/jobs"); S.jobs = stampJobs(r.jobs); S.replying = r.replying || []; });

const BUSY_LABEL = { image: "drawing", diffusion: "drawing", picture: "drawing", music: "making a song", song: "making a song",
  video: "making a video", movie: "making a movie", coding: "coding", reasoning: "thinking it through", studio: "creating" };
/** What PixelBro is doing in a chat right now ("" when nothing): a reply being written or a job for that chat. It
 * comes from the server (replies in flight, running jobs), so it's right again after the app is reopened. */
export function chatBusy(chatId) {
  const job = S.jobs.find((j) => j.chat_id === chatId && (j.status === "working" || j.status === "queued") && j.kind !== "standby");
  if (job) return `PixelBro is ${BUSY_LABEL[job.kind] || "working"}…`;
  if (S.streaming[chatId] != null || S.steps[chatId] != null || S.sending[chatId] || (S.replying || []).includes(chatId)) return "PixelBro is replying…";
  return "";
}
export const loadTelemetry = () => run(async () => { absorbTelemetry(await api("/api/v1/telemetry")); });

const HISTORY = 40;
function push(list, v) { if (v == null || Number.isNaN(v)) return; list.push(v); if (list.length > HISTORY) list.shift(); }
export function absorbTelemetry(t) {
  if (!t) return;
  S.telemetry = t;
  push(S.history.cpu, t.cpu_percent);
  push(S.history.mem, t.unified_memory?.percent);
  if (t.server) { push(S.history.srv, t.server.cpu_percent); push(S.history.srvmem, t.server.percent); }
  const g = t.legion?.online ? t.legion.gpu : null;
  if (g) { push(S.history.gpu, g.util_percent); if (g.vram_total_gb) push(S.history.vram, (g.vram_total_gb - g.vram_free_gb) / g.vram_total_gb * 100); }
}

/** Host or OP mode: the detailed hardware snapshot (GET /api/v1/hardware). */
export async function loadHardware() {
  try {
    const hw = await api("/api/v1/hardware");
    S.hardware = hw;
    push(S.hwHistory.net, (hw.network?.down_mb_s || 0) + (hw.network?.up_mb_s || 0));
    // Per-device graphs for the Hardware tabs
    for (const d of hw.devices || []) {
      const hh = (S.hwHistory.dev[d.id] ??= { cpu: [], mem: [], net: [], gpu: [], vram: [] });
      const x = d.hardware;
      if (x?.cpu) { push(hh.cpu, x.cpu.percent); push(hh.mem, x.memory?.percent); push(hh.net, (x.network?.down_mb_s || 0) + (x.network?.up_mb_s || 0)); }
      if (d.kind === "worker" && d.online && d.gpu) {
        push(hh.gpu, d.gpu.util_percent);
        if (d.gpu.vram_total_gb) push(hh.vram, (d.gpu.vram_total_gb - d.gpu.vram_free_gb) / d.gpu.vram_total_gb * 100);
      }
    }
    S.admin.error = "";
  } catch (e) { S.admin.error = msg(e); }
  invalidate();
}
export const loadMessages = (id, around = 0) => run(async () => {
  S.messages[id] = await api("/api/v1/messages", { query: around ? { chat_id: id, around } : { chat_id: id } });
});
// Gallery "Find in chat": which chat a picture, song or video was asked for in, and the message that asked
export async function findInChat(kind, itemId) {
  try { return await api("/api/v1/gallery/find_in_chat", { query: { kind, item_id: itemId } }); }
  catch (e) { toast(e.status === 404 ? "That chat no longer exists" : msg(e), { tone: "bad", icon: "warn" }); return null; }
}
let dossiersLoading = 0;
export const busyLoadingDossiers = () => dossiersLoading > 0;
export const loadDossiers = () => run(async () => {
  dossiersLoading++;
  try { S.dossiers = (await api("/api/v1/profiles")).profiles || []; cached.delete("dossiers"); } finally { dossiersLoading--; }
});

export async function loadGallery() {
  const g = (p, k) => run(async () => { S[k] = (await api(p))[k === "creations" ? "creations" : k] || []; });
  await Promise.all([g("/api/v1/gallery", "images"), g("/api/v1/music", "tracks"), g("/api/v1/videos", "videos"),
    g("/api/v1/ai-gen", "creations"), g("/api/v1/library", "files")]);
  S.galleryLoaded = true;
  if (S.connected || !S.error) for (const k of ["gallery", "images", "tracks", "videos", "creations", "files"]) cached.delete(k);
  invalidate();
}

// ------------------------------------------------------------------ notifications (backend/notify.py, native notify.*)
export const notifySupported = () => inShell && Number(S.shell?.shell || 0) >= 4;
export async function loadNotify() {
  try { S.notify = await api("/api/v1/notify"); } catch {}
  if (notifySupported()) { try { S.notifyDevice = await call("notify.status"); } catch {} }
  invalidate();
}
/** Asks the phone for permission (iOS/Android prompt the first time) and registers this phone with the server. */
export async function allowNotifications() {
  try { S.notifyDevice = await call("notify.request"); } catch (e) { toast(e.message || "Couldn't turn notifications on", { tone: "bad", icon: "warn" }); }
  await loadNotify();
  if (S.notifyDevice?.permission === "denied") toast("Notifications are off for PixelBro in the phone's Settings", { tone: "warn", icon: "bell" });
}
export async function stopNotifications() {
  try { await call("notify.disable"); } catch {}
  await loadNotify();
}
export async function saveNotify(patch) {
  const prefs = S.notify?.prefs;
  if (prefs) {  // shown at once; the server's answer follows
    Object.assign(prefs.own, patch.own || {});
    for (const [pid, ev] of Object.entries(patch.follow || {})) prefs.follow[pid] = { ...(prefs.follow[pid] || {}), ...ev };
    invalidate();
  }
  await run(async () => { const r = await api("/api/v1/notify", { method: "PUT", json: patch }); if (S.notify) S.notify.prefs = r.prefs; });
}
export const testNotification = () => run(async () => {
  const r = await api("/api/v1/notify/test", { method: "POST", json: {} });
  toast(S.shell?.platform === "android" || r.apns_ready ? "Test sent" : "Sent to open apps; iPhone push starts once the host adds the APNs key", { icon: "bell" });
});

export async function loadSchedule() {
  try { S.schedule = await api("/api/v1/schedule"); invalidate(); } catch {}
}

/** Whether PixelBro sends this person a morning check-in (backend/scheduler.py). */
export async function setCheckins(on) {
  if (S.schedule?.checkins) S.schedule.checkins.mine = on;
  invalidate();
  await run(async () => { await api("/api/v1/proactive/me", { method: "PUT", json: { checkins: on } }); await loadSchedule(); });
}

export async function loadLife() {
  await Promise.all([
    loadDossiers(),
    loadSchedule(),
    run(async () => { S.tasks = await api("/api/v1/tasks"); cached.delete("tasks"); }),
    run(async () => { S.memories = await api("/api/v1/memories"); cached.delete("memories"); }),
    run(async () => { S.briefing = (await api("/api/v1/briefing")).briefing || ""; }),
  ]);
}

export async function refreshAll() {
  // PixelOS: its imported apps too (a first load that failed offline, or apps imported on another device)
  const px = document.documentElement.dataset.mode === "pixelos" ? [loadPxApps()] : [];
  await loadSession();   // first: it decides whether the phone's copy belongs to the person signed in here
  await Promise.all([loadChats(), loadJobs(), loadTelemetry(), ...px]);
  // What the screens are still showing from the phone's copy gets the server's version now
  if (S.connected || !cached.has("chats")) {
    const stale = [];
    if (cached.has("gallery") || CACHE_LISTS.slice(0, 5).some((k) => cached.has(k))) stale.push(loadGallery());
    if (cached.has("px") || cached.has("pxApps")) stale.push(loadPxApps());
    if (["tasks", "memories", "dossiers"].some((k) => cached.has(k))) stale.push(loadLife());
    await Promise.all(stale);
  }
}

// ------------------------------------------------------------------ chats
export async function createChat({ title, icon, locked, privateChat }) {
  let made = null;
  await run(async () => {
    const r = await api("/api/v1/chats", { method: "POST", json: { title, icon, is_locked: locked, is_ephemeral: privateChat } });
    made = r.chat || r;
    await loadChats();
  });
  return made;
}
export const renameChat = (c, title) => run(async () => { await api(`/api/v1/chats/${c.chat_id}`, { method: "PATCH", json: { title } }); await loadChats(); });
/** Name, icon, "locked to me" and private, like the browser's channel settings. True when saved. */
export async function updateChat(c, fields) {
  let ok = false;
  await run(async () => { await api(`/api/v1/chats/${c.chat_id}`, { method: "PATCH", json: fields }); await loadChats(); ok = true; });
  return ok;
}
export const clearChat = (c) => run(async () => {
  await api(`/api/v1/messages?chat_id=${encodeURIComponent(c.chat_id)}`, { method: "DELETE" });
  S.messages[c.chat_id] = [];
  await loadChats();
});
/** Who may change a channel: anyone may rename a shared one; the owner or the host a locked one (the server checks too). */
export const canEditChat = (c) => !c?.is_locked || isHost() || c.owner_profile_id === S.session?.profile_id;
/** Locking, making private and clearing take a channel away from everyone else: its owner or the host only. */
export const ownsChat = (c) => isHost() || c?.owner_profile_id === S.session?.profile_id;
export const canDeleteChat = (c) => c?.chat_id !== "chat-main" && (isHost() || c.owner_profile_id === S.session?.profile_id);
export const deleteChat = (c) => run(async () => { await api(`/api/v1/chats/${c.chat_id}`, { method: "DELETE" }); await loadChats(); });

function absorb(m, chatId) {
  const list = S.messages[chatId] || (S.messages[chatId] = []);
  if (m.id != null && list.some((x) => x.id === m.id)) return;
  list.push(m);
  if (m.role === "assistant") { delete S.streaming[chatId]; delete S.steps[chatId]; }
  invalidate();
}

export async function send(text, chatId, attachments, route) {
  S.sending[chatId] = true;
  invalidate();
  try {
    const m = await api("/api/v1/chat", { method: "POST", json: {
      prompt: text, chat_id: chatId, route_override: route, attachments: attachments.map((a) => a.file_id), detach_heavy: true } });
    if (m && (m.content || m.metadata?.image_url)) absorb(m, chatId);
    S.error = "";
  } catch (e) {
    if (e.offline && S.prefs.answerOnPhone && S.ai.available && !attachments.length) await answerOnPhone(text, chatId, true);
    else S.error = msg(e);
  } finally { delete S.sending[chatId]; delete S.steps[chatId]; invalidate(); }
}

// Stops the reply PixelBro is writing in this chat (the server keeps what was written so far)
export async function stopReply(chatId) {
  try { await api(`/api/v1/chats/${encodeURIComponent(chatId)}/stop_reply`, { method: "POST" }); S.error = ""; }
  catch (e) { S.error = msg(e); }
  invalidate();
}

let streamSeq = 0;
const streams = {};
on("ai_stream", (d) => { const s = streams[d.id]; if (s) s(d); });

// ---- date, time and near holidays for the on-device model (the server's replies get these from backend/holidays.py)
function nthWeekday(y, m, wd, n) { // m 0-based, wd 0=Sun; n=-1: last
  if (n > 0) { const d = new Date(y, m, 1); d.setDate(1 + ((wd - d.getDay() + 7) % 7) + 7 * (n - 1)); return d; }
  const d = new Date(y, m + 1, 0); d.setDate(d.getDate() - ((d.getDay() - wd + 7) % 7)); return d;
}
function easter(y) {
  const a = y % 19, b = Math.floor(y / 100), c = y % 100, d = Math.floor(b / 4), e = b % 4, f = Math.floor((b + 8) / 25);
  const g = Math.floor((b - f + 1) / 3), h = (19 * a + b - d - g + 15) % 30, i = Math.floor(c / 4), k = c % 4;
  const l = (32 + 2 * e + 2 * i - h - k) % 7, m = Math.floor((a + 11 * h + 22 * l) / 451);
  return new Date(y, Math.floor((h + l - 7 * m + 114) / 31) - 1, ((h + l - 7 * m + 114) % 31) + 1);
}
function holidaysOf(y) {
  const fixed = [[0, 1, "New Year's Day"], [1, 14, "Valentine's Day"], [2, 17, "St. Patrick's Day"], [6, 4, "Independence Day"],
    [5, 19, "Juneteenth"], [9, 31, "Halloween"], [10, 11, "Veterans Day"], [11, 24, "Christmas Eve"], [11, 25, "Christmas Day"],
    [11, 31, "New Year's Eve"]].map(([m, d, n]) => [new Date(y, m, d), n]);
  const tg = nthWeekday(y, 10, 4, 4);
  return fixed.concat([[nthWeekday(y, 0, 1, 3), "Martin Luther King Jr. Day"], [nthWeekday(y, 1, 1, 3), "Presidents' Day"],
    [easter(y), "Easter"], [nthWeekday(y, 4, 0, 2), "Mother's Day"], [nthWeekday(y, 4, 1, -1), "Memorial Day"],
    [nthWeekday(y, 5, 0, 3), "Father's Day"], [nthWeekday(y, 8, 1, 1), "Labor Day"], [tg, "Thanksgiving"]]);
}
export function phoneTimeContext(now = new Date()) {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const soon = holidaysOf(now.getFullYear()).concat(holidaysOf(now.getFullYear() + 1))
    .map(([d, n]) => [Math.round((d - today) / 86400000), d, n]).filter(([k]) => k >= 0 && k <= 21).sort((a, b) => a[0] - b[0]).slice(0, 3)
    .map(([k, d, n]) => `${n} ${k === 0 ? "today" : k === 1 ? "tomorrow" : `on ${d.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" })} (${k} days)`}`);
  const when = now.toLocaleString(undefined, { weekday: "long", year: "numeric", month: "long", day: "numeric", hour: "numeric", minute: "2-digit" });
  return `(Context for you, don't repeat it: it is now ${when}.${soon.length ? ` Coming up: ${soon.join("; ")}.` : ""})`;
}

/** Streams a reply from Apple's on-device model (in the shell). Calls onText with the whole text so far. */
export function aiStream({ history, latest, system }, onText) {
  latest = `${phoneTimeContext()}\n\n${latest}`;
  return new Promise((resolve, reject) => {
    const id = `s${++streamSeq}`;
    streams[id] = (d) => {
      if (d.text != null) onText(d.text);
      if (d.error) { delete streams[id]; reject(new Error(d.error)); }
      else if (d.done) { delete streams[id]; resolve(d.text || ""); }
    };
    call("ai.stream", { id, history, latest, system }).catch((e) => { delete streams[id]; reject(e); });
  });
}

export async function answerOnPhone(text, chatId, note) {
  absorb({ role: "user", content: text, chat_id: chatId, onDevice: true, created_at: Date.now() / 1000 }, chatId);
  const history = (S.messages[chatId] || []).slice(-13, -1).map((m) => ({ role: m.role, content: m.content }));
  S.streaming[chatId] = "";
  let reply = "";
  try { reply = await aiStream({ history, latest: text }, (t) => { S.streaming[chatId] = t; invalidate(); }); }
  catch (e) { reply = `I couldn't answer on the ${ph()}: ${msg(e)}`; }
  delete S.streaming[chatId];
  absorb({ role: "assistant", content: reply + (note ? `\n\n_Answered on this ${ph()}: the Mac couldn't be reached._` : ""),
    chat_id: chatId, onDevice: true, created_at: Date.now() / 1000 }, chatId);
}

// ------------------------------------------------------------------ PixelOS apps (backend/pixelos.py)
export const PX_MAX_BYTES = 1_500_000;
export async function loadPxApps() {
  await run(async () => { S.pxApps = (await api("/api/v1/pixelos/apps")).apps || []; S.pxLoaded = true; cached.delete("px"); cached.delete("pxApps"); });
}
function absorbPxApp(a) {
  if (!a?.app_id) return;
  const i = S.pxApps.findIndex((x) => x.app_id === a.app_id);
  const before = i >= 0 ? S.pxApps[i].status : "";
  if (i >= 0) S.pxApps[i] = a; else S.pxApps.unshift(a);
  const isMine = a.profile_id === S.session?.profile_id;
  if (isMine && before === "pending" && a.status !== "pending") {
    const words = { safe: ["passed and is installed for everyone", "ok", "shield"], warning: ["is installed, with a security warning", "warn", "warn"],
      blocked: ["was blocked by the security check", "warn", "shield"], failed: ["didn't pass the code check: PixelBro sent you the details", "warn", "warn"],
      error: ["couldn't be checked yet", "warn", "warn"] }[a.status];
    if (words) toast(`“${a.name}” ${words[0]}`, { tone: words[1], icon: words[2] });
  } else if (!isMine && a.shared && (i < 0 || !S.pxApps[i]?.shared) && document.documentElement.dataset.mode === "pixelos") {
    toast(`New app on your PixelOS: “${a.name}”`, { icon: "sparkles" });  // someone's app was just installed for everyone
  }
}
/** The app's own container: its files (pictures, data) and how much its database holds. */
export async function loadPxFiles(a) {
  try { return await api(`/api/v1/pixelos/apps/${a.app_id}/files`); } catch { return { files: [], db: {} }; }
}
/** An app's recent internet connections (through PixelBro's filtered connection) and the verdict on each site. */
export async function loadPxNetwork(a) {
  try { return await api(`/api/v1/pixelos/apps/${a.app_id}/network`); } catch { return { hosts: [], recent: [] }; }
}
export const setPxNetHost = (host, verdict) => run(async () => { await api("/api/v1/pixelos/net-hosts", { method: "POST", json: { host, verdict } }); });
// App details › Allow internet access (anyone; applies to everyone) and the app's own firewall (anyone)
export const setPxInternet = (a, on) => run(async () => {
  const r = await api(`/api/v1/pixelos/apps/${a.app_id}/internet`, { method: "POST", json: { on } });
  absorbPxApp(r.app);
});
export const setPxFirewall = (a, host, block) => run(async () =>
  (await api(`/api/v1/pixelos/apps/${a.app_id}/firewall`, { method: "POST", json: { host, block } })).firewall || []);
// The fix library (OP and admins): proven fixes PixelBro's coding model learned
export async function loadFixes(q = "") {
  try { return await api(`/api/v1/pixelos/fixes${q ? `?q=${encodeURIComponent(q)}` : ""}`); } catch (e) { return { fixes: [], stats: {}, error: msg(e) }; }
}
export const saveFix = (id, data) => run(async () => (await api(id ? `/api/v1/pixelos/fixes/${id}` : "/api/v1/pixelos/fixes",
  { method: id ? "PUT" : "POST", json: data })).fix);
export const deleteFix = (id) => run(async () => { await api(`/api/v1/pixelos/fixes/${id}`, { method: "DELETE" }); });
export async function loadPxErrors(a) {
  try { return (await api(`/api/v1/pixelos/apps/${a.app_id}/errors`)).errors || []; } catch { return []; }
}
export async function reportPxError(appId, data) {
  try { await api(`/api/v1/pixelos/apps/${appId}/errors`, { method: "POST", json: data }); } catch {}
}
/** Change with PixelBro: the coding model changes the parts the request touches; the new version replaces the app once it
 *  passes the checks (someone else's app: a changed copy). The result comes as a message in the PixelOS apps chat. */
export const editPxApp = (a, request) => run(async () => {
  const r = await api(`/api/v1/pixelos/apps/${a.app_id}/edit`, { method: "POST", json: { request } });
  absorbPxApp(r.app);
  return r;
});
export const undoPxApp = (a) => run(async () => absorbPxApp((await api(`/api/v1/pixelos/apps/${a.app_id}/undo`, { method: "POST", json: {} })).app));
export const improvePxApp = (a) => run(async () => { const r = await api(`/api/v1/pixelos/apps/${a.app_id}/improve`, { method: "POST", json: {} }); absorbPxApp(r.app); return r; });
/** PixelBro's image model draws a new home-screen icon for an app, kept in the app's own container (2026-12-03). */
export const drawPxIcon = (a) => run(async () => { const r = await api(`/api/v1/pixelos/apps/${a.app_id}/icon`, { method: "POST", json: {} }); absorbPxApp(r.app); return r; });
/** The kept earlier versions of an app (the last three), newest first. */
export async function loadPxVersions(a) {
  try { return (await api(`/api/v1/pixelos/apps/${a.app_id}/versions`)).versions || []; } catch { return []; }
}
export const restorePxApp = (a, version) => run(async () => absorbPxApp((await api(`/api/v1/pixelos/apps/${a.app_id}/restore`, { method: "POST", json: { version } })).app));
/** Removing apps: the Host, OP mode or an admin device (anyone can import, build and change them). */
export const canRemovePx = () => !!(S.session?.is_host || S.session?.can_access_admin);
/** Imports an app: one .html or .js file, or an .html file with its own .js/.css files (picked together). It can't run
 *  until the server has scanned every file. */
export async function importPxApp(files) {
  const list = Array.isArray(files) ? files : [files];
  const main = list.find((f) => /\.html?$/i.test(f.name || "")) || (list.length === 1 ? list[0] : null);
  if (!main || !/\.(html?|m?js)$/i.test(main.name || "")) throw new ApiError(415, "Choose an .html or .js file (with any .js and .css files it uses).");
  const extra = list.filter((f) => f !== main);
  if (extra.some((f) => !/\.(js|css)$/i.test(f.name || ""))) throw new ApiError(415, "Only .js and .css files can go with an app's .html file.");
  if (extra.length && !/\.html?$/i.test(main.name)) throw new ApiError(415, "Pick the app's .html file with its .js/.css files.");
  if ([main, ...extra].some((f) => f.size > PX_MAX_BYTES)) throw new ApiError(413, "A file is too big (limit 1.5 MB each).");
  const content = await main.text();
  const extraFiles = await Promise.all(extra.map(async (f) => ({ filename: f.name, content: await f.text() })));
  const r = await api("/api/v1/pixelos/apps", { method: "POST", json: { filename: main.name, content, files: extraFiles } });
  absorbPxApp(r.app);
  invalidate();
  return r.app;
}
export async function importPxFromLibrary(fileId) {
  const r = await api("/api/v1/pixelos/apps/from-library", { method: "POST", json: { file_id: fileId } });
  absorbPxApp(r.app); invalidate();
  return r.app;
}
export const renamePxApp = (a, name) => run(async () => absorbPxApp((await api(`/api/v1/pixelos/apps/${a.app_id}`, { method: "PATCH", json: { name } })).app));
export const rescanPxApp = (a) => run(async () => absorbPxApp((await api(`/api/v1/pixelos/apps/${a.app_id}/rescan`, { method: "POST", json: {} })).app));
export const deletePxApp = (a) => run(async () => {
  await api(`/api/v1/pixelos/apps/${a.app_id}`, { method: "DELETE" });
  S.pxApps = S.pxApps.filter((x) => x.app_id !== a.app_id);
});

// ------------------------------------------------------------------ Ask AI bubble: the person's locked "Quick Chats" channel
export async function quickChatId() {
  if (S.quickChat) return S.quickChat;
  try { S.quickChat = (await api("/api/v1/quickchat")).chat_id; await loadMessages(S.quickChat); } catch (e) { S.error = msg(e); }
  return S.quickChat || "";
}
/** Sends from the bubble: like send(), plus what's on the screen (used for this reply only, never saved). */
export async function sendQuick(text, screen) {
  const chatId = await quickChatId();
  if (!chatId) return;
  S.sending[chatId] = true; invalidate();
  try {
    const m = await api("/api/v1/chat", { method: "POST", json: { prompt: text, chat_id: chatId, detach_heavy: true, ...(screen ? { screen } : {}) } });
    if (m && (m.content || m.metadata?.image_url)) absorb(m, chatId);
    S.error = "";
  } catch (e) { S.error = msg(e); }
  finally { delete S.sending[chatId]; delete S.steps[chatId]; invalidate(); }
}
/** PixelOS "Build an app": the coding model writes it a block at a time on the server; the result comes as a message. */
export async function buildPxApp(request, name) {
  return run(async () => { await api("/api/v1/pixelos/build", { method: "POST", json: { request, name } }); });
}

/** Uploads through the shell, which reads photos on the phone first (OCR, HEIC to JPEG) when that's on. */
export async function upload(file, chatId) {
  const res = await fetch("/_native/upload", {
    method: "POST", body: await file.arrayBuffer(),
    headers: { "Content-Type": file.type || "application/octet-stream", "X-Filename": encodeURIComponent(file.name || "file"),
      "X-Chat-Id": chatId || "" },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.detail || `Upload failed (${res.status})`);
  return data.file;
}

/** Edit-and-resend your latest message (like the web app): it replaces the message and PixelBro's reply after it. */
export async function editMessage(m, text, chatId) {
  const list = S.messages[chatId] || [];
  const i = list.indexOf(m);
  if (i >= 0) { list.splice(i); list.push({ ...m, content: text, pending: true }); }  // show it right away
  S.sending[chatId] = true; invalidate();
  try {
    const r = await api(`/api/v1/chats/${chatId}/messages/${m.id}/edit`, { method: "POST",
      json: { content: text, route_override: m.metadata?.route_override || "auto" } });
    const now = S.messages[chatId] || [];
    const j = now.findIndex((x) => x.id === m.id || x.pending);
    if (j >= 0) now.splice(j);
    for (const x of [r.user_message, r.reply]) if (x) absorb(x, chatId);
    S.error = "";
  } catch (e) { S.error = msg(e); await loadMessages(chatId); }
  finally { delete S.sending[chatId]; invalidate(); }
}

export const feedback = (m, rating) => run(async () => {
  await api(`/api/v1/chats/${m.chat_id}/messages/${m.id}/feedback`, { method: "POST", json: { rating } });
  m.my_feedback = { rating };
});
export const stopJob = (j) => run(async () => { await api(`/api/v1/jobs/${j.id}/stop`, { method: "POST", json: {} }); await loadJobs(); });

// ------------------------------------------------------------------ Life OS and profiles
export const addTask = (title, priority) => run(async () => { await api("/api/v1/tasks", { method: "POST", json: { title, priority, category: `${ph(true)}` } }); await loadLife(); });
export const toggleTask = (t) => run(async () => { await api(`/api/v1/tasks/${t.id}`, { method: "PATCH", json: { completed: !t.completed } }); await loadLife(); });
export const deleteTask = (t) => run(async () => { await api(`/api/v1/tasks/${t.id}`, { method: "DELETE" }); await loadLife(); });
export const addMemory = (content) => run(async () => { await api("/api/v1/memories", { method: "POST", json: { content, tag: "preference" } }); await loadLife(); });
export const deleteMemory = (m) => run(async () => { await api(`/api/v1/memories/${m.id}`, { method: "DELETE" }); await loadLife(); });
export const deleteImage = (img) => run(async () => { await api(`/api/v1/gallery/${img.image_id}`, { method: "DELETE" }); await loadGallery(); });

// What PixelBro knows about a person (backend/facts.py): private to them and the host
export const loadFacts = (id) => run(async () => { S.facts[id] = (await api(`/api/v1/profiles/${encodeURIComponent(id)}/facts`)).facts || []; });
export const addFact = (id, fact, category, shared) => run(async () => {
  await api(`/api/v1/profiles/${encodeURIComponent(id)}/facts`, { method: "POST", json: { fact, category, scope: shared ? "shared" : "private" } });
  await loadFacts(id);
});
export const updateFact = (id, f, patch) => run(async () => {
  await api(`/api/v1/profiles/${encodeURIComponent(id)}/facts/${f.id}`, { method: "PATCH", json: patch });
  await loadFacts(id);
});
export const deleteFact = (id, f) => run(async () => {
  await api(`/api/v1/profiles/${encodeURIComponent(id)}/facts/${f.id}`, { method: "DELETE" });
  await loadFacts(id);
});

export const updateProfile = (id, patch) => run(async () => {
  await api(`/api/v1/profiles/${id}`, { method: "PATCH", json: patch });
  await loadDossiers();
  if (id === S.session?.profile_id) await loadSession();
});
export const renameDevice = (name) => run(async () => { await api("/api/v1/devices/me", { method: "PATCH", json: { device_name: name } }); await loadSession(); });

// ------------------------------------------------------------------ OP mode
export async function setOpMode(onMode) {
  if (onMode) {
    const ok = await call("shell.biometric", { reason: "Turn on OP mode: host controls for PixelBro" }).catch(() => false);
    if (!ok) return;
  }
  S.opBusy = true;
  invalidate();
  try {
    await api("/api/v1/auth/op-mode", { method: "POST", json: { enabled: onMode } });
    await accessChanged();
    haptic("success");
    toast(onMode ? `OP mode on: this ${ph()} has host controls` : "OP mode off", { tone: onMode ? "op" : "ok", icon: "crown" });
  } catch (e) {
    haptic("error");
    toast(msg(e), { tone: "bad", icon: "warn" });
  } finally { S.opBusy = false; invalidate(); }
}

// ------------------------------------------------------------------ admin (host controls)
const A = S.admin;
export function clearAdmin() {
  Object.assign(A, { code: null, devices: [], profiles: [], guestCodes: [], freshGuestCodes: [], gate: null, auditLogs: [],
    settings: null, studio: null, elevation: null, preferences: null, legion: null, appUpdate: null, network: null });
}
const arun = (w) => run(w, A);

export function absorbCode(info) {
  if (!info) return;
  A.code = info;
  A.codeExpires = Date.now() + (info.expires_in_sec ?? 45) * 1000;
  invalidate();
}
export const codeSecondsLeft = () => Math.max(0, Math.ceil((A.codeExpires - Date.now()) / 1000));
export async function loadCode() {
  try { absorbCode(await api("/api/v1/host/verification-code")); A.codeError = ""; }
  catch (e) { A.codeError = msg(e); }
  invalidate();
}
export const rotateCode = () => arun(async () => absorbCode(await api("/api/v1/host/verification-code/rotate", { method: "POST", json: {} })));

export const loadDevices = () => arun(async () => {
  const r = await api("/api/v1/devices");
  A.devices = (r.devices || []).filter((d) => !d.revoked);
  A.profiles = r.profiles || [];
});
export const updateDevice = (id, patch) => arun(async () => { await api(`/api/v1/devices/${id}`, { method: "PATCH", json: patch }); await loadDevices(); });
export const revokeDevice = (d) => arun(async () => { await api(`/api/v1/devices/${d.device_id}`, { method: "DELETE" }); await loadDevices(); });
export const signInDevice = async (deviceId, profileId, merge) => {
  let res = null;
  const ok = await arun(async () => {
    res = await api(`/api/v1/devices/${deviceId}/sign-in`, { method: "POST", json: { profile_id: profileId, merge } });
    await loadDevices();
  });
  return ok ? res : null;
};
export const mergeDevices = (devices, target, fold) => arun(async () => {
  await api("/api/v1/profiles/merge", { method: "POST", json: { target_profile_id: target, device_ids: devices, source_profile_ids: fold } });
  await loadDevices();
});
export const loadGuestCodes = () => arun(async () => { A.guestCodes = (await api("/api/v1/host/guest-codes")).guest_codes || []; });
export const regenerateGuestCodes = () => arun(async () => {
  const r = await api("/api/v1/host/guest-codes/regenerate", { method: "POST", json: {} });
  A.freshGuestCodes = r.guest_codes || []; A.guestCodes = r.guest_codes || [];
});

export const loadSecurity = () => arun(async () => {
  const r = await api("/api/v1/host/security-gate", { query: { event_type: A.logFilter } });
  A.gate = r.security_gate; A.auditLogs = r.audit_logs || []; A.eventTypes = r.event_types || [];
});
export const resetGate = () => arun(async () => { await api("/api/v1/host/security-gate/reset", { method: "POST", json: {} }); await loadSecurity(); });
export const clearLog = () => arun(async () => { await api("/api/v1/host/security-gate/clear-log", { method: "POST", json: {} }); A.logFilter = ""; await loadSecurity(); });

export const SLOT_ORDER = ["main", "standby", "coding", "reasoning", "diffusion", "music", "video"];
export const SLOT_INFO = {
  main: ["Chat", "brain"], standby: ["Backup chat", "chat"], coding: ["Coding", "code"],
  reasoning: ["Deep reasoning", "sparkles"], diffusion: ["Pictures", "image"], music: ["Songs", "music"], video: ["Video", "film"],
};
export function slots() {
  const m = A.settings?.models || {};
  return SLOT_ORDER.filter((k) => m[k]).map((k) => ({ id: k, modelId: m[k].model_id || "", provider: m[k].provider || "",
    temperature: m[k].temperature, chat: ["ollama", "llama_cpp"].includes(m[k].provider) }));
}
export const loadSettings = () => arun(async () => { A.settings = await api("/api/v1/settings"); });
export const loadOptimizer = () => arun(async () => { A.optimizer = await api("/api/v1/optimizer"); });
export const saveOptimizer = (patch) => arun(async () => { A.optimizer = await api("/api/v1/optimizer", { method: "POST", json: patch }); });
export const saveSettings = (patch) => arun(async () => { A.settings = await api("/api/v1/settings", { method: "POST", json: patch }); });
export const loadCatalog = () => arun(async () => {
  const c = await api("/api/v1/catalog");
  A.installedModels = (c.installed_ollama_models || []).map((m) => m.name).sort();
  // Friendly names for model ids ("Big Lust 1.6 (adult, men and women, 8 steps)"), like the web Models page
  A.modelNames = {};
  for (const list of Object.values(c.recommended || {})) for (const m of list || []) if (m.id && m.name && !A.modelNames[m.id]) A.modelNames[m.id] = m.name;
});
export const modelName = (id) => (A.modelNames && A.modelNames[id]) || id;
// Security sentinel (backend/sentinel.py): the server model's watch on attacks (host only)
export const loadSentinel = () => arun(async () => { A.sentinel = await api("/api/v1/security/sentinel"); });
export const sentinelPost = (body) => arun(async () => { A.sentinel = await api("/api/v1/security/sentinel", { method: "POST", json: body }); });
export const loadSanityLogs = () => arun(async () => { A.sanityLogs = await api("/api/v1/sanity-logs"); });
export async function runHealthCheck() {
  A.checking = true; invalidate();
  await arun(async () => { await api("/api/v1/sanity-check", { method: "POST", json: {} }); await loadSanityLogs(); });
  A.checking = false; invalidate();
}
// Model checks per device (backend/verify.py): real tiny jobs on each device, run one at a time on the server
export const loadVerify = () => arun(async () => { A.verify = await api("/api/v1/verify"); });
export const runVerify = (device = "all", slots = null) =>
  arun(async () => { A.verify = await api("/api/v1/verify", { method: "POST", json: { device, slots } }); });
export const cancelVerify = () => arun(async () => { await api("/api/v1/verify/cancel", { method: "POST", json: {} }); await loadVerify(); });
export const loadStorage = () => arun(async () => { A.storage = await api("/api/v1/models/storage"); });

export const loadStudio = () => arun(async () => { A.studio = await api("/api/v1/studio"); });
export const saveStudio = (patch) => arun(async () => { A.studio = await api("/api/v1/studio/settings", { method: "POST", json: patch }); });
export const createNow = (kind, idea) => arun(async () => {
  A.studio = await api("/api/v1/studio/create", { method: "POST", json: kind ? { idea, kind } : { idea } });
  toast("PixelBro is making something. It'll appear in Gallery › AI-Gen.", { icon: "sparkles" });
});
export const loadElevation = () => arun(async () => { A.elevation = await api("/api/v1/elevation"); });
export const saveElevation = (patch) => arun(async () => { A.elevation = await api("/api/v1/elevation", { method: "PUT", json: patch }); });
export const runElevation = () => arun(async () => { await api("/api/v1/elevation/run", { method: "POST", json: {} }); toast("Study session started"); await loadElevation(); });
export const stopElevation = () => arun(async () => { await api("/api/v1/elevation/stop", { method: "POST", json: {} }); await loadElevation(); });
export const loadPreferences = () => arun(async () => { A.preferences = await api("/api/v1/preferences"); });
export const savePreferences = (guide) => arun(async () => { A.preferences = await api("/api/v1/preferences", { method: "PUT", json: { guide } }); toast("Saved"); });
export const rebuildPreferences = () => arun(async () => { A.preferences = await api("/api/v1/preferences/rebuild", { method: "POST", json: {} }); toast("Rebuilt from your ratings"); });

export async function loadLegion() {
  await arun(async () => { A.legion = await api("/api/v1/legion"); });
  await arun(async () => { A.legionUpdate = await api("/api/v1/legion/update"); });
}
export const saveLegion = (body) => arun(async () => { await api("/api/v1/legion/preferences", { method: "POST", json: body }); await loadLegion(); });
export async function pushLegionUpdate() {
  A.legionUpdating = true; invalidate();
  await arun(async () => { await api("/api/v1/legion/update", { method: "POST", json: { passphrase: "" } }); toast("The Legion installed the update"); await loadLegion(); await loadNetwork(); });
  A.legionUpdating = false; invalidate();
}
// The Pixel Network: the server's devices (each Mac and GPU helper) and, for helpers, the jobs and models they take
export async function loadNetwork() {
  await arun(async () => { A.network = await api("/api/v1/network"); });
  if (A.network?.devices?.some((d) => d.id === "legion")) await arun(async () => { A.legionUpdate = await api("/api/v1/legion/update"); });
}
export const saveNode = (id, body) => arun(async () => {
  await api(`/api/v1/network/devices/${encodeURIComponent(id)}/preferences`, { method: "POST", json: body });
  await loadNetwork();
});
export const isBrain = () => S.session?.server_role === "brain" || S.telemetry?.role === "brain";
export const restartServer = () => arun(async () => { await api("/api/v1/system/restart", { method: "POST", json: {} }); });

// iPhone app updates (this bundle): published from the server, installed by the shell
export const loadAppUpdate = () => arun(async () => { A.appUpdate = await api("/api/v1/ios-app/update"); });
// Update packages kept on the server and signed there when deployed (backend/app_packages.py)
export const loadPackages = () => arun(async () => { A.packages = await api("/api/v1/app-packages"); });
export async function deployPackage(id) {
  A.deploying = id; invalidate();
  const ok = await arun(async () => { await api(`/api/v1/app-packages/${id}/deploy`, { method: "POST", json: {} }); });
  A.deploying = null;
  await Promise.all([loadPackages(), loadAppUpdate()]);
  if (ok !== false) toast("Signed and sent to every phone", { icon: "update" });
  return ok;
}
export const deletePackage = (id) => arun(async () => { await api(`/api/v1/app-packages/${id}`, { method: "DELETE" }); await loadPackages(); });
export async function publishApp(passphrase) {
  A.publishing = true; invalidate();
  const r = await arun(async () => {
    const res = await api("/api/v1/ios-app/update", { method: "POST", json: { passphrase } });
    toast(`Published ${ph()} app build ${res.build}`, { icon: "update" });
    await loadAppUpdate();
  });
  A.publishing = false; invalidate();
  return r;
}

// ------------------------------------------------------------------ shell state
export async function loadShell() {
  if (!inShell) return;
  try { Object.assign(S.shell, await call("shell.info")); } catch {}
  S.ai = S.shell.ai || S.ai;
  S.images = S.shell.images || S.images;
  S.worker = S.shell.worker || S.worker;
  S.prefs = S.shell.prefs || S.prefs;
  S.connected = !!S.shell.connected;
  S.local = !!S.shell.local;
  invalidate();
}
export async function loadLocalChats() {
  if (!inShell) return;
  try { S.localChats = await call("local.list"); } catch {}
  invalidate();
}
export async function setPref(key, value) {
  S.prefs[key] = value;
  invalidate();
  await call("prefs.set", { [key]: value }).catch(() => {});
}
export async function setHelping(v) {
  S.worker.enabled = v;
  invalidate();
  S.worker = await call("worker.set", { enabled: v }).catch(() => S.worker);
  invalidate();
}

// ------------------------------------------------------------------ live events (the Mac's WebSocket, via the shell)
function handle(type, data) {
  switch (type) {
    case "chat_message": if (data?.chat_id) absorb(data, data.chat_id); break;
    case "messages_truncated": {  // a message was edited (here or elsewhere): drop it and what followed
      const l = S.messages[data?.chat_id || "chat-main"];
      if (l) { const k = l.findIndex((x) => x.id != null && x.id >= Number(data.from_message_id || 0)); if (k >= 0) l.splice(k); }
      break;
    }
    case "chat_stream": {
      const id = data?.chat_id;
      if (!id) break;
      if ((data.kind || "delta") === "delta") S.streaming[id] = (S.streaming[id] || "") + (data.text || "");
      else if (data.kind === "abort") delete S.streaming[id];
      break;
    }
    case "swap_step": {
      const id = data?.chat_id || data?.metadata?.chat_id;
      const d = data?.detail || data?.step;
      // The last step ("…responded at 13 tok/s") can land just after the reply itself; a step for a chat whose
      // newest message is already PixelBro's answer is left over from that reply, not the start of another
      const l = S.messages[id], last = l && l[l.length - 1];
      if (id && d && !/_COMPLETE$/.test(data?.step || "") && !(last && last.role === "assistant")) S.steps[id] = d;
      break;
    }
    case "chats_updated": if (data?.chats) { S.chats = data.chats; pruneHiddenChats(); } break;
    case "jobs_updated": if (data?.jobs) S.jobs = stampJobs(data.jobs); if (Array.isArray(data?.replying)) S.replying = data.replying; break;
    case "telemetry": absorbTelemetry(data); break;
    case "tasks_updated": if (Array.isArray(data)) { S.tasks = data; clearTimeout(scheduleTimer); scheduleTimer = setTimeout(loadSchedule, 600); } break;
    case "reminder":  // a reminder is due right now (the message also lands in its chat)
      haptic("success");
      toast(`⏰ ${String(data?.title || "Reminder").slice(0, 80)}`, { icon: "bell" });
      loadSchedule();
      break;
    case "memories_updated": if (Array.isArray(data)) S.memories = data; break;
    case "gallery_updated": case "music_updated": case "videos_updated": case "ai_creation": case "library_updated":
      if (S.galleryLoaded) loadGallery(); break;
    case "messages_cleared": case "force_reload": refreshAll(); break;
    case "verification_code_rotated": absorbCode(data); break;
    case "device_permissions_changed": accessChanged().then(() => canAdmin() && loadDevices()); break;
    case "device_revoked": if (data?.device_id !== S.session?.device_id && canAdmin()) loadDevices(); break;
    case "devices_updated": if (canAdmin()) loadDevices(); break;
    case "security_gate_updated": A.gate = data; break;
    case "security_audit_changed": if (A.auditLogs.length) loadSecurity(); break;
    case "security_alert": if (data?.message) { toast(data.message, { tone: "warn", icon: "shield" }); haptic("warning"); } if (A.sentinel) loadSentinel(); break;
    case "guest_codes_updated": if (data?.guest_codes) A.guestCodes = data.guest_codes; break;
    case "settings_updated": if (data?.models) A.settings = data; break;
    case "preferences_updated": A.preferences = data; break;
    case "elevation_status": if (A.elevation) loadElevation(); break;
    case "sanity_report": if (canAdmin()) loadSanityLogs(); break;
    case "verify_update": if (canAdmin()) { A.verify = data; if (!data?.running) loadSanityLogs(); } break;
    case "models_storage_changed": if (Object.keys(A.storage).length) loadStorage(); break;
    case "profiles_updated": if (data?.profiles?.length) S.dossiers = data.profiles; break;
    case "facts_updated": if (data?.profile_id && S.facts[data.profile_id]) loadFacts(data.profile_id); break;
    case "ios_app_release": if (isHost() && A.appUpdate) loadAppUpdate(); break;
    case "app_packages_updated": if (isHost() && A.packages) loadPackages(); break;
    case "pixelos_updated": absorbPxApp(data?.app); break;
    case "pixelos_desktop": window.dispatchEvent(new CustomEvent("pixelbro-userspace", { detail: data?.data })); break;   // js/userspace.js
    case "pixelos_removed": S.pxApps = S.pxApps.filter((x) => x.app_id !== data?.app_id); break;
  }
  cacheSoon();
  invalidate();
}

export function startEvents() {
  on("ws", ({ type, data }) => handle(type, data));
  on("ws_state", (d) => {
    S.connected = !!d.connected;
    S.local = !!d.local;
    if (d.connected) refreshAll();
    invalidate();
  });
  on("signed_out", (d) => { clearCache(); S.paired = false; S.signedOutReason = d?.reason || ""; S.session = null; S.chats = []; S.messages = {}; clearAdmin(); invalidate(); });
  // Leaving the app (or switching away): the copy is written now, not a moment later
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden" && cacheTimer) { clearTimeout(cacheTimer); cacheWrite(); } });
  on("net", (d) => { S.local = !!d.local; invalidate(); });
  on("worker", (d) => { S.worker = { ...S.worker, ...d }; invalidate(); });
  on("images", (d) => { S.images = d; invalidate(); });
  // Android: the app's own update (signed APK) and whether installing is allowed (it can change in Settings)
  on("apk", (d) => { S.shell.apk = d; invalidate(); });
  on("ai", (d) => { S.ai = d; invalidate(); });  // Android: Gemini Nano became available (or downloading)
  on("lifecycle", () => { if (S.shell.platform === "android") call("app.status").then((d) => { S.shell.apk = d; invalidate(); }).catch(() => {}); });
  on("update", (d) => { S.shell.update = d; invalidate(); });
  on("lifecycle", (d) => { if (d === "active" && S.paired) refreshAll(); });
}
