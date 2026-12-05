import { h, invalidate, cls, call, haptic, sleep, bytes } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { push, confirm, Card, Badge, Orb, Toggle, Button, Group, Row, Field, ErrorBar, Spinner, CodeTiles, Empty } from "./ui.js";
import { RoleHero, OpCard, controlScreen } from "./control.js";
import { STATIC_THEMES, ANIMATED_THEMES, APPEARANCES, themeId, theme, appearance, scheme, setTheme, setAppearance, mode, setMode } from "./theme.js";

/** Android: the app itself (its native part updates from PixelBro's server too, as a signed APK). */
function androidAppRows(a) {
  const rows = [Row({ icon: "phone", tone: "mac", title: "Android app", value: `${a.current_name} · build ${a.current_code}` })];
  if (a.state === "downloading") rows.push(Row({ title: "Downloading the app update", sub: `${Math.round((a.progress || 0) * 100)}%`, right: Spinner(true) }));
  else if (a.state === "ready") rows.push(Row({ title: h("span", { class: "fg-mac strong" }, `Install app update ${a.version_name} · build ${a.version_code}`),
    sub: a.can_install ? "PixelBro closes for a moment while it updates" : "First allow PixelBro to install updates (once)",
    onClick: () => call(a.can_install ? "app.install" : "app.allowInstalls").catch((e) => St.toast(e.message, { tone: "bad", icon: "warn" })) }));
  else if (a.state === "installing" || a.state === "failed") rows.push(Row({ title: "App update", sub: a.message }));
  return rows;
}

/** The shell's update line, with the build number of a downloaded version (the shell only names its version). */
function updateLine(up, sh) {
  const msg = up.message || (sh.keyPinned ? "Up to date" : "Not set up yet");
  if (up.state === "ready" && up.pending) {
    const m = /^Version (.+) is ready$/.exec(msg);
    return m ? `Version ${m[1]} · build ${up.pending} is ready` : `${msg} (build ${up.pending})`;
  }
  return msg;
}

const isAndroid = () => S.shell.platform === "android";

const pct = (im) => (im.total ? `${Math.floor((100 * im.received) / im.total)}%` : "");

// ------------------------------------------------------------------ picture models on this iPhone (shell v3+)
export function phoneImagesScreen(_, st) {
  const im = S.images;
  if (!im) return { title: "Picture models", body: Empty("image", `Update the app from Xcode to draw pictures on this ${St.ph()}.`) };
  const busy = !!im.downloading;
  return {
    title: "Picture models",
    onEnter: async () => { try { S.images = await call("images.status"); invalidate(); } catch {} },
    body: [
      h("div", { class: "muted small pad-x" }, `Download a picture model and this ${St.ph()} can draw pictures itself: for you here, and for PixelBro when your Mac and GPU helpers are busy. Models are Apple's own ${St.ph()} builds of Stable Diffusion. They're big, so use Wi-Fi and keep the app open while it downloads (the screen stays on).`),
      Group({ title: "Library", children: im.models.map((m) => {
        const dl = im.downloading === m.id;
        const using = im.active === m.id;
        return h("div", { key: m.id, class: "row col" },
          h("div", { class: "row-flat" },
            h("span", { class: "row-ico bg-op fg-op" }, icon("image", 17)),
            h("div", { class: "grow" }, h("div", { class: "row-title" }, m.name, using ? Badge("In use", "ok", "check") : null),
              h("div", { class: "row-sub" }, `${bytes(m.size)} · ${m.resolution} × ${m.resolution}`))),
          h("div", { class: "row-sub" }, m.detail),
          dl ? [h("div", { class: "progress" }, h("i", { style: { width: im.total ? `${(100 * im.received) / im.total}%` : "2%" } })),
            h("div", { class: "row-flat" }, h("span", { class: "muted small grow num" }, `${bytes(im.received)} of ${bytes(im.total)}`),
              Button({ label: "Stop", small: true, onClick: () => call("images.cancel") }))]
          : m.installed ? h("div", { class: "row-flat" },
              !using ? Button({ label: "Use this one", small: true, kind: "prominent", onClick: async () => { S.images = await call("images.use", { id: m.id }); invalidate(); } }) : null,
              Button({ label: "Delete", small: true, tone: "danger", onClick: () => confirm({ title: `Delete ${m.name}?`, message: `Frees ${bytes(m.size)}. You can download it again later.`,
                actions: [{ label: "Delete", tone: "danger", run: async () => { S.images = await call("images.delete", { id: m.id }); invalidate(); } }] }) }))
          : Button({ label: `Download (${bytes(m.size)})`, icon: "download", small: true, kind: "prominent", disabled: busy,
              onClick: async () => { haptic("tap"); S.images = await call("images.download", { id: m.id }); invalidate(); } }));
      }) }),
      im.error ? h("div", { class: "note glass fg-warn" }, icon("warn", 15), `Download stopped: ${im.error}. Tap Download to carry on where it left off.`) : null,
      im.active ? Group({ title: "Try it", children: [
        h("div", { class: "row col" }, Field({ value: st.prompt ?? "", placeholder: "A lighthouse on a cliff at sunset", onInput: (v) => { st.prompt = v; invalidate(); } })),
        Row({ icon: "wand", tone: "op", title: im.generating ? `Drawing… step ${im.step} of ${im.steps}` : `Draw it on this ${St.ph()}`,
          right: im.generating ? Spinner(true) : null,
          onClick: im.generating ? null : async () => {
            st.result = null; st.err = null; invalidate();
            try { st.result = await call("images.generate", { prompt: (st.prompt || "A lighthouse on a cliff at sunset").trim() }); haptic("success"); }
            catch (e) { st.err = e.message; }
            invalidate();
          } }),
        st.err ? h("div", { class: "row-sub fg-warn pad-x" }, st.err) : null,
        st.result ? h("img", { class: "phone-image", src: st.result.image, alt: `Picture drawn on this ${St.ph()}` }) : null,
      ] }) : null,
    ],
  };
}

