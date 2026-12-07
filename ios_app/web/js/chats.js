import { h, invalidate, cls, ago, haptic, call, inShell, pickFiles, api } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { push, pop, openSheet, closeSheet, confirm, promptText, SheetFrame, Card, Badge, Dot, Orb, Toggle, Button, Group,
  Row, Field, Empty, Rich, Img, Audio, Video, Spinner, copyText, accentTone, top } from "./ui.js";

export const ROUTES = [
  ["auto", "Auto", "sparkles"], ["diffusion", "Picture", "image"], ["music", "Song", "music"],
  ["video", "Video", "film"], ["coding", "Coding", "code"], ["reasoning", "Deep reasoning", "brain"],
];

const greeting = () => {
  const hr = new Date().getHours();
  return `${hr < 5 ? "Up late" : hr < 12 ? "Good morning" : hr < 18 ? "Good afternoon" : "Good evening"}, ${St.profileName()}`;
};

function Hero() {
  const busy = Object.keys(S.streaming).length || Object.keys(S.steps).length || S.jobs.some((j) => j.status === "working");
  const job = S.jobs.find((j) => j.status === "working");
  const line = job ? `Working on ${job.title || job.label || "a job"}` : Object.keys(S.streaming).length ? "Writing a reply…"
    : S.connected ? "Ready when you are" : "Reconnecting to PixelBro…";
  const t = S.telemetry;
  const chip = (ic, text, tone) => h("span", { class: `stat bg-${tone} fg-${tone}` }, icon(ic, 11, { weight: 2.6 }), text);
  return h("div", { class: "hero glass tint-brand" },
    h("div", { class: "hero-top" },
      Orb({ size: 52, active: !!busy, tone: accentTone() }),
      h("div", { class: "hero-text" },
        h("div", { class: "hero-kicker" }, new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })),
        h("div", { class: "hero-title" }, greeting()), h("div", { class: "muted small" }, line))),
    h("div", { class: "stats" },
      chip(S.connected ? (S.local ? "home" : "globe") : "offline", S.connected ? (S.local ? "Home" : "Remote") : "Offline", S.connected ? "ok" : "warn"),
      t?.cpu_percent != null ? chip("cpu", `${Math.round(t.cpu_percent)}%`, "cpu") : null,
      t?.unified_memory?.percent != null ? chip("gauge", `${Math.round(t.unified_memory.percent)}%`, "mem") : null,
      helpersOnline(t) ? chip("bolt", helpersOnline(t) === 1 ? (t.legion?.online ? (t.legion.name || "Legion") : "GPU") : `${helpersOnline(t)} GPUs`, "gpu") : null,
      St.opActive() ? chip("crown", "OP", "op") : null,
      S.worker.enabled && S.worker.accepted ? chip("phone", "Helping", "mac") : null),
    h("div", { class: "create-row" },
      h("button", { class: "create-btn glass", onClick: () => openCreate({ kind: "picture" }) }, h("span", { class: "create-ico" }, icon("image", 18)), "Make a picture"),
      h("button", { class: "create-btn glass", onClick: () => openCreate({ kind: "song" }) }, h("span", { class: "create-ico", style: { "--c": "var(--accent2)" } }, icon("music", 18)), "Make a song")),
    activeJobs().length ? h("div", { class: "stack-s" }, activeJobs().slice(0, 2).map(JobCard)) : null);
}

const activeJobs = () => S.jobs.filter((j) => (j.status === "working" || j.status === "queued") && j.kind !== "standby");

function ChatRow(c) {
  const busy = St.chatBusy(c.chat_id);
  const live = !!busy;
  const sub = live ? busy : [c.message_count != null ? `${c.message_count} messages` : null, ago(c.updated_at)].filter(Boolean).join(" · ");
  return h("div", { key: c.chat_id, class: "row tappable chat-row", onClick: () => push("chat", { id: c.chat_id }),
    onContextmenu: (e) => { e.preventDefault(); chatMenu(c); } },
  h("span", { class: "chat-ico" }, c.icon || "💬", live ? Dot("brand", true) : null),
  h("div", { class: "row-main" },
    h("div", { class: "row-title" }, c.title, c.is_locked ? icon("lock", 12, { class: "muted" }) : null, c.is_ephemeral ? icon("eyeOff", 13, { class: "fg-violet" }) : null),
    h("div", { class: cls("row-sub", live && "fg-brand") }, sub)),
  h("button", { class: "icon-btn", onClick: (e) => { e.stopPropagation(); chatMenu(c); } }, icon("more", 18)));
}

function chatMenu(c) {
  confirm({ title: `${c.icon || ""} ${c.title}`.trim(), actions: [
    St.canEditChat(c) ? { label: "Edit channel", run: () => editChat(c) } : null,
    St.canDeleteChat(c) ? { label: "Delete", tone: "danger", run: () => confirmDelete(c) } : null,
  ].filter(Boolean) });
}

const confirmDelete = (c, after) => confirm({ title: `Delete “${c.title}”?`, message: "Its messages are deleted from PixelBro too.",
  actions: [{ label: "Delete", tone: "danger", run: async () => { await St.deleteChat(c); after?.(); } }] });

