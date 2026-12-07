import { h, mount, invalidate, cls, call, on, inShell, haptic, api } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { ensureSpace } from "./userspace.js";
import { updatePrompt } from "./updates.js";
import { S } from "./store.js";
import { TABS, nav, top, pop, push, selectTab, prune, overlays, closeSheet, closeDialog, Orb, pullToRefresh } from "./ui.js";
import { chatsScreen, chatScreen, localScreen } from "./chats.js";
import { galleryScreen } from "./gallery.js";
import { lifeScreen, dossierScreen } from "./life.js";
import { controlScreen, devicesScreen, deviceScreen, securityScreen, sentinelScreen, modelsScreen, slotScreen, checksScreen, mindScreen, optimizerScreen, personaScreen,
  networkScreen, nodeScreen, serverScreen, appUpdatesScreen, hardwareScreen } from "./control.js";
import { youScreen, settingsScreen, Pairing, phoneImagesScreen, appearanceScreen, notificationsScreen } from "./you.js";
import { homeScreen } from "./home.js";
import { chromeTheme, adoptShellPrefs, mode } from "./theme.js";
import { PixelOS, pixelosOff, pixelosBack } from "./pixelos.js";
import { AskAI } from "./askai.js";
import { musicScreen, MiniPlayer, current as musicCurrent } from "./music.js";

const screens = {
  chats: chatsScreen, chat: chatScreen, local: localScreen, gallery: galleryScreen, life: lifeScreen, dossier: dossierScreen,
  control: controlScreen, devices: devicesScreen, device: deviceScreen, security: securityScreen, sentinel: sentinelScreen, models: modelsScreen, checks: checksScreen,
  slot: slotScreen, mind: mindScreen, optimizer: optimizerScreen, persona: personaScreen, network: networkScreen, legion: networkScreen, node: nodeScreen, server: serverScreen,
  appupdates: appUpdatesScreen, hardware: hardwareScreen, you: youScreen, home: homeScreen, settings: settingsScreen, phoneimages: phoneImagesScreen, appearance: appearanceScreen,
  notifications: notificationsScreen, music: musicScreen,
};

// Errors before the app reports itself ready tell the shell this version is broken (it then goes back)
window.addEventListener("error", (e) => { if (inShell) call("shell.error", { message: `${e.message} (${(e.filename || "").split("/").pop()}:${e.lineno})` }).catch(() => {}); });
window.addEventListener("unhandledrejection", (e) => console.warn("unhandled", e.reason));

// ------------------------------------------------------------------ pieces of the frame
function Backdrop(tone) {
  return h("div", { class: cls("backdrop-fx", `fx-${tone}`) }, h("i", { class: "b1" }), h("i", { class: "b2" }), h("i", { class: "b3" }),
    h("i", { class: "fx fx1" }), h("i", { class: "fx fx2" }), h("i", { class: "grain" }));  // fx: animated themes only
}

// One "last screen" per tab: in PixelOS several tabs are on screen at once, each in its own window
const lastTops = {};
let curSpec = {};
function Screen(tabId = nav.tab, inWindow = false) {
  const stack = nav.stacks[tabId];
  const e = stack[stack.length - 1];
  const spec = (screens[e.name] || homeScreen)(e.params, e.st);
  if (tabId === nav.tab) curSpec = spec;
  const lastTop = lastTops[tabId];
  if (lastTop !== e) {
    if (lastTop && lastTop.onLeave && !Object.values(nav.stacks).some((s) => s.includes(lastTop))) lastTop.onLeave();
    e.dir = tabId === nav.tab ? nav.dir : "fade"; lastTops[tabId] = e;
  }
  e.refresh = spec.refresh; e.onLeave = spec.onLeave;
  if (!e.entered) { e.entered = true; if (spec.onEnter) queueMicrotask(spec.onEnter); }
  const isRoot = stack[0] === e;
  const prevTitle = "Back";
  return h("div", { key: e.id, class: cls("screen", `enter-${e.dir || "fade"}`, spec.chat && "is-chat", spec.hideTabs && "no-tabs") },
    h("header", { class: cls("bar", (e.scrolled || !spec.large) && "solid") },
      h("div", { class: "bar-side" }, isRoot ? spec.left || null : h("button", { class: "back glass", "aria-label": prevTitle, onClick: () => { haptic("tap"); nav.tab = tabId; pop(); } }, icon("back", 21, { weight: 2.6 }))),
      h("div", { class: cls("bar-title", spec.large && !e.scrolled && "hidden", !spec.large && "capsule glass") }, spec.title),
      h("div", { class: "bar-side right" }, spec.right || null)),
    h("main", {
      class: cls("scroll", spec.chat && "chat-scroll"),
      ref: (el) => {
        if (spec.refresh) pullToRefresh(el, () => e.refresh && e.refresh());
        if (spec.scroll) spec.scroll(el); else el.scrollTop = e.scrollTop || 0;
      },
      refAlways: !!spec.scroll,
      onScroll: (ev) => {
        const el = ev.target;
        e.scrollTop = el.scrollTop;
        const sc = el.scrollTop > 34;
        if (sc !== !!e.scrolled) { e.scrolled = sc; invalidate(); }
        if (spec.onScroll) spec.onScroll(el);
      },
    },
    spec.large ? h("h1", { class: "large-title" }, spec.title) : null,
    h("div", { class: "content" }, spec.body)),
    spec.footer || null);
}