// ------------------------------------------------------------------ appearance: light/dark and a colour theme
function ThemeCard(t) {
  const on = themeId() === t.id, light = scheme() === "light";
  return h("button", { key: t.id, class: cls("theme-card", on && "on"), "aria-label": `${t.name} theme`, onClick: () => { haptic("tap"); setTheme(t.id); } },
    h("div", { class: cls("theme-swatch", light && "light", t.anim && `sw-anim sw-${t.anim}`), style: { background: light ? t.light : t.dark, "--sw-accent": t.accent } },
      h("i", { class: "w1", style: { background: t.wall[0] } }), h("i", { class: "w2", style: { background: t.wall[1] } }), h("i", { class: "w3", style: { background: t.wall[2] } }),
      h("b", { class: "g1" }), h("b", { class: "g2" }), h("s"),
      on ? h("span", { class: "theme-check" }, icon("check", 12, { weight: 3.2 })) : t.anim ? h("span", { class: "theme-anim" }, icon("sparkles", 11, { weight: 2.6 })) : null),
    t.name);
}

const APPEAR_LABEL = Object.fromEntries(APPEARANCES);

function NotificationsRow() {
  const d = S.notifyDevice;
  const on = d?.registered && d?.permission === "authorized";
  return Row({ icon: "bell", tone: on ? "ok" : "muted", title: "Notifications", value: !St.notifySupported() ? "Update the app" : on ? "On" : "Off",
    chevron: true, onClick: () => push("notifications") });
}

const OWN_LABELS = [["reply", "PixelBro replies to you"], ["job", "Your pictures, songs and videos are ready"],
  ["reminder", "Reminders you asked for"], ["checkin", "Morning check-in"], ["creation", "PixelBro's free-time creations"]];