const editChat = (c) => openSheet(EditChatSheet, { state: { c } });

/** Channel settings, as in the browser: name, icon, locked to me, private; clear its messages; delete it. */
function EditChatSheet(st) {
  const c = S.chats.find((x) => x.chat_id === st.c.chat_id) || st.c;
  const main = c.chat_id === "chat-main";
  const owns = St.ownsChat(c);  // lock / private / clear: the channel's owner or the host only
  st.title ??= c.title || ""; st.icon ??= c.icon || "💬"; st.locked ??= !!c.is_locked; st.priv ??= !!c.is_ephemeral;
  return SheetFrame({
    title: "Edit channel", done: "Save", busy: st.busy, doneDisabled: !st.title.trim(),
    onDone: async () => {
      st.busy = true; invalidate();
      const priv = !main && st.priv;
      const ok = await St.updateChat(c, { title: st.title.trim(), icon: [...(st.icon.trim() || "💬")].slice(0, 2).join(""),
        ...(owns ? { is_ephemeral: priv, is_locked: !main && (priv || st.locked) } : {}) });
      st.busy = false;
      if (ok) { haptic("success"); closeSheet(); } else invalidate();
    },
    children: h("div", { class: "pad stack" },
      Group({ children: [
        h("div", { class: "row" }, Field({ value: st.title, placeholder: "Channel name", onInput: (v) => { st.title = v; invalidate(); } })),
        h("div", { class: "row" }, h("span", { class: "row-title grow" }, "Icon"), Field({ value: st.icon, class: "emoji-field", onInput: (v) => { st.icon = v; invalidate(); } })),
      ] }),
      main ? Group({ footer: "The main channel is always shared with everyone.", children: [] }) : !owns ? Group({
        footer: "Only the person who made this channel (or the host) can lock it, make it private or clear it.", children: [] }) : Group({
        footer: st.priv ? "Private channels are locked to you and erased when the server restarts." : null, children: [
          Row({ title: "Locked to me", sub: "Only you and the host can read it", right: Toggle({ on: st.locked || st.priv, onChange: (v) => { st.locked = v; if (!v) st.priv = false; invalidate(); } }) }),
          Row({ title: "Private", sub: "Kept only in the server's memory", right: Toggle({ on: st.priv, tone: "violet", onChange: (v) => { st.priv = v; invalidate(); } }) }),
        ] }),
      main || !owns ? null : Group({ children: [
        h("div", { class: "row tappable", onClick: () => confirm({ title: `Clear all messages in “${c.title}”?`, message: "The channel stays; its messages are deleted.",
          actions: [{ label: "Clear messages", tone: "danger", run: async () => { await St.clearChat(c); haptic("success"); St.toast("Messages cleared"); closeSheet(); } }] }) },
          h("span", { class: "row-ico bg-brand fg-brand" }, icon("refresh", 17)), h("div", { class: "row-title" }, "Clear messages")),
        St.canDeleteChat(c) ? h("div", { class: "row tappable danger", onClick: () => confirmDelete(c, () => { closeSheet(); if (top().name === "chat" && top().params.id === c.chat_id) pop(); }) },
          h("span", { class: "row-ico", style: { "--c": "var(--bad)" } }, icon("trash", 17)), h("div", { class: "row-title" }, "Delete channel")) : null,
      ] }),
      S.error ? h("div", { class: "fg-brand small" }, S.error) : null),
  });
}

// GPU helpers online right now (the Legion and any other PC in the Pixel Network)
const helpersOnline = (t) => (t?.legion?.online ? 1 : 0) + (t?.devices || []).filter((d) => d.kind === "worker" && d.online).length;

