// The floating "Ask AI" button (2026-11-30): tap it and a small chat bubble opens over whatever is on screen; tap it
// again and the bubble folds back into the button. Questions go to the person's own locked "Quick Chats" channel (it's in
// the channel list like any chat), and, unless they switch it off, PixelBro also sees what's on the screen: the visible
// text of the screen or PixelOS window in front, or for a PixelOS app, the app itself (the server adds its code). The
// screen is used for that one reply and never saved in the chat.
import { h, invalidate, cls, haptic } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { top, push, overlays, Rich, Spinner, Img } from "./ui.js";
import { mode } from "./theme.js";
import { pixelosFocused } from "./pixelos.js";
import { D, saveD } from "./userspace.js";

// The button can be dragged anywhere (2026-11-30: it sat on top of chat's send button); where it was left is kept in the
// person's userspace (D.prefs.askai = {r, b}: px from the right and bottom edges), and the bubble opens on whichever
// side of it has room
const DRAG = { start: null, base: null, moved: false, justDragged: false, r: 0, b: 0 };
// Open, the chat window sits above the button and the button stays at the window's bottom-right corner: the pair is
// kept wholly on screen (2026-11-30: dragged high, the window pushed the button off the top, so it couldn't be closed)
const FAB = 54, GAP = 10, TOP_ROOM = 44;
function panelSize() {
  const el = document.querySelector(".askai-panel");
  return { w: el?.offsetWidth || Math.min(360, window.innerWidth - 28), h: el?.offsetHeight || Math.min(window.innerHeight * 0.62, 560) };
}
function clampPos(r, b, open = A.open) {
  const maxR = open ? window.innerWidth - panelSize().w - 8 : window.innerWidth - 60;
  const maxB = open ? window.innerHeight - panelSize().h - FAB - GAP - TOP_ROOM : window.innerHeight - 60;
  return { r: Math.max(6, Math.min(maxR, r)), b: Math.max(6, Math.min(maxB, b)) };
}
const fabDrag = {
  onPointerdown: (e) => {
    if (e.button > 0) return;
    const box = e.currentTarget.getBoundingClientRect();
    DRAG.start = { x: e.clientX, y: e.clientY };
    DRAG.base = { r: window.innerWidth - box.right, b: window.innerHeight - box.bottom };
    DRAG.moved = false;
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch {}
  },
  onPointermove: (e) => {
    if (!DRAG.start) return;
    const dx = e.clientX - DRAG.start.x, dy = e.clientY - DRAG.start.y;
    if (!DRAG.moved && Math.hypot(dx, dy) < 7) return;
    DRAG.moved = true;
    const p = clampPos(DRAG.base.r - dx, DRAG.base.b - dy);
    DRAG.r = p.r; DRAG.b = p.b;
    const wrap = e.currentTarget.closest(".askai");
    if (wrap) { wrap.style.right = `${p.r}px`; wrap.style.bottom = `${p.b}px`; wrap.classList.add("dragging"); }
  },
  onPointerup: () => {
    if (!DRAG.start) return;
    DRAG.start = null;
    if (!DRAG.moved) return;
    DRAG.justDragged = true; setTimeout(() => { DRAG.justDragged = false; }, 50);
    D.prefs = { ...D.prefs, askai: { r: Math.round(DRAG.r), b: Math.round(DRAG.b) } };
    saveD(); haptic("soft"); invalidate();
  },
  onPointercancel: () => { DRAG.start = null; },
};

const A = { open: false, draft: "", screen: true };
/** After the window opens (its real size is known): nudge the pair back on screen if it doesn't fit. */
function keepOnScreen() {
  const wrap = document.querySelector(".askai");
  if (!wrap || !A.open || DRAG.start) return;
  const r = parseFloat(wrap.style.right) || 14, b = parseFloat(wrap.style.bottom) || 0;
  const p = clampPos(r, b, true);
  if (p.r !== r || p.b !== b) { wrap.style.right = `${p.r}px`; wrap.style.bottom = `${p.b}px`; }
}
try { A.screen = localStorage.getItem("pixelbro.askai.screen") !== "0"; } catch {}

function visibleText(el) {
  if (!el) return "";
  const t = (el.innerText || "").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  return t.length > 5000 ? t.slice(0, 5000) + " …" : t;
}

