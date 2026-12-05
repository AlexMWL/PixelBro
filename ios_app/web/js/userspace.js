// Each person's own userspace (2026-11-30): their PixelOS desktop (icon positions, hidden icons, folders, background) and
// their preferences (theme, light/dark, layout mode, where the Ask AI bubble sits) belong to their profile. They're
// saved on PixelBro's server (GET/PUT /api/v1/pixelos/desktop), follow them to every device they sign in on, change live
// on their other devices, and are kept on the phone per profile so they work offline too. The last change wins.
import { invalidate, api } from "./core.js";
import { S } from "./store.js";
import { onPrefs, adoptShellPrefs } from "./theme.js";

const LEGACY = "pixelbro.pixelos";   // the one desktop a phone had before userspaces
const fresh = () => ({ pos: {}, hidden: [], folders: {}, bg: "", prefs: {}, t: 0, v: 2 });
/** The current person's userspace (the same object for the life of the app: its contents are swapped). */
export const D = fresh();
let owner = null, timer = null, applying = false, ready = false, dirty = false;
const key = (pid) => `pixelbro.userspace.${pid || "me"}`;

function reset(obj) {
  for (const k of Object.keys(D)) delete D[k];
  Object.assign(D, fresh(), obj && typeof obj === "object" ? obj : {});
  if (!D.pos || typeof D.pos !== "object") D.pos = {};
  if (!Array.isArray(D.hidden)) D.hidden = [];
  if (!D.folders || typeof D.folders !== "object") D.folders = {};
  if (!D.prefs || typeof D.prefs !== "object") D.prefs = {};
}
function writeLocal() { try { localStorage.setItem(key(owner), JSON.stringify(D)); } catch {} }
async function push() {
  timer = null;
  try { await api("/api/v1/pixelos/desktop", { method: "PUT", json: { data: D } }); } catch {}
}
/** Theme, light/dark and layout mode from the userspace (without saving them straight back). */
function applyPrefs() {
  const p = D.prefs || {};
  if (!p.theme && !p.appearance && !p.mode) return;
  applying = true;
  try { adoptShellPrefs({ theme: p.theme, appearance: p.appearance, mode: p.mode, v: 2 }); } finally { applying = false; }
}

/** Saves a change: on the phone now, on the server a moment later (changes in a burst go together). `quiet`: bookkeeping
 *  the phone does by itself (placing new icons): kept on the phone only, not a change to send anywhere. Until the
 *  server's copy has arrived nothing is sent (2026-11-30: a fresh phone's automatic layout overwrote the real desktop). */
export function saveD(quiet = false) {
  if (!quiet) { D.t = Date.now(); dirty = true; }
  writeLocal();
  if (quiet || !ready) return;
  clearTimeout(timer);
  timer = setTimeout(push, 700);
}

/** Loads the signed-in person's userspace when they change (or on first use): the phone's copy first, then the server's
 *  if it's newer (a newer phone copy is sent up instead). */
export function ensureSpace() {
  const pid = S.session?.profile_id;
  if (!pid || owner === pid) return;
  owner = pid;
  ready = false; dirty = false;
  let local = null;
  try { local = JSON.parse(localStorage.getItem(key(pid)) || "null"); } catch {}
  if (!local) {   // first time on this phone: the desktop it had before becomes this person's starting point
    try { local = JSON.parse(localStorage.getItem(LEGACY) || "null"); } catch {}
    if (local) { local.t = 1; try { localStorage.removeItem(LEGACY); } catch {} }
  }
  reset(local);
  writeLocal();
  pullSpace();
}

export async function pullSpace() {
  const me = owner;
  try {
    const r = await api("/api/v1/pixelos/desktop");
    if (me !== owner) return;   // someone else signed in meanwhile
    const srv = r?.data;
    ready = true;
    if (srv && (srv.t || 0) >= (D.t || 0) && !(dirty && (D.t || 0) > (srv.t || 0))) { reset(srv); writeLocal(); applyPrefs(); invalidate(); }
    else if ((D.t || 0) > ((srv && srv.t) || 0)) push();
  } catch { ready = true; }
}

// Another of this person's devices saved a change
window.addEventListener("pixelbro-userspace", (e) => {
  const data = e.detail;
  if (data && typeof data === "object" && (data.t || 0) > (D.t || 0)) { reset(data); writeLocal(); applyPrefs(); invalidate(); }
});

// Theme, light/dark and mode changes are part of the userspace
onPrefs((st) => {
  if (!owner || applying) return;
  D.prefs = { ...D.prefs, theme: st.theme, appearance: st.appearance, mode: st.mode };
  saveD();
});
