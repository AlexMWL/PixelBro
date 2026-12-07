import { h, invalidate, cls, ago, haptic, hexColor } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { push, openSheet, closeSheet, confirm, SheetFrame, Card, Badge, Orb, Button, Group, Row, Field, Rich, Chips,
  Avatar, Mono, Empty, ErrorBar, Toggle } from "./ui.js";

function sortedDossiers() {
  const me = S.session?.profile_id;
  return [...S.dossiers].sort((a, b) => ((b.profile_id === me) - (a.profile_id === me)) || ((b.interaction_count || 0) - (a.interaction_count || 0)));
}

function DossierCard(d) {
  const me = d.profile_id === S.session?.profile_id;
  const c = hexColor(d.avatar_color);
  return h("div", { key: d.profile_id, class: "dossier-card glass tappable", style: { "--tint": c }, onClick: () => push("dossier", { id: d.profile_id }) },
    h("div", { class: "dossier-card-top" }, Avatar({ name: d.display_name, color: d.avatar_color, size: 46 }),
      me ? Badge("You", "mac") : d.limited ? icon("lock", 12, { class: "muted" }) : null),
    h("div", { class: "dossier-name" }, d.display_name || "Someone"),
    h("div", { class: "muted small clamp2" }, d.role_relation || ""),
    h("div", { class: "grow" }),
    !d.limited ? h("div", { class: "muted tiny" }, `${d.interaction_count || 0} chats`) : null);
}

