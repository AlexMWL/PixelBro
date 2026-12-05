// Home (2026-11-28 layout): the first tab. A greeting with PixelBro's state, quick ways to make something, the chats
// to pick up again, what's being made right now, what's coming up, and (for the host and admins) the live machines.
import { h, cls, ago, haptic } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { push, openSheet, Group, Orb, Dot, accentTone } from "./ui.js";
import { openCreate, JobCard, NewChatSheet } from "./chats.js";
import { UpNext } from "./life.js";
import { SystemCards } from "./control.js";
import { MusicTile } from "./music.js";

const greeting = () => {
  const hr = new Date().getHours();
  const name = S.session?.active_profile?.honorific || S.session?.active_profile?.display_name || "";
  return `${hr < 5 ? "Up late" : hr < 12 ? "Good morning" : hr < 18 ? "Good afternoon" : "Good evening"}${name ? `, ${name}` : ""}`;
};

const activeJobs = () => S.jobs.filter((j) => (j.status === "working" || j.status === "queued") && j.kind !== "standby");

function StatusLine() {
  const job = S.jobs.find((j) => j.status === "working");
  if (job) return `Working on ${job.title || job.label || "a job"}`;
  if (Object.keys(S.streaming).length) return "Writing a reply…";
  return S.connected ? "Ready when you are" : "Reconnecting to PixelBro…";
}

function Tile({ ic, label, sub, tone, onClick }) {
  return h("button", { class: cls("home-tile glass", `tint-${tone}`), onClick: () => { haptic("tap"); onClick(); } },
    h("span", { class: cls("home-tile-ico", `grad-${tone}`) }, icon(ic, 20, { weight: 2.2 })),
    h("span", { class: "home-tile-label" }, label), sub ? h("span", { class: "home-tile-sub" }, sub) : null);
}

function RecentChat(c) {
  const busy = St.chatBusy(c.chat_id);
  return h("button", { key: c.chat_id, class: "recent-card glass", onClick: () => push("chat", { id: c.chat_id }) },
    h("span", { class: "recent-ico" }, c.icon || "💬", busy ? Dot("brand", true) : null),
    h("span", { class: "recent-title" }, c.title),
    h("span", { class: cls("recent-sub", busy && "fg-brand") }, busy || ago(c.updated_at)));
}

export function homeScreen() {
  const recent = [...S.chats].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0)).slice(0, 8);
  const jobs = activeJobs();
  const busy = !!(jobs.length || Object.keys(S.streaming).length);
  const t = S.telemetry;
  const chip = (ic, text, tone) => h("span", { class: `stat bg-${tone} fg-${tone}` }, icon(ic, 11, { weight: 2.6 }), text);
  return {
    title: "Home", large: false,
    refresh: async () => { await St.loadChats(); await St.loadLife(); await St.loadTelemetry(); },
    onEnter: () => { St.loadLife(); },
    body: [
      h("section", { class: "home-hero" },
        Orb({ size: 64, active: busy, tone: accentTone() }),
        h("div", { class: "home-kicker" }, new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })),
        h("h1", { class: "home-title" }, greeting()),
        h("div", { class: "home-status" }, StatusLine()),
        h("div", { class: "stats center" },
          chip(S.connected ? (S.local ? "home" : "globe") : "offline", S.connected ? (S.local ? "At home" : "Remote") : "Offline", S.connected ? "ok" : "warn"),
          t?.mac_online === false ? chip("warn", "Mac offline", "warn") : null,
          St.opActive() ? chip("crown", "OP mode", "op") : null,
          S.worker.enabled && S.worker.accepted ? chip("phone", "Helping out", "mac") : null)),
      h("div", { class: "home-grid" },
        Tile({ ic: "image", label: "Picture", sub: "Draw anything", tone: "brand", onClick: () => openCreate({ kind: "picture" }) }),
        Tile({ ic: "music", label: "Song", sub: "Lyrics and all", tone: "violet", onClick: () => openCreate({ kind: "song" }) }),
        Tile({ ic: "chat", label: "New chat", sub: "Start a channel", tone: "cpu", onClick: () => openSheet(NewChatSheet) }),
        Tile({ ic: "dossier", label: "Your dossier", sub: "What PixelBro knows", tone: "mac",
          onClick: () => S.session?.profile_id && push("dossier", { id: S.session.profile_id }) }),
        MusicTile()),
      jobs.length ? Group({ title: "Making now", children: h("div", { class: "pad-s stack-s" }, jobs.slice(0, 3).map(JobCard)) }) : null,
      recent.length ? h("section", { class: "group" },
        h("div", { class: "group-title" }, "Pick up where you left off"),
        h("div", { class: "hscroll recent-row" }, recent.map(RecentChat))) : null,
      UpNext(),
      St.canAdmin() ? [h("div", { class: "section-title" }, "Live"), SystemCards()] : null,
    ],
  };
}