export function chatsScreen() {
  return {
    title: "Chats", large: true,
    right: h("button", { class: "icon-btn glass", "aria-label": "New channel", onClick: () => { haptic("tap"); openSheet(NewChatSheet); } }, icon("plus", 20)),
    refresh: async () => { await St.loadChats(); await St.loadLocalChats(); },
    onEnter: () => St.loadLocalChats(),
    body: [
      activeJobs().length ? h("div", { class: "stack-s" }, activeJobs().slice(0, 2).map(JobCard)) : null,
      Group({ title: "Channels", children: [
        !S.chats.length ? h("div", { class: "row" }, !S.connected ? Spinner(true) : null, h("span", { class: "muted" }, S.connected ? "No channels yet" : "Connecting to PixelBro…")) : null,
        ...S.chats.map(ChatRow),
        h("div", { class: "row tappable new-row fg-brand", onClick: () => { haptic("tap"); openSheet(NewChatSheet); } },
          h("span", { class: "row-ico bg-brand fg-brand" }, icon("plus", 17)), h("div", { class: "row-title" }, "New channel")),
      ] }),
      // Chats kept on the phone need its own on-device model (Apple's on iPhone, Gemini Nano on Android phones
      // that have it): hidden on an Android phone without one
      St.isAndroid() && !S.ai.available ? null : Group({ title: h("span", { class: "fg-mac" }, `On this ${St.ph()}`),
        footer: S.ai.available ? `Answered by ${St.aiName()}. These chats never leave the phone.` : (S.ai.status || `${St.aiName()} isn't available.`),
        children: [
          ...S.localChats.map((c) => h("div", { key: c.id, class: "row tappable", onClick: () => push("local", { id: c.id }) },
            h("span", { class: "row-ico bg-mac fg-mac" }, icon("phoneLock", 17)),
            h("div", { class: "row-main" }, h("div", { class: "row-title" }, c.title), h("div", { class: "row-sub" }, `${c.messages.length} messages · ${ago(c.updated)}`)),
            h("button", { class: "icon-btn", onClick: (e) => { e.stopPropagation(); confirm({ title: "Delete this chat?", message: `It's only on this ${St.ph()}, so it's gone for good.`,
              actions: [{ label: "Delete", tone: "danger", run: async () => { await call("local.delete", { id: c.id }); St.loadLocalChats(); } }] }); } }, icon("trash", 17)))),
          h("div", { class: cls("row tappable fg-mac", !S.ai.available && "disabled"), onClick: async () => {
            if (!S.ai.available) return;
            const c = await call("local.create");
            await St.loadLocalChats();
            push("local", { id: c.id });
          } }, h("span", { class: "row-ico bg-mac fg-mac" }, icon("plus", 17)), h("div", { class: "row-title" }, `New chat on this ${St.ph()}`)),
        ] }),
    ],
  };
}

export function NewChatSheet(st) {
  st.icon ??= "💬"; st.title ??= ""; st.locked ??= false; st.priv ??= false;
  return SheetFrame({
    title: "New channel", done: "Create", busy: st.busy,
    onDone: async () => {
      st.busy = true; invalidate();
      const chat = await St.createChat({ title: st.title.trim() || "New Chat", icon: [...st.icon].slice(0, 2).join(""), locked: st.locked, privateChat: st.priv });
      closeSheet();
      if (chat?.chat_id) push("chat", { id: chat.chat_id });
    },
    children: h("div", { class: "pad stack" },
      Group({ children: [
        h("div", { class: "row" }, Field({ value: st.title, placeholder: "Channel name", autofocus: true, onInput: (v) => { st.title = v; invalidate(); } })),
        h("div", { class: "row" }, h("span", { class: "row-title grow" }, "Icon"), Field({ value: st.icon, class: "emoji-field", onInput: (v) => { st.icon = v; invalidate(); } })),
      ] }),
      Group({ children: [
        Row({ title: "Locked to me", right: Toggle({ on: st.locked, onChange: (v) => { st.locked = v; invalidate(); } }) }),
        Row({ title: "Private", sub: "Kept only in the server's memory, and erased when it restarts", right: Toggle({ on: st.priv, tone: "violet", onChange: (v) => { st.priv = v; invalidate(); } }) }),
      ] })),
  });
}

// ------------------------------------------------------------------ one channel
function speaker(m) {
  if (m.role === "user") return m.metadata?.profile_name || "You";
  if (m.onDevice) return `PixelBro · on this ${St.ph()}`;
  if (m.metadata?.handled_by === "phone") return `PixelBro · answered on your ${St.ph()}`;
  return `PixelBro · ${m.metadata?.target_slot || m.metadata?.handled_by || "main"}`;
}

/** Touch handlers that call `fn` when the element is held for half a second (not on a scroll or a tap). Spread into
 *  the element's props, so they always see the current message. */
function holdProps(fn) {
  const stop = (e) => { clearTimeout(e.currentTarget.__lpTimer); e.currentTarget.__lpTimer = null; };
  return {
    onTouchstart: (e) => {
      const el = e.currentTarget, t = e.touches[0];
      el.__lpX = t.clientX; el.__lpY = t.clientY;
      clearTimeout(el.__lpTimer);
      el.__lpTimer = setTimeout(() => { el.__lpTimer = null; haptic("soft"); fn(); }, 480);
    },
    onTouchmove: (e) => { const el = e.currentTarget, t = e.touches[0]; if (Math.hypot(t.clientX - el.__lpX, t.clientY - el.__lpY) > 10) stop(e); },
    onTouchend: stop, onTouchcancel: stop,
  };
}

/** Long-press menu on a message: copy it, or edit your most recent message (it's sent again). */
function messageMenu(m) {
  const chatId = m.chat_id || top().params.id;
  const list = S.messages[chatId] || [];
  const lastMine = [...list].reverse().find((x) => x.role === "user");
  const canEdit = m.role === "user" && m.id != null && lastMine === m && !S.sending[chatId]
    && (!m.metadata?.profile_id || m.metadata.profile_id === S.session?.profile_id);
  confirm({ actions: [
    { label: "Copy message", run: () => copyText(m.content) },
    canEdit ? { label: "Edit message", run: () => openSheet(EditSheet, { state: { m, chatId, text: m.content } }) } : null,
  ].filter(Boolean) });
}