/** What's on the screen right now (the bubble itself is never part of it). */
function screenNow() {
  if (mode() === "pixelos") {
    const f = pixelosFocused();
    if (f && f.kind === "frame") return { title: f.title, where: "a PixelOS app window", app_id: f.appId, text: "" };
    if (f) return { title: f.title, where: "a PixelOS window", text: visibleText(f.el) };
    return { title: "PixelOS desktop", where: "PixelOS", text: visibleText(document.querySelector(".pxo-desk")) };
  }
  const scr = [...document.querySelectorAll(".app > .screen")].pop();
  const title = scr?.querySelector(".bar-title")?.textContent?.trim() || scr?.querySelector(".large-title")?.textContent?.trim() || "";
  return { title, where: "the PixelBro app", text: visibleText(scr?.querySelector("main")) };
}

async function sendIt() {
  const text = A.draft.trim();
  if (!text) return;
  A.draft = "";
  haptic("tap");
  const screen = A.screen ? screenNow() : null;
  invalidate();
  await St.sendQuick(text, screen);
}

function Msg(m, i) {
  const me = m.role === "user";
  return h("div", { key: m.id ?? `q${i}`, class: cls("askai-msg", me ? "me" : "ai") },
    me ? h("div", { class: "askai-text" }, m.content) : Rich(m.content || ""),
    m.metadata?.image_url ? Img({ src: m.metadata.image_url, class: "askai-img" }) : null);
}

export function AskAI() {
  // PixelOS only (2026-11-30, the user's spec): never in the standard layout
  if (!S.paired || overlays.sheets.length || overlays.dialog || mode() !== "pixelos") return null;
  const pxo = true, inChat = false;
  const id = S.quickChat;
  const msgs = (id && S.messages[id]) || [];
  const busy = id && (S.sending[id] || S.streaming[id] != null);
  const toggle = async () => {
    haptic("soft");
    A.open = !A.open;
    invalidate();
    if (A.open) await St.quickChatId();
  };
  const at = D.prefs?.askai ? clampPos(D.prefs.askai.r, D.prefs.askai.b) : null;
  // closed, the button may sit anywhere; open, the window always goes above it (never flipped below or to the side)
  const flip = false, left = false;
  if (A.open && at) requestAnimationFrame(keepOnScreen);
  return h("div", { class: cls("askai", pxo && "in-pxo", inChat && "in-chat", A.open && "open", at && "placed", flip && "flip", left && "left"),
    style: at ? { right: `${at.r}px`, bottom: `${at.b}px` } : {} },
    A.open ? h("div", { key: "panel", class: "askai-panel glass-strong", onPointerdown: (e) => e.stopPropagation() },
      h("div", { class: "askai-head" },
        h("span", { class: "askai-title" }, icon("sparkles", 16), "Ask AI"),
        h("button", { class: cls("askai-chip", A.screen && "on"), "aria-label": "Let PixelBro see this screen",
          onClick: () => { A.screen = !A.screen; try { localStorage.setItem("pixelbro.askai.screen", A.screen ? "1" : "0"); } catch {} haptic("tap"); invalidate(); } },
          icon("eye", 13), A.screen ? "Sees this screen" : "Screen off"),
        id ? h("button", { class: "askai-link", "aria-label": "Open Quick Chats", onClick: () => { A.open = false; push("chat", { id }); } }, icon("chat", 15)) : null),
      h("div", { class: "askai-list", ref: (el) => { el.scrollTop = el.scrollHeight; }, refAlways: true },
        !id ? h("div", { class: "askai-empty" }, Spinner(true)) : msgs.length ? msgs.slice(-12).map(Msg)
          : h("div", { class: "askai-empty" }, A.screen ? "Ask about what's on your screen, or anything else." : "Ask PixelBro anything."),
        id && S.streaming[id] ? h("div", { class: "askai-msg ai" }, Rich(S.streaming[id])) : null,
        busy && !S.streaming[id] ? h("div", { class: "askai-msg ai typing" }, h("i"), h("i"), h("i")) : null),
      S.error && A.open ? h("div", { class: "askai-err" }, S.error) : null,
      h("div", { class: "askai-compose" },
        h("input", { class: "askai-input", value: A.draft, placeholder: A.screen ? "Ask about this screen…" : "Quick chat…", enterkeyhint: "send",
          onInput: (e) => { A.draft = e.target.value; invalidate(); }, onKeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); sendIt(); } } }),
        h("button", { class: cls("askai-send", A.draft.trim() && !busy && "ready"), disabled: !A.draft.trim() || busy, "aria-label": "Send", onClick: sendIt },
          busy ? Spinner(true) : icon("up", 18, { weight: 2.6 })))) : null,
    h("button", { key: "fab", class: "askai-fab", "aria-label": A.open ? "Close Ask AI" : "Ask AI (drag to move)", ...fabDrag,
      onClick: () => { if (!DRAG.justDragged) toggle(); } },
      A.open ? icon("down", 22, { weight: 2.6 }) : icon("sparkles", 24, { weight: 2.2 })));
}