/** You › Notifications: allow them on this phone, choose your own events, follow other people. */
export function notificationsScreen(_, st) {
  const n = S.notify, d = S.notifyDevice || {};
  const android = S.shell?.platform === "android";
  const supported = St.notifySupported();
  const allowed = d.permission === "authorized", registered = !!d.registered && allowed;
  const prefs = n?.prefs || { own: {}, follow: {} };
  const follow = (pid) => prefs.follow?.[pid] || {};
  return {
    title: "Notifications", accent: "brand", onEnter: () => St.loadNotify(), refresh: () => St.loadNotify(),
    body: !n ? h("div", { class: "center pad" }, Spinner()) : [
      Group({ title: `On this ${St.ph()}`, footer: !supported ? `This version of the app can't show notifications yet: install the new app${android ? " update" : " from Xcode"}.`
          : android ? "Android keeps a light link to PixelBro's server so notifications arrive while the app is closed; it shows a small \"PixelBro is connected\" notification you can hide in Android's settings."
          : n.apns_ready ? "Delivered by Apple's push service, signed by PixelBro's server." : "Notifications show once the host gives the server its Apple push key (scripts/set_apns_key.py on the Mac).",
        children: !supported ? [Row({ icon: "bell", tone: "muted", title: "Not available in this version" })] : [
          registered
            ? Row({ icon: "bell", tone: "ok", title: "Notifications are on", right: Button({ label: "Turn off", small: true, kind: "glass", onClick: St.stopNotifications }) })
            : d.permission === "denied"
              ? Row({ icon: "bell", tone: "warn", title: "Turned off in the phone's Settings", sub: `Settings › ${android ? "Apps › PixelBro › Notifications" : "PixelBro › Notifications"}` })
              : Row({ icon: "bell", tone: "brand", title: h("span", { class: "fg-brand strong" }, "Allow notifications"), onClick: St.allowNotifications }),
          registered ? Row({ icon: "sparkles", title: "Send a test notification", onClick: St.testNotification }) : null,
          d.error ? Row({ icon: "warn", tone: "warn", title: "Problem", sub: d.error }) : null,
        ] }),
      Group({ title: "Your events", footer: "What PixelBro tells you about yourself.", children: OWN_LABELS.map(([k, label]) =>
        Row({ key: k, title: label, right: Toggle({ on: !!prefs.own?.[k], onChange: (v) => St.saveNotify({ own: { [k]: v } }) }) })) }),
      Group({ title: "Follow people", footer: "Get notified about someone else's messages, or their pictures, songs and videos, in the channels you can open yourself. Their locked and private chats are never included.",
        children: (n.people || []).length ? n.people.map((p) => {
          const f = follow(p.profile_id);
          const any = !!(f.messages || f.media);
          return h("div", { key: p.profile_id, class: "follow-person" },
            Row({ title: p.display_name, value: any ? "Following" : "", valueTone: any ? "brand" : null,
              right: Toggle({ on: any, onChange: (v) => St.saveNotify({ follow: { [p.profile_id]: { messages: v, media: v } } }) }) }),
            any ? Row({ title: "Their messages", sub: "At most one a minute per channel", right: Toggle({ on: !!f.messages, onChange: (v) => St.saveNotify({ follow: { [p.profile_id]: { messages: v } } }) }) }) : null,
            any ? Row({ title: "Their pictures, songs and videos", right: Toggle({ on: !!f.media, onChange: (v) => St.saveNotify({ follow: { [p.profile_id]: { media: v } } }) }) }) : null);
        }) : [Row({ title: "Nobody else has paired yet" })] }),
      n.apns ? Group({ title: "Apple push (host)", footer: "Make a key at developer.apple.com › Certificates, IDs & Profiles › Keys (Apple Push Notifications service), then on the Mac: .venv/bin/python scripts/set_apns_key.py ~/Downloads/AuthKey_XXXXXXXXXX.p8 --team-id YOURTEAMID",
        children: [Row({ icon: "key", tone: n.apns.configured ? "ok" : "warn", title: "APNs key", value: n.apns.configured ? `${n.apns.key_id} · team ${n.apns.team_id}` : "Not set yet" })] }) : null,
    ],
  };
}

/** The row on You that opens the appearance screen: a little swatch of the current theme. */
function AppearanceRow() {
  const t = theme();
  return h("div", { class: "row tappable", onClick: () => { haptic("tap"); push("appearance"); } },
    h("span", { class: cls("row-ico theme-dot", t.anim && "anim"), style: { "--dot": `linear-gradient(135deg, ${t.wall[0]}, ${t.wall[1]} 60%, ${t.wall[2]})` } }),
    h("div", { class: "row-main" }, h("div", { class: "row-title" }, "Appearance"),
      h("div", { class: "row-sub" }, `${t.name}${t.anim ? " (animated)" : ""} · ${APPEAR_LABEL[appearance()] || "Dark"}`)),
    h("span", { class: "row-chev" }, icon("next", 15, { weight: 2.5 })));
}

