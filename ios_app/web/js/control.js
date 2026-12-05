import { h, invalidate, cls, ago, bytes, haptic, api } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { push, pop, openSheet, closeSheet, confirm, SheetFrame, Card, Badge, Dot, Orb, Toggle, Button, Group, Row, Field,
  Segmented, Empty, ErrorBar, Chips, Gauge, CodeTiles, Ring, Mono, Spinner, copyText, accentTone, Spark, Bar } from "./ui.js";
import { JobCard } from "./chats.js";

const A = S.admin;
const adminErr = () => ErrorBar(A.error, () => { A.error = ""; invalidate(); });

// ------------------------------------------------------------------ pairing code
let codeTimer = 0;
function tickCode() {
  clearTimeout(codeTimer);
  if (!A.code) return;
  codeTimer = setTimeout(() => {
    if (St.codeSecondsLeft() === 0) setTimeout(St.loadCode, 1200);
    invalidate();
    tickCode();
  }, 1000);
}

export function CodePill() {
  if (!A.code) St.loadCode().then(tickCode);
  else if (!codeTimer) tickCode();
  return h("button", { class: "pill glass", onClick: () => openSheet(CodeSheet) }, icon("key", 13, { weight: 2.6 }),
    h("span", { class: "num" }, A.code ? `${St.codeSecondsLeft()}s` : "Code"));
}

export function CodeCard(st = {}) {
  if (!A.code && !A.codeError) St.loadCode().then(tickCode);
  else tickCode();
  const secs = St.codeSecondsLeft();
  return Card({ tint: "brand", children: [
    h("div", { class: "row-flat" },
      h("div", { class: "grow" }, Mono("Pairing code", "brandHot"), h("div", { class: "muted small" }, "Enter it once on a new device")),
      Ring({ seconds: secs, total: A.code?.interval_sec || 45 })),
    A.codeError && !A.code ? h("div", { class: "muted row-flat" }, icon("lock", 14), A.codeError)
      : h("div", { class: "code-wrap", onClick: () => A.code && copyText(A.code.code, "Code copied (clears in a minute)") }, CodeTiles(A.code?.code || "", { hidden: st.hidden })),
    h("div", { class: "btn-row" },
      Button({ label: "Copy", icon: "copy", small: true, onClick: () => A.code && copyText(A.code.code, "Code copied (clears in a minute)") }),
      Button({ label: st.hidden ? "Show" : "Hide", icon: st.hidden ? "eye" : "eyeOff", small: true, onClick: () => { st.hidden = !st.hidden; invalidate(); } }),
      St.isHost() ? Button({ label: "New code", icon: "refresh", kind: "prominent", small: true, onClick: St.rotateCode }) : null),
  ] });
}

const codeCardState = {};
function CodeSheet() {
  return SheetFrame({ title: "Pair a device", cancel: "Done", children: h("div", { class: "pad stack" },
    CodeCard(codeCardState),
    A.code?.public_url ? Card({ children: [Mono("Connect at"), h("div", { class: "mono-text selectable" }, A.code.public_url),
      h("div", { class: "muted small" }, "Open this on the new device, then enter the code. Devices already paired stay signed in.")] }) : null) });
}

// ------------------------------------------------------------------ role and OP mode
export function RoleHero() {
  const tone = accentTone();
  return h("div", { class: cls("hero glass", `tint-${tone}`) }, h("div", { class: "hero-top" },
    h("div", { class: "orb-badge" }, Orb({ size: 58, active: St.opActive(), tone }), icon(St.roleIcon(), 20, { weight: 2.6 })),
    h("div", { class: "hero-text" },
      h("div", { class: "hero-title" }, S.session?.device_name || `This ${St.ph()}`),
      h("div", { class: "badges" }, Badge(St.roleTitle(), tone, St.roleIcon()),
        Badge(S.connected ? (S.local ? "Home" : "Internet") : "Offline", S.connected ? "ok" : "warn", S.connected ? (S.local ? "home" : "globe") : "offline")),
      h("div", { class: "muted small" }, `Signed in as ${St.profileName()}`))));
}

export function OpCard() {
  const on = St.opActive();
  return Card({ tint: on ? "op" : null, children: [
    h("div", { class: "row-flat" },
      h("span", { class: cls("op-ico", on && "on") }, icon("crown", 22, { weight: 2.4 })),
      h("div", { class: "grow" }, h("div", { class: "card-title" }, "OP mode"),
        h("div", { class: "muted small" }, on ? `This ${St.ph()} has host controls. Turn it off when you're done.` : `Host controls on this ${St.ph()}: phones, guest codes, Pixel Network, restart, app updates.`)),
      S.opBusy ? Spinner() : Toggle({ on, tone: "op", onChange: (v) => St.setOpMode(v) })),
    S.session && !S.session.key_bound ? h("div", { class: "fg-warn small row-flat" }, icon("warn", 13), `Needs a device-key login: pair this ${St.ph()} again.`) : null,
  ] });
}

// ------------------------------------------------------------------ Control root
export function controlScreen(_, st) {
  const g = A.gate;
  const n = A.devices.length;
  const up = A.appUpdate;
  return {
    title: St.canAdmin() ? "Control" : "System", large: true,
    onEnter: async () => {
      await St.loadSession();
      if (St.canAdmin()) { St.loadSecurity(); St.loadDevices(); }
      if (St.isHost()) { St.loadAppUpdate(); St.loadPackages(); St.loadNetwork(); St.loadSentinel(); }
      St.loadTelemetry();
    },
    refresh: async () => { await St.loadSession(); await St.loadTelemetry(); if (St.canAdmin()) await St.loadSecurity(); if (St.isHost()) await St.loadAppUpdate(); },
    body: [
      RoleHero(),
      St.canShowCode() ? CodeCard(codeCardState) : null,
      St.canAdmin() ? [
        Group({ title: "People and safety", children: [
          Row({ icon: "phone", tone: "cpu", title: "Access", sub: n ? `${n} paired phones and browsers` : "Paired phones and browsers", chevron: true, onClick: () => push("devices") }),
          Row({ icon: "shieldCheck", tone: g?.is_locked ? "brand" : "ok", title: "Security",
            sub: !g ? "Pairing gate and log" : g.is_locked ? "Locked after failed codes" : `Gate armed · ${g.attempts_remaining ?? 0} tries left`,
            value: g?.is_locked ? Badge("Locked", "brand") : null, chevron: true, onClick: () => push("security") }),
          St.isHost() ? Row({ icon: "shield", tone: "violet", title: "Security sentinel", chevron: true,
            sub: !A.sentinel ? "The server model blocks attackers" : !A.sentinel.enabled ? "Off"
              : `Watching · ${(A.sentinel.blocks || []).length} blocked now`,
            value: (A.sentinel?.blocks || []).length ? Badge(String(A.sentinel.blocks.length), "violet") : null, onClick: () => push("sentinel") }) : null,
        ] }),
        Group({ title: "PixelBro", children: [
          Row({ icon: "cpu", tone: "mem", title: "Models", sub: "The model for each job", chevron: true, onClick: () => push("models") }),
          Row({ icon: "sparkles", tone: "violet", title: "PixelBro's mind", sub: "Free time, study, persona", chevron: true, onClick: () => push("mind") }),
          St.isHost() ? Row({ icon: "chat", tone: "violet", title: "Server brain", sub: "Dossiers, summaries and reply optimizer", chevron: true, onClick: () => push("optimizer") }) : null,
        ] }),
        St.isHost() ? Group({ title: "System", children: [
          Row({ icon: "bolt", tone: "gpu", title: "Pixel Network", sub: networkSummary(), chevron: true,
            value: A.legionUpdate?.update_available && A.legionUpdate?.online ? Badge("Update", "gpu") : null, onClick: () => push("network") }),
          Row({ icon: "gauge", tone: "cpu", title: "Hardware", sub: "Live readings for every machine", chevron: true, onClick: () => push("hardware") }),
          Row({ icon: "update", tone: "mac", title: "App updates", sub: "Packages uploaded to the server, signed when deployed",
            value: (A.packages?.packages || []).some((p) => p.status === "uploaded") ? Badge("To deploy", "mac") : null, chevron: true, onClick: () => push("appupdates") }),
          Row({ icon: "server", tone: "op", title: "Server", sub: S.telemetry?.server ? S.telemetry.server.hostname || "Brain" : "Restart PixelBro", chevron: true, onClick: () => push("server") }),
        ] }) : null,
      ] : null,
      h("div", { class: "section-title" }, "Live"),
      SystemCards(),
      adminErr(),
    ],
  };
}

// "2 of 3 devices online", from the live telemetry (the Network screen has the full list)
function networkSummary() {
  const t = S.telemetry || {};
  const devs = [];
  if (t.role === "brain") devs.push({ name: t.mac_name || "Mac", online: !!t.mac_online });
  if (t.legion?.paired) devs.push({ name: t.legion.name || "Legion", online: !!t.legion.online });
  (t.devices || []).forEach((d) => devs.push(d));
  if (!devs.length) return "The devices PixelBro uses: jobs, models, updates";
  const on = devs.filter((d) => d.online);
  return `${on.length} of ${devs.length} devices online${on.length ? ` · ${on.map((d) => d.name).join(", ")}` : ""}`;
}