function EditSheet(st) {
  const changed = st.text.trim() && st.text.trim() !== (st.m.content || "").trim();
  return SheetFrame({ title: "Edit message", done: "Send", doneDisabled: !changed,
    onDone: () => { closeSheet(); St.editMessage(st.m, st.text.trim(), st.chatId); },
    children: h("div", { class: "pad stack" },
      Field({ value: st.text, multiline: true, rows: 5, autofocus: true, onInput: (v) => { st.text = v; invalidate(); } }),
      h("div", { class: "muted small" }, "Sending replaces this message and PixelBro's reply after it.")) });
}

function Bubble(m) {
  const mine = m.role === "user";
  const md = m.metadata || {};
  const rating = Number(m.my_feedback?.rating ?? (typeof m.my_feedback === "number" ? m.my_feedback : 0)) || 0;
  const atts = Array.isArray(md.attachments) ? md.attachments : [];
  return h("div", { key: `${m.id ?? ""}-${m.created_at ?? ""}-${m.role}`, "data-mid": m.id ?? "", class: cls("msg", mine ? "mine" : "theirs", m.onDevice && "device") },
    !mine ? Orb({ size: 26, tone: m.onDevice ? "mac" : "brand" }) : null,
    h("div", { class: "msg-col" },
      h("div", { class: "msg-who" }, speaker(m)),
      atts.length ? h("div", { class: "msg-atts" }, atts.map((a, i) => a.media === "image" && a.url
        ? Img({ src: a.url, class: "att-thumb", onClick: () => viewImage(a.url) })
        : h("span", { key: i, class: "att-file glass" }, icon(a.media === "video" ? "film" : "file", 14), a.filename || "file"))) : null,
      m.content ? h("div", { class: "bubble", ...holdProps(() => messageMenu(m)),
        onContextmenu: (e) => e.preventDefault() }, Rich(m.content)) : null,
      md.image_url ? Img({ src: md.image_url, class: "msg-img", onClick: () => viewImage(md.image_url) }) : null,
      md.audio_url ? Audio({ src: md.audio_url, title: md.song_title }) : null,
      md.video_url ? Video({ src: md.video_url }) : null,
      !mine && Array.isArray(md.files) && md.files.length ? h("div", { class: "msg-atts" }, md.files.map((f, i) =>
        h("button", { key: f.file_id || i, class: "att-file glass", onClick: () => viewFile(f) },
          icon(f.media === "video" ? "film" : f.media === "image" ? "image" : "file", 14), f.filename || "file"))) : null,
      !mine && m.id != null ? h("div", { class: "msg-actions" },
        h("button", { class: cls("icon-btn", rating === 1 && "fg-ok"), onClick: () => { haptic("tap"); St.feedback(m, rating === 1 ? 0 : 1); } }, icon("thumbUp", 15)),
        h("button", { class: cls("icon-btn flip", rating === -1 && "fg-brand"), onClick: () => { haptic("tap"); St.feedback(m, rating === -1 ? 0 : -1); } }, icon("thumbUp", 15)),
        h("button", { class: "icon-btn", onClick: () => copyText(m.content) }, icon("copy", 15))) : null));
}

const fmtLeft = (sec) => (sec == null ? "" : sec < 60 ? `${Math.max(1, Math.round(sec))} s left` : `${Math.round(sec / 60)} min left`);

export function JobCard(j) {
  const ic = { image: "image", diffusion: "image", picture: "image", music: "music", song: "music", video: "film", movie: "film", coding: "code" }[j.kind] || "sparkles";
  const legion = /legion/i.test(j.device || "");
  // The server sends progress when a stage changes; in between it moves on with the clock
  const since = j._got ? (Date.now() - j._got) / 1000 : 0;
  const prog = j.status === "working" && j.estimate_sec ? Math.min(0.97, ((j.elapsed_sec || 0) + since) / j.estimate_sec) : j.progress;
  const left = j.status === "working" && j.remaining_sec != null ? Math.max(0, j.remaining_sec - since) : null;
  const sub = j.status === "queued"
    ? `Waiting${j.queue_position ? ` · #${j.queue_position} in line` : ""}${j.starts_in_sec ? ` · starts in about ${fmtLeft(j.starts_in_sec).replace(" left", "")}` : ""}`
    : [j.stage, j.device ? `on the ${j.device}` : null, fmtLeft(left)].filter(Boolean).join(" · ");
  // A live draft (pictures, video) gets its own full-width row, so the title and Stop always fit below it
  return h("div", { key: j.id, class: "job glass tint-brand" },
    j.preview_url ? Img({ src: `${j.preview_url}${j.preview_url.includes("?") ? "&" : "?"}rev=${j.preview_rev || 0}`, class: "job-draft", onClick: () => viewImage(j.preview_url) }) : null,
    h("div", { class: "job-top" },
      j.preview_url ? null
        : h("div", { class: "job-orb" }, Orb({ size: 34, active: j.status === "working", tone: legion ? "gpu" : "brand" }), icon(ic, 13, { weight: 2.6 })),
      h("div", { class: "row-main" }, h("div", { class: "row-title" }, j.title || j.label || "Working"), h("div", { class: "row-sub" }, sub)),
      j.cancellable !== false ? Button({ label: "Stop", kind: "glass", tone: "brand", small: true, onClick: () => St.stopJob(j) }) : null),
    prog != null ? h("div", { class: "job-bar" }, h("i", { style: { width: `${Math.round(prog * 100)}%` } })) : null);
}