export function appearanceScreen() {
  const prev = (v) => v === "light" ? h("span", { class: "ap-light" }, h("i"), h("i")) : v === "dark" ? h("span", { class: "ap-dark" }, h("i"), h("i"))
    : [h("span", { class: "ap-light" }, h("i"), h("i")), h("span", { class: "ap-dark" }, h("i"), h("i"))];
  return {
    title: "Appearance",
    body: [
      Group({ title: "Mobile experience", footer: mode() === "pixelos"
        ? "PixelOS: a desktop with icons you can drag anywhere, a Start menu and windows. PixelBro's screens, his games and apps you import open in windows. Start › Standard mode switches back."
        : "PixelOS turns the app into a pocket desktop: drag icons anywhere, open PixelBro's screens, games and your own imported apps in windows.", children:
        h("div", { class: "experience-row" }, [["standard", "Standard", "Tabs and screens"], ["pixelos", "PixelOS", "Desktop and windows"]].map(([v, label, sub]) =>
          h("button", { key: v, class: cls("experience-opt", mode() === v && "on"), onClick: () => { haptic("tap"); setMode(v); } },
            h("div", { class: cls("experience-prev", `xp-${v}`) }, v === "pixelos"
              ? [h("i", { class: "xp-bar" }), h("span", { class: "xp-icons" }, h("i"), h("i"), h("i"), h("i"), h("i"), h("i")), h("i", { class: "xp-win" }), h("i", { class: "xp-keys" })]
              : [h("span", { class: "xp-lines" }, h("i"), h("i"), h("i")), h("i", { class: "xp-tabs" })]),
            h("div", { class: "experience-label" }, label), h("div", { class: "experience-sub" }, sub)))) }),
      Group({ title: "Mode", footer: `Automatic follows the ${isAndroid() ? "phone" : `${St.ph(true)}`}'s light and dark setting.`, children:
        h("div", { class: "appearance-row" }, APPEARANCES.map(([v, label]) => h("button", { key: v, class: cls("appearance-opt", appearance() === v && "on"),
          onClick: () => { haptic("tap"); setAppearance(v); } }, h("div", { class: "appearance-prev" }, prev(v)), label))) }),
      Group({ title: "Themes", children: h("div", { class: "theme-grid" }, STATIC_THEMES.map(ThemeCard)) }),
      Group({ title: "Animated", footer: `The wallpaper moves gently behind the glass. Animated themes use a little more battery, and they stay still when Reduce Motion is on. Your choice is saved on this ${St.ph()}.`,
        children: h("div", { class: "theme-grid" }, ANIMATED_THEMES.map(ThemeCard)) }),
    ],
  };
}

/** Settings (2026-11-28 layout): You and PixelBro's controls in one tab. Your profile and look first, then the host's
 *  and admins' controls, then this device. */
export function settingsScreen(p, st) {
  st.ctl ??= {};
  const you = youScreen(p, st);
  const ctl = controlScreen(p, st.ctl);
  const yb = you.body, cb = ctl.body;  // you: [hero, look, op…, names, …]; control: [hero, code, groups, live title, live, error]
  return {
    title: "Settings", large: true,
    onEnter: () => { you.onEnter && you.onEnter(); ctl.onEnter && ctl.onEnter(); },
    refresh: async () => { await you.refresh(); await ctl.refresh(); },
    body: [yb[0], yb[1], yb[2], cb[1], cb[2], ...yb.slice(3), cb[5]],
  };
}

