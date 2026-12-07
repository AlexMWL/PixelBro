import { h, invalidate, cls, haptic, md, call, inShell, hexColor, initials } from "./core.js";
import { icon } from "./icons.js";
import { S } from "./store.js";

// ------------------------------------------------------------------ navigation: one stack per tab
// 2026-11-28 layout: Home, Chats, Studio (pictures, songs, videos), People (dossiers, tasks, notes), Settings (you +
// PixelBro's controls). The iPhone shell draws these as its native tab bar (SF Symbols); Android draws the page's own.
export const TABS = [
  { id: "home", title: "Home", icon: "home", symbol: "house.fill" },
  { id: "chats", title: "Chats", icon: "chat", symbol: "bubble.left.and.bubble.right.fill" },
  { id: "gallery", title: "Studio", icon: "sparkles", symbol: "sparkles.rectangle.stack.fill" },
  { id: "life", title: "People", icon: "people", symbol: "person.2.fill" },
  { id: "settings", title: "Settings", icon: "dial", symbol: "gearshape.fill" },
];
let seq = 0;
export const nav = { tab: "home", dir: "", stacks: {} };
for (const t of TABS) nav.stacks[t.id] = [{ name: t.id, params: {}, st: {}, id: ++seq }];

export const top = () => nav.stacks[nav.tab][nav.stacks[nav.tab].length - 1];
export function push(name, params = {}) {
  nav.stacks[nav.tab].push({ name, params, st: {}, id: ++seq });
  nav.dir = "push";
  haptic("soft");
  invalidate();
}
export function pop() {
  const st = nav.stacks[nav.tab];
  if (st.length > 1) { st.pop(); nav.dir = "pop"; invalidate(); }
}
export function selectTab(id) {
  if (nav.onSelect && nav.onSelect(id)) return;  // PixelOS: a tab opens (or brings forward) its window instead
  if (nav.tab === id) { const st = nav.stacks[id]; if (st.length > 1) { st.length = 1; nav.dir = "pop"; } }
  else { nav.tab = id; nav.dir = "fade"; }
  invalidate();
}
/** Removes screens whose subject is gone (e.g. a chat that just became hidden). */
export function prune(test) {
  for (const id in nav.stacks) {
    const st = nav.stacks[id];
    const keep = [st[0], ...st.slice(1).filter((e) => !test(e))];
    if (keep.length !== st.length) { nav.stacks[id] = keep; nav.dir = "pop"; }
  }
}

// ------------------------------------------------------------------ sheets and dialogs
export const overlays = { sheets: [], dialog: null };
export function openSheet(render, opts = {}) {
  overlays.sheets.push({ render, st: opts.state || {}, id: ++seq, tall: !!opts.tall });
  haptic("soft");
  invalidate();
}
export function closeSheet() { overlays.sheets.pop(); invalidate(); }

/** An iOS-style action sheet. actions: [{label, tone: "danger"|"accent", run}] */
export function confirm({ title, message, actions }) {
  overlays.dialog = { title, message, actions };
  haptic("warning");
  invalidate();
}
export function closeDialog() { overlays.dialog = null; invalidate(); }

export function promptText({ title, value = "", placeholder = "", ok = "Save", run }) {
  openSheet((st) => SheetFrame({
    title, done: ok, doneDisabled: !st.v.trim(),
    onDone: () => { closeSheet(); run(st.v.trim()); },
    children: h("div", { class: "pad" }, Field({ value: st.v, placeholder, autofocus: true, onInput: (v) => { st.v = v; invalidate(); },
      onEnter: () => { if (st.v.trim()) { closeSheet(); run(st.v.trim()); } } })),
  }), { state: { v: value } });
}

export function SheetFrame({ title, cancel = "Cancel", done, onDone, doneDisabled, busy, children, tint }) {
  return h("div", { class: "sheet-inner" },
    h("div", { class: "grabber" }),
    h("div", { class: "sheet-head" },
      h("button", { class: "link", onClick: closeSheet }, cancel),
      h("div", { class: "sheet-title" }, title),
      done ? h("button", { class: cls("link strong", tint), disabled: doneDisabled || busy, onClick: onDone }, busy ? Spinner() : done) : h("span", { class: "link-spacer" })),
    h("div", { class: "sheet-body" }, children));
}

// ------------------------------------------------------------------ pieces
export const Spinner = (small) => h("span", { class: cls("spinner", small && "small") });