const TEXT_EXT = /\.(txt|md|markdown|csv|json|ya?ml|py|js|ts|sh|html|css|swift|sql|rb|go|rs|java|c|cpp|php|log)$/i;

// A document PixelBro saved: text files open here; anything else goes to the phone's share sheet
export function viewFile(f) {
  if (f.media === "image" && f.url) return viewImage(f.url);
  if (!TEXT_EXT.test(f.filename || "")) return St.toast("This file opens in Documents on the web page.", { icon: "file" });
  const st = { text: null, err: null };
  api(f.url, { raw: true }).then(async (r) => { if (!r.ok) throw new Error(`Error ${r.status}`); st.text = await r.text(); })
    .catch((e) => { st.err = e.message || "Couldn't open it."; }).finally(invalidate);
  openSheet(() => SheetFrame({ title: f.filename || "Document", cancel: "Done", done: st.text != null ? "Copy" : null,
    onDone: () => copyText(st.text),
    children: h("div", { class: "pad stack" },
      st.err ? h("div", { class: "muted" }, st.err)
        : st.text == null ? Spinner()
        : h("pre", { class: "file-view" }, st.text),
      inShell && st.text != null ? Button({ label: "Share", kind: "glass", icon: "share", onClick: () => call("shell.share", { text: st.text }).catch((e) => St.toast(e.message, { tone: "bad", icon: "warn" })) }) : null) }), { tall: true });
}

export function viewImage(src, extra) {
  openSheet(() => h("div", { class: "viewer" },
    h("div", { class: "viewer-bar" },
      h("button", { class: "link", onClick: closeSheet }, "Done"),
      h("div", { class: "grow" }),
      inShell ? h("button", { class: "icon-btn", onClick: () => call("shell.share", { path: src }).catch((e) => St.toast(e.message, { tone: "bad", icon: "warn" })) }, icon("share", 20)) : null,
      extra || null),
    h("div", { class: "viewer-img" }, Img({ src, fit: "contain" }))), { tall: true });
}

const draftKey = (id) => `draft:${id}`;
function saveDraft(id, v) { try { v ? localStorage.setItem(draftKey(id), v) : localStorage.removeItem(draftKey(id)); } catch {} }
function loadDraft(id) { try { return localStorage.getItem(draftKey(id)) || ""; } catch { return ""; } }

function grow(el) { el.style.height = "auto"; el.style.height = `${Math.min(el.scrollHeight, 150)}px`; }

