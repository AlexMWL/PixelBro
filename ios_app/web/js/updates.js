// App updates (2026-11-30, the user's spec): a new version downloads by itself and starts with the app (a fresh start,
// or coming back after 10+ minutes away). If it arrives while the app is in use, this asks "New version ready, restart?"
// with Restart now / Next time I open the app. The prompt is the page's own on Android (any shell) and on iPhone shells
// from level 5 (they hide their native banner when told shell.updateUI); older iPhone shells keep their banner.
import { call, inShell, invalidate } from "./core.js";
import { S } from "./store.js";
import { confirm } from "./ui.js";

const asked = new Set();   // pending builds already asked about in this session
let told = false;

const pagePrompts = () => inShell && (S.shell?.platform === "android" || Number(S.shell?.shell || 0) >= 5);

/** Called on every render: tells a capable shell the page asks itself, and asks once per downloaded build. */
export function updatePrompt() {
  if (!pagePrompts()) return;
  if (!told) { told = true; call("shell.updateUI", { prompt: true }).catch(() => {}); }
  const up = S.shell?.update;
  if (!up || up.state !== "ready" || !up.pending || asked.has(up.pending) || document.hidden) return;
  asked.add(up.pending);
  const ver = /^Version (.+) is ready$/.exec(up.message || "")?.[1];
  setTimeout(() => confirm({
    title: "New version ready, restart?",
    message: `PixelBro ${ver ? `${ver} ` : ""}is downloaded. Restart now to use it, or it starts by itself the next time you open the app.`,
    actions: [
      { label: "Restart now", run: () => call("shell.applyUpdate").catch(() => {}) },
      { label: "Next time I open the app", run: () => invalidate() },
    ],
  }), 0);
}
