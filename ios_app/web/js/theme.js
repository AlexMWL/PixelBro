// Themes: an accent colour, a wallpaper the glass floats over, and light or dark. Saved on this iPhone (the shell's
// preferences when it has them, else this page's storage). The shell tints its native glass tab bar to match.
import { call, inShell, invalidate } from "./core.js";

// The same eight themes as the web app (static/glass.css, 2026-11-28 redesign), then the animated extras.
export const THEMES = [
  { id: "midnight", name: "Midnight", accent: "#7c8cff", accent2: "#c084fc", wall: ["#4f46e5", "#0e7490", "#9333ea"], dark: "#070913", light: "#eef0fa" },
  { id: "graphite", name: "Graphite", accent: "#0a84ff", accent2: "#64d2ff", wall: ["#52525b", "#27272a", "#1e40af"], dark: "#0a0a0c", light: "#f2f2f5" },
  { id: "aurora", name: "Aurora", accent: "#2dd4bf", ink: "#032520", accent2: "#818cf8", wall: ["#10b981", "#6366f1", "#22d3ee"], dark: "#05111a", light: "#edf8f5" },
  { id: "pixelbro", name: "PixelBro", accent: "#ff4d6a", accent2: "#a855f7", wall: ["#ff4d6a", "#7c3aed", "#22d3ee"], dark: "#0b0a18", light: "#f6f1fb" },
  { id: "ocean", name: "Ocean", accent: "#3b82f6", accent2: "#06b6d4", wall: ["#2563eb", "#0891b2", "#6366f1"], dark: "#050c1d", light: "#edf3fc" },
  { id: "sunset", name: "Sunset", accent: "#fb7a3c", accent2: "#ec4899", wall: ["#f97316", "#db2777", "#eab308"], dark: "#140a0c", light: "#fcf2ec" },
  { id: "forest", name: "Forest", accent: "#4ade80", ink: "#04240f", accent2: "#eab308", wall: ["#16a34a", "#ca8a04", "#0d9488"], dark: "#06120a", light: "#f0f6ee" },
  { id: "lavender", name: "Lavender", accent: "#c084fc", accent2: "#f472b6", wall: ["#a855f7", "#ec4899", "#60a5fa"], dark: "#0f0a1b", light: "#f5f0fc" },
  // Animated: the wallpaper moves behind the glass (app.css, :root[data-anim]). Still when Reduce Motion is on.
  { id: "lights", anim: "lights", name: "Borealis", accent: "#34d399", ink: "#03241a", accent2: "#818cf8", wall: ["#10b981", "#6366f1", "#22d3ee"], dark: "#030a12", light: "#eef7f4" },
  { id: "lava", anim: "lava", name: "Lava Lamp", accent: "#fb923c", ink: "#2b0d00", accent2: "#f43f5e", wall: ["#f97316", "#e11d48", "#facc15"], dark: "#12060a", light: "#fdf1ea" },
  { id: "stars", anim: "stars", name: "Starfield", accent: "#a78bfa", accent2: "#38bdf8", wall: ["#4c1d95", "#0c4a6e", "#312e81"], dark: "#02030a", light: "#eef0fb" },
  { id: "neon", anim: "neon", name: "Neon Grid", accent: "#e879f9", ink: "#2a0530", accent2: "#22d3ee", wall: ["#c026d3", "#0891b2", "#7c3aed"], dark: "#0a0314", light: "#f8eefc" },
  { id: "sea", anim: "sea", name: "Deep Sea", accent: "#22d3ee", ink: "#032530", accent2: "#3b82f6", wall: ["#0e7490", "#1d4ed8", "#0f766e"], dark: "#010b14", light: "#eaf6fa" },
];
export const STATIC_THEMES = THEMES.filter((t) => !t.anim);
export const ANIMATED_THEMES = THEMES.filter((t) => t.anim);
export const APPEARANCES = [["auto", "Automatic"], ["light", "Light"], ["dark", "Dark"]];