export function chatScreen({ id, find }, st) {
  st.draft ??= loadDraft(id); st.route ??= "auto"; st.atts ??= []; st.uploading ??= 0; st.stick ??= !find;
  const chat = S.chats.find((c) => c.chat_id === id);
  const list = S.messages[id] || [];
  const stream = S.streaming[id];
  // Also after reopening the app mid-reply: the server says the reply is still being written
  const working = (S.sending[id] || S.steps[id] != null || (S.replying || []).includes(id)) && !stream;
  const jobs = S.jobs.filter((j) => j.chat_id === id && (j.status === "working" || j.status === "queued"));
  const route = ROUTES.find((r) => r[0] === st.route);
  const canSend = !st.uploading && !S.sending[id] && (st.draft.trim() || st.atts.length);
  const replying = !!(stream != null || working);
  if (!replying) st.stopAsked = false;
  const stopping = replying && !st.stopAsked && !st.draft.trim() && !st.atts.length;

  const doSend = async () => {
    if (!canSend) return;
    haptic("tap");
    const text = st.draft.trim(), files = st.atts, r = st.route;
    st.draft = ""; st.atts = []; st.route = "auto"; st.stick = true;
    saveDraft(id, "");
    const ta = document.querySelector(".composer textarea");
    if (ta) { ta.value = ""; grow(ta); }
    await St.send(text, id, files, r);
  };
  const pick = (accept) => {
    pickFiles({ accept, multiple: true }, async (files) => {
      st.uploadError = "";
      for (const f of files) {
        st.uploading++; invalidate();
        try { st.atts.push(await St.upload(f, id)); } catch (e) { st.uploadError = e.message; }
        st.uploading--; invalidate();
      }
    });
  };
  const plusMenu = () => confirm({ title: "Add to your message", actions: [
    { label: "Photos and videos", run: () => pick("image/*,video/*") },
    { label: "Files", run: () => pick("") },
    { label: "Create a picture or song…", tone: "accent", run: () => openCreate({ idea: st.draft.trim(), chatId: id }) },
    ...ROUTES.map(([v, label]) => ({ label: `${v === st.route ? "✓ " : ""}${v === "auto" ? "Answer: automatic" : `Make: ${label}`}`, tone: v === st.route ? "accent" : "", run: () => { st.route = v; invalidate(); } })),
  ] });

  return {
    title: chat ? `${chat.icon || ""} ${chat.title}`.trim() : "Chat",
    right: chat && St.canEditChat(chat) ? h("button", { class: "icon-btn", "aria-label": "Edit channel", onClick: () => { haptic("tap"); editChat(chat); } }, icon("pencil", 18)) : null,
    hideTabs: true, chat: true,
    onEnter: () => St.loadMessages(id, find || 0),
    refresh: () => St.loadMessages(id),
    scroll: (el) => {
      // Opened from the gallery's "Find in chat": centre the message that asked for it and flash it, again while
      // pictures above it finish loading and push it down (until the reader scrolls)
      const reveal = () => {
        const m = el.querySelector(`[data-mid="${find}"]`);
        if (!m) return false;
        el.scrollTop += m.getBoundingClientRect().top - el.getBoundingClientRect().top - (el.clientHeight - m.offsetHeight) / 2;
        return true;
      };
      if (find && !st.found && reveal()) {
        st.found = true; st.pinFind = true;
        const m = el.querySelector(`[data-mid="${find}"]`);
        m.classList.add("find-flash"); setTimeout(() => m.classList.remove("find-flash"), 3200);
        setTimeout(() => { st.pinFind = false; }, 2500);
      }
      // Pictures finish loading after the first layout: stay at the bottom while they do
      if (!el.__stickOnLoad) {
        el.__stickOnLoad = true;
        el.addEventListener("load", () => { if (st.pinFind) reveal(); else if (st.stick) el.scrollTop = el.scrollHeight; }, true);
      }
      if (st.stick && !st.pinFind) el.scrollTop = el.scrollHeight;
    },
    onScroll: (el) => { st.stick = el.scrollHeight - el.scrollTop - el.clientHeight < 80; },
    body: h("div", { class: "msgs" },
      !list.length && !stream ? Empty("chat", "Say hello. Ask PixelBro anything, or attach a photo to change it.") : null,
      list.map(Bubble),
      stream ? h("div", { key: "stream", class: "msg theirs" }, Orb({ size: 26, active: true }),
        h("div", { class: "msg-col" }, h("div", { class: "msg-who" }, "PixelBro · writing"), h("div", { class: "bubble" }, Rich(stream + " ▍")))) : null,
      working ? h("div", { key: "typing", class: "msg theirs" }, Orb({ size: 28, active: true }),
        h("div", { class: "bubble typing" }, h("div", { class: "dots" }, h("i"), h("i"), h("i")),
          S.steps[id] ? h("div", { class: "muted small step" }, String(S.steps[id]).slice(0, 140)) : null)) : null,
      jobs.map(JobCard)),
    footer: h("div", { class: "composer" },
      st.atts.length || st.uploading ? h("div", { key: "atts", class: "att-strip" },
        st.atts.map((f) => h("span", { key: f.file_id, class: "att-chip glass" },
          f.media === "image" && f.url ? Img({ src: f.url, class: "att-chip-img" }) : icon(f.media === "video" ? "film" : "file", 18),
          h("span", { class: "att-name" }, f.filename || "file"),
          h("button", { class: "icon-btn", onClick: () => { st.atts = st.atts.filter((x) => x !== f); invalidate(); } }, icon("x", 13)))),
        st.uploading ? h("span", { class: "att-chip glass" }, Spinner(true), h("span", { class: "small" }, S.prefs.processPhotos ? "Reading and sending…" : "Sending…")) : null) : null,
      st.uploadError || S.error ? h("div", { key: "err", class: "composer-err", onClick: () => { st.uploadError = ""; S.error = ""; invalidate(); } }, icon("warn", 14), st.uploadError || S.error) : null,
      // Every child keeps its place (and a key): if the text box were swapped for a new element while you type, the
      // keyboard would close. The wand collapses instead of leaving the row once there's text.
      h("div", { key: "row", class: "composer-row" },
        h("button", { key: "plus", class: cls("round-btn glass", st.route !== "auto" && "fg-brand"), onClick: plusMenu }, icon(st.route === "auto" ? "plus" : route[2], 20)),
        h("button", { key: "wand", class: cls("round-btn glass fg-brandHot wand-btn", (st.draft.trim() || st.atts.length) && "collapsed"),
          tabindex: st.draft.trim() || st.atts.length ? "-1" : "0", "aria-hidden": st.draft.trim() || st.atts.length ? "true" : "false",
          onClick: () => openCreate({ chatId: id }) }, icon("wand", 19)),
        h("textarea", { key: "input", class: "composer-input glass", rows: 1, value: st.draft,
          placeholder: st.route === "auto" ? "Message PixelBro" : `Ask for a ${route[1].toLowerCase()}`,
          ref: (el) => grow(el),
          onInput: (e) => { st.draft = e.target.value; grow(e.target); saveDraft(id, st.draft); invalidate(); } }),
        // While PixelBro is replying (and nothing new is typed) the send button becomes Stop
        stopping
          ? h("button", { key: "send", class: "send-btn stop-btn", "aria-label": "Stop the reply",
              onClick: () => { haptic("tap"); st.stopAsked = true; invalidate(); St.stopReply(id); } }, icon("stop", 17))
          : h("button", { key: "send", class: cls("send-btn", canSend && "ready"), disabled: !canSend, onClick: doSend }, icon("up", 19, { weight: 2.8 })))),
  };
}