export function youScreen(_, st) {
  const myName = S.session?.active_profile?.display_name || "";
  const devName = S.session?.device_name || "";
  if (st.forName !== myName) { st.name = myName; st.forName = myName; }
  if (st.forDev !== devName) { st.dev = devName; st.forDev = devName; }
  const nameChanged = st.name.trim() && st.name.trim() !== myName;
  const devChanged = st.dev.trim() && st.dev.trim() !== devName;
  const saveName = async () => { const n = st.name.trim(); if (nameChanged && S.session?.profile_id && await St.updateProfile(S.session.profile_id, { display_name: n })) { haptic("success"); St.toast(`You're now ${n}`); } };
  const saveDev = async () => { const n = st.dev.trim(); if (devChanged && await St.renameDevice(n)) { haptic("success"); St.toast(`This ${St.ph()} is now “${n}”`); } };
  const perm = (title, ic, value, on, tone = "ok") => Row({ icon: ic, tone: on ? tone : "muted", title, value, valueTone: on ? tone : null });
  const sh = S.shell, up = sh.update || {};
  return {
    title: "You", large: true,
    refresh: async () => { await St.loadSession(); await St.loadShell(); },
    onEnter: () => St.loadShell(),
    body: [
      RoleHero(),
      Group({ children: [AppearanceRow(), NotificationsRow()] }),
      St.canOp() || St.opActive() ? [OpCard(), h("div", { class: "group-foot" }, `The host allows OP mode for this ${St.ph()}. Turning it on asks for ${St.bioName()} and is logged. Only the host's own Mac can allow or remove OP mode.`)] : null,
      Group({ title: "Names", footer: `Your name is how you appear to PixelBro and everyone in shared chats. The device name is how this ${St.ph()} shows up in Access.`, children: [
        h("div", { class: "row" }, h("span", { class: "row-ico bg-brand fg-brand" }, icon("user", 17)), h("span", { class: "row-title" }, "Your name"),
          Field({ value: st.name, class: "right", onInput: (v) => { st.name = v; invalidate(); }, onEnter: saveName })),
        h("div", { class: "row" }, h("span", { class: "row-ico bg-cpu fg-cpu" }, icon("phone", 17)), h("span", { class: "row-title" }, "Device name"),
          Field({ value: st.dev, class: "right", onInput: (v) => { st.dev = v; invalidate(); }, onEnter: saveDev })),
        nameChanged || devChanged ? Row({ title: h("span", { class: "fg-brand strong" }, "Save names"), onClick: () => { saveName(); saveDev(); } }) : null,
        S.session?.profile_id ? Row({ icon: "dossier", tone: "violet", title: "Your dossier", chevron: true, onClick: () => push("dossier", { id: S.session.profile_id }) }) : null,
      ] }),
      Group({ title: "What the host allows", footer: "The host changes these under Access. They update here straight away.", children: [
        perm("Pairing code", "key", St.canShowCode() ? "Allowed" : "Not allowed", St.canShowCode()),
        perm("Admin settings", "shield", S.session?.can_access_admin ? "Allowed" : "Not allowed", !!S.session?.can_access_admin),
        perm("OP mode", "crown", St.opActive() ? "On" : St.canOp() ? "Allowed" : "Not allowed", St.opActive() || St.canOp(), St.opActive() ? "op" : "ok"),
      ] }),
      Group({ title: "Connection", children: [
        Row({ icon: S.connected ? (S.local ? "home" : "globe") : "offline", tone: S.connected ? "ok" : "warn", title: "Status",
          value: S.connected ? (S.local ? "Connected at home" : `Connected to ${sh.remoteHost || "PixelBro's server"}`) : "Not connected", valueTone: S.connected ? "ok" : null }),
      ] }),
      // On iPhone: helping, answering and reading photos with Apple's models. On Android: helping and answering with
      // Gemini Nano, only on phones that have it (no photo reading); hidden on a phone without an on-device model.
      isAndroid() ? (S.ai.supported ? Group({ title: "On this phone", footer: `Helping: while the app is open, PixelBro can ask this phone to answer your chats with ${St.aiName()} when your Mac and GPU helpers are all busy. It only ever sends your own chats. The model runs on the phone: nothing leaves it.`, children: [
        S.ai.available ? Row({ title: "Help PixelBro while the app is open", right: Toggle({ on: !!S.worker.enabled, onChange: St.setHelping }) }) : null,
        S.ai.available ? Row({ title: "Answer here when PixelBro can't be reached", right: Toggle({ on: !!S.prefs.answerOnPhone, onChange: (v) => St.setPref("answerOnPhone", v) }) }) : null,
        Row({ title: "On-device model", value: S.ai.status || "–" }),
        S.ai.downloadable ? Row({ icon: "download", tone: "mac", title: h("span", { class: "fg-mac" }, `Download ${St.aiName()}`), sub: "Android downloads it over Wi-Fi; it then runs on this phone",
          onClick: () => call("ai.download").then((d) => { S.ai = d; invalidate(); }).catch((e) => St.toast(e.message, { tone: "bad", icon: "warn" })) }) : null,
      ] }) : null) : Group({ title: "On this iPhone", footer: `Helping: while the app is open, PixelBro can ask this iPhone to read the text in your pictures, answer your chats with ${St.aiName()}, or draw your pictures with a picture model, when your Mac and GPU helpers are all busy. It only ever sends your own pictures and chats. Reading photos: text and what's in a photo are found on the iPhone and sent with it; big photos and HEIC are converted to a smaller JPEG first.`, children: [
        Row({ title: "Help PixelBro while the app is open", right: Toggle({ on: !!S.worker.enabled, onChange: St.setHelping }) }),
        S.images ? Row({ icon: "image", tone: "op", title: "Picture models", chevron: true, onClick: () => push("phoneimages"),
          sub: S.images.downloading ? `Downloading… ${pct(S.images)}` : S.images.active ? `Using ${S.images.models.find((m) => m.id === S.images.active)?.name || S.images.active}` : "None downloaded" }) : null,
        Row({ title: "Answer here when PixelBro can't be reached", right: Toggle({ on: !!S.prefs.answerOnPhone, disabled: !S.ai.available, onChange: (v) => St.setPref("answerOnPhone", v) }) }),
        Row({ title: "Read photos before sending", right: Toggle({ on: !!S.prefs.processPhotos, onChange: (v) => St.setPref("processPhotos", v) }) }),
        Row({ title: "On-device model", value: S.ai.status || "–" }),
      ] }),
      Group({ title: "App", footer: "The app's screens update from PixelBro's server: the host uploads each version, the server signs it when it's deployed, and it's checked here before it runs. If a new version doesn't start, the app goes back to the one before by itself."
        + (isAndroid() ? " The Android app itself updates the same way: a signed new version downloads by itself and installs when you tap Install (or while PixelBro is in the background once it's allowed)." : ""), children: [
        Row({ icon: "update", tone: "mac", title: S.shell.platform === "android" ? "Screens" : "Version", value: `${sh.version || "?"} · build ${sh.build || "?"}` }),
        S.shell.platform === "android" && sh.apk ? androidAppRows(sh.apk) : null,
        Row({ title: "Updates", sub: updateLine(up, sh) }),
        up.state === "ready" ? Row({ title: h("span", { class: "fg-mac strong" }, "Restart into the new version"), onClick: () => call("shell.applyUpdate").catch(() => {}) }) : null,
        Row({ title: h("span", { class: "fg-mac" }, "Check for updates"), right: st.checking ? Spinner(true) : null, onClick: async () => {
          st.checking = true; invalidate();
          try { const r = await call("shell.checkUpdate"); S.shell.update = r; St.toast(r.message || "Checked", { icon: "update" }); }
          catch (e) { St.toast(e.message, { tone: "bad", icon: "warn" }); }
          st.checking = false; invalidate();
        } }),
        !sh.factory ? Row({ title: "Go back to the built-in version", onClick: () => confirm({ title: "Use the built-in version?", message: "The app reloads with the version Xcode installed. Newer published versions install again on the next check.",
          actions: [{ label: "Use built-in version", tone: "danger", run: () => call("shell.resetToFactory").catch(() => {}) }] }) }) : null,
      ] }),
      Group({ title: "This device", children: [
        Row({ title: "Device key", value: isAndroid() ? (sh.secureEnclave ? "Android Keystore (secure hardware)" : "Android Keystore") : sh.secureEnclave ? "Secure Enclave" : "Keychain (simulator)" }),
        Row({ title: "Device id", value: (sh.deviceId || "–").slice(0, 14) }),
      ] }),
      Group({ footer: `Forgets the pairing and the device key. The host can also remove this ${St.ph()} under Access.`,
        children: Row({ title: `Unpair this ${St.ph()}`, danger: true, onClick: () => confirm({ title: `Unpair this ${St.ph()}?`, message: "You'll need a new pairing code to pair again.",
          actions: [{ label: "Unpair", tone: "danger", run: () => call("auth.unpair").catch(() => {}) }] }) }) }),
      ErrorBar(S.error, () => { S.error = ""; invalidate(); }),
    ],
  };
}

