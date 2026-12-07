// PixelBro iPhone app: the updatable part. Runs inside the native shell (Xcode/PixelBro/Shell), which serves these
// files from a signed bundle at pixelbro-app://app, forwards /api and /static to PixelBro over its pinned connection,
// and offers native powers through window.webkit.messageHandlers.pb (see Shell/Bridge.swift).

// ------------------------------------------------------------------ tiny virtual DOM
// h(tag, props, ...children) builds a description; patch() updates the real DOM in place, so typing, focus,
// scroll positions and playing media survive the frequent re-renders live events cause.
const SKIP = new Set(["key", "ref", "html"]);

export function h(tag, props, ...kids) {
  props = props || {};
  if (typeof tag === "function") return tag({ ...props, children: flat(kids) });
  return { tag, props, kids: props.html != null ? [] : flat(kids), key: props.key };
}

function flat(list, out = []) {
  for (const k of list) {
    if (k == null || k === false || k === true) continue;
    if (Array.isArray(k)) flat(k, out);
    else if (typeof k === "object") out.push(k);
    else out.push({ tag: "#text", text: String(k) });
  }
  return out;
}

function setProp(el, name, value, old) {
  if (name.startsWith("on")) {
    const type = name.slice(2).toLowerCase();
    el.__on = el.__on || {};
    if (!el.__on[type]) el.addEventListener(type, (e) => el.__on[type] && el.__on[type](e), type.startsWith("touch") ? { passive: true } : false);
    el.__on[type] = value;
  } else if (name === "class") {
    if (el.getAttribute("class") !== (value || "")) el.setAttribute("class", value || "");
  } else if (name === "style") {
    if (typeof value === "string") el.style.cssText = value;
    else {
      for (const k in old || {}) if (!value || !(k in value)) el.style.removeProperty(k);
      for (const k in value || {}) if (el.style.getPropertyValue(k) !== String(value[k])) el.style.setProperty(k, value[k]);
    }
  } else if (name === "value" || name === "checked" || name === "muted" || name === "volume") {
    if (el[name] !== value) el[name] = value;
  } else if (value == null || value === false) {
    el.removeAttribute(name);
  } else {
    const v = value === true ? "" : String(value);
    if (el.getAttribute(name) !== v) el.setAttribute(name, v);
  }
}

function create(v) {
  if (v.tag === "#text") return (v.el = document.createTextNode(v.text));
  const svg = v.tag === "svg" || v.svg;
  const el = svg ? document.createElementNS("http://www.w3.org/2000/svg", v.tag) : document.createElement(v.tag);
  v.el = el;
  for (const k in v.props) if (!SKIP.has(k)) setProp(el, k, v.props[k]);
  if (v.props.html != null) el.innerHTML = v.props.html;
  for (const kid of v.kids) {
    if (svg) kid.svg = true;
    el.appendChild(create(kid));
  }
  if (v.props.ref) queueMicrotask(() => v.props.ref(el));
  return el;
}

function update(o, n) {
  const el = (n.el = o.el);
  if (n.tag === "#text") {
    if (o.text !== n.text) el.nodeValue = n.text;
    return el;
  }
  const op = o.props, np = n.props;
  for (const k in op) if (!(k in np) && !SKIP.has(k)) setProp(el, k, null, op[k]);
  for (const k in np) if (!SKIP.has(k) && op[k] !== np[k]) setProp(el, k, np[k], op[k]);
  if (np.html != null) {
    if (op.html !== np.html) el.innerHTML = np.html;
  } else {
    if (o.svg) n.kids.forEach((k) => (k.svg = true));
    patchKids(el, op.html != null ? [] : o.kids, n.kids);
  }
  if (np.ref && np.refAlways) np.ref(el);
  return el;
}

function patchKids(el, oldKids, newKids) {
  const keyed = new Map();
  const loose = [];
  for (const k of oldKids) (k.key != null ? keyed.set(k.key, k) : loose.push(k));
  let u = 0;
  for (let i = 0; i < newKids.length; i++) {
    const nk = newKids[i];
    let ok = null;
    if (nk.key != null) { ok = keyed.get(nk.key); if (ok) keyed.delete(nk.key); }
    else if (u < loose.length) { ok = loose[u]; loose[u++] = null; }
    let node;
    if (ok && ok.tag === nk.tag) node = update(ok, nk);
    else { if (ok && ok.el && ok.el.parentNode === el) el.removeChild(ok.el); node = create(nk); }
    const at = el.childNodes[i];
    if (at !== node) el.insertBefore(node, at || null);
  }
  for (const k of keyed.values()) if (k.el && k.el.parentNode === el) el.removeChild(k.el);
  for (const k of loose) if (k && k.el && k.el.parentNode === el) el.removeChild(k.el);
}

let rootEl = null, rootV = null, viewFn = null, queued = false;
export function mount(el, fn) { rootEl = el; viewFn = fn; render(); }
function render() {
  queued = false;
  const next = viewFn();
  if (!rootV) { rootEl.innerHTML = ""; rootEl.appendChild(create(next)); }
  else if (rootV.tag !== next.tag) { rootEl.replaceChild(create(next), rootV.el); }
  else update(rootV, next);
  rootV = next;
  afterRender.splice(0).forEach((f) => f());
}
const afterRender = [];
/** Re-renders on the next frame (cheap to call often). */
export function invalidate(then) {
  if (then) afterRender.push(then);
  if (!queued) { queued = true; requestAnimationFrame(render); }
}