// ------------------------------------------------------------------ on-iPhone chat
export function localScreen({ id }, st) {
  st.draft ??= ""; st.stick ??= true;
  if (!st.loaded) { st.loaded = true; call("local.list").then((l) => { S.localChats = l; invalidate(); }).catch(() => {}); }
  const chat = S.localChats.find((c) => c.id === id);
  const lines = chat?.messages || [];
  const canSend = !st.thinking && S.ai.available && st.draft.trim();
  const doSend = async () => {
    if (!canSend) return;
    const text = st.draft.trim();
    st.draft = ""; st.error = ""; st.thinking = true; st.reply = ""; st.stick = true;
    const history = lines.map((l) => ({ role: l.role, content: l.content }));
    await call("local.append", { id, role: "user", content: text });
    await St.loadLocalChats();
    try {
      const reply = await St.aiStream({ history, latest: text }, (t) => { st.reply = t; invalidate(); });
      await call("local.append", { id, role: "assistant", content: reply });
    } catch (e) { st.error = `The on-device model couldn't answer: ${e.message}`; }
    st.thinking = false; st.reply = "";
    await St.loadLocalChats();
  };
  return {
    title: chat?.title || `On this ${St.ph()}`, hideTabs: true, chat: true, accent: "mac",
    scroll: (el) => { if (st.stick) el.scrollTop = el.scrollHeight; },
    onScroll: (el) => { st.stick = el.scrollHeight - el.scrollTop - el.clientHeight < 80; },
    body: h("div", { class: "msgs" },
      h("div", { class: "local-note fg-mac" }, icon("phoneLock", 14), `Private: answered on this ${St.ph()}, never sent to PixelBro's server`),
      lines.map((l, i) => h("div", { key: i, class: cls("msg", l.role === "user" ? "mine local" : "theirs device") },
        l.role !== "user" ? Orb({ size: 26, tone: "mac" }) : null,
        h("div", { class: "msg-col" }, h("div", { class: "bubble" }, Rich(l.content))))),
      st.thinking ? h("div", { class: "msg theirs device" }, Orb({ size: 26, tone: "mac", active: true }),
        h("div", { class: "msg-col" }, h("div", { class: "bubble" }, st.reply ? Rich(st.reply + " ▍") : h("div", { class: "dots" }, h("i"), h("i"), h("i"))))) : null,
      st.error ? h("div", { class: "fg-brand small pad" }, st.error) : null),
    footer: h("div", { class: "composer" }, h("div", { key: "row", class: "composer-row" },
      h("textarea", { key: "input", class: "composer-input glass", rows: 1, value: st.draft, placeholder: `Message (stays on this ${St.ph()})`,
        onInput: (e) => { st.draft = e.target.value; grow(e.target); invalidate(); } }),
      h("button", { class: cls("send-btn mac", canSend && "ready"), disabled: !canSend, onClick: doSend }, icon("up", 19, { weight: 2.8 })))),
  };
}

// ------------------------------------------------------------------ Create: pictures and songs
const STYLES = [["", "Any style"], ["a realistic photo", "Photo"], ["cinematic film still, dramatic lighting", "Cinematic"], ["anime illustration", "Anime"],
  ["pixel art", "Pixel art"], ["watercolor painting", "Watercolor"], ["oil painting", "Oil painting"], ["3D render", "3D"], ["comic book art", "Comic"]];
const GENRES = ["", "pop", "rock", "hip-hop", "lo-fi", "EDM", "jazz", "orchestral", "country", "R&B", "metal", "acoustic"];
const LENGTHS = [[30, "30 s"], [60, "1 min"], [120, "2 min"], [180, "3 min"]];

/** Builds the request PixelBro's planner understands: it reads style, length, "instrumental" and quoted lyrics from it. */
function buildPrompt(st) {
  const idea = st.idea.trim();
  if (st.kind === "picture") {
    if (st.photo) return `Edit this picture: ${idea}${st.style ? `, as ${st.style}` : ""}`;
    return `Create an image of ${idea}${st.style ? `, ${st.style}` : ""}`;
  }
  const parts = [`Make a ${st.length} second${st.genre ? ` ${st.genre}` : ""} ${st.instrumental ? "instrumental track" : "song"}${idea ? ` about ${idea}` : ""}`];
  if (!st.instrumental && st.lyrics.trim()) parts.push(`Use these lyrics word for word:\n${st.lyrics.trim()}`);
  return parts.join(". ");
}

export function openCreate({ kind = "picture", idea = "", chatId } = {}) {
  openSheet(CreateSheet, { tall: true, state: { kind, idea, chatId: chatId || (S.chats.find((c) => c.chat_id === "chat-main") || S.chats[0])?.chat_id || "chat-main",
    style: "", genre: "", length: 60, instrumental: false, lyrics: "", photo: null } });
}