function tabsConfig() {
  const spec = curSpec;
  return {
    tabs: TABS.map((t) => t.id === "settings"
      ? { ...t, symbol: St.opActive() ? "crown.fill" : t.symbol, badge: S.admin.gate?.is_locked ? "!" : S.shell.update?.state === "ready" ? "1" : "" }
      : { ...t, badge: "" }),
    selected: nav.tab,
    visible: S.paired && !spec.hideTabs && !overlays.sheets.length && mode() !== "pixelos",  // PixelOS draws its own bars
    ...chromeTheme(St.opActive()),
  };
}

let lastChrome = "";
function syncChrome() {
  if (!inShell || !S.ready) return;
  const cfg = S.paired ? tabsConfig() : { tabs: [], selected: "", visible: false, ...chromeTheme(false) };
  const json = JSON.stringify(cfg);
  if (json !== lastChrome) { lastChrome = json; call("shell.chrome", cfg).catch(() => {}); }
}

function WebTabs() {
  // Only outside the app (a plain browser): inside it the shell draws the native glass tab bar
  if (inShell && S.shell.nativeTabs !== false) return null;
  if (mode() === "pixelos") return null;
  const cfg = tabsConfig();
  if (!cfg.visible) return null;
  return h("nav", { class: "web-tabs glass" }, cfg.tabs.map((t) => h("button", { key: t.id, class: cls(t.id === nav.tab && "on"), onClick: () => selectTab(t.id) },
    icon(t.icon, 22), h("span", null, t.title))));
}

function sheetDrag(el) {
  let y0 = null, dy = 0;
  const sheet = el.closest(".sheet");
  el.addEventListener("touchstart", (e) => { y0 = e.touches[0].clientY; dy = 0; sheet.style.transition = "none"; }, { passive: true });
  el.addEventListener("touchmove", (e) => { if (y0 == null) return; dy = Math.max(0, e.touches[0].clientY - y0); sheet.style.transform = `translateY(${dy}px)`; }, { passive: true });
  el.addEventListener("touchend", () => {
    sheet.style.transition = "";
    if (dy > 120) closeSheet(); else sheet.style.transform = "";
    y0 = null;
  }, { passive: true });
}

function Overlays() {
  const d = overlays.dialog;
  return [
    ...overlays.sheets.map((s, i) => h("div", { key: `sheet${s.id}`, class: "sheet-wrap" },
      h("div", { class: "dim", onClick: closeSheet }),
      h("div", { class: cls("sheet glass-strong", s.tall && "tall"), style: { "--depth": overlays.sheets.length - 1 - i },
        ref: (el) => { const g = el.querySelector(".grabber, .viewer-bar"); if (g) sheetDrag(g); } }, s.render(s.st)))),
    d ? h("div", { key: "dialog", class: "dialog-wrap" },
      h("div", { class: "dim", onClick: closeDialog }),
      h("div", { class: "action-sheet" },
        h("div", { class: "as-group glass-strong" },
          d.title || d.message ? h("div", { class: "as-head" }, d.title ? h("div", { class: "as-title" }, d.title) : null, d.message ? h("div", { class: "as-msg" }, d.message) : null) : null,
          d.actions.map((a, i) => h("button", { key: i, class: cls("as-btn", a.tone && `as-${a.tone}`), onClick: () => { haptic(a.tone === "danger" ? "warning" : "tap"); closeDialog(); a.run && a.run(); } }, a.label))),
        h("button", { class: "as-cancel glass-strong", onClick: closeDialog }, "Cancel"))) : null,
    S.toast ? h("div", { key: `toast${S.toast.id}`, class: cls("toast glass-strong", `toast-${S.toast.tone}`) }, icon(S.toast.icon, 18), h("span", null, S.toast.text)) : null,
  ];
}

