import SwiftUI
import WebKit

struct GalleryView: View {
    @Environment(AppModel.self) private var app
    enum Section: String, CaseIterable, Identifiable {
        case images = "Pictures", songs = "Songs", videos = "Videos", aigen = "AI-Gen", files = "Files"
        var id: String { rawValue }
    }
    @State private var section: Section = .images
    @State private var openImage: GalleryImage?
    @State private var openVideo: Video?
    @State private var openCreation: Creation?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Picker("Show", selection: $section) {
                        ForEach(Section.allCases) { Text($0.rawValue).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    switch section {
                    case .images: images
                    case .songs: songs
                    case .videos: videosList
                    case .aigen: aigen
                    case .files: filesList
                    }
                }
                .padding(14)
            }
            .pixelScreen()
            .navigationTitle("Gallery")
            .task { await app.loadGallery() }
            .refreshable { await app.loadGallery() }
            .sheet(item: $openImage) { ImageDetail(image: $0) }
            .sheet(item: $openVideo) { v in
                NavigationStack {
                    VStack(alignment: .leading, spacing: 12) {
                        RemoteVideo(path: v.url)
                        if let p = v.prompt { Text(p).font(.callout).foregroundStyle(.secondary) }
                        Spacer()
                    }
                    .padding()
                    .navigationTitle(v.title ?? "Video").navigationBarTitleDisplayMode(.inline)
                }
            }
            .sheet(item: $openCreation) { CreationDetail(creation: $0) }
        }
    }

    private let grid = [GridItem(.adaptive(minimum: 108), spacing: 6)]

    @ViewBuilder private var images: some View {
        if app.images.isEmpty { empty("No pictures yet", "photo") }
        LazyVGrid(columns: grid, spacing: 6) {
            ForEach(app.images) { img in
                RemoteImage(path: img.url)
                    .frame(minWidth: 0, maxWidth: .infinity).aspectRatio(1, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 10))
                    .contentShape(Rectangle())
                    .onTapGesture { openImage = img }
                    .accessibilityLabel(img.description ?? img.prompt ?? "Picture")
            }
        }
    }

    @ViewBuilder private var songs: some View {
        if app.tracks.isEmpty { empty("No songs yet", "music.note") }
        ForEach(app.tracks) { t in
            Card {
                AudioPlayerView(path: t.url, title: t.title)
                if let c = t.caption { Text(c).font(.caption).foregroundStyle(.secondary).lineLimit(3) }
                if let l = t.lyrics, !l.isEmpty {
                    DisclosureGroup("Lyrics") { Text(l).font(.callout).textSelection(.enabled) }.font(.subheadline)
                }
            }
        }
    }

    @ViewBuilder private var videosList: some View {
        if app.videos.isEmpty { empty("No videos yet", "film") }
        ForEach(app.videos) { v in
            Button { openVideo = v } label: {
                HStack(spacing: 12) {
                    Image(systemName: "play.rectangle.fill").font(.largeTitle).foregroundStyle(Theme.brand)
                    VStack(alignment: .leading) {
                        Text(v.title ?? "Video").font(.headline)
                        Text([v.duration_sec.map { "\(Int($0)) s" }, v.created_at?.relativeDate].compactMap { $0 }.joined(separator: " · "))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                }
                .padding(12).glassEffect(.regular.interactive(), in: .rect(cornerRadius: 18))
            }
            .buttonStyle(.plain)
        }
    }

    @ViewBuilder private var aigen: some View {
        if app.creations.isEmpty { empty("PixelBro hasn't made anything in his free time yet", "paintpalette") }
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 10)], spacing: 10) {
            ForEach(app.creations) { c in
                Button { openCreation = c } label: {
                    VStack(alignment: .leading, spacing: 6) {
                        ZStack {
                            if let poster = c.poster_url ?? (c.kind == "picture" ? c.url : nil) {
                                RemoteImage(path: poster)
                            } else {
                                Image(systemName: c.kind == "song" ? "music.note" : "gamecontroller").font(.largeTitle)
                            }
                        }
                        .frame(height: 120).frame(maxWidth: .infinity).clipped()
                        .background(Theme.brand.opacity(0.12))
                        .clipShape(RoundedRectangle(cornerRadius: 12))
                        Text(c.title ?? "Untitled").font(.subheadline.weight(.semibold)).lineLimit(1)
                        Text((c.kind_label ?? c.kind ?? "").uppercased())
                            .font(.system(size: 10, weight: .bold, design: .monospaced)).foregroundStyle(Theme.brand)
                    }
                }
                .buttonStyle(.plain)
            }
        }
    }

    @ViewBuilder private var filesList: some View {
        if app.files.isEmpty { empty("No files yet", "doc") }
        ForEach(app.files) { f in
            HStack(alignment: .top, spacing: 12) {
                if f.media == "image", let url = f.url {
                    RemoteImage(path: url).frame(width: 56, height: 56).clipShape(RoundedRectangle(cornerRadius: 8))
                } else {
                    Image(systemName: f.media == "video" ? "film" : "doc.text").font(.title2).frame(width: 56, height: 56)
                        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 8))
                }
                VStack(alignment: .leading, spacing: 3) {
                    Text(f.filename ?? f.file_id).font(.subheadline.weight(.semibold)).lineLimit(1)
                    Text(f.description ?? (f.status ?? "")).font(.caption).foregroundStyle(.secondary).lineLimit(3)
                }
            }
            .padding(10).frame(maxWidth: .infinity, alignment: .leading)
            .glassEffect(.regular.interactive(), in: .rect(cornerRadius: 18))
        }
    }

    private func empty(_ text: String, _ icon: String) -> some View {
        ContentUnavailableView(text, systemImage: icon).frame(maxWidth: .infinity).padding(.top, 40)
    }
}