export function lifeScreen(_, st) {
  st.task ??= ""; st.prio ??= "normal"; st.mem ??= "";
  const open = S.tasks.filter((t) => !t.completed);
  const done = S.tasks.filter((t) => t.completed);
  const addTask = () => { const t = st.task.trim(); if (!t) return; st.task = ""; St.addTask(t, st.prio); invalidate(); };
  const addMem = () => { const m = st.mem.trim(); if (!m) return; st.mem = ""; St.addMemory(m); invalidate(); };
  const reminderText = (t) => {
    const at = Number(t.remind_at || 0);
    if (!at || t.completed || (at * 1000 < Date.now() && Number(t.reminded_at || 0) >= at)) return "";
    const d = new Date(at * 1000);
    return `⏰ ${d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" })}, ${d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}${t.repeat_rule ? ` · ${t.repeat_rule}` : ""}`;
  };
  const taskRow = (t) => h("div", { key: t.id, class: "row" },
    h("button", { class: cls("check", t.completed && "on"), onClick: () => { haptic("tap"); St.toggleTask(t); } }, icon(t.completed ? "checkCircle" : "circle", 22)),
    h("div", { class: "row-main" }, h("div", { class: cls("row-title", t.completed && "done") }, t.title),
      [reminderText(t), t.category, reminderText(t) ? "" : t.due_date].filter(Boolean).length
        ? h("div", { class: "row-sub" }, [reminderText(t), t.category, reminderText(t) ? "" : t.due_date].filter(Boolean).join(" · ")) : null),
    t.priority === "high" ? icon("warn", 16, { class: "fg-brand" }) : null,
    h("button", { class: "icon-btn", onClick: () => St.deleteTask(t) }, icon("trash", 16)));
  return {
    title: "People", large: true,
    onEnter: () => St.loadLife(),
    refresh: () => St.loadLife(),
    body: [
      S.dossiers.length ? h("section", { class: "group" },
        h("div", { class: "group-title" }, "People & dossiers"),
        h("div", { class: "hscroll" }, sortedDossiers().map(DossierCard)),
        h("div", { class: "group-foot" }, "PixelBro keeps a dossier on each person and adapts to them. Others see only a short summary of you.")) : null,
      S.briefing ? Card({ tint: "violet", children: [
        h("div", { class: "row-flat" }, Orb({ size: 30 }), h("div", { class: "card-title grow" }, "Daily briefing"),
          h("div", { class: "muted small" }, new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" }))),
        h("div", { class: cls("briefing", !st.allBrief && "clamp6") }, Rich(S.briefing)),
        h("button", { class: "link small", onClick: () => { st.allBrief = !st.allBrief; invalidate(); } }, st.allBrief ? "Show less" : "Read all"),
      ] }) : null,
      UpNext(),
      Group({ title: `Tasks · ${open.length} open`, children: [
        h("div", { class: "row" },
          Field({ value: st.task, placeholder: "Add a task", onInput: (v) => { st.task = v; invalidate(); }, onEnter: addTask }),
          h("button", { class: cls("icon-btn", st.prio === "high" && "fg-brand"), onClick: () => confirm({ title: "Priority", actions:
            [["high", "High"], ["normal", "Normal"], ["low", "Low"]].map(([v, l]) => ({ label: (st.prio === v ? "✓ " : "") + l, run: () => { st.prio = v; invalidate(); } })) }) },
          icon(st.prio === "high" ? "warn" : "flag", 18)),
          Button({ label: "Add", kind: "plain", disabled: !st.task.trim(), onClick: addTask })),
        ...open.map(taskRow)] }),
      done.length ? Group({ title: "Done", children: done.map(taskRow) }) : null,
      Group({ title: "Household notes", footer: "Everyone's PixelBro knows these. Personal details live in each person's dossier.", children: [
        h("div", { class: "row" }, Field({ value: st.mem, placeholder: "Something every household member's PixelBro should know", onInput: (v) => { st.mem = v; invalidate(); }, onEnter: addMem }),
          Button({ label: "Add", kind: "plain", disabled: !st.mem.trim(), onClick: addMem })),
        ...S.memories.map((m) => h("div", { key: m.id, class: "row" },
          h("div", { class: "row-main" }, h("div", { class: "row-title wrap" }, m.content), m.tag ? h("div", { class: "mono" }, m.tag) : null),
          h("button", { class: "icon-btn", onClick: () => St.deleteMemory(m) }, icon("trash", 16)))),
      ] }),
    ],
  };
}

// ------------------------------------------------------------------ what's coming up (the brain's scheduler)
const UPNEXT_ICON = { reminder: "bell", checkin: "chat", research: "study" };

export function UpNext() {
  const sch = S.schedule;
  if (!sch) return null;
  const items = (sch.items || []).slice(0, 6);
  const mine = !!sch.checkins?.mine;
  return Group({ title: "Up next", footer: sch.checkins?.enabled
      ? `PixelBro's morning check-in comes around ${fmtClock(sch.checkins.time)} in your own locked chat: what's due today and a follow-up on something you mentioned. Ask him to remind you of anything ("remind me Friday at 6 to call Sam").`
      : "Ask PixelBro to remind you of anything: \"remind me Friday at 6 to call Sam\".",
    children: [
      ...items.map((it, i) => h("div", { key: `${it.kind}-${it.task_id || i}`, class: "row" },
        h("div", { class: "row-icon" }, icon(UPNEXT_ICON[it.kind] || "bell", 18)),
        h("div", { class: "row-main" }, h("div", { class: "row-title" }, it.title),
          h("div", { class: "row-sub" }, [it.when, it.repeat ? `repeats ${it.repeat}` : ""].filter(Boolean).join(" · "))))),
      items.length ? null : h("div", { class: "row" }, h("div", { class: "row-main muted" }, "Nothing scheduled yet.")),
      sch.checkins?.enabled ? h("div", { class: "row" },
        h("div", { class: "row-main" }, h("div", { class: "row-title" }, "Morning check-ins"),
          h("div", { class: "row-sub" }, mine ? "On for you" : "Off for you")),
        Toggle({ on: mine, onChange: (v) => St.setCheckins(v) })) : null,
    ] });
}

function fmtClock(hhmm) {
  const [hh, mm] = String(hhmm || "08:30").split(":").map(Number);
  const d = new Date(); d.setHours(hh || 0, mm || 0, 0, 0);
  return d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

// ------------------------------------------------------------------ one person's dossier
// Profiles the list was refreshed for because they were missing (a new person, or this device moved by a merge):
// the list is loaded once at start, so a missing one is first fetched again before it counts as gone.
const dossierRefetched = new Set();

export function dossierScreen({ id }, st) {
  const d = S.dossiers.find((x) => x.profile_id === id);
  if (!d && id && !dossierRefetched.has(id)) {
    dossierRefetched.add(id);
    St.loadDossiers();
  }
  const checking = !d && St.busyLoadingDossiers();
  const me = id === S.session?.profile_id;
  const canEdit = me || St.isHost();
  const section = (title, text, ic) => text ? Card({ children: [h("div", { class: "card-label" }, icon(ic, 16), title), h("div", { class: "muted selectable" }, text)] }) : null;
  return {
    title: me ? "Your dossier" : "Dossier", accent: d?.avatar_color,
    right: canEdit && d && !d.limited ? h("button", { class: "link strong", onClick: () => openSheet(ProfileEditor, { state: { d } }) }, "Edit") : null,
    refresh: () => { St.loadDossiers(); if (id) St.loadFacts(id); },
    body: !d ? (checking ? Empty("dossier", "Loading…") : Empty("dossier", "This person isn't here any more.")) : [
      h("div", { class: "dossier-hero" },
        Avatar({ name: d.display_name, color: d.avatar_color, size: 88 }),
        h("div", { class: "dossier-hero-name" }, d.display_name || "Someone"),
        d.honorific && d.honorific !== d.display_name ? h("div", { class: "muted" }, `PixelBro calls ${me ? "you" : "them"} “${d.honorific}”`) : null,
        d.role_relation ? h("span", { class: "badge", style: { color: hexColor(d.avatar_color), background: `${hexColor(d.avatar_color)}29` } }, d.role_relation) : null),
      d.limited ? Card({ children: [Mono("What PixelBro shares"), h("div", null, d.public_summary || "Nothing yet."),
        h("div", { class: "muted small row-flat" }, icon("lock", 12), "Their full dossier is private to them and the host.")] }) : [
        FactsCard(d, me, canEdit, st),
        section("Dossier", d.bio_summary, "dossier"),
        section("Humour and tone", d.humor_and_tone, "mask"),
        section(`How PixelBro answers ${me ? "you" : "them"}`, d.response_directive, "chat"),
        d.style_requests?.length ? Card({ children: [h("div", { class: "card-label" }, icon("chat", 16), `${me ? "You" : "They"} asked PixelBro to`),
          ...d.style_requests.map((r) => h("div", { class: "muted selectable" }, `• ${r}`)),
          h("div", { class: "muted small" }, `Say “talk normally again” in a chat to clear these, or remove them under Edit.`)] }) : null,
        d.learned_traits?.length ? Card({ children: [h("div", { class: "card-label" }, icon("sparkles", 16), "Learned traits and running gags"), Chips(d.learned_traits, "violet")] }) : null,
        d.linked_devices?.length ? Card({ children: [h("div", { class: "card-label" }, icon("phone", 16), "Devices"), ...d.linked_devices.map((x) => h("div", { class: "muted" }, x))] }) : null,
        section("What others see", d.public_summary, "people"),
        h("div", { class: "muted small pad" }, "PixelBro's server keeps this dossier up to date by itself, from every chat except private ones, about a minute after each conversation goes quiet. Anything you ask PixelBro to remember is saved right away."),
      ],
      ErrorBar(S.error, () => { S.error = ""; invalidate(); }),
    ],
  };
}

// What PixelBro knows (backend/facts.py): facts grouped by kind; tap one to forget it or change where it's used
const FACT_KINDS = [["identity", "About"], ["people", "People & pets"], ["work", "Work & school"], ["interests", "Interests"],
  ["preferences", "Likes & dislikes"], ["routine", "Routine"], ["health", "Health"], ["other", "Other"]];
function FactsCard(d, me, canEdit, st) {
  const list = S.facts[d.profile_id];
  if (list === undefined || list === null) {
    if (list === undefined) { S.facts[d.profile_id] = null; St.loadFacts(d.profile_id); }  // null = loading (one request)
    return Card({ children: [h("div", { class: "card-label" }, icon("sparkles", 16), "What PixelBro knows"), h("div", { class: "muted" }, "Loading…")] });
  }
  st.newFact ??= "";
  const add = async () => {
    const t = st.newFact.trim();
    if (!t) return;
    st.newFact = ""; haptic("tap"); invalidate();
    await St.addFact(d.profile_id, t, null, false);
  };
  const tapFact = (f) => canEdit && confirm({
    title: f.fact, message: f.scope === "private" ? "Only comes up in locked chats." : "Can come up in any chat with them.",
    actions: [
      { label: f.scope === "private" ? "Allow in any chat" : "Only in locked chats", run: () => St.updateFact(d.profile_id, f, { scope: f.scope === "private" ? "shared" : "private" }) },
      { label: "Forget this", tone: "danger", run: () => St.deleteFact(d.profile_id, f) },
    ],
  });
  const groups = FACT_KINDS.map(([k, label]) => [label, list.filter((f) => f.category === k)]).filter(([, fs]) => fs.length);
  return Card({ children: [
    h("div", { class: "card-label" }, icon("sparkles", 16), "What PixelBro knows", h("span", { class: "muted small", style: { marginLeft: "auto" } }, `${list.length}`)),
    list.length ? groups.map(([label, fs]) => h("div", { key: label },
      h("div", { class: "muted tiny", style: { margin: "8px 0 4px", fontWeight: "600" } }, label),
      ...fs.map((f) => h("div", { key: f.id, class: cls("row-flat", canEdit && "tappable"), style: { padding: "4px 0", gap: "8px" }, onClick: () => tapFact(f) },
        h("div", { class: "grow selectable" }, f.fact), f.scope === "private" ? icon("lock", 12) : null))))
      : h("div", { class: "muted" }, `Nothing yet. Say “remember that…” in a chat${canEdit ? " or add one below" : ""}.`),
    canEdit ? h("div", { class: "row-flat", style: { marginTop: "10px", gap: "8px" } },
      Field({ value: st.newFact, placeholder: `Add something about ${me ? "you" : d.display_name || "them"}`, onInput: (v) => { st.newFact = v; invalidate(); }, onEnter: add }),
      st.newFact.trim() ? h("button", { class: "link strong", onClick: add }, "Add") : null) : null,
    h("div", { class: "muted small" }, `Private to ${me ? "you" : "them"} and the host.${canEdit ? " Tap a fact to forget it." : ""}`),
  ] });
}

const COLORS = ["#ff4d5e", "#ff8a3d", "#ffb833", "#33d499", "#5eebd4", "#4a8cff", "#7d5cff", "#e05cff", "#ff6fae", "#9aa3b5"];

function ProfileEditor(st) {
  const d = st.d;
  st.name ??= d.display_name || ""; st.hon ??= d.honorific || ""; st.role ??= d.role_relation || "";
  st.dir ??= d.response_directive || ""; st.color ??= hexColor(d.avatar_color);
  st.humor ??= d.humor_and_tone || ""; st.bio ??= d.bio_summary || ""; st.pub ??= d.public_summary || "";
  st.traits ??= (d.learned_traits || []).join("\n");
  st.reqs ??= [...(d.style_requests || [])]; st.newReq ??= "";
  const addReq = () => { const t = st.newReq.trim(); if (t && !st.reqs.includes(t) && st.reqs.length < 8) st.reqs.push(t); st.newReq = ""; invalidate(); };
  return SheetFrame({
    title: "Edit profile", done: "Save", busy: st.saving, doneDisabled: !st.name.trim(),
    onDone: async () => {
      st.saving = true; invalidate();
      // Only what was changed on this screen: a field the server updated meanwhile isn't overwritten with the
      // older text this screen opened with
      const all = { display_name: st.name.trim(), honorific: st.hon.trim(), role_relation: st.role.trim(),
        response_directive: st.dir.trim(), avatar_color: st.color, style_requests: st.reqs,
        humor_and_tone: st.humor.trim(), bio_summary: st.bio.trim(), public_summary: st.pub.trim(),
        learned_traits: st.traits.split("\n").map((t) => t.trim()).filter(Boolean) };
      const was = { display_name: (d.display_name || "").trim(), honorific: (d.honorific || "").trim(), role_relation: (d.role_relation || "").trim(),
        response_directive: (d.response_directive || "").trim(), avatar_color: hexColor(d.avatar_color), style_requests: d.style_requests || [],
        humor_and_tone: (d.humor_and_tone || "").trim(), bio_summary: (d.bio_summary || "").trim(), public_summary: (d.public_summary || "").trim(),
        learned_traits: d.learned_traits || [] };
      const patch = Object.fromEntries(Object.entries(all).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(was[k])));
      const ok = Object.keys(patch).length ? await St.updateProfile(d.profile_id, patch) : true;
      st.saving = false;
      if (ok) { haptic("success"); St.toast("Profile saved"); closeSheet(); } else invalidate();
    },
    children: h("div", { class: "pad stack" },
      h("div", { class: "center" }, Avatar({ name: st.name, color: st.color, size: 72 })),
      Group({ title: "Name", children: [
        h("div", { class: "row" }, Field({ value: st.name, placeholder: "Display name", onInput: (v) => { st.name = v; invalidate(); } })),
        h("div", { class: "row" }, Field({ value: st.hon, placeholder: "PixelBro calls them", onInput: (v) => { st.hon = v; invalidate(); } })),
        h("div", { class: "row" }, Field({ value: st.role, placeholder: "Role or relationship", onInput: (v) => { st.role = v; invalidate(); } })),
      ] }),
      Group({ title: "Accent colour", children: h("div", { class: "swatches" }, COLORS.map((c) =>
        h("button", { key: c, class: cls("swatch", st.color.toLowerCase() === c && "on"), style: { background: c }, onClick: () => { haptic("tap"); st.color = c; invalidate(); } }))) }),
      Group({ title: "How PixelBro should answer",
        children: h("div", { class: "row" }, Field({ value: st.dir, multiline: true, rows: 5, onInput: (v) => { st.dir = v; invalidate(); } })) }),
      Group({ title: "Dossier",
        children: h("div", { class: "row" }, Field({ value: st.bio, multiline: true, rows: 5, placeholder: "Who they are and what they care about", onInput: (v) => { st.bio = v; invalidate(); } })) }),
      Group({ title: "Humour and tone",
        children: h("div", { class: "row" }, Field({ value: st.humor, placeholder: "How they talk", onInput: (v) => { st.humor = v; invalidate(); } })) }),
      Group({ title: "Learned traits", footer: "One per line.",
        children: h("div", { class: "row" }, Field({ value: st.traits, multiline: true, rows: 5, onInput: (v) => { st.traits = v; invalidate(); } })) }),
      Group({ title: "What others see", footer: "The only part other household members' devices show. What you write or clear on this screen stays exactly so: PixelBro's server won't rewrite it.",
        children: h("div", { class: "row" }, Field({ value: st.pub, multiline: true, rows: 3, onInput: (v) => { st.pub = v; invalidate(); } })) }),
      Group({ title: "Asked PixelBro to", footer: "Requests like “talk to me like a pirate” or “keep it short” land here and PixelBro follows them in every reply.",
        children: [
          ...st.reqs.map((r, i) => h("div", { class: "row", key: `${i}-${r}` }, h("div", { class: "grow" }, r),
            h("button", { class: "link", "aria-label": "Remove", onClick: () => { haptic("tap"); st.reqs.splice(i, 1); invalidate(); } }, icon("x", 16)))),
          st.reqs.length < 8 ? h("div", { class: "row" }, Field({ value: st.newReq, placeholder: "Add one, e.g. Never use emojis", onInput: (v) => { st.newReq = v; invalidate(); }, onEnter: addReq }),
            st.newReq.trim() ? h("button", { class: "link strong", onClick: addReq }, "Add") : null) : null,
        ] }),
      S.error ? h("div", { class: "fg-brand small" }, S.error) : null),
  });
}