export function Card({ tint, class: c, children, onClick, style }) {
  return h("div", { class: cls("card glass", tint && `tint-${tint}`, onClick && "tappable", c), onClick, style }, children);
}

export const Mono = (text, tone) => h("div", { class: cls("mono", tone && `fg-${tone}`) }, text);

export function Badge(text, tone = "brand", ic) {
  return h("span", { class: `badge bg-${tone}` }, ic ? icon(ic, 10, { weight: 3 }) : null, text);
}

export const Dot = (tone, pulse) => h("span", { class: cls("dot", `bg-solid-${tone}`, pulse && "pulse") });

/** PixelBro himself: a little computer chip with a face, in the theme's colour. It blinks now and then; while he's
 *  working the pins light up and his eyes dart about. (Still called Orb: it replaced the glowing ball.) */
const PIN_AT = [21, 32, 43];
export function Orb({ size = 40, active = false, tone = "brand" } = {}) {
  const pins = PIN_AT.flatMap((p) => [
    h("rect", { x: p - 2, y: 3, width: 4, height: 10, rx: 2 }), h("rect", { x: p - 2, y: 51, width: 4, height: 10, rx: 2 }),
    h("rect", { x: 3, y: p - 2, width: 10, height: 4, rx: 2 }), h("rect", { x: 51, y: p - 2, width: 10, height: 4, rx: 2 })]);
  return h("div", { class: cls("orb", `orb-${tone}`, active && "active"), style: { width: `${size}px`, height: `${size}px`, "--s": `${size}px` } },
    h("b"),
    h("svg", { viewBox: "0 0 64 64", class: "orb-pins", "aria-hidden": "true" }, pins),
    h("i"),
    h("svg", { viewBox: "0 0 64 64", class: "orb-face", "aria-hidden": "true" },
      h("g", { class: "orb-eyes" }, h("rect", { x: 22.5, y: 24, width: 6, height: 10, rx: 3 }), h("rect", { x: 35.5, y: 24, width: 6, height: 10, rx: 3 })),
      h("path", { class: "orb-mouth", d: "M25.5 39.5 Q32 45 38.5 39.5" })));
}

export function Toggle({ on, onChange, tone = "ok", disabled }) {
  return h("button", { class: cls("toggle", on && `on tg-${tone}`), role: "switch", "aria-checked": on ? "true" : "false", disabled,
    onClick: (e) => { e.stopPropagation(); haptic("tap"); onChange(!on); } }, h("i"));
}

export function Button({ label, icon: ic, kind = "glass", onClick, disabled, busy, full, tone, small }) {
  return h("button", { class: cls("btn", `btn-${kind}`, tone && `tone-${tone}`, full && "full", small && "small"), disabled: disabled || busy,
    onClick: (e) => { haptic("tap"); onClick && onClick(e); } },
  busy ? Spinner(true) : ic ? icon(ic, small ? 15 : 17) : null, label ? h("span", null, label) : null);
}

/** A grouped list section, like an iOS form. */
export function Group({ title, footer, children, class: c }) {
  return h("section", { class: cls("group", c) },
    title ? h("div", { class: "group-title" }, title) : null,
    h("div", { class: "group-body glass" }, children),
    footer ? h("div", { class: "group-foot" }, footer) : null);
}

export function Row({ icon: ic, tone = "brand", title, sub, value, valueTone, chevron, onClick, right, danger, key, class: c }) {
  return h("div", { key, class: cls("row", (onClick || chevron) && "tappable", danger && "danger", c), onClick },
    ic ? h("span", { class: `row-ico bg-${tone} fg-${tone}` }, icon(ic, 17)) : null,
    h("div", { class: "row-main" }, h("div", { class: cls("row-title", right && "wrap") }, title), sub ? h("div", { class: "row-sub" }, sub) : null),
    value != null ? h("div", { class: cls("row-value", valueTone && `fg-${valueTone}`) }, value) : null,
    right || null,
    chevron ? h("span", { class: "row-chev" }, icon("next", 15, { weight: 2.5 })) : null);
}

export function Segmented({ options, value, onChange }) {
  return h("div", { class: "segmented glass" }, options.map(([v, label]) =>
    h("button", { key: v, class: cls(v === value && "on"), onClick: () => { haptic("tap"); onChange(v); } }, label)));
}