function CreateSheet(st) {
  const chat = S.chats.find((c) => c.chat_id === st.chatId);
  const ready = (st.idea.trim() || (st.kind === "song" && st.genre)) && !st.uploading && !st.busy;
  const chip = (on, label, run, tone = "brand") => h("button", { class: cls("kind", on && "on", tone === "mac" && "mac"), onClick: () => { haptic("tap"); run(); invalidate(); } }, label);
  const go = async () => {
    st.busy = true; invalidate();
    const prompt = buildPrompt(st);
    const route = st.kind === "picture" ? "diffusion" : "music";
    closeSheet();
    push("chat", { id: st.chatId });
    haptic("success");
    St.toast(st.kind === "picture" ? "Making your picture…" : "Writing your song…", { icon: st.kind === "picture" ? "image" : "music" });
    await St.send(prompt, st.chatId, st.photo ? [st.photo] : [], route);
  };
  const pickPhoto = () => {
    pickFiles({ accept: "image/*" }, async ([f]) => {
      st.uploading = true; st.err = ""; invalidate();
      try { st.photo = await St.upload(f, st.chatId); } catch (e) { st.err = e.message; }
      st.uploading = false; invalidate();
    });
  };
  return SheetFrame({ title: "Create", done: st.kind === "picture" ? "Make it" : "Compose", doneDisabled: !ready, busy: st.busy, onDone: go,
    children: h("div", { class: "pad stack" },
      h("div", { class: "create-kinds" },
        h("button", { class: cls("create-kind glass", st.kind === "picture" && "on"), onClick: () => { haptic("tap"); st.kind = "picture"; invalidate(); } },
          icon("image", 26), h("span", null, "Picture")),
        h("button", { class: cls("create-kind glass", st.kind === "song" && "on song"), onClick: () => { haptic("tap"); st.kind = "song"; invalidate(); } },
          icon("music", 26), h("span", null, "Song"))),
      Group({ title: st.kind === "picture" ? (st.photo ? "What to change" : "Describe the picture") : "What's it about?", children: h("div", { class: "row" },
        Field({ value: st.idea, multiline: true, rows: 3, autofocus: !st.idea,
          placeholder: st.kind === "picture" ? (st.photo ? "Make the sky stormy, add a dragon…" : "A neon fox in a rainy city at night…") : "Late-night drives, missing someone, summer…",
          onInput: (v) => { st.idea = v; invalidate(); } })) }),
      st.kind === "picture" ? [
        Group({ title: "Style", children: h("div", { class: "pad-s kind-grid" }, STYLES.map(([v, l]) => chip(st.style === v, l, () => (st.style = v)))) }),
        Group({ title: "Start from a photo", footer: "PixelBro changes your photo instead of starting from scratch.", children:
          st.photo ? h("div", { class: "row" }, st.photo.url ? Img({ src: st.photo.url, class: "att-chip-img" }) : icon("image", 20),
            h("div", { class: "row-main" }, h("div", { class: "row-title" }, st.photo.filename || "Photo")),
            h("button", { class: "icon-btn", onClick: () => { st.photo = null; invalidate(); } }, icon("x", 16)))
            : Row({ icon: "image", tone: "violet", title: st.uploading ? "Sending…" : "Choose a photo", right: st.uploading ? Spinner(true) : null, onClick: st.uploading ? null : pickPhoto }) }),
      ] : [
        Group({ title: "Genre", children: h("div", { class: "pad-s kind-grid" }, GENRES.map((g) => chip(st.genre === g, g ? g[0].toUpperCase() + g.slice(1) : "Any", () => (st.genre = g)))) }),
        Group({ title: "Length", children: h("div", { class: "pad-s kind-grid four" }, LENGTHS.map(([v, l]) => chip(st.length === v, l, () => (st.length = v)))) }),
        Group({ children: [
          Row({ icon: "music", tone: "violet", title: "Instrumental", sub: "No vocals", right: Toggle({ on: st.instrumental, tone: "violet", onChange: (v) => { st.instrumental = v; invalidate(); } }) }),
        ] }),
        !st.instrumental ? Group({ title: "Your own lyrics (optional)", footer: "Leave empty and PixelBro writes them. Yours are sung word for word.",
          children: h("div", { class: "row" }, Field({ value: st.lyrics, multiline: true, rows: 5, placeholder: "[Verse 1]\n…", onInput: (v) => { st.lyrics = v; invalidate(); } })) }) : null,
      ],
      Group({ title: "Send to", children: Row({ icon: "chat", tone: "brand", title: chat ? `${chat.icon || ""} ${chat.title}`.trim() : "Main channel", chevron: true,
        onClick: () => confirm({ title: "Send to which channel?", actions: S.chats.map((c) => ({ label: `${c.chat_id === st.chatId ? "✓ " : ""}${c.icon || ""} ${c.title}`, run: () => { st.chatId = c.chat_id; st.photo = null; invalidate(); } })) }) }) }),
      st.err ? h("div", { class: "fg-brand small" }, st.err) : null,
      h("div", { class: "muted tiny" }, st.kind === "picture" ? "Pictures take about a minute (faster on a GPU helper)." : "Songs take a few minutes. You can leave the app; it'll be in the channel and in Gallery › Songs."),
    ) });
}