// ------------------------------------------------------------------ native bridge
const native = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.pb;
export const inShell = !!native;
const listeners = {};

/** Calls the native shell. Rejects with the shell's message on failure. */
export async function call(method, args = {}) {
  if (!native) throw new Error("This page needs the PixelBro app.");
  return native.postMessage({ method, args });
}

export function on(type, fn) { (listeners[type] = listeners[type] || []).push(fn); }

window.__pb = {
  emit(type, data) {
    for (const fn of listeners[type] || []) {
      try { fn(data); } catch (e) { console.error(type, e); }
    }
  },
};

// ------------------------------------------------------------------ API (proxied to PixelBro's server by the shell)
export class ApiError extends Error {
  constructor(status, message, offline = false) { super(message); this.status = status; this.offline = offline; }
}

export async function api(path, { method = "GET", json, query, body, headers = {}, raw = false } = {}) {
  let url = path;
  if (query) {
    const q = new URLSearchParams(Object.entries(query).filter(([, v]) => v != null && v !== ""));
    if ([...q].length) url += (url.includes("?") ? "&" : "?") + q;
  }
  const init = { method, headers: { ...headers } };
  if (json !== undefined) { init.body = JSON.stringify(json); init.headers["Content-Type"] = "application/json"; }
  else if (body !== undefined) init.body = body;
  let res;
  try { res = await fetch(url, init); }
  catch (e) { throw new ApiError(0, "PixelBro can't be reached right now.", true); }
  if (raw) return res;
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const detail = data && typeof data === "object" ? data.detail : null;
    throw new ApiError(res.status, typeof detail === "string" ? detail : `Error ${res.status}`,
      !!(data && data.offline));
  }
  return data;
}

// ------------------------------------------------------------------ small helpers
export const $ = (sel) => document.querySelector(sel);
export const cls = (...parts) => parts.filter(Boolean).join(" ");
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
export function ago(sec) {
  if (!sec) return "";
  const d = sec - Date.now() / 1000;
  const a = Math.abs(d);
  if (a < 45) return d < 0 ? "just now" : "in a moment";
  for (const [unit, size] of [["minute", 60], ["hour", 3600], ["day", 86400], ["week", 604800], ["month", 2592000], ["year", 31536000]]) {
    const next = { minute: 3600, hour: 86400, day: 604800, week: 2592000, month: 31536000, year: Infinity }[unit];
    if (a < next) return rtf.format(Math.round(d / size), unit);
  }
  return "";
}

export function bytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(u.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
  return `${(n / 1024 ** i).toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
}

/** Markdown-ish text to safe HTML: everything is escaped first, then a small set of formatting is added back. */
export function md(text) {
  const blocks = [];
  let s = esc(text).replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(`<pre><code>${code.replace(/\n$/, "")}</code></pre>`);
    return `\u0000${blocks.length - 1}\u0000`;
  });
  s = s
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
    .replace(/(^|\s)_([^_\n]+)_(?=\s|$|[.,!?])/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" data-ext="1">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" data-ext="1">$2</a>');
  const lines = s.split("\n");
  const out = [];
  let list = null;
  for (const line of lines) {
    const m = line.match(/^\s*([-*•]|\d+[.)])\s+(.*)$/);
    const hd = line.match(/^(#{1,4})\s+(.*)$/);
    if (m) {
      const kind = /\d/.test(m[1]) ? "ol" : "ul";
      if (list !== kind) { if (list) out.push(`</${list}>`); out.push(`<${kind}>`); list = kind; }
      out.push(`<li>${m[2]}</li>`);
      continue;
    }
    if (list) { out.push(`</${list}>`); list = null; }
    if (hd) out.push(`<div class="md-h md-h${hd[1].length}">${hd[2]}</div>`);
    else out.push(line === "" ? "<br>" : `<div>${line}</div>`);
  }
  if (list) out.push(`</${list}>`);
  return out.join("").replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[+i]).replace(/(<br>){3,}/g, "<br><br>");
}

export function hexColor(c, fallback = "#ff4d5e") {
  return typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c) ? c : fallback;
}

export function initials(name) {
  return String(name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((p) => p[0].toUpperCase()).join("") || "?";
}

export function haptic(kind = "tap") { if (inShell) call("shell.haptic", { kind }).catch(() => {}); }

/** Opens the system file picker and calls `onFiles(files)` with what was chosen. The input stays in the page while
 *  the picker is open: iOS WebKit can drop a detached input, and then the choice never arrives. */
export function pickFiles({ accept = "", multiple = false } = {}, onFiles) {
  const inp = document.createElement("input");
  inp.type = "file";
  if (multiple) inp.multiple = true;
  if (accept) inp.accept = accept;
  inp.style.cssText = "position:fixed;left:-9999px;top:0;width:1px;height:1px;opacity:0";
  document.body.appendChild(inp);
  const done = () => { inp.onchange = inp.oncancel = null; setTimeout(() => inp.remove(), 0); };
  inp.onchange = () => { const files = [...(inp.files || [])]; done(); if (files.length) onFiles(files); };
  inp.oncancel = done;
  inp.click();
}
