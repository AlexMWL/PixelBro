import { h, invalidate, cls, ago, haptic } from "./core.js";
import { icon } from "./icons.js";
import * as St from "./store.js";
import { S } from "./store.js";
import { openSheet, closeSheet, confirm, push, SheetFrame, Card, Segmented, Empty, Img, Audio, Video, Mono, Spinner } from "./ui.js";
import { viewImage, openCreate, JobCard } from "./chats.js";
import { library, SongRow, playList, openMusic } from "./music.js";

// Opens the chat this was asked for in, at the message that asked (on top of the Studio screen: Back returns here)
async function goFind(kind, itemId, close = false) {
  haptic("tap");
  const d = await St.findInChat(kind, itemId);
  if (!d) return;
  if (close) closeSheet();
  push("chat", { id: d.chat_id, find: d.message_id || d.result_id });
}
const FindBtn = (kind, itemId, close) => h("button", { class: "find-chip glass", onClick: (e) => { e.stopPropagation(); goFind(kind, itemId, close); } },
  icon("chat", 14), "Find in chat");

const SECTIONS = [["images", "Pictures"], ["songs", "Songs"], ["videos", "Videos"], ["aigen", "AI-Gen"], ["files", "Files"]];

export function galleryScreen(_, st) {
  st.section ??= "images";
  const body = [];
  if (!S.galleryLoaded) body.push(h("div", { class: "center pad" }, Spinner()));
  else if (st.section === "images") {
    body.push(S.images.length ? h("div", { class: "grid" }, S.images.map((img) =>
      h("div", { key: img.image_id, class: "grid-cell", onClick: () => imageDetail(img) }, Img({ src: img.url, alt: img.description || img.prompt || "Picture" }))))
      : Empty("image", "No pictures yet"));
  } else if (st.section === "songs") {
    // Every song PixelBro made, played by the one music player (js/music.js); lyrics and Find in chat are in each song's … menu
    const songs = library();
    body.push(songs.length ? [
      h("div", { key: "acts", class: "mp-actions" },
        h("button", { class: "mp-action glass", onClick: () => playList(songs, 0, { shuffle: false }) }, icon("play", 16, { fill: true }), "Play all"),
        h("button", { class: "mp-action glass", onClick: () => playList(songs, -1, { shuffle: true }) }, icon("shuffle", 17), "Shuffle"),
        h("button", { class: "mp-action glass", onClick: openMusic }, icon("music", 17), "Player")),
      h("div", { key: "list", class: "mp-list glass" }, songs.map((s, i) => SongRow(s, songs, i)))] : Empty("music", "No songs yet"));
  } else if (st.section === "videos") {
    body.push(S.videos.length ? S.videos.map((v) => h("div", { key: v.video_id, class: "row glass rounded tappable", onClick: () => openSheet(() => SheetFrame({
      title: v.title || "Video", cancel: "Done", children: h("div", { class: "pad stack" }, Video({ src: v.url }),
        v.chat_title ? h("div", { class: "find-row" }, FindBtn("video", v.video_id, true)) : null,
        v.prompt ? h("div", { class: "muted" }, v.prompt) : null) }), { tall: true }) },
    h("span", { class: "row-ico bg-brand fg-brand" }, icon("play", 17)),
    h("div", { class: "row-main" }, h("div", { class: "row-title" }, v.title || "Video"),
      h("div", { class: "row-sub" }, [v.duration_sec ? `${Math.round(v.duration_sec)} s` : null, ago(v.created_at)].filter(Boolean).join(" · ")))))
      : Empty("film", "No videos yet"));
  } else if (st.section === "aigen") {
    body.push(S.creations.length ? h("div", { class: "grid wide" }, S.creations.map((c) => {
      const poster = c.poster_url || (c.kind === "picture" || c.kind === "art" ? c.url : null);
      return h("div", { key: c.id, class: "creation glass tappable", onClick: () => creationDetail(c) },
        h("div", { class: "creation-art" }, poster ? Img({ src: poster }) : icon(c.kind === "song" ? "music" : "game", 34)),
        h("div", { class: "creation-title" }, c.title || "Untitled"),
        h("div", { class: "mono fg-brand" }, c.kind_label || c.kind || ""));
    })) : Empty("sparkles", "PixelBro hasn't made anything in his free time yet"));
  } else {
    body.push(S.files.length ? S.files.map((f) => h("div", { key: f.file_id, class: "row glass rounded" },
      f.media === "image" && f.url ? Img({ src: f.url, class: "file-thumb", onClick: () => viewImage(f.url) })
        : h("span", { class: "file-thumb icon-box" }, icon(f.media === "video" ? "film" : "file", 22)),
      h("div", { class: "row-main" }, h("div", { class: "row-title" }, f.filename || f.file_id), h("div", { class: "row-sub clamp3" }, f.description || f.status || ""))))
      : Empty("file", "No files yet"));
  }
  const tile = (ic, label, tone, kind) => h("button", { class: cls("home-tile glass compact", `tint-${tone}`), onClick: () => openCreate({ kind }) },
    h("span", { class: cls("home-tile-ico", `grad-${tone}`) }, icon(ic, 18, { weight: 2.2 })), h("span", { class: "home-tile-label" }, label));
  return {
    title: "Studio", large: true,
    onEnter: () => St.loadGallery(),
    refresh: () => St.loadGallery(),
    body: [
      h("div", { class: "home-grid two" }, tile("image", "Make a picture", "brand", "picture"), tile("music", "Make a song", "violet", "song")),
      Segmented({ options: SECTIONS, value: st.section, onChange: (v) => { st.section = v; invalidate(); } }),
      // What's being made right now, with its live draft
      ...S.jobs.filter((j) => (j.status === "working" || j.status === "queued") && ["diffusion", "music", "video", "movie", "studio"].includes(j.kind)).map(JobCard),
      h("div", { class: "stack" }, body)],
  };
}

function imageDetail(img) {
  viewImage(img.url, [
    img.chat_title ? FindBtn("image", img.image_id, true) : null,
    h("button", { class: "icon-btn fg-brand", onClick: () => confirm({ title: "Delete this picture?", actions: [
      { label: "Delete", tone: "danger", run: async () => { await St.deleteImage(img); closeSheet(); } }] }) }, icon("trash", 20))]);
}

function creationDetail(c) {
  openSheet(() => SheetFrame({ title: c.title || "Creation", cancel: "Done", children: h("div", { class: "pad stack" },
    c.url ? (c.kind === "song" ? [c.poster_url ? Img({ src: c.poster_url, class: "rounded-img" }) : null, Audio({ src: c.url, title: c.title })]
      : c.kind === "game" || c.kind === "gif"
        // Games run in a sandboxed frame with no access to the app (the shell also serves them with a sandbox policy)
        ? h("iframe", { class: "game-frame", src: c.url, sandbox: "allow-scripts allow-pointer-lock", referrerpolicy: "no-referrer" })
        : Img({ src: c.url, class: "rounded-img", fit: "contain" })) : null,
    c.note ? [Mono("His note"), h("div", null, c.note)] : null,
    c.idea ? [Mono("The idea"), h("div", { class: "muted" }, c.idea)] : null,
    h("div", { class: "muted small" }, [c.mood, c.model, ago(c.created_at)].filter(Boolean).join(" · "))) }), { tall: true });
}