const KEY = "pixelbro.theme";
const state = { theme: "midnight", appearance: "dark", mode: "standard", v: 2 };
try {
  const saved = JSON.parse(localStorage.getItem(KEY) || "{}");
  // Before the 2026-11-28 redesign the default was PixelBro: move people who never picked a theme to the new default
  if (!saved.v && (!saved.theme || saved.theme === "pixelbro")) saved.theme = "midnight";
  Object.assign(state, saved, { v: 2 });
} catch {}

const media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
export const themeId = () => (THEMES.some((t) => t.id === state.theme) ? state.theme : "midnight");
export const theme = () => THEMES.find((t) => t.id === themeId());
export const appearance = () => state.appearance;
/** The mobile experience: "standard" (tabs and screens) or "pixelos" (a desktop with icons and windows, js/pixelos.js). */
export const MODES = [["standard", "Standard"], ["pixelos", "PixelOS"]];
export const mode = () => (state.mode === "pixelos" ? "pixelos" : "standard");
/** The scheme in effect right now: "light" or "dark". */
export const scheme = () => (state.appearance === "auto" ? (media && media.matches ? "light" : "dark") : state.appearance === "light" ? "light" : "dark");

/** Puts the theme on the page: CSS variables and data attributes that app.css keys off. */
export function applyTheme() {
  const t = theme(), s = scheme(), root = document.documentElement;
  root.dataset.scheme = s;
  root.dataset.theme = t.id;
  root.dataset.anim = t.anim || "";
  root.dataset.mode = mode();
  const set = (k, v) => root.style.setProperty(k, v);
  set("--accent-base", t.accent); set("--accent2", t.accent2); set("--on-accent", t.ink || "#fff");
  set("--wall1", t.wall[0]); set("--wall2", t.wall[1]); set("--wall3", t.wall[2]);
  set("--bg", s === "light" ? t.light : t.dark);
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", s);
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", s === "light" ? t.light : t.dark);
}

/** Settings for the shell's native tab bar and background (older shells ignore what they don't know). */
export function chromeTheme(op) {
  const t = theme();
  return { accent: op ? "op" : t.accent, scheme: state.appearance, bg: scheme() === "light" ? t.light : t.dark };
}

const prefListeners = [];
/** Called with the new state whenever the person changes theme, light/dark or mode (their userspace keeps them). */
export function onPrefs(fn) { prefListeners.push(fn); }
function save() {
  try { localStorage.setItem(KEY, JSON.stringify(state)); } catch {}
  for (const fn of prefListeners) { try { fn({ ...state }); } catch {} }
  if (inShell) call("prefs.set", { theme: state.theme, appearance: state.appearance, mode: state.mode, v: 2 }).catch(() => {});
}
export function setTheme(id) { state.theme = id; save(); applyTheme(); invalidate(); }
export function setAppearance(a) { state.appearance = a; save(); applyTheme(); invalidate(); }
export function setMode(m) { state.mode = m === "pixelos" ? "pixelos" : "standard"; save(); applyTheme(); invalidate(); }
/** The shell keeps a copy too (page storage can be cleared); it wins when present. */
export function adoptShellPrefs(prefs) {
  if (!prefs) return;
  let changed = false;
  // (the shell's copy from before the redesign still says PixelBro: the new default wins once)
  if (prefs.theme && prefs.theme !== state.theme && !(prefs.theme === "pixelbro" && !prefs.v)) { state.theme = prefs.theme; changed = true; }
  if (prefs.appearance && prefs.appearance !== state.appearance) { state.appearance = prefs.appearance; changed = true; }
  if ((prefs.mode === "pixelos" || prefs.mode === "standard") && prefs.mode !== state.mode) { state.mode = prefs.mode; changed = true; }
  if (changed) { try { localStorage.setItem(KEY, JSON.stringify(state)); } catch {} applyTheme(); invalidate(); }
}

media?.addEventListener?.("change", () => { if (state.appearance === "auto") { applyTheme(); invalidate(); } });
applyTheme();