export function Field({ value, placeholder, onInput, onEnter, type = "text", autofocus, class: c, multiline, rows = 4, disabled, mono, autocap = "sentences" }) {
  const props = { class: cls("field", mono && "mono-field", c), value: value ?? "", placeholder, disabled, autocapitalize: autocap,
    onInput: (e) => onInput && onInput(e.target.value),
    onKeydown: (e) => { if (e.key === "Enter" && !multiline && onEnter) { e.preventDefault(); onEnter(); } },
    ref: autofocus ? (el) => setTimeout(() => el.focus(), 350) : undefined };
  return multiline ? h("textarea", { ...props, rows }) : h("input", { ...props, type });
}

export const Empty = (ic, text) => h("div", { class: "empty" }, h("div", { class: "empty-ico" }, icon(ic, 30)), h("div", null, text));

export function ErrorBar(text, dismiss) {
  if (!text) return null;
  return h("div", { class: "error-bar glass tint-brand", onClick: dismiss }, icon("warn", 16), h("span", null, text), icon("x", 14));
}

export function Chips(items, tone = "violet", remove) {
  return h("div", { class: "chips" }, (items || []).map((t) =>
    h("span", { key: t, class: `chip bg-${tone} fg-${tone}` }, t,
      remove ? h("button", { class: "chip-x", onClick: () => remove(t) }, icon("x", 10, { weight: 3 })) : null)));
}

export function Gauge({ title, value, unit = "%", tone = "cpu", detail }) {
  const v = Math.max(0, Math.min(100, value ?? 0));
  const c = 2 * Math.PI * 23;
  return h("div", { class: "gauge" },
    h("div", { class: "gauge-ring" },
      h("svg", { viewBox: "0 0 54 54", width: 54, height: 54 },
        h("circle", { cx: 27, cy: 27, r: 23, class: "gauge-track" }),
        h("circle", { cx: 27, cy: 27, r: 23, class: `gauge-val stroke-${tone}`, "stroke-dasharray": `${(v / 100) * c} ${c}` })),
      h("span", null, value == null ? "--" : Math.round(value))),
    h("div", null, h("div", { class: "gauge-title" }, title), h("div", { class: "muted small" }, detail || (value != null ? unit : " "))));
}

export function Avatar({ name, color, size = 54 }) {
  const c = hexColor(color);
  return h("div", { class: "avatar", style: { width: `${size}px`, height: `${size}px`, "font-size": `${size * 0.36}px`,
    background: `linear-gradient(135deg, ${c}f2, ${c}73 55%, rgba(125,92,255,.6))`, "box-shadow": `0 0 ${size * 0.35}px ${c}73` } },
  initials(name));
}

export function Rich(text, extra = "") { return h("div", { class: cls("rich", extra), html: md(text) }); }

export function Img({ src, class: c, alt = "", onClick, fit = "cover" }) {
  return h("img", { class: cls("img", c), src, alt, loading: "lazy", decoding: "async", draggable: "false", style: { "object-fit": fit },
    onLoad: (e) => e.target.classList.add("loaded"), onClick });
}

// Songs play through PixelBro's one music player (js/music.js sets this when it loads), so only one plays at a time
// and every song shows in the mini player; without it, the plain built-in player.
export const audioHook = { render: null };
export function Audio({ src, title }) {
  if (audioHook.render) return audioHook.render({ src, title });
  return h("div", { class: "audio glass" },
    h("div", { class: "audio-head" }, h("span", { class: "audio-ico bg-brand fg-brand" }, icon("music", 18)), h("div", { class: "audio-title" }, title || "Song")),
    h("audio", { src, controls: true, preload: "metadata", playsinline: true }));
}

export function Video({ src, poster }) {
  return h("video", { class: "video", src, poster, controls: true, playsinline: true, preload: "metadata" });
}

export function CodeTiles(code, { hidden, small } = {}) {
  const chars = (code || "").padEnd(8, " ").slice(0, 8).split("");
  const tile = (ch, i) => h("span", { key: i, class: cls("tile", ch.trim() && "filled", small && "small") }, hidden && ch.trim() ? "•" : ch);
  return h("div", { class: "tiles" }, h("div", { class: "tile-group" }, chars.slice(0, 4).map(tile)), h("div", { class: "tile-group" }, chars.slice(4).map((c, i) => tile(c, i + 4))));
}