function readableBus(b) {
  if (!b || b === "IDLE" || b.endsWith("_READY")) return "Idle";
  return b.replace(/_/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
}

/** One machine as a compact widget: icon, name, state and up to two big live metrics with sparklines. */
function Widget({ ic, tone, name, sub, state, stateTone = "ok", metrics = [], foot }) {
  return Card({ class: "widget", children: [
    h("div", { class: "widget-head" }, h("span", { class: `row-ico bg-${tone}` }, icon(ic, 17)),
      h("div", { class: "grow" }, h("div", { class: "widget-name" }, name), sub ? h("div", { class: "widget-sub" }, sub) : null),
      state ? h("span", { class: cls("widget-state", `fg-${stateTone}`) }, h("span", { class: cls("dot", `bg-solid-${stateTone}`, stateTone === "ok" && S.connected && "pulse") }), state) : null),
    metrics.length ? h("div", { class: "metrics" }, metrics.map((m) => h("div", { key: m.label, class: "metric" },
      h("div", { class: "metric-label" }, m.label),
      h("div", { class: "metric-value num" }, m.value == null ? "–" : Math.round(m.value), m.value == null ? null : h("small", null, m.unit ?? "%")),
      m.detail ? h("div", { class: "metric-detail" }, m.detail) : null,
      m.spark && m.spark.length > 1 ? Spark(m.spark, m.tone, { height: 26, max: m.max ?? 100 }) : h("div", { class: "metric-bar" }, h("i", { class: `bg-solid-${m.tone}`, style: { width: `${Math.max(0, Math.min(100, m.value || 0))}%` } }))))) : null,
    foot ? h("div", { class: "widget-foot" }, foot) : null,
  ] });
}

export function SystemCards() {
  const t = S.telemetry || {};
  const lg = t.legion;
  const active = S.jobs.filter((j) => j.status === "working" || j.status === "queued");
  const sv = t.server;
  const brain = t.role === "brain";
  const macOff = brain && !t.mac_online;
  const up = (sec) => !sec ? "–" : sec >= 86400 ? `${Math.floor(sec / 86400)}d ${Math.floor((sec % 86400) / 3600)}h` : `${Math.floor(sec / 3600)}h ${Math.floor((sec % 3600) / 60)}m`;
  const vram = (g) => g?.vram_total_gb ? ((g.vram_total_gb - g.vram_free_gb) / g.vram_total_gb) * 100 : null;
  const loaded = (t.resident_models || []).map((m) => m.name).filter(Boolean);
  return [
    sv ? Widget({ ic: "server", tone: "brand", name: sv.hostname || "Server", sub: "The brain · runs no models", state: "Live",
      metrics: [{ label: "CPU", value: sv.cpu_percent, tone: "cpu", spark: S.history.srv, detail: sv.cores ? `${sv.cores} vCPU` : null },
        { label: "Memory", value: sv.percent, tone: "mem", spark: S.history.srvmem, detail: `${(sv.used_gb ?? 0).toFixed(1)} of ${(sv.total_gb ?? 0).toFixed(1)} GB` }],
      foot: `Up ${up(sv.uptime_sec)} · disk ${sv.disk?.total_gb ? `${Math.round(sv.disk.percent)}%` : "–"}` }) : null,
    Widget({ ic: "cpu", tone: "cpu", name: brain ? (t.mac_name || "Mac") : (t.chip || "Mac"), sub: brain ? `Mac · ${t.chip || ""}`.replace(/ · $/, "") : "Runs PixelBro",
      state: macOff ? "Offline" : (t.heavy_task || readableBus(t.bus_state)) === "Idle" ? "Ready" : "Working", stateTone: macOff ? "warn" : "ok",
      metrics: macOff ? [] : [{ label: "CPU", value: t.cpu_percent, tone: "cpu", spark: S.history.cpu },
        { label: "Memory", value: t.unified_memory?.percent, tone: "mem", spark: S.history.mem,
          detail: t.unified_memory?.used_gb != null ? `${t.unified_memory.used_gb.toFixed(1)} of ${Math.round(t.unified_memory.total_gb || 0)} GB` : null }],
      foot: macOff ? "Not reachable: chat, pictures and songs go to the other devices; video waits for a Mac."
        : t.heavy_task ? t.heavy_task : loaded.length ? `Loaded: ${loaded.join(", ")}` : null }),
    lg?.paired ? Widget({ ic: "bolt", tone: "gpu", name: lg.name || "Legion", sub: lg.gpu?.name || "GPU helper",
      state: lg.online ? (lg.busy ? "Working" : "Ready") : "Offline", stateTone: lg.online ? "ok" : "warn",
      metrics: lg.online ? [{ label: "GPU", value: lg.gpu?.util_percent, tone: "gpu", spark: S.history.gpu, detail: lg.gpu?.temp_c != null ? `${Math.round(lg.gpu.temp_c)}°C` : null },
        { label: "Video memory", value: vram(lg.gpu), tone: "gpu", spark: S.history.vram,
          detail: lg.gpu?.vram_total_gb ? `${(lg.gpu.vram_total_gb - lg.gpu.vram_free_gb).toFixed(1)} of ${Math.round(lg.gpu.vram_total_gb)} GB` : null }] : [],
      foot: lg.online ? lg.busy?.label || null : (lg.error || "Not reachable: its jobs go to the other devices.") }) : null,
    ...(t.devices || []).map((d) => Widget({ ic: d.kind === "mac" ? "cpu" : "bolt", tone: d.kind === "mac" ? "cpu" : "gpu", name: d.name || "Device",
      sub: d.kind === "mac" ? "Mac" : (d.gpu?.name || "GPU helper"), state: d.online ? (d.busy ? "Working" : d.paused ? "Paused" : "Ready") : "Offline", stateTone: d.online ? "ok" : "warn",
      metrics: !d.online ? [] : d.kind === "mac" ? [{ label: "Memory", value: d.telemetry?.unified_memory?.percent, tone: "mem" }] : [{ label: "Video memory", value: vram(d.gpu), tone: "gpu" }],
      foot: d.online ? d.busy?.label || null : d.error || "Not reachable" })),
    Widget({ ic: "phone", tone: "mac", name: S.shell.model || `${St.ph(true)}`, sub: `This ${St.ph()}`,
      state: S.worker.enabled ? (S.worker.accepted ? "Helping" : "Waiting") : "Not helping", stateTone: S.worker.accepted ? "ok" : "muted",
      foot: [S.worker.current || null, `On-device AI: ${S.ai.status || "–"}`, `${S.worker.jobsDone || 0} jobs this session`, S.shell.thermal ? `Temperature ${S.shell.thermal}` : null].filter(Boolean).join(" · ") }),
    active.length ? Group({ title: "Jobs", children: h("div", { class: "pad-s stack-s" }, active.map(JobCard)) }) : null,
  ];
}

// ------------------------------------------------------------------ devices
const deviceIcon = (d) => {
  const ua = (d.user_agent || "").toLowerCase();
  return /pixelbro-ios|iphone|android|ipad/.test(ua) ? "phone" : "server";
};
const devOp = (d) => !!(d.op_mode && d.allow_op && d.key_bound);

function DeviceRow(d) {
  const me = d.device_id === S.session?.device_id;
  return h("div", { key: d.device_id, class: "row tappable", onClick: () => push("device", { id: d.device_id }) },
    h("span", { class: cls("row-ico", devOp(d) ? "bg-op fg-op" : "bg-cpu fg-cpu") }, icon(deviceIcon(d), 18)),
    h("div", { class: "row-main" },
      h("div", { class: "row-title" }, d.device_name, me ? Badge(`This ${St.ph()}`, "mac") : null),
      h("div", { class: "badges" },
        devOp(d) ? Badge("OP", "op", "crown") : d.allow_op ? Badge("OP allowed", "op") : null,
        d.allow_admin ? Badge("Admin", "violet") : null, d.allow_show_code ? Badge("Code", "brand") : null,
        !d.key_bound ? Badge("No key", "warn") : null),
      h("div", { class: "row-sub" }, `${d.profile_name ? d.profile_name + " · " : ""}seen ${ago(d.last_seen_at) || "never"}`)),
    h("span", { class: "row-chev" }, icon("next", 15, { weight: 2.5 })));
}

export function devicesScreen() {
  const host = St.isHost();
  return {
    title: "Devices",
    onEnter: () => { St.loadDevices(); if (host) St.loadGuestCodes(); },
    onLeave: () => { A.freshGuestCodes = []; },
    refresh: async () => { await St.loadDevices(); if (host) await St.loadGuestCodes(); },
    body: [
      !host ? h("div", { class: "note glass" }, icon("eye", 15), "You can see devices. Changing them needs OP mode.") : null,
      Group({ title: "Paired devices", children: A.devices.length ? A.devices.map(DeviceRow) : h("div", { class: "row muted" }, "No paired devices") }),
      host ? Group({ footer: "For someone with several devices: they share one profile, one dossier, and their chats and pictures.",
        children: Row({ icon: "merge", tone: "violet", title: "Merge devices into one person", chevron: true,
          onClick: () => A.devices.length >= 2 ? openSheet(MergeSheet, { tall: true }) : St.toast("Pair at least two devices first", { tone: "warn", icon: "warn" }) }) }) : null,
      host ? Group({ title: "One-time guest codes", footer: "Each works once, for one new device, and never expires. Generating a new set retires every unused code.", children: [
        A.freshGuestCodes.length ? h("div", { class: "row col" },
          h("div", { class: "fg-warn small row-flat" }, icon("warn", 13), "Shown only now. Copy them somewhere safe."),
          ...A.freshGuestCodes.map((g) => h("div", { class: "row-flat", key: g.id },
            h("span", { class: "muted small code-label" }, typeof g.label === "number" ? `Code ${g.label}` : g.label || `Code ${g.id}`),
            h("span", { class: "mono-text strong grow selectable" }, g.code || ""),
            h("button", { class: "icon-btn", onClick: () => copyText(g.code || "") }, icon("copy", 16))))) : null,
        ...A.guestCodes.map((g) => Row({ key: g.id, title: typeof g.label === "number" ? `Code ${g.label}` : g.label || `Code ${g.id}`,
          right: g.used ? h("span", { class: "muted small strike" }, g.used_by ? `Used by ${g.used_by}` : "Used") : Badge("Unused", "ok") })),
        Row({ icon: "wand", tone: "brand", title: "Generate new set", onClick: () => confirm({ title: "Generate new guest codes?", message: "Every unused guest code stops working.",
          actions: [{ label: "Generate", tone: "danger", run: St.regenerateGuestCodes }] }) }),
      ] }) : null,
      adminErr(),
    ],
  };
}

export function deviceScreen({ id }, st) {
  const d = A.devices.find((x) => x.device_id === id);
  const edit = St.isHost();
  if (d && st.name == null) st.name = d.device_name;
  if (!d) return { title: "Device", body: Empty("phone", "Device removed") };
  const perm = (key, title, ic) => Row({ icon: ic, tone: "violet", title, right: Toggle({ on: !!d[key], disabled: !edit, onChange: (v) => St.updateDevice(id, { [key]: v }) }) });
  const profileName = (pid) => A.profiles.find((p) => p.profile_id === pid)?.display_name || pid || "No profile";
  return {
    title: d.device_name,
    body: [
      h("div", { class: "device-hero" }, h("span", { class: "big-ico bg-cpu fg-cpu" }, icon(deviceIcon(d), 30)),
        h("div", null, h("div", { class: "hero-title" }, d.device_name),
          h("div", { class: cls("small", d.key_bound ? "fg-ok" : "fg-warn") }, d.key_bound ? "Signs in with its own device key" : "Cookie only (no device key)"))),
      Group({ title: "Name", children: h("div", { class: "row" }, Field({ value: st.name, disabled: !edit, onInput: (v) => { st.name = v; invalidate(); } }),
        edit && st.name.trim() && st.name.trim() !== d.device_name ? Button({ label: "Save", kind: "plain", onClick: () => St.updateDevice(id, { device_name: st.name.trim() }) }) : null) }),
      Group({ title: "Permissions", footer: edit ? "Allowing OP mode can only be changed from the Mac's own screen." : "Changing permissions needs OP mode.", children: [
        perm("allow_admin", "Admin settings", "shield"), perm("allow_show_code", "See the pairing code", "key"),
        Row({ icon: "crown", tone: "op", title: "OP mode", value: d.allow_op ? (devOp(d) ? "On now" : "Allowed") : "Not allowed", valueTone: d.allow_op ? "op" : null }),
      ] }),
      Group({ title: "Profile", footer: edit ? "Sign this device in as someone who already has a profile: everything PixelBro had under its "
          + "old profile (chats, pictures, songs, reminders, dossier) moves to that person, so they use several devices as one." : null,
        children: Row({ icon: "user", tone: "mac", title: "Signed in as", value: profileName(d.profile_id), chevron: edit,
        onClick: edit ? () => confirm({ title: `Sign ${d.device_name} in as…`, actions: A.profiles.filter((p) => p.profile_id !== d.profile_id).map((p) => ({
          label: p.display_name || p.profile_id, run: () => signInAs(d, p, profileName) })) }) : null }) }),
      Group({ title: "Details", children: [
        Row({ title: "Last address", value: d.last_ip || "–" }), Row({ title: "Paired", value: ago(d.first_paired_at) || "–" }),
        Row({ title: "Last seen", value: ago(d.last_seen_at) || "–" }), h("div", { class: "row mono-text tiny muted wrap" }, d.user_agent || ""),
      ] }),
      edit ? Group({ footer: "It is signed out right away and needs a new code to come back.", children: Row({ title: "Remove this device", danger: true,
        onClick: () => confirm({ title: `Remove ${d.device_name}?`, actions: [{ label: "Remove", tone: "danger", run: async () => { await St.revokeDevice(d); pop(); } }] }) }) }) : null,
      adminErr(),
    ],
  };
}

const PROTECTED = new Set(["usr-host", "usr-guest"]);

/** Signs device `d` in as person `p`, folding its old profile into theirs unless that one is shared or protected. */
function signInAs(d, p, profileName) {
  const old = d.profile_id || "usr-guest";
  const shared = A.devices.some((x) => x.device_id !== d.device_id && (x.profile_id || "usr-guest") === old);
  const target = p.display_name || p.profile_id;
  const go = async (merge) => {
    const r = await St.signInDevice(d.device_id, p.profile_id, merge);
    if (r) { St.toast(r.merged ? `${d.device_name} is now ${target}; ${profileName(old)} merged in` : `${d.device_name} is now ${target}`, { icon: "people" }); St.loadDossiers(); }
  };
  if (PROTECTED.has(old) || shared) {
    return confirm({ title: `Sign in as ${target}?`, message: PROTECTED.has(old) ? `${profileName(old)} stays as it is.`
        : `${profileName(old)} is still used by another device, so it stays; only this device switches.`,
      actions: [{ label: `Sign in as ${target}`, run: () => go(false) }] });
  }
  return confirm({ title: `Sign in as ${target}?`,
    message: `${profileName(old)}'s chats, pictures, songs, reminders and dossier notes move to ${target}, and ${profileName(old)} is removed. This can't be undone.`,
    actions: [{ label: `Sign in and merge`, run: () => go(true) }, { label: `Just switch (keep ${profileName(old)})`, run: () => go(false) }] });
}
function MergeSheet(st) {
  st.picked ??= new Set(); st.target ??= "";
  const name = (pid) => A.profiles.find((p) => p.profile_id === pid)?.display_name || pid || "No profile";
  const pickedDevs = A.devices.filter((d) => st.picked.has(d.device_id));
  const candidates = A.profiles.filter((p) => pickedDevs.some((d) => d.profile_id === p.profile_id));
  if (!candidates.some((p) => p.profile_id === st.target) && !A.profiles.some((p) => p.profile_id === st.target)) st.target = candidates[0]?.profile_id || "";
  const folding = candidates.filter((p) => p.profile_id !== st.target && !PROTECTED.has(p.profile_id));
  const doMerge = () => confirm({ title: `Merge into ${name(st.target)}?`, message: folding.length ? "This can't be undone." : "The devices switch to this profile.",
    actions: [{ label: folding.length ? `Merge and remove ${folding.length} profile${folding.length === 1 ? "" : "s"}` : `Move ${st.picked.size} device${st.picked.size === 1 ? "" : "s"}`,
      tone: "danger", run: async () => {
        st.working = true; invalidate();
        const ok = await St.mergeDevices([...st.picked], st.target, folding.map((p) => p.profile_id));
        st.working = false;
        if (ok) { St.toast(`Merged into ${name(st.target)}`, { icon: "people" }); St.loadDossiers(); closeSheet(); } else invalidate();
      } }] });
  return SheetFrame({ title: "Merge devices", done: "Merge", busy: st.working, doneDisabled: !st.picked.size || !st.target, onDone: doMerge,
    children: h("div", { class: "pad stack" },
      Group({ title: "1 · Devices that belong to one person", children: A.devices.map((d) => h("div", { key: d.device_id, class: "row tappable",
        onClick: () => { haptic("tap"); st.picked.has(d.device_id) ? st.picked.delete(d.device_id) : st.picked.add(d.device_id); st.target = ""; invalidate(); } },
        h("span", { class: cls("check", st.picked.has(d.device_id) && "on fg-brand") }, icon(st.picked.has(d.device_id) ? "checkCircle" : "circle", 22)),
        h("span", { class: "fg-cpu" }, icon(deviceIcon(d), 18)),
        h("div", { class: "row-main" }, h("div", { class: "row-title" }, d.device_name), h("div", { class: "row-sub" }, name(d.profile_id))))) }),
      st.picked.size ? Group({ title: "2 · Profile to keep", footer: "All the chosen devices sign in as this profile.", children: A.profiles.map((p) =>
        h("div", { key: p.profile_id, class: "row tappable", onClick: () => { haptic("tap"); st.target = p.profile_id; invalidate(); } },
          h("span", { class: cls("check", st.target === p.profile_id && "on fg-brand") }, icon(st.target === p.profile_id ? "checkCircle" : "circle", 22)),
          h("div", { class: "row-main" }, h("div", { class: "row-title" }, p.display_name || p.profile_id), p.role_relation ? h("div", { class: "row-sub" }, p.role_relation) : null))) }) : null,
      folding.length ? Group({ title: "Merged in and removed",
        footer: `Their chats, pictures, songs, videos, files and ratings move to ${name(st.target)}, and their learned traits are combined. The Host and Guest profiles are never removed.`,
        children: folding.map((p) => Row({ key: p.profile_id, icon: "next", tone: "violet", title: p.display_name || p.profile_id })) }) : null,
      adminErr()) });
}

// ------------------------------------------------------------------ security
const readable = (t) => t.replace(/_/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase()).replace("Ws", "WebSocket").replace("Op Mode", "OP mode").replace("Ios", "iOS");
const severity = (t) => /FAIL|BLOCKED|CLONE|LOCK|REVOKED/.test(t) ? "brand" : /OP_MODE|PERMISSION|RESTART|IOS_APP/.test(t) ? "op" : "ok";

export function securityScreen(_, st) {
  const g = A.gate || {};
  const locked = !!g.is_locked, left = g.attempts_remaining ?? 0, max = Math.max(1, g.max_initial_attempts || 5);
  const chip = (title, value, count) => h("button", { key: value || "all", class: cls("filter", A.logFilter === value && "on"),
    onClick: () => { A.logFilter = value; St.loadSecurity(); invalidate(); } }, title, count != null ? h("span", { class: "muted" }, ` ${count}`) : null);
  return {
    title: "Security",
    right: St.isHost() ? h("button", { class: "icon-btn glass", onClick: () => confirm({ title: "Security", actions: [
      { label: "Reset the gate", run: async () => { await St.resetGate(); St.toast("Gate reset"); } },
      { label: "Clear the log", tone: "danger", run: () => confirm({ title: "Clear the intrusion log?", message: "One entry stays to record that it was cleared.",
        actions: [{ label: "Clear", tone: "danger", run: St.clearLog }] }) }] }) }, icon("more", 18)) : null,
    onEnter: St.loadSecurity, refresh: St.loadSecurity,
    body: [
      Card({ tint: locked ? "brand" : "ok", children: [
        h("div", { class: "row-flat" }, h("span", { class: cls(locked ? "fg-brand pulse-soft" : "fg-ok") }, icon(locked ? "lock" : "shieldCheck", 30)),
          h("div", null, h("div", { class: "hero-title" }, locked ? "Pairing locked" : "Gate armed"),
            h("div", { class: "muted small" }, locked ? `Too many wrong codes. It opens again on its own${g.cooldown_remaining_sec ? ` in ${Math.round(g.cooldown_remaining_sec)} s` : ""}.`
              : `${left} of ${max} tries left before a lockout of ${g.next_cooldown_label || "a while"}.`))),
        h("div", { class: "tries" }, Array.from({ length: max }, (_, i) => h("i", { class: i < left ? "bg-solid-ok" : "bg-solid-brand dim" }))),
        g.last_failed_at ? h("div", { class: "muted tiny" }, `Last wrong code ${ago(g.last_failed_at)}`) : null,
      ] }),
      h("div", { class: "hscroll filters" }, chip("All", "", null), ...A.eventTypes.map((t) => chip(readable(t.event_type), t.event_type, t.count))),
      A.auditLogs.length ? A.auditLogs.map((l) => h("div", { key: l.id, class: "log glass tappable", onClick: () => { st.open = st.open === l.id ? null : l.id; invalidate(); } },
        h("i", { class: `bg-solid-${severity(l.event_type)}` }),
        h("div", { class: "row-main" },
          h("div", { class: "row-flat" }, h("div", { class: "row-title grow" }, readable(l.event_type)), h("span", { class: "muted tiny" }, ago(l.created_at))),
          h("div", { class: cls("muted small", st.open !== l.id && "clamp2") }, l.detail || ""),
          st.open === l.id ? [l.client_ip ? h("div", { class: "mono-text tiny" }, l.client_ip) : null, l.user_agent ? h("div", { class: "mono-text tiny muted wrap" }, l.user_agent) : null] : null)))
        : Empty("shieldCheck", "Nothing logged"),
      adminErr(),
    ],
  };
}

// ------------------------------------------------------------------ models
const SLOT_TONE = { main: "brand", standby: "mac", coding: "cpu", reasoning: "violet", diffusion: "op", music: "mem", video: "warn" };
const DEV_ICON = { mac: "cpu", worker: "bolt", phone: "phone" };

/** The newest check result for a job on any Mac or GPU helper (phones answer for themselves). */
function latestFor(slot) {
  let best = null;
  for (const d of A.verify?.devices || []) {
    if (d.kind === "phone") continue;
    for (const c of d.checks) if (c.slot === slot && c.last && c.last.status !== "SKIP" && (!best || c.last.at > best.at)) best = c.last;
  }
  return best;
}

function checksSummary() {
  const v = A.verify;
  if (!v) return "Test each model on each device";
  if (v.running) return `Testing ${v.running.label} on the ${v.running.name}…`;
  let fail = 0, pass = 0;
  for (const d of v.devices) for (const c of d.checks) { if (c.last?.status === "FAIL") fail++; else if (c.last?.status === "PASS") pass++; }
  return fail ? `${fail} failing · ${pass} working` : pass ? `${pass} working on ${v.devices.length} devices` : "Not tested yet";
}

export function modelsScreen() {
  const load = () => Promise.all([St.loadSettings(), St.loadVerify(), St.loadStorage(), St.loadCatalog()]);
  const failing = (A.verify?.devices || []).reduce((n, d) => n + d.checks.filter((c) => c.last?.status === "FAIL").length, 0);
  return {
    title: "Models", onEnter: load, refresh: load,
    body: [
      Group({ title: "Jobs", children: St.slots().map((s) => {
        const last = latestFor(s.id);
        const [title, ic] = St.SLOT_INFO[s.id] || [s.id, "cpu"];
        return Row({ key: s.id, icon: ic, tone: SLOT_TONE[s.id] || "mem", title, sub: St.modelName(s.modelId), chevron: true,
          value: last?.status === "FAIL" ? Badge("Failing", "brand") : null, onClick: () => push("slot", { id: s.id }) });
      }) }),
      Group({ children: Row({ icon: "shieldCheck", tone: failing ? "brand" : "ok", title: "Model checks", sub: checksSummary(), chevron: true,
        value: A.verify?.running ? Spinner(true) : failing ? Badge(`${failing} failing`, "brand") : null, onClick: () => push("checks") }),
        footer: "Each device makes a small picture, song or clip, or answers a line, so you know its models really work." }),
      Card({ children: [Mono(A.storage?.brain ? `Storage on ${A.storage.where || "the Mac"}` : "Storage"), !Object.keys(A.storage).length ? h("div", { class: "muted" }, "Loading…") :
        ["diffusion", "music", "video"].filter((k) => Array.isArray(A.storage[k])).flatMap((kind) => (A.storage[kind] || []).filter((it) => !it.builtin).map((it) => h("div", { class: "row-flat", key: kind + it.id },
          h("span", { class: it.downloaded ? "fg-ok" : "muted" }, icon(it.downloaded ? "checkCircle" : "download", 16)),
          h("div", { class: "grow" }, h("div", { class: "small ellipsis" }, St.modelName(it.id)), h("div", { class: "muted tiny ellipsis" }, `${{ diffusion: "Pictures", music: "Songs", video: "Video" }[kind] || kind}${St.modelName(it.id) !== it.id ? ` · ${it.id}` : ""}`)),
          h("span", { class: "muted tiny num" }, bytes(it.size_bytes)))))] }),
      adminErr(),
    ],
  };
}

function checkRow(d, c) {
  const [, ic] = St.SLOT_INFO[c.slot] || [c.label, "cpu"];
  const l = c.last;
  const status = c.state === "running" ? "Testing now…" : c.state === "queued" ? "Waiting its turn"
    : !l ? "Not tested yet" : l.status === "PASS" ? `Working · ${l.note || "passed"} · ${ago(l.at)}`
    : l.status === "SKIP" ? `Skipped ${ago(l.at)}: ${l.error}` : `Failed ${ago(l.at)}: ${l.error}`;
  const value = c.state === "running" ? Spinner(true) : c.state === "queued" ? Badge("Queued", "mem")
    : l?.status === "FAIL" ? Badge("Failed", "brand") : l?.status === "PASS" ? Badge("OK", "ok", "check") : l?.status === "SKIP" ? Badge("Skipped", "warn") : null;
  return Row({ key: d.id + c.slot, icon: ic, tone: SLOT_TONE[c.slot] || "mem", title: c.label,
    sub: h("span", null, h("span", { class: "mono-text" }, c.model_id), h("br"), h("span", { class: cls("clamp3", l?.status === "FAIL" && c.state === "" && "fg-brand") }, status)),
    value, onClick: c.state ? null : () => { haptic("tap"); St.runVerify(d.id, [c.slot]); } });
}

export function checksScreen() {
  const v = A.verify;
  const load = St.loadVerify;
  return {
    title: "Model checks", onEnter: load, refresh: load,
    right: v?.running || v?.queued ? h("button", { class: "icon-btn glass", "aria-label": "Stop the checks", onClick: () => St.cancelVerify() }, icon("stop", 17)) : null,
    body: [
      h("div", { class: "muted small pad-x" }, "Tap a job to test it on that device. Checks run one at a time: a picture takes about a minute, a song a few, a video clip several."),
      Button({ label: v?.running ? `Testing ${v.running.label} on the ${v.running.name}…` : "Test everything", icon: "play", kind: "prominent", full: true,
        disabled: !v || !!v.running, onClick: () => St.runVerify("all") }),
      !v ? Empty("cpu", "Loading…") : v.devices.length ? v.devices.map((d) => Group({ key: d.id,
        title: h("span", { class: "row-flat" }, icon(DEV_ICON[d.kind] || "cpu", 13), d.name,
          !d.online ? Badge("Offline", "warn") : d.busy ? Badge("Busy", "warn") : null),
        children: [
          ...d.checks.map((c) => checkRow(d, c)),
          d.checks.length ? Row({ icon: "play", tone: "ok", title: `Test all on the ${d.name}`,
            onClick: d.online ? () => St.runVerify(d.id) : null }) : Row({ title: "Nothing to test", sub: "This device isn't set to do any jobs." }),
        ],
        footer: d.kind === "phone" ? "Only while the PixelBro app is open on it." : d.busy ? `Busy: ${d.busy}. Tests on it are skipped until it's free.` : null,
      })) : Empty("cpu", "No devices run models yet"),
      adminErr(),
    ],
  };
}

export function slotScreen({ id }, st) {
  const s = St.slots().find((x) => x.id === id);
  if (!s) return { title: "Model", body: Empty("cpu", "Loading…") };
  st.model ??= s.modelId; st.temp ??= s.temperature ?? 0.6;
  const [title, ic] = St.SLOT_INFO[id] || [id, "cpu"];
  const choices = [...new Set([s.modelId, ...A.installedModels].filter(Boolean))];
  const changed = st.model !== s.modelId || (s.temperature != null && st.temp !== s.temperature);
  return {
    title,
    body: [
      h("div", { class: "device-hero" }, h("span", { class: "big-ico bg-mem fg-mem" }, icon(ic, 28)),
        h("div", null, h("div", { class: "hero-title" }, title), h("div", { class: "mono-text muted small" }, s.provider))),
      s.chat ? [
        Group({ title: "Model", footer: "Chat models installed on the Mac. New ones are downloaded from the web app's Models page.",
          children: choices.map((m) => h("div", { key: m, class: "row tappable", onClick: () => { st.model = m; invalidate(); } },
            h("span", { class: cls("check", st.model === m && "on fg-mem") }, icon(st.model === m ? "checkCircle" : "circle", 20)),
            h("div", { class: "row-title mono-text small" }, m))) }),
        s.temperature != null ? Group({ title: "Creativity", children: h("div", { class: "row" },
          h("input", { type: "range", min: 0, max: 1.5, step: 0.05, value: st.temp, class: "slider grow", onInput: (e) => { st.temp = Number(e.target.value); invalidate(); } }),
          h("span", { class: "num muted" }, Number(st.temp).toFixed(2))) }) : null,
        Button({ label: "Save", kind: "prominent", full: true, busy: st.saving, disabled: !changed, onClick: async () => {
          st.saving = true; invalidate();
          const patch = { model_id: st.model };
          if (s.temperature != null) patch.temperature = st.temp;
          if (await St.saveSettings({ models: { [id]: patch } })) St.toast(`${title} saved`);
          st.saving = false; invalidate();
        } }),
      ] : Group({ footer: "Picture, song and video models are chosen and downloaded on the web app's Models page.", children: Row({ title: "Model", value: s.modelId }) }),
      id === "music" || id === "video" ? Group({ title: id === "music" ? "Songs" : "Videos",
        footer: id === "music"
          ? "Detailed: the studio-quality model, about 20 minutes for a 3-minute song. Quick: the fast model, a minute-long song in a few minutes. Saying \"quick\" or \"detailed\" in a request overrides this."
          : "Detailed: your size and length settings. Quick: 512×320 and 5-second clips, a fraction of the time. Saying \"quick\" or \"detailed\" in a request overrides this.",
        children: h("div", { class: "row" }, Segmented({ options: [["detailed", "Detailed"], ["quick", "Quick"]],
          value: A.settings?.models?.[id]?.speed || "detailed",
          onChange: async (v) => { if (await St.saveSettings({ models: { [id]: { speed: v } } })) St.toast(`${v === "quick" ? "Quick" : "Detailed"} ${id === "music" ? "songs" : "videos"}`); } })) }) : null,
      adminErr(),
    ],
  };
}

// ------------------------------------------------------------------ the server's reply optimizer
export function optimizerScreen(_, st) {
  const o = A.optimizer;
  const load = () => St.loadOptimizer();
  const ago2 = (t) => t ? ago(t) : "never";
  return {
    title: "Server brain", onEnter: load, refresh: load,
    body: !o ? Empty("chat", "Loading…") : [
      Card({ children: [
        h("div", { class: "row-flat" }, h("div", { class: "card-label grow" }, icon("chat", 17), "Optimizer"),
          o.running ? Badge(o.current ? `Studying ${o.current}` : "Working", "brand", "sparkles") : null,
          Toggle({ on: !!o.enabled, disabled: !o.available, onChange: (v) => St.saveOptimizer({ enabled: v }) })),
        h("div", { class: "muted small" }, o.available
          ? `PixelBro's server runs its own small model (${o.model || "Qwen3 4B"}, always loaded). It keeps everyone's dossier up to date from their chats and writes long-chat summaries. It also reads his recent replies every ${o.every_min} minutes and checks them against your persona directives and each person's dossier. It keeps a short reply guide for each person and tries improvements, keeping one only if the next replies score as well or better. It never answers anyone, and never reads private chats.`
          : "The optimizer's model isn't installed on this server."),
        h("div", { class: "muted tiny" }, `Last pass ${ago2(o.last_pass)}${o.last_error ? ` · ${o.last_error}` : ""}`),
        h("div", { class: "muted tiny" }, `Server model ${o.server_model?.running ? "loaded" : "not running"}${o.server_model?.busy ? ` · busy${o.server_model.current ? ` (${o.server_model.current})` : ""}` : ""} · dossiers ${o.dossiers?.current ? `updating ${o.dossiers.current}` : o.dossiers?.unread_messages ? `${o.dossiers.unread_messages} older messages to read` : "up to date"}`),
        o.enabled && !o.running ? Button({ label: "Run a pass now", kind: "plain", onClick: () => St.saveOptimizer({ run_now: true }) }) : null,
      ] }),
      ...(o.people || []).map((p) => Group({ key: p.profile_id, title: p.name,
        footer: [p.score != null ? `Fit ${p.score}/10` : null, p.trial ? "trying a new guide" : null, p.target_words ? `~${p.target_words} words` : null,
          p.emoji ? `emojis: ${p.emoji}` : null, `updated ${ago2(p.updated_at)}`].filter(Boolean).join(" · "),
        children: [
          ...(p.guide || []).map((g, i) => h("div", { key: i, class: "row" }, h("div", { class: "row-main small" }, g))),
          (p.avoid_phrases || []).length ? h("div", { class: "row" }, h("div", { class: "row-main muted small" }, `Filtered out: ${p.avoid_phrases.map((x) => `“${x}”`).join(", ")}`)) : null,
          Row({ title: "Start over for this person", danger: true, onClick: () => confirm({ title: `Forget ${p.name}'s reply guide?`, actions: [{ label: "Start over", tone: "danger", run: () => St.saveOptimizer({ reset_profile_id: p.profile_id }) }] }) }),
        ] })),
      (o.people || []).length ? null : h("div", { class: "muted small pad" }, "Nothing learned yet: each person needs a few new replies first."),
      adminErr(),
    ],
  };
}

// ------------------------------------------------------------------ PixelBro's mind
const KINDS = [["game", "Mini-games", "game"], ["gif", "Animated GIFs", "film"], ["art", "Artwork", "pencil"], ["song", "Songs", "music"], ["picture", "Pictures", "image"]];

export function mindScreen(_, st) {
  st.idea ??= ""; st.kind ??= "any"; st.topic ??= "";
  const stu = A.studio, el = A.elevation, p = A.preferences;
  if (st.guide == null && p) st.guide = p.preferences?.guide || "";
  const me = stu?.self;
  const enabled = !!stu?.settings?.enabled;
  const kinds = new Set(stu?.settings?.kinds || []);
  const possible = (k) => !Array.isArray(stu?.possible_kinds) || stu.possible_kinds.includes(k);
  const running = !!el?.status?.running;
  const stat = (v, l) => h("div", { class: "stat-box glass" }, h("div", { class: "stat-num" }, v), h("div", { class: "muted tiny" }, l));
  const addTopic = () => { const t = st.topic.trim(); if (!t) return; st.topic = ""; St.saveElevation({ topics: [...(el?.settings?.topics || []), t.slice(0, 150)] }); };
  const load = () => Promise.all([St.loadStudio(), St.loadElevation(), St.loadPreferences()]).then(() => { st.guide = A.preferences?.preferences?.guide || ""; invalidate(); });
  return {
    title: "PixelBro's mind", onEnter: load, refresh: load,
    body: [
      me ? Card({ tint: "violet", children: [
        h("div", { class: "row-flat" }, Orb({ size: 52, active: !!stu.running }),
          h("div", null, h("div", { class: "card-title" }, `Feeling ${me.mood || "curious"}`), h("div", { class: "muted small" }, `${me.creations || 0} things made`))),
        me.summary ? h("div", { class: "muted" }, me.summary) : null,
        Chips([...(me.traits || []), ...(me.interests || [])], "violet"),
      ] }) : null,
      Card({ children: [
        h("div", { class: "row-flat" }, h("div", { class: "card-label grow" }, icon("sparkles", 17), "Free time"),
          stu?.running ? Badge("Making", "brand", "sparkles") : null,
          Toggle({ on: enabled, onChange: (v) => St.saveStudio({ enabled: v }) })),
        h("div", { class: "muted small" }, stu?.sandbox === false
          ? "When nobody needs him, he makes games, songs and pictures. GIFs and artwork are off: their programs need the macOS sandbox, and PixelBro's server isn't a Mac."
          : "When nobody needs him, he makes things of his own. His programs run in a sandbox: no internet, no access to your files."),
        enabled ? [
          h("div", { class: "row-flat" }, h("div", { class: "grow" }, "At most every ", h("strong", null, `${Math.round(stu.settings.every_hours || 3)} h`)),
            h("div", { class: "stepper glass" },
              h("button", { onClick: () => St.saveStudio({ every_hours: Math.max(1, (stu.settings.every_hours || 3) - 1) }) }, "−"),
              h("button", { onClick: () => St.saveStudio({ every_hours: Math.min(24, (stu.settings.every_hours || 3) + 1) }) }, "+"))),
          h("div", { class: "kind-grid" }, KINDS.filter(([k]) => possible(k)).map(([k, label, ic]) => h("button", { key: k, class: cls("kind", kinds.has(k) && "on"), onClick: () => {
            haptic("tap"); const next = new Set(kinds); next.has(k) ? next.delete(k) : next.add(k); St.saveStudio({ kinds: [...next] });
          } }, icon(kinds.has(k) ? "check" : ic, 14), label))),
          stu.next_after > Date.now() / 1000 ? h("div", { class: "muted tiny" }, `Next idea ${ago(stu.next_after)}`) : null,
        ] : null,
        h("div", { class: "divider" }),
        h("div", { class: "row-flat" }, Field({ value: st.idea, placeholder: "Ask for something (optional)", class: "pill-field", onInput: (v) => { st.idea = v; invalidate(); } }),
          h("button", { class: "round-btn glass", onClick: () => confirm({ title: "What kind?", actions: [["any", "Anything"], ...KINDS.filter(([k]) => possible(k))].map(([k, l]) => ({ label: (st.kind === k ? "✓ " : "") + l, run: () => { st.kind = k; invalidate(); } })) }) },
            icon(KINDS.find((k) => k[0] === st.kind)?.[2] || "sparkles", 17))),
        Button({ label: "Make something now", icon: "wand", kind: "prominent", full: true, disabled: !!stu?.running,
          onClick: async () => { if (await St.createNow(st.kind === "any" ? null : st.kind, st.idea)) { st.idea = ""; invalidate(); } } }),
      ] }),
      Card({ children: [
        h("div", { class: "row-flat" }, h("div", { class: "card-label grow" }, icon("study", 17), "Study sessions"),
          Toggle({ on: !!el?.settings?.enabled, onChange: (v) => St.saveElevation({ enabled: v }) })),
        h("div", { class: "muted small" }, "PixelBro reads the open web on a schedule and keeps notes in his Mindscape."),
        h("div", { class: "stat-row" }, stat(el?.stats?.notes || 0, "notes"), stat(el?.stats?.sources_read || 0, "pages read"), stat(el?.stats?.sites || 0, "sites")),
        Segmented({ options: [["topics", "My topics"], ["mix", "Mix"], ["discovery", "Discovery"]], value: el?.settings?.mode || "discovery", onChange: (v) => St.saveElevation({ mode: v }) }),
        (el?.settings?.mode || "discovery") !== "discovery" ? [
          Chips(el?.settings?.topics || [], "mac", (t) => St.saveElevation({ topics: (el.settings.topics || []).filter((x) => x !== t) })),
          h("div", { class: "row-flat" }, Field({ value: st.topic, placeholder: "Add a topic", onInput: (v) => { st.topic = v; invalidate(); }, onEnter: addTopic }),
            Button({ label: "Add", kind: "plain", disabled: !st.topic.trim(), onClick: addTopic })),
        ] : null,
        running ? h("div", { class: "row-flat" }, Spinner(true), h("div", null, h("div", { class: "small strong" }, el.status.topic || "Researching…"), h("div", { class: "muted tiny clamp2" }, el.status.step || "")))
          : el?.status?.next_run_at ? h("div", { class: "muted tiny" }, `Next session ${ago(el.status.next_run_at)}`) : null,
        Button({ label: running ? "Stop" : "Study now", icon: running ? "stop" : "play", full: true, onClick: () => (running ? St.stopElevation() : St.runElevation()) }),
        el?.runs?.length ? [Mono("Recent"), ...el.runs.slice(0, 4).map((r) => h("div", { class: "row-flat top", key: r.run_id },
          h("span", { class: r.status === "failed" ? "fg-brand" : "fg-ok" }, icon(r.status === "failed" ? "x" : r.status === "done" || r.status === "ok" ? "checkCircle" : "circle", 15)),
          h("div", { class: "grow" }, h("div", { class: "small strong" }, r.topic || (r.mode || "Session")), r.detail ? h("div", { class: "muted tiny clamp2" }, r.detail) : null),
          h("span", { class: "muted tiny" }, ago(r.started_at))))] : null,
      ] }),
      Card({ children: [
        h("div", { class: "row-flat" }, h("div", { class: "card-label grow" }, icon("thumbUp", 17), "Learned from your ratings"),
          h("span", { class: "muted small num" }, `👍 ${p?.stats?.up || 0}  👎 ${p?.stats?.down || 0}`)),
        st.editGuide ? [Field({ value: st.guide, multiline: true, rows: 7, onInput: (v) => { st.guide = v; invalidate(); } }),
          h("div", { class: "btn-row" }, Button({ label: "Cancel", onClick: () => { st.guide = p?.preferences?.guide || ""; st.editGuide = false; invalidate(); } }),
            Button({ label: "Save", kind: "prominent", onClick: async () => { await St.savePreferences(st.guide); st.editGuide = false; invalidate(); } }))]
          : [h("div", { class: (st.guide || "") ? "" : "muted" }, st.guide || "No guide yet. Rate PixelBro's replies with 👍 or 👎 and he learns what you like."),
            h("div", { class: "btn-row" }, Button({ label: "Edit", icon: "pencil", onClick: () => { st.editGuide = true; invalidate(); } }),
              Button({ label: "Rebuild", icon: "refresh", onClick: async () => { await St.rebuildPreferences(); st.guide = A.preferences?.preferences?.guide || st.guide; invalidate(); } }))],
      ] }),
      Group({ children: Row({ icon: "mask", tone: "violet", title: "Persona", sub: "Name, how he addresses you, his personality", chevron: true, onClick: () => push("persona") }) }),
      adminErr(),
    ],
  };
}

export function personaScreen(_, st) {
  const s = A.settings;
  if (!s && !st.loading) { st.loading = true; St.loadSettings(); }
  if (s && st.name == null) { st.name = s.assistant_name || "PixelBro"; st.user = s.user_name || ""; st.persona = s.system_persona || ""; }
  return {
    title: "Persona",
    body: !s ? h("div", { class: "center pad" }, Spinner()) : [
      Group({ title: "Names", children: [
        h("div", { class: "row" }, h("span", { class: "row-title" }, "Assistant"), Field({ value: st.name, class: "right", onInput: (v) => { st.name = v; invalidate(); } })),
        h("div", { class: "row" }, h("span", { class: "row-title" }, "Calls you"), Field({ value: st.user, class: "right", onInput: (v) => { st.user = v; invalidate(); } })),
      ] }),
      Group({ title: "Personality", footer: "The instructions at the top of every conversation with the chat model.",
        children: h("div", { class: "row" }, Field({ value: st.persona, multiline: true, rows: 10, onInput: (v) => { st.persona = v; invalidate(); } })) }),
      Button({ label: "Save", kind: "prominent", full: true, busy: st.saving, disabled: !st.name.trim(), onClick: async () => {
        st.saving = true; invalidate();
        if (await St.saveSettings({ assistant_name: st.name, user_name: st.user, system_persona: st.persona })) St.toast("Persona saved");
        st.saving = false; invalidate();
      } }),
      adminErr(),
    ],
  };
}

// ------------------------------------------------------------------ Pixel Network and server
const NODE_ROLES = [["diffusion", "Pictures", "image"], ["music", "Songs and movie scores", "music"], ["coding", "Coding", "code"],
  ["reasoning", "Deep reasoning", "sparkles"], ["standby", "Backup chat", "chat"]];
const NODE_MODELS = [["coding", "Coding"], ["reasoning", "Deep reasoning"], ["standby", "Backup chat"]];
const CAN = [["chat", "Chat"], ["image", "Pictures"], ["music", "Songs"], ["video", "Video"]];
const nodeState = (d) => !d.online ? "Offline" : d.busy ? (d.busy.label || "Working") : d.paused ? "Paused" : "Ready";
const nodeKind = (d) => d.kind === "mac" ? (d.id === "mac" ? "Mac · the main one" : "Mac") : (d.id === "legion" ? "GPU helper · the Legion" : "GPU helper");

export function networkScreen() {
  const net = A.network;
  const devs = net?.devices || [];
  const up = A.legionUpdate || {};
  const sv = S.telemetry?.server;
  return {
    title: "Pixel Network", onEnter: St.loadNetwork, refresh: St.loadNetwork,
    body: !net ? h("div", { class: "center pad" }, Spinner()) : [
      sv ? Card({ tint: "brand", children: [
        h("div", { class: "row-flat" }, h("span", { class: "big-ico bg-brand fg-brand" }, icon("server", 24)),
          h("div", { class: "grow" }, h("div", { class: "card-title" }, sv.hostname || "Server"), h("div", { class: "muted small" }, "The brain: chats, memory and the planner. It runs no models itself.")),
          Dot(S.connected ? "ok" : "warn", S.connected)),
      ] }) : null,
      Group({ title: "Devices", footer: "Each device is a tool the server uses on its own: GPU helpers go first for the jobs they take, and whichever are reachable do the work. Without a Mac, chat, pictures and songs move to the helpers; video waits for a Mac.",
        children: devs.length ? devs.map((d) => Row({ key: d.id, icon: d.kind === "mac" ? "cpu" : "bolt", tone: !d.online ? "muted" : d.kind === "mac" ? "cpu" : "gpu",
          title: d.name, sub: `${nodeKind(d)} · ${nodeState(d)}`, chevron: true,
          value: d.id === "legion" && up.update_available && d.online ? "Update" : null, valueTone: "gpu",
          onClick: () => push("node", { id: d.id }) })) : Row({ title: "No devices yet", sub: "Add them from the web app's Network tab." }) }),
      h("div", { class: "muted small pad-x" }, "New PCs and Macs are added from the web app's Network tab (installer or invite)."),
      adminErr(),
    ],
  };
}

export function nodeScreen({ id }, st) {
  const d = (A.network?.devices || []).find((x) => x.id === id);
  if (!d) return { title: "Device", onEnter: St.loadNetwork, body: Empty("bolt", "Loading…") };
  const up = A.legionUpdate || {};
  const worker = d.kind === "worker";
  const hw = d.hardware_tier || {};
  const hwNo = (role) => (hw.jobs || []).some((j) => j.job === role && !j.ok);
  const models = d.chat_models || [];
  const pickModel = (role, label) => confirm({ title: `${label} model`, message: d.online ? "Chat models downloaded on the PC" : "The PC is offline, so its model list isn't known",
    actions: (models.length ? models : [d.models?.[role]].filter(Boolean)).map((m) => ({ label: (d.models?.[role] === m ? "✓ " : "") + m,
      run: () => St.saveNode(d.id, { models: { [role]: m } }) })) });
  return {
    title: d.name, onEnter: St.loadNetwork, refresh: St.loadNetwork,
    body: [
      h("div", { class: "device-hero" }, h("span", { class: cls("big-ico", d.online ? (worker ? "bg-gpu fg-gpu pulse-soft" : "bg-cpu fg-cpu") : "bg-muted") }, icon(worker ? "bolt" : "cpu", 28)),
        h("div", null, h("div", { class: "hero-title" }, d.name), Badge(nodeState(d), d.online ? "ok" : "warn"),
          h("div", { class: "muted small" }, [nodeKind(d), d.version ? `${worker ? "worker" : "node"} ${d.version}` : null].filter(Boolean).join(" · ")))),
      !d.online && d.error ? h("div", { class: "muted small pad-x" }, d.error) : null,
      d.online ? Group({ title: "Can do", children: CAN.map(([k, label]) => Row({ key: k, title: label, value: d.can?.[k] ? "Yes" : "No", valueTone: d.can?.[k] ? "ok" : null })) }) : null,
      // Hardware tier (the server's backend/device_tiers.py): jobs this machine's hardware can't run never reach it
      d.online && hw.tier_label ? Group({ title: "Hardware tier", footer: "Measured by the device itself. The server never sends it a job its hardware can't run.", children: [
        Row({ icon: "cpu", tone: worker ? "gpu" : "cpu", title: hw.tier_label }),
        ...(hw.jobs || []).filter((j) => worker ? !["main", "vision", "video"].includes(j.job) : j.job !== "standby").map((j) =>
          Row({ key: "hw-" + j.job, title: j.name, sub: j.ok ? (j.max_sec ? `Up to ${Math.round(j.max_sec / 60 * 10) / 10} min` : j.max_px ? `Up to ${j.max_px} px` : null) : j.why,
            value: j.ok ? "Yes" : "No", valueTone: j.ok ? "ok" : "warn" })),
      ] }) : null,
      worker ? [
        Group({ title: "Jobs it takes", footer: "It takes these first when it's online, since it's faster. Off for private chats keeps their jobs on a Mac.", children: [
          ...NODE_ROLES.map(([k, label, ic]) => hwNo(k)
            ? Row({ key: k, icon: ic, tone: "muted", title: label, value: "Not on this hardware" })
            : Row({ key: k, icon: ic, tone: "gpu", title: label,
                right: Toggle({ on: !!d.roles?.[k], onChange: (v) => St.saveNode(d.id, { roles: { [k]: v } }) }) })),
          Row({ icon: "eyeOff", tone: "violet", title: "Private chats too", right: Toggle({ on: !!d.allow_private, onChange: (v) => St.saveNode(d.id, { allow_private: v }) }) }),
        ] }),
        Group({ title: "Chat models on the PC", children: NODE_MODELS.map(([k, label]) => Row({ key: k, title: label,
          value: d.models?.[k] || "–", chevron: true, onClick: () => pickModel(k, label) })) }),
      ] : null,
      d.id === "legion" ? Group({ title: "Software", footer: "Updates are signed by the server with its own key, and the PC checks the signature before installing.", children: [
        Row({ title: "On the Legion", value: (up.legion_version || d.version || "–") + (up.legion_build ? ` · build ${up.legion_build}` : "") }),
        Row({ title: up.update_available ? "Available" : "Newest", value: (up.local_version || "–") + (up.update_available && up.local_build ? ` · build ${up.local_build}` : ""),
          valueTone: up.update_available ? "gpu" : null }),
        up.update_available ? Row({ icon: "update", tone: "gpu", title: "Install the update", right: A.legionUpdating ? Spinner(true) : null,
          onClick: !up.busy && !A.legionUpdating ? () => confirm({ title: "Install the Legion update?", message: "The Legion restarts with the new version (about a minute). Its jobs go to the other devices meanwhile.",
            actions: [{ label: "Install", tone: "accent", run: St.pushLegionUpdate }] }) : null,
          sub: null })
          : Row({ icon: "checkCircle", tone: "ok", title: up.online ? "Up to date" : "Checks when the Legion is online" }),
      ] }) : null,
      d.kind === "mac" && d.online ? Group({ title: "Mac", footer: d.id === "mac" ? "The main Mac also carries the Host's own screen to the server." : null, children: [
        d.telemetry?.chip ? Row({ title: "Chip", value: d.telemetry.chip }) : null,
        d.telemetry?.unified_memory?.total_gb ? Row({ title: "Memory", value: `${Math.round(d.telemetry.unified_memory.percent || 0)}% of ${Math.round(d.telemetry.unified_memory.total_gb)} GB` }) : null,
        Row({ title: "Chat models", value: String(models.length) }),
      ] }) : null,
      adminErr(),
    ],
  };
}

export function serverScreen(_, st) {
  const active = S.jobs.filter((j) => j.status === "working" || j.status === "queued");
  const sv = S.telemetry?.server;
  return {
    title: "Server", accent: "op", onEnter: St.loadJobs,
    body: [Card({ tint: "op", children: [
      h("div", { class: "row-flat" }, h("span", { class: "fg-op" }, icon("server", 28)),
        h("div", { class: "grow" }, h("div", { class: "card-title" }, sv ? (sv.hostname || "PixelBro's server") : "PixelBro on the Mac"),
          h("div", { class: "muted small" }, sv ? [sv.os, sv.cores ? `${sv.cores} vCPU` : null, sv.total_gb ? `${Math.round(sv.total_gb)} GB RAM` : null].filter(Boolean).join(" · ") : (S.telemetry?.chip || "Mac"))),
        Dot(S.connected ? "ok" : "warn", S.connected)),
      active.length ? [h("div", { class: "fg-warn small row-flat" }, icon("warn", 13), `${active.length} job${active.length === 1 ? "" : "s"} running. Restarting now would stop ${active.length === 1 ? "it" : "them"}.`), ...active.map(JobCard)] : null,
      Button({ label: "Restart PixelBro", icon: "refresh", kind: "prominent", tone: "brand", full: true, busy: st.restarting, onClick: () => confirm({
        title: "Restart PixelBro?", message: active.length ? "Running jobs will be stopped." : "It takes about half a minute.",
        actions: [{ label: active.length ? "Restart and stop the jobs" : "Restart", tone: "danger", run: async () => {
          st.restarting = true; invalidate();
          if (await St.restartServer()) St.toast("Restarting… the app reconnects by itself", { icon: "refresh" });
          setTimeout(() => { st.restarting = false; invalidate(); }, 4000);
        } }] }) }),
      h("div", { class: "muted small" }, "Every connected device reloads. Private chats live only in the server's memory, so a restart erases them."),
    ] }), adminErr()],
  };
}

// ------------------------------------------------------------------ iPhone app updates (this bundle)
/** Update packages uploaded to the server (scripts/upload_apps.py). Deploying has the server sign and send one. */
function PackagesGroup() {
  const P = A.packages;
  if (!P) return null;
  const kindName = { screens: "Screens", android: "Android app", legion: "GPU helper" };
  const ver = (p) => p.kind === "android" ? `${p.version_name} · build ${p.version_code}`
    : p.kind === "legion" ? `worker ${p.version}${p.build ? ` · build ${p.build}` : ""}` : `${p.version}${p.build ? ` · build ${p.build}` : ""} · ${p.files} files`;
  const liveApk = Number(P.published?.android?.version_code || 0);
  const arch = P.archive || {};
  const actionFor = (p) => {
    if (A.deploying === p.id) return Spinner(true);
    if (p.status === "live") return Badge("Live", "ok");
    const past = p.status === "deployed";
    if (p.kind === "android" && past && Number(p.version_code) <= liveApk) return Badge("Archived", "mac");  // Android can't go back
    return h("div", { class: "row-flat" },
      Button({ label: past ? "Roll back" : "Deploy", small: true, kind: "prominent", tone: "mac", disabled: !P.can_sign || !!A.deploying,
        onClick: () => confirm({ title: `${past ? "Roll back to" : "Deploy"} ${kindName[p.kind]} ${ver(p)}?`, message: p.kind === "legion"
          ? "The server signs this worker code with its own key and installs it on the Legion, which restarts (about a minute)."
          : p.kind === "android"
          ? "The server signs it and every Android phone downloads it, checks it and offers to install it."
          : past ? "The server sends this older release out again under a new build number, and every phone switches back to it."
            : "The server signs it and every phone switches to it. If it doesn't start on a phone, that phone goes back by itself.",
          actions: [{ label: past ? "Roll back" : "Deploy", tone: "accent", run: () => St.deployPackage(p.id) }] }) }),
      past ? null : Button({ icon: "trash", small: true, tone: "danger", onClick: () => St.deletePackage(p.id) }));
  };
  return Group({ title: "Releases", footer: (P.can_sign
    ? "Upload from the Mac with scripts/upload_apps.py (--notes \"what changed\"). Packages wait here until you deploy one: the server signs it with the update key and every phone gets it."
    : "The server can't sign right now: its update key or passphrase is missing.")
    + ` The server keeps every release it deployed (${arch.releases || 0} so far, ${bytes(arch.bytes || 0)}), so you can roll the screens back to any of them.`,
  children: P.packages.length ? P.packages.map((p) => Row({ key: p.id, icon: p.kind === "android" ? "phone" : p.kind === "legion" ? "cpu" : "update", tone: p.status === "live" ? "ok" : "mac",
    title: `${kindName[p.kind] || p.kind} ${ver(p)}`,
    sub: [p.status === "live" ? `Live · deployed ${ago(p.deployed_at)}` : p.status === "deployed" ? `Deployed ${ago(p.deployed_at)}`
      : `Uploaded ${ago(p.uploaded_at)} · ${bytes(p.size)}`, p.notes].filter(Boolean).join(" · "),
    right: actionFor(p) }))
    : Row({ title: "No packages uploaded", sub: "Run scripts/upload_apps.py on the Mac" }) });
}

export function appUpdatesScreen(_, st) {
  const u = A.appUpdate;
  const sh = S.shell;
  const pub = u?.published || {};
  return {
    title: "App updates", accent: "mac", onEnter: () => Promise.all([St.loadAppUpdate(), St.loadPackages()]),
    refresh: () => Promise.all([St.loadAppUpdate(), St.loadPackages()]),
    body: !u ? h("div", { class: "center pad" }, Spinner()) : [
      Card({ tint: "mac", children: [
        h("div", { class: "row-flat" }, h("span", { class: "big-ico bg-mac fg-mac" }, icon("update", 26)),
          h("div", { class: "grow" }, h("div", { class: "card-title" }, "Screens"),
            h("div", { class: "muted small" }, pub.build ? `Every phone gets build ${pub.build} (${pub.version}).` : "Nothing deployed yet."))),
        h("div", { class: "kv" }, h("span", null, `This ${St.ph()} runs`), h("span", { class: "num" }, `${sh.version || "?"} · build ${sh.build || "?"}${sh.factory ? " (built in)" : ""}`)),
        h("div", { class: "kv" }, h("span", null, "Published"), h("span", { class: "num" }, pub.build ? `${pub.version} · build ${pub.build} · ${ago(pub.created_at)}` : "–")),
        h("div", { class: "kv" }, h("span", null, "Shell"), h("span", { class: "num" }, `v${sh.shell || "?"}${sh.keyPinned ? " · key pinned" : " · no key yet"}`)),
        u.android?.published?.version_code ? h("div", { class: "kv" }, h("span", null, "Android app"),
          h("span", { class: "num" }, `${u.android.published.version_name} · build ${u.android.published.version_code}`)) : null,
      ] }),
      PackagesGroup(),
      sh.update?.state && sh.update.state !== "idle" ? Card({ children: [h("div", { class: "card-label" }, icon("phone", 16), `On this ${St.ph()}`), h("div", { class: "muted" }, sh.update.message || sh.update.state)] }) : null,
      Group({ title: "Signing key", footer: `The server makes and keeps the update key and its passphrase itself: nothing to set, and nothing is signed on the Mac. The ${St.ph()} only trusts the key built into the app by Xcode, so a hacked server still can't swap in its own key.`, children: [
        Row({ icon: "key", tone: "mac", title: "Update key", value: u.key_set ? "Kept by the server" : "Made with the first update" }),
        Row({ icon: "lock", tone: "mac", title: "Passphrase", value: "Generated by the server" }),
        Row({ icon: "phone", tone: u.key_in_xcode ? "ok" : "warn", title: "Key in the Xcode project", value: u.key_in_xcode ? "Yes" : "No",
          sub: sh.keyPinned ? `This ${St.ph()} has it pinned.` : "Build the app in Xcode once so phones pin it." }),
      ] }),
      u.devices?.length ? Group({ title: `${St.ph(true)}s`, footer: `What each ${St.ph()} reported since the server started.`, children: u.devices.map((d) => Row({ key: d.device_id, icon: "phone",
        tone: d.problem ? "brand" : "mac", title: d.device_name || d.device_id, value: d.version || (d.build ? `build ${d.build}` : ""),
        sub: [d.state, d.problem ? `last problem: ${d.problem.state} build ${d.problem.build} (${d.problem.why || "no reason"}) ${ago(d.problem.at)}` : null].filter(Boolean).join(" · ") })) }) : null,
      adminErr(),
    ],
  };
}

// ------------------------------------------------------------------ hardware status (host / OP mode)
const fmtUptime = (sec) => {
  if (!sec) return "–";
  const d = Math.floor(sec / 86400), hr = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d} d ${hr} h` : hr ? `${hr} h ${m} min` : `${m} min`;
};
const rate = (mb) => (mb == null ? "–" : mb >= 1 ? `${mb.toFixed(1)} MB/s` : `${Math.round(mb * 1000)} KB/s`);
const pctTone = (p) => (p >= 90 ? "brand" : p >= 75 ? "warn" : null);

export function hardwareScreen(_, st) {
  const hw = S.hardware;
  if (!hw) return { title: "Hardware", onEnter: St.loadHardware, body: [h("div", { class: "center pad" }, Spinner()), adminErr()] };
  // One tab per machine: the server (when PixelBro's brain runs on one), each Mac, each GPU helper, and this iPhone
  const devices = hw.devices?.length ? hw.devices : [{ id: "mac", kind: "mac", name: "Mac", online: true, hardware: hw, chip: hw.chip,
    resident_models: hw.resident_models, metal_wired_limit_gb: hw.metal_wired_limit_gb, bus_state: hw.bus_state }];
  const tabs = [...devices.map((d) => [d.id, tabName(d)]), ["iphone", `${St.ph(true)}`]];
  if (!tabs.some(([id]) => id === st.tab)) st.tab = devices.find((d) => d.kind === "mac")?.id || tabs[0][0];
  const d = devices.find((x) => x.id === st.tab);
  const hist = (d && S.hwHistory.dev[d.id]) || { cpu: [], mem: [], net: [], gpu: [], vram: [] };
  let body;
  if (st.tab === "iphone") body = iphoneHardware();
  else if (!d.online) body = [Card({ tint: "warn", children: [deviceHead(d), h("div", { class: "muted" }, d.error || "Not reachable right now: its jobs go to the other devices.")] })];
  else if (d.kind === "worker") body = workerHardware(d, hist);
  else body = machineHardware(d, hist);
  return {
    title: "Hardware", accent: "op",
    onEnter: St.loadHardware, refresh: St.loadHardware,
    body: [
      tabs.length > 2 || st.tab !== "iphone" ? Segmented({ options: tabs, value: st.tab, onChange: (v) => { st.tab = v; invalidate(); } }) : null,
      ...body,
      h("div", { class: "muted tiny center" }, `Updated ${new Date(hw.at * 1000).toLocaleTimeString()} · refreshes every 3 s`),
      adminErr(),
    ],
  };
}

function tabName(d) {
  if (d.kind === "server") return "Server";
  const n = String(d.name || (d.kind === "mac" ? "Mac" : "PC"));
  if (d.kind === "mac" && (d.id === "mac" || /mac|mbp|book/i.test(n))) return d.id === "mac" ? "Mac" : n.slice(0, 10);
  return n.length > 10 ? n.slice(0, 9) + "…" : n;
}

const hwKv = (k, v, tone) => h("div", { class: "kv" }, h("span", null, k), h("span", { class: cls("num", tone && `fg-${tone}`) }, v));

function deviceHead(d, sub) {
  const ic = d.kind === "server" ? "server" : d.kind === "worker" ? "bolt" : "cpu";
  const tone = d.kind === "server" ? "brand" : d.kind === "worker" ? "gpu" : "cpu";
  const state = !d.online ? ["OFFLINE", "muted"] : d.paused ? ["PAUSED", "muted"] : d.busy ? ["WORKING", "fg-warn"] : ["LIVE", "fg-ok"];
  return h("div", { class: "row-flat" }, h("span", { class: `big-ico bg-${tone} fg-${tone}` }, icon(ic, 24)),
    h("div", { class: "grow" }, h("div", { class: "hero-title" }, d.name || "Device"), sub ? h("div", { class: "muted small" }, sub) : null),
    h("span", { class: cls("live mono", state[1]) }, d.online && !d.paused ? Dot(d.busy ? "warn" : "ok", true) : null, state[0]));
}

/** The Mac or the server: both send the same detailed snapshot (backend/hardware.py). */
function machineHardware(d, hist) {
  const x = d.hardware || {};
  const cpu = x.cpu || {}, mem = x.memory || {}, th = x.thermal || {}, swap = x.swap || {}, net = x.network || {};
  const isMac = d.kind === "mac";
  const memParts = isMac ? [["Wired", mem.wired_gb, "brand"], ["Active", mem.active_gb, "mem"], ["Inactive", mem.inactive_gb, "violet"]]
    : [["Used", mem.used_gb, "mem"]];
  const what = isMac ? (d.busy || readableBus(d.bus_state)) : "Orchestration only: no models run here";
  return [
    h("div", { class: "hw-hero glass tint-op" },
      deviceHead(d, [isMac ? (d.chip || "Mac") : (d.os || "Server"), cpu.cores ? `${cpu.threads || cpu.cores} cores` : null, `up ${fmtUptime(x.uptime_sec)}`].filter(Boolean).join(" · ")),
      h("div", { class: "muted small" }, what),
      h("div", { class: "hw-chips" },
        isMac ? h("span", { class: cls("stat", th.state === "nominal" ? "bg-ok fg-ok" : "bg-brand fg-brand") }, icon("gauge", 11), th.state === "nominal" ? "Cool" : `Throttled ${th.cpu_speed_limit}%`) : null,
        x.battery ? h("span", { class: "stat bg-mac fg-mac" }, icon("bolt", 11), `${x.battery.percent}%${x.battery.plugged ? " · plugged in" : x.battery.minutes_left ? ` · ${x.battery.minutes_left} min` : ""}`) : null,
        h("span", { class: "stat bg-cpu fg-cpu" }, icon("globe", 11), `↓ ${rate(net.down_mb_s)}  ↑ ${rate(net.up_mb_s)}`))),

    Card({ children: [
      h("div", { class: "card-label" }, icon("cpu", 16), "Processor"),
      h("div", { class: "gauges" },
        Gauge({ title: "CPU", value: cpu.percent, tone: "cpu", detail: isMac && cpu.load?.length ? `load ${cpu.load[0].toFixed(1)}` : cpu.cores ? `${cpu.threads || cpu.cores} cores` : null }),
        isMac ? Gauge({ title: "Speed limit", value: th.cpu_speed_limit ?? 100, tone: (th.cpu_speed_limit ?? 100) < 100 ? "warn" : "ok", detail: th.state === "nominal" ? "no throttling" : th.state })
          : Gauge({ title: "Load (1 min)", value: cpu.load?.length && cpu.cores ? Math.min(100, (cpu.load[0] / (cpu.threads || cpu.cores)) * 100) : null, tone: "violet", detail: cpu.load?.length ? `${cpu.load[0]} on ${cpu.threads || cpu.cores} cores` : null })),
      hist.cpu.length > 1 ? Spark(hist.cpu, "cpu", { height: 46 }) : null,
      Mono("Cores"),
      h("div", { class: "cores" }, (cpu.per_core || []).map((v, i) => h("div", { key: i, class: "core" },
        h("div", { class: "core-track" }, h("i", { class: `bg-solid-${v > 85 ? "brand" : v > 60 ? "warn" : "ok"}`, style: { height: `${Math.max(3, v)}%` } })),
        h("span", { class: "tiny muted num" }, i + 1)))),
    ] }),

    Card({ children: [
      h("div", { class: "card-label" }, icon("gauge", 16), "Memory"),
      h("div", { class: "gauges" },
        Gauge({ title: isMac ? "Unified memory" : "Memory", value: mem.percent, tone: "mem", detail: mem.total_gb ? `${(mem.used_gb ?? 0).toFixed(1)} of ${Math.round(mem.total_gb)} GB` : null }),
        swap.total_gb ? Gauge({ title: "Swap", value: swap.percent, tone: swap.percent > 80 ? "warn" : "violet", detail: `${swap.used_gb.toFixed(1)} of ${swap.total_gb.toFixed(1)} GB` })
          : Gauge({ title: "Free", value: mem.total_gb ? (mem.available_gb / mem.total_gb) * 100 : null, tone: "ok", detail: mem.available_gb != null ? `${mem.available_gb.toFixed(1)} GB` : null })),
      hist.mem.length > 1 ? Spark(hist.mem, "mem", { height: 46 }) : null,
      mem.total_gb ? [
        h("div", { class: "stacked" }, memParts.map(([k, v, tone]) => h("i", { key: k, class: `bg-solid-${tone}`, style: { width: `${((v || 0) / mem.total_gb) * 100}%` } }))),
        h("div", { class: "legend" }, memParts.map(([k, v, tone]) => h("span", { key: k }, h("i", { class: `bg-solid-${tone}` }), `${k} ${(v || 0).toFixed(1)} GB`)),
          h("span", null, h("i", { class: "free" }), `Free ${(mem.available_gb ?? 0).toFixed(1)} GB`)),
      ] : null,
      isMac && d.metal_wired_limit_gb ? hwKv("GPU memory limit (Metal)", `${d.metal_wired_limit_gb} GB`) : null,
      isMac ? ((d.resident_models || []).length ? [Mono("Models in memory"), ...d.resident_models.map((m) => hwKv(m.name || "model", `${(m.memory_gb ?? 0).toFixed(1)} GB · ${m.runtime || ""}`))] : hwKv("Models in memory", "none")) : null,
    ] }),

    Card({ children: [
      h("div", { class: "card-label" }, icon("server", 16), "Storage and network"),
      ...(x.disks || []).map((dk) => Bar({ label: dk.name, value: dk.percent, tone: pctTone(dk.percent) || "cpu", detail: `${Math.round(dk.free_gb)} GB free of ${Math.round(dk.total_gb)}` })),
      x.disk_io ? hwKv("Disk", `read ${rate(x.disk_io.read_mb_s)} · write ${rate(x.disk_io.write_mb_s)}`) : null,
      hwKv("Network", `↓ ${rate(net.down_mb_s)} · ↑ ${rate(net.up_mb_s)}`),
      hist.net.length > 1 ? Spark(hist.net, "mac", { height: 34, max: Math.max(0.05, ...hist.net) }) : null,
    ] }),

    (x.processes || []).length ? Card({ children: [
      h("div", { class: "card-label" }, icon("sparkles", 16), "Processes"),
      ...x.processes.map((p) => hwKv(`${p.name}${p.count > 1 ? ` (${p.count})` : ""}`, `${p.rss_gb.toFixed(1)} GB · CPU ${Math.round(p.cpu_percent)}%`)),
    ] }) : null,
  ];
}

/** A GPU helper (the Legion or another PC running the worker). */
function workerHardware(d, hist) {
  const g = d.gpu || {}, sys = d.system || {};
  const vram = g.vram_total_gb ? ((g.vram_total_gb - g.vram_free_gb) / g.vram_total_gb) * 100 : null;
  return [
    h("div", { class: "hw-hero glass tint-op" },
      deviceHead(d, [g.name, sys.cpu].filter(Boolean).join(" · ")),
      h("div", { class: "muted small" }, d.busy?.label ? `${d.busy.label}${d.waiting ? ` · ${d.waiting} waiting` : ""}` : "Idle"),
      h("div", { class: "hw-chips" },
        g.temp_c != null ? h("span", { class: cls("stat", g.temp_c > 80 ? "bg-brand fg-brand" : "bg-ok fg-ok") }, icon("gauge", 11), `${Math.round(g.temp_c)}°C`) : null,
        g.power_w != null ? h("span", { class: "stat bg-gpu fg-gpu" }, icon("bolt", 11), `${g.power_w.toFixed(0)} W${g.power_limit_w ? ` of ${g.power_limit_w}` : ""}`) : null)),
    Card({ children: [
      h("div", { class: "card-label" }, icon("bolt", 16), "Graphics card"),
      h("div", { class: "gauges" },
        Gauge({ title: "GPU", value: g.util_percent, tone: "gpu", detail: g.temp_c != null ? `${Math.round(g.temp_c)}°C` : "load" }),
        Gauge({ title: "Video memory", tone: "gpu", value: vram, detail: g.vram_total_gb ? `${(g.vram_total_gb - g.vram_free_gb).toFixed(1)} of ${Math.round(g.vram_total_gb)} GB` : null })),
      hist.gpu.length > 1 ? h("div", { class: "sparks" },
        h("div", null, h("div", { class: "mono" }, "GPU"), Spark(hist.gpu, "gpu")),
        h("div", null, h("div", { class: "mono" }, "Video memory"), Spark(hist.vram, "gpu"))) : null,
      g.driver ? hwKv("Driver", g.driver) : null,
    ] }),
    Card({ children: [
      h("div", { class: "card-label" }, icon("cpu", 16), "Processor and memory"),
      sys.cpu_percent != null ? Bar({ label: "CPU", value: sys.cpu_percent, tone: "cpu", detail: `${Math.round(sys.cpu_percent)}% of ${sys.threads || sys.cores || "?"} threads` }) : null,
      sys.ram_total_gb ? Bar({ label: "RAM", value: (sys.ram_used_gb / sys.ram_total_gb) * 100, tone: "mem", detail: `${sys.ram_used_gb.toFixed(1)} of ${Math.round(sys.ram_total_gb)} GB` }) : null,
      sys.os ? hwKv("System", sys.os) : null,
    ] }),
    Card({ children: [
      h("div", { class: "card-label" }, icon("sparkles", 16), "Loaded"),
      hwKv("Pictures", d.loaded?.image ? String(d.loaded.image).split("/").pop() : "–"),
      hwKv("Songs", d.loaded?.music ? "ACE-Step" : "–"),
      hwKv("Chat models", (d.loaded?.ollama || []).join(", ") || "–"),
    ] }),
  ];
}

function iphoneHardware() {
  return [Card({ children: [
    h("div", { class: "card-label" }, icon("phone", 16), S.shell.model || `This ${St.ph()}`),
    hwKv("Temperature", S.shell.thermal || "–", S.shell.thermal && S.shell.thermal !== "Normal" ? "warn" : null),
    hwKv("On-device AI", S.ai.status || "–"),
    hwKv("Helping PixelBro", !S.worker.enabled ? "Off" : S.worker.current || (S.worker.accepted ? "Ready" : "Waiting"), S.worker.accepted ? "ok" : null),
    hwKv("Jobs done this session", String(S.worker.jobsDone || 0)),
    hwKv("Connection", S.connected ? (S.local ? "Home network" : "Internet") : "Offline", S.connected ? "ok" : "warn"),
    hwKv("App", `${S.shell.version || "?"} · build ${S.shell.build || "?"}`),
  ] })];
}

// ------------------------------------------------------------------ Security sentinel (host)
const sAgo = (ts) => (ts ? ago(ts) : "never");
const sLeft = (m) => (m < 90 ? `${m} min left` : m < 2880 ? `${Math.round(m / 60)} h left` : `${Math.round(m / 1440)} days left`);
const flagOf = (cc) => (/^[A-Z]{2}$/.test(String(cc || "").toUpperCase())
  ? String.fromCodePoint(...[...String(cc).toUpperCase()].map((ch) => 0x1f1e6 + ch.charCodeAt(0) - 65)) : "");
const intelLine = (i) => (i ? [i.category, (i.network || "").replace(/^[A-Z0-9-]+ - /, "").slice(0, 40),
  i.country ? `${flagOf(i.country)} ${i.country}` : "", i.times_blocked > 1 ? `blocked ${i.times_blocked}×` : ""].filter(Boolean).join(" · ") : "");
const intelFiles = {}; // ip -> what the sentinel gathered about it (null while loading)

async function loadIntel(ip, again = false) {
  intelFiles[ip] = intelFiles[ip] && again ? { ...intelFiles[ip], looking: true } : null;
  invalidate();
  try {
    intelFiles[ip] = again ? await api(`/api/v1/security/sentinel/intel/lookup`, { method: "POST", query: { ip } })
      : await api(`/api/v1/security/sentinel/intel`, { query: { ip } });
  } catch (e) { intelFiles[ip] = { error: e.message }; }
  invalidate();
}

function intelSheet(b) {
  loadIntel(b.ip);
  openSheet(() => {
    const f = intelFiles[b.ip];
    const kv = (k, v) => (v ? h("div", { class: "kv-row" }, h("span", { class: "muted" }, k), h("span", { class: "selectable" }, v)) : null);
    const reqs = (arr) => (arr || []).map((e, i) => h("div", { key: i, class: "mono-text small selectable" },
      `${e.method || ""} ${e.path || ""}${e.status ? ` → ${e.status}` : ""}${e.at ? `  · ${ago(e.at)}` : ""}`));
    let body;
    if (f === null || f === undefined) body = h("div", { class: "center pad" }, Spinner());
    else if (f.error) body = h("div", { class: "pad muted" }, f.error);
    else {
      const lk = f.lookup || {}, c = f.client || {}, seen = f.seen || {}, after = f.after || {}, g = f.group || {};
      body = h("div", { class: "pad stack" },
        Card({ children: [Mono("Who"),
          kv("Kind", f.category),
          kv("Reverse DNS", lk.ptr ? `${lk.ptr}${lk.ptr_confirmed ? " (confirmed)" : ""}` : lk.at ? "none" : ""),
          kv("Network", lk.asn ? `AS${lk.asn} ${lk.as_name || ""}` : ""),
          kv("Prefix", lk.prefix), kv("Country", lk.country || lk.net_country ? `${flagOf(lk.country || lk.net_country)} ${lk.country || lk.net_country}` : ""),
          kv("Registered to", [lk.owner, lk.net_name].filter(Boolean).join(" · ")),
          kv("Abuse contact", lk.abuse),
          kv("Same network", g.same_network ? `${g.same_network} other blocked` : ""),
          !lk.at ? h("div", { class: "muted small" }, "Not looked up yet.") : lk.error ? h("div", { class: "muted small" }, `Lookup failed: ${lk.error}`) : null] }),
        Card({ children: [Mono("How it connects"),
          kv("Client", (c.kinds || []).join(", ")), kv("System", c.os),
          c.fake_browser ? h("div", { class: "small fg-warn" }, "Claims to be a browser but sends too few headers") : null,
          c.asked_by_ip ? h("div", { class: "small muted" }, "Asked for the bare IP, not PixelBro's name (mass scanning)") : null,
          kv("Headers", seen.header_order), kv("Language", (seen.languages || []).join(", ")),
          ...(seen.user_agents || []).map((u, i) => h("div", { key: `ua${i}`, class: "mono-text small selectable" }, u)),
          !c.kinds?.length && !seen.header_order ? h("div", { class: "muted small" }, "Blocked before the sentinel kept these details.") : null] }),
        Card({ children: [Mono("What got it blocked"),
          seen.requests ? h("div", { class: "muted small" }, `${seen.requests} suspicious requests to ${seen.pages} pages, first ${ago(seen.first)}`) : null,
          ...(f.evidence?.length ? reqs(f.evidence) : [h("div", { class: "muted small" }, "Not recorded (blocked before evidence was kept).")])] }),
        after.count ? Card({ children: [Mono(`Tried ${after.count}× while blocked`), ...reqs((after.last || []).slice().reverse())] }) : null,
        Card({ children: [Mono("Block history"), ...(f.blocks || []).slice().reverse().map((x, i) =>
          h("div", { key: i, class: "small" }, `${ago(x.at)}: ${x.reason || ""} (${x.by === "model" ? "server model" : x.by || "rule"})`))] }),
        Button({ label: f.looking ? "Looking up…" : "Look up again", kind: "glass", icon: "refresh", onClick: f.looking ? null : () => loadIntel(b.ip, true) }));
    }
    return SheetFrame({ title: b.ip, cancel: "Done", children: body });
  }, { tall: true });
}
export function sentinelScreen(_, st) {
  const sn = A.sentinel;
  const load = () => St.loadSentinel();
  return {
    title: "Security sentinel", onEnter: load, refresh: load,
    body: !sn ? Empty("shield", "Loading…") : [
      Group({ footer: "The server's own model watches every refused or probing request and blocks attackers: exploit and scanner probes, floods, pairing-code guessing. Household addresses (any a paired device used in the last 3 days), private and Tailscale addresses are never blocked, and every block expires.",
        children: [
          Row({ icon: "shield", tone: sn.enabled ? "ok" : "muted", title: "Sentinel", sub: sn.enabled ? `Watching · protecting ${sn.household_addresses || 0} household addresses` : "Off: attackers aren't blocked automatically",
            right: Toggle({ on: !!sn.enabled, onChange: (v) => v ? St.sentinelPost({ enabled: true })
              : confirm({ title: "Turn the sentinel off?", message: "Attackers won't be blocked automatically until you turn it back on.",
                  actions: [{ label: "Turn off", tone: "danger", run: () => St.sentinelPost({ enabled: false }) }] }) }) }),
          Row({ icon: "sparkles", tone: "violet", title: st.checking ? "Checking…" : "Check now", sub: `Last model check ${sAgo(sn.last_check)}`,
            onClick: st.checking ? null : async () => { st.checking = true; invalidate(); await St.sentinelPost({ check_now: true }); st.checking = false; invalidate(); } }),
        ] }),
      sn.report?.text ? Card({ children: [h("div", { class: "card-label" }, icon("sparkles", 16), "The model's latest report"),
        h("div", { class: "selectable" }, sn.report.text), h("div", { class: "muted small" }, sAgo(sn.report.at))] }) : null,
      Group({ title: `Blocked now (${(sn.blocks || []).length})`, footer: "Tap an address for what the sentinel found out about it.", children: (sn.blocks || []).length ? sn.blocks.map((b) => Row({ key: b.ip,
        title: h("span", { class: "mono-ip" }, b.ip), onClick: () => { haptic("tap"); intelSheet(b); },
        sub: [intelLine(b.intel) ? h("div", { class: "intel-line" }, intelLine(b.intel)) : null,
          h("div", null, `${b.reason || ""} · ${b.by === "model" ? "the model's call" : b.by === "host" ? "by you" : "rule"} · ${sLeft(b.left_min || 0)}`)],
        right: h("button", { class: "link strong", onClick: (e) => e.stopPropagation() || confirm({ title: `Unblock ${b.ip}?`, message: "It can reach PixelBro again straight away.",
          actions: [{ label: "Unblock", run: () => St.sentinelPost({ unblock: b.ip }) }] }) }, "Unblock") }))
        : h("div", { class: "row" }, h("span", { class: "muted" }, "Nothing blocked right now.")) }),
      Group({ title: "Recent activity", children: (sn.recent || []).length ? sn.recent.slice(0, 20).map((r, i) => h("div", { key: i, class: "row" },
        h("div", { class: "sentinel-item grow" }, h("span", { class: cls("sentinel-dot", r.severity) }),
          h("div", { class: "grow" }, r.ip ? h("div", { class: "mono-ip" }, r.ip) : null, h("div", { class: "small" }, r.text), h("div", { class: "muted tiny" }, sAgo(r.at))))))
        : h("div", { class: "row" }, h("span", { class: "muted" }, "All quiet.")) }),
      adminErr(),
    ],
  };
}