// ------------------------------------------------------------------ root
const pairState = {};
function view() {
  queueMicrotask(syncChrome);
  if (!S.ready) return h("div", { class: "app boot" }, Backdrop("brand"), Orb({ size: 80, active: true }));
  if (!inShell) return h("div", { class: "app boot" }, Backdrop("brand"), h("div", { class: "pad center" }, "Open this in the PixelBro app on your iPhone."));
  const tone = St.opActive() ? "op" : "brand";
  if (!S.paired) return h("div", { class: "app" }, Backdrop("brand"), Pairing(pairState), Overlays());
  ensureSpace();   // this person's desktop and preferences (js/userspace.js)
  updatePrompt();  // "New version ready, restart?" (js/updates.js)
  if (mode() === "pixelos") {
    return h("div", { class: cls("app pixelos-app", `tone-${tone}`) }, Backdrop(tone), PixelOS({ renderTab: (t) => Screen(t, true) }), AskAI(), Overlays());
  }
  pixelosOff();
  // The screen first (it decides whether this one has a tab bar), then the mini player above the tab bar while a song
  // is loaded (js/music.js); not over a chat's composer or the Music screen itself
  const screen = Screen();
  const mini = musicCurrent() && !curSpec.chat && !curSpec.hideTabs && top().name !== "music" ? MiniPlayer() : null;
  return h("div", { class: cls("app", `tone-${tone}`, inShell && S.shell.nativeTabs !== false && "native-tabs", mini && "has-mini") },
    Backdrop(tone), screen, mini, WebTabs(), AskAI(), Overlays());
}

// Live readings: while the app is on screen, ask PixelBro for fresh telemetry every 3 s (the overview, the System
// cards and their graphs), and refresh the hardware page when it's open.
setInterval(() => {
  if (!S.paired || document.visibilityState !== "visible") return;
  if (S.connected && inShell) call("ws.send", { action: "ping" }).catch(() => {});
  if (top().name === "hardware" && St.isHost()) St.loadHardware();
}, 3000);

function startSignedIn() {
  St.refreshAll();
  St.loadLocalChats();
  St.loadShell();
}

async function boot() {
  St.startEvents();
  on("tab", (id) => { selectTab(id); });
  on("tab_reselect", (id) => { selectTab(id); });
  // Android's back button (the Android shell sends "back"): close what's on top, step back, then leave the app
  on("back", () => {
    if (overlays.dialog) closeDialog();
    else if (overlays.sheets.length) closeSheet();
    else if (mode() === "pixelos") { if (!pixelosBack()) { call("shell.exit").catch(() => {}); return; } }
    else if (nav.stacks[nav.tab].length > 1) pop();
    else if (nav.tab !== "home") selectTab("home");
    else { call("shell.exit").catch(() => {}); return; }
    invalidate();
  });
  window.addEventListener("pb-paired", () => { S.paired = true; startSignedIn(); invalidate(); });
  // A chat that just became hidden (left OP mode, permissions changed) closes itself
  window.addEventListener("pb-chats", () => prune((e) => e.name === "chat" && !S.chats.some((c) => c.chat_id === e.params.id)));
  mount(document.getElementById("app"), view);
  await St.loadShell();
  adoptShellPrefs(S.shell.prefs);
  let auth = { paired: false };
  if (inShell) { try { auth = await call("auth.state"); } catch {} }
  S.paired = !!auth.paired;
  S.signedOutReason = auth.reason || "";
  if (S.paired) St.restoreCache(); else St.clearCache();   // their own things at once, from the phone's copy
  S.ready = true;
  console.log("boot: paired", S.paired, "build", S.shell.build);
  invalidate(() => { if (inShell) call("shell.ready", {}).catch(() => {}); });
  // A tapped notification opens its chat (also when the tap launched the app)
  // A tapped notification opens its chat at the message it was about (older shells only pass the chat id: ask the server)
  const openFromNotification = async (d) => {
    if (!d?.chat_id) return;
    let find = Number(d.message_id) || 0;
    if (!find) { try { find = Number((await api("/api/v1/notify/last", { query: { chat_id: d.chat_id } })).message_id) || 0; } catch {} }
    push("chat", find ? { id: d.chat_id, find } : { id: d.chat_id });
  };
  on("notify_open", openFromNotification);
  if (inShell && Number(S.shell?.shell || 0) >= 4) setTimeout(() => call("notify.pending").then(openFromNotification).catch(() => {}), 600);
  if (S.paired) St.loadNotify();
  if (S.paired) startSignedIn();
  // Debug builds of the shell can open a tab or screen on launch (automated screenshots)
  const t = S.shell.debugTab;
  if (t && nav.stacks[t]) { selectTab(t); if (S.shell.debugScreen) { nav.stacks[t].push({ name: S.shell.debugScreen, params: {}, st: {}, id: 99999 }); } invalidate(); }
}

boot();