// ------------------------------------------------------------------ pairing
export function Pairing(st) {
  st.code ??= ""; st.name ??= S.shell.model ? `${S.shell.model}` : `${St.ph(true)}`;
  const clean = st.code.replace(/[^A-Za-z0-9]/g, "").slice(0, 8);
  const pair = async () => {
    if (clean.length < 8 || st.busy) return;
    st.busy = true; st.err = ""; invalidate();
    try {
      await call("auth.pair", { code: clean, name: st.name.trim() || `${St.ph(true)}` });
      haptic("success");
      S.signedOutReason = "";
      window.dispatchEvent(new Event("pb-paired"));
    } catch (e) {
      haptic("error");
      st.err = e.message || String(e);
      st.shake = (st.shake || 0) + 1;
    }
    st.busy = false; invalidate();
  };
  const sh = S.shell;
  return h("div", { class: "pairing scroll" },
    h("div", { class: "pair-hero" }, Orb({ size: 96, active: !!st.busy }),
      h("div", { class: "wordmark" }, "PixelBro"),
      h("div", { class: "muted center" }, "Enter the 8-character pairing code from the host, or a guest code.")),
    S.signedOutReason ? h("div", { class: "note glass tint-warn fg-warn" }, icon("shield", 16), S.signedOutReason) : null,
    h("label", { class: cls("code-entry", st.shake && `shake${st.shake % 2}`) },
      CodeTiles(clean),
      h("input", { class: "code-input", value: clean, autocapitalize: "none", autocomplete: "one-time-code", autocorrect: "off", spellcheck: "false", maxlength: 12,
        onInput: (e) => { st.code = e.target.value; const c = st.code.replace(/[^A-Za-z0-9]/g, ""); if (c.length === 8) haptic("soft"); invalidate(); },
        onKeydown: (e) => { if (e.key === "Enter") pair(); } })),
    h("div", { class: "muted tiny center" }, "Letters are case-sensitive"),
    Card({ children: [h("div", { class: "mono" }, "Device name"), Field({ value: st.name, onInput: (v) => { st.name = v; invalidate(); } })] }),
    Button({ label: isAndroid() ? "Pair this phone" : `Pair this ${St.ph()}`, icon: "link", kind: "prominent", full: true, busy: st.busy, disabled: clean.length < 8, onClick: pair }),
    st.err ? h("div", { class: "fg-brand small row-flat" }, icon("warn", 14), st.err) : null,
    Card({ children: [
      h("div", { class: "row-flat" }, h("span", { class: "fg-mac" }, icon("globe", 18)),
        h("div", null, h("div", { class: "strong small" }, `Connects to ${sh.remoteHost || "pixelbro.duckdns.org"}`),
          h("div", { class: "muted tiny" }, "PixelBro's server, from anywhere"))),
      h("details", { class: "small" }, h("summary", null, "Server address"),
        Field({ value: st.remote ?? sh.remote ?? "", mono: true, autocap: "none", placeholder: "https://pixelbro.duckdns.org:6969", onInput: (v) => { st.remote = v; invalidate(); } }),
        Button({ label: "Use this address", small: true, onClick: async () => { try { await call("auth.setRemote", { url: st.remote }); St.loadShell(); St.toast("Address saved"); } catch (e) { st.err = e.message; invalidate(); } } })),
      h("div", { class: "muted tiny" }, isAndroid() ? "This phone gets its own key in its secure hardware and only accepts PixelBro's real certificate." : `This ${St.ph()} gets its own key in the Secure Enclave and only accepts PixelBro's real certificate.`),
    ] }));
}