export function Ring({ seconds, total, size = 46 }) {
  const c = 2 * Math.PI * 20;
  const f = Math.max(0, Math.min(1, seconds / (total || 45)));
  return h("div", { class: "ring", style: { width: `${size}px`, height: `${size}px` } },
    h("svg", { viewBox: "0 0 46 46", width: size, height: size },
      h("circle", { cx: 23, cy: 23, r: 20, class: "gauge-track" }),
      h("circle", { cx: 23, cy: 23, r: 20, class: cls("gauge-val", seconds <= 8 ? "stroke-warn" : "stroke-brand"), "stroke-dasharray": `${f * c} ${c}` })),
    h("span", null, seconds));
}

export function NavTile({ title, sub, ic, tone, badge, onClick }) {
  return h("div", { class: "navtile glass tappable", onClick },
    h("span", { class: `navtile-ico bg-${tone} fg-${tone}` }, icon(ic, 20)),
    h("div", { class: "row-main" }, h("div", { class: "navtile-title" }, title), h("div", { class: "row-sub" }, sub)),
    badge ? Badge(badge, "brand") : null,
    h("span", { class: "row-chev" }, icon("next", 15, { weight: 2.5 })));
}

// ------------------------------------------------------------------ pull to refresh (direct DOM: runs per touch move)
export function pullToRefresh(el, refresh) {
  if (!el || el.__ptr) return;
  el.__ptr = true;
  let startY = null, dy = 0, busy = false;
  const ind = document.createElement("div");
  ind.className = "ptr";
  ind.innerHTML = '<span class="spinner small"></span>';
  el.prepend(ind);
  el.addEventListener("touchstart", (e) => { if (el.scrollTop <= 0 && !busy) startY = e.touches[0].clientY; }, { passive: true });
  el.addEventListener("touchmove", (e) => {
    if (startY == null) return;
    dy = Math.max(0, e.touches[0].clientY - startY);
    ind.style.height = `${Math.min(70, dy * 0.45)}px`;
    ind.style.opacity = Math.min(1, dy / 140);
    if (dy > 150 && !ind.dataset.armed) { ind.dataset.armed = "1"; haptic("soft"); }
  }, { passive: true });
  el.addEventListener("touchend", async () => {
    if (startY == null) return;
    startY = null;
    if (dy > 150 && !busy) {
      busy = true;
      ind.style.height = "50px";
      try { await refresh(); } finally { busy = false; }
    }
    dy = 0; delete ind.dataset.armed;
    ind.style.height = "0px"; ind.style.opacity = 0;
  }, { passive: true });
}

// ------------------------------------------------------------------ external links open in Safari
document.addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest("a[href]");
  if (!a) return;
  const href = a.getAttribute("href");
  if (/^https?:/i.test(href)) {
    e.preventDefault();
    if (inShell) call("shell.openURL", { url: href }).catch(() => {});
    else window.open(href, "_blank");
  }
});

export function copyText(text, note = "Copied") {
  const done = () => import("./store.js").then((m) => m.toast(note, { icon: "copy" }));
  if (inShell) call("shell.copy", { text, expires: 60 }).then(done).catch(() => {});
  else navigator.clipboard?.writeText(text).then(done);
}

export const accentTone = () => (S.session?.op_mode ? "op" : "brand");

/** A small live line graph of 0–100 values. */
export function Spark(values, tone = "cpu", { height = 34, max = 100 } = {}) {
  const v = values.length ? values : [0];
  const top = Math.max(max, ...v);
  const w = 100, n = Math.max(v.length - 1, 1);
  const pts = v.map((x, i) => `${((i / n) * w).toFixed(1)},${(height - (x / top) * (height - 3) - 1.5).toFixed(1)}`).join(" ");
  return h("svg", { class: `spark stroke-${tone}`, viewBox: `0 0 ${w} ${height}`, preserveAspectRatio: "none", height },
    h("polyline", { points: `0,${height} ${pts} ${w},${height}`, class: `spark-fill fill-${tone}` }),
    h("polyline", { points: pts, class: "spark-line" }));
}

/** A labelled horizontal bar (0–100). */
export function Bar({ label, value, detail, tone = "cpu" }) {
  const v = Math.max(0, Math.min(100, value || 0));
  return h("div", { class: "bar-row" },
    h("div", { class: "bar-head" }, h("span", null, label), h("span", { class: "muted num" }, detail ?? `${Math.round(v)}%`)),
    h("div", { class: "bar-track" }, h("i", { class: `bg-solid-${tone}`, style: { width: `${v}%` } })));
}