struct ImageDetail: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    let image: GalleryImage
    @State private var share: URL?
    @State private var confirmDelete = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    RemoteImage(path: image.url, contentMode: .fit).clipShape(RoundedRectangle(cornerRadius: 16))
                    if let p = image.prompt { MonoLabel("Prompt"); Text(p).font(.callout).textSelection(.enabled) }
                    if let d = image.description { MonoLabel("What PixelBro sees"); Text(d).font(.callout).foregroundStyle(.secondary) }
                    Text([image.profile_name, image.chat_title, image.created_at?.relativeDate].compactMap { $0 }.joined(separator: " · "))
                        .font(.caption).foregroundStyle(.secondary)
                }
                .padding()
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItemGroup(placement: .primaryAction) {
                    if let share { ShareLink(item: share) }
                    Button(role: .destructive) { confirmDelete = true } label: { Image(systemName: "trash") }
                }
            }
            .confirmationDialog("Delete this picture?", isPresented: $confirmDelete, titleVisibility: .visible) {
                Button("Delete", role: .destructive) { Task { await app.deleteImage(image); dismiss() } }
            }
            .task { share = try? await app.api.cachedFile(image.url) }
        }
    }
}

struct CreationDetail: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    let creation: Creation

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if let url = creation.url {
                        switch creation.kind {
                        case "song":
                            if let poster = creation.poster_url {
                                RemoteImage(path: poster, contentMode: .fit).clipShape(RoundedRectangle(cornerRadius: 16))
                            }
                            AudioPlayerView(path: url, title: creation.title)
                        case "game", "gif":
                            CachedWebFile(path: url).frame(height: 460).clipShape(RoundedRectangle(cornerRadius: 16))
                        default:
                            RemoteImage(path: url, contentMode: .fit).clipShape(RoundedRectangle(cornerRadius: 16))
                        }
                    }
                    if let note = creation.note { MonoLabel("His note"); Text(note).font(.callout) }
                    if let idea = creation.idea { MonoLabel("The idea"); Text(idea).font(.callout).foregroundStyle(.secondary) }
                    Text([creation.mood, creation.model, creation.created_at?.relativeDate].compactMap { $0 }.joined(separator: " · "))
                        .font(.caption).foregroundStyle(.secondary)
                }
                .padding()
            }
            .navigationTitle(creation.title ?? "Creation").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } } }
        }
    }
}

/// Shows a game or animated GIF PixelBro made: downloaded through the signed-in API, then opened from the phone.
struct CachedWebFile: UIViewRepresentable {
    @Environment(AppModel.self) private var app
    let path: String

    func makeUIView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: cfg)
        view.isOpaque = false
        view.backgroundColor = .black
        let api = app.api
        Task {
            if let url = try? await api.cachedFile(path) {
                view.loadFileURL(url, allowingReadAccessTo: url.deletingLastPathComponent())
            }
        }
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {}
}
