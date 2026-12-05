import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

struct ChatView: View {
    @Environment(AppModel.self) private var app
    let chatId: String

    @State private var draft = ""
    @State private var route = "auto"
    @State private var attachments: [LibraryFile] = []
    @State private var uploading = 0
    @State private var picks: [PhotosPickerItem] = []
    @State private var importing = false
    @State private var showPhotos = false
    @State private var uploadError: String?
    @FocusState private var focused: Bool

    private var chat: ChatThread? { app.chats.first { $0.chat_id == chatId } }
    private var list: [ChatMessage] { app.messages[chatId] ?? [] }
    private var chatJobs: [JobInfo] { app.jobs.filter { $0.chat_id == chatId && ($0.status == "working" || $0.status == "queued") } }

    static let routes: [(String, String, String)] = [
        ("auto", "Auto", "sparkles"), ("diffusion", "Picture", "photo"), ("music", "Song", "music.note"),
        ("video", "Video", "film"), ("coding", "Coding", "chevron.left.forwardslash.chevron.right"),
        ("reasoning", "Deep reasoning", "brain"),
    ]

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if list.isEmpty {
                        ContentUnavailableView("Say hello", systemImage: "bubble.left",
                                               description: Text("Ask PixelBro anything, or attach a photo to change it."))
                            .padding(.top, 60)
                    }
                    ForEach(list) { msg in
                        MessageBubble(message: msg).id(msg.id)
                    }
                    if let text = app.streaming[chatId], !text.isEmpty {
                        StreamingBubble(text: text)
                    }
                    if app.sending.contains(chatId) || app.steps[chatId] != nil, app.streaming[chatId]?.isEmpty ?? true {
                        HStack(alignment: .center, spacing: 10) {
                            PixelOrb(size: 28, active: true)
                            VStack(alignment: .leading, spacing: 6) {
                                TypingDots()
                                if let step = app.steps[chatId] {
                                    Text(String(step.prefix(140))).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                                        .contentTransition(.opacity)
                                }
                            }
                            .padding(.horizontal, 14).padding(.vertical, 11)
                            .glassEffect(.regular, in: .rect(cornerRadius: 20))
                        }
                        .transition(.opacity.combined(with: .scale(scale: 0.9, anchor: .bottomLeading)))
                    }
                    ForEach(chatJobs) { job in JobCard(job: job) }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
            }
            .scrollDismissesKeyboard(.interactively)
            .animation(.spring(duration: 0.35), value: list.count)
            .sensoryFeedback(.impact(weight: .light), trigger: list.last?.role == "assistant" ? list.count : 0)
            .defaultScrollAnchor(.bottom)
            .onChange(of: list.count) { _, _ in withAnimation { proxy.scrollTo("bottom", anchor: .bottom) } }
            .onChange(of: app.streaming[chatId]) { _, _ in proxy.scrollTo("bottom", anchor: .bottom) }
            .safeAreaInset(edge: .bottom) { composer }
        }
        .navigationTitle(chat.map { "\($0.icon ?? "") \($0.title)".trimmingCharacters(in: .whitespaces) } ?? "Chat")
        .navigationBarTitleDisplayMode(.inline)
        .pixelScreen()
        .toolbar(.hidden, for: .tabBar)
        .task {
            #if DEBUG
            if UserDefaults.standard.bool(forKey: "showPhotos") {  // test hook: -showPhotos YES opens the picker
                UserDefaults.standard.removeObject(forKey: "showPhotos")
                try? await Task.sleep(for: .seconds(1.5))
                showPhotos = true
            }
            #endif
            await app.loadMessages(chatId)
        }
        .refreshable { await app.loadMessages(chatId) }
        .onChange(of: picks) { _, items in
            guard !items.isEmpty else { return }
            picks = []
            Task { await upload(items) }
        }
        // A PhotosPicker inside a Menu never opens on iOS: present it from here instead
        .photosPicker(isPresented: $showPhotos, selection: $picks, maxSelectionCount: 6,
                      matching: .any(of: [.images, .videos]), photoLibrary: .shared())
        .fileImporter(isPresented: $importing, allowedContentTypes: [.item], allowsMultipleSelection: true) { result in
            if case .success(let urls) = result { Task { await uploadFiles(urls) } }
        }
    }

    // MARK: Composer

    private var composer: some View {
        VStack(spacing: 8) {
            if !attachments.isEmpty || uploading > 0 {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(attachments) { f in
                            AttachmentChip(file: f) { attachments.removeAll { $0.file_id == f.file_id } }
                        }
                        if uploading > 0 {
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text(app.processPhotos ? "Reading and sending…" : "Sending…").font(.caption)
                            }
                            .padding(.horizontal, 10).frame(height: 54)
                            .glassEffect(.regular, in: .rect(cornerRadius: 12))
                        }
                    }
                }
            }
            if let err = uploadError ?? app.lastError {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                    Text(err).lineLimit(2)
                    Spacer()
                    Button { uploadError = nil; app.lastError = nil } label: { Image(systemName: "xmark") }
                        .accessibilityLabel("Dismiss")
                }
                .font(.caption).foregroundStyle(.red)
            }
            HStack(alignment: .bottom, spacing: 8) {
                Menu {
                    Button { showPhotos = true } label: { Label("Photos", systemImage: "photo.on.rectangle") }
                    Button { importing = true } label: { Label("Files", systemImage: "doc") }
                    Divider()
                    Picker("Send to", selection: $route) {
                        ForEach(Self.routes, id: \.0) { r in Label(r.1, systemImage: r.2).tag(r.0) }
                    }
                } label: {
                    Image(systemName: route == "auto" ? "plus" : (Self.routes.first { $0.0 == route }?.2 ?? "plus"))
                        .font(.system(size: 18, weight: .semibold))
                        .foregroundStyle(route == "auto" ? Color.primary : Theme.brand)
                        .frame(width: 44, height: 44)
                        .contentTransition(.symbolEffect(.replace))
                }
                .glassEffect(.regular.interactive(), in: .circle)
                .accessibilityLabel("Attach or choose who answers")

                TextField(route == "auto" ? "Message PixelBro" : "Ask for a \(Self.routes.first { $0.0 == route }?.1.lowercased() ?? "reply")",
                          text: $draft, axis: .vertical)
                    .lineLimit(1...6)
                    .focused($focused)
                    .padding(.horizontal, 16).padding(.vertical, 12)
                    .glassEffect(.regular.interactive(), in: .rect(cornerRadius: 22))

                Button { Haptics.tap(); Task { await send() } } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 44, height: 44)
                        .background(canSend ? AnyShapeStyle(Theme.brandGradient) : AnyShapeStyle(Color.gray.opacity(0.35)), in: Circle())
                        .shadow(color: Theme.brand.opacity(canSend ? 0.5 : 0), radius: 10, y: 3)
                        .scaleEffect(canSend ? 1 : 0.92)
                        .animation(.spring(duration: 0.3), value: canSend)
                }
                .disabled(!canSend)
                .accessibilityLabel("Send")
            }
        }
        .padding(.horizontal, 12)
        .padding(.top, 14)
        .padding(.bottom, 8)
        .background {
            LinearGradient(colors: [Theme.bgDeep.opacity(0), Theme.bgDeep.opacity(0.92)], startPoint: .top, endPoint: .init(x: 0.5, y: 0.45))
                .ignoresSafeArea()
        }
    }

    private var canSend: Bool {
        uploading == 0 && !app.sending.contains(chatId)
            && (!draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !attachments.isEmpty)
    }

    private func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        let files = attachments
        draft = ""
        attachments = []
        let r = route
        route = "auto"
        await app.send(text, chatId: chatId, attachments: files, route: r)
    }

    private func upload(_ items: [PhotosPickerItem]) async {
        uploadError = nil
        for item in items {
            uploading += 1
            defer { uploading -= 1 }
            do {
                guard let data = try await item.loadTransferable(type: Data.self) else { continue }
                let isVideo = item.supportedContentTypes.contains { $0.conforms(to: .movie) }
                let file: LibraryFile
                if isVideo {
                    let ext = item.supportedContentTypes.first { $0.conforms(to: .movie) }?.preferredFilenameExtension ?? "mov"
                    file = try await app.uploadFile(data, filename: "video.\(ext)", mime: "video/quicktime", chatId: chatId)
                } else {
                    let ext = item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg"
                    file = try await app.uploadPhoto(data, filename: "photo.\(ext)", chatId: chatId)
                }
                attachments.append(file)
            } catch {
                uploadError = (error as? APIError)?.message ?? error.localizedDescription
            }
        }
    }

    private func uploadFiles(_ urls: [URL]) async {
        uploadError = nil
        for url in urls {
            uploading += 1
            defer { uploading -= 1 }
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            do {
                let data = try Data(contentsOf: url)
                let type = UTType(filenameExtension: url.pathExtension)
                let file: LibraryFile
                if type?.conforms(to: .image) == true {
                    file = try await app.uploadPhoto(data, filename: url.lastPathComponent, chatId: chatId)
                } else {
                    file = try await app.uploadFile(data, filename: url.lastPathComponent,
                                                    mime: type?.preferredMIMEType ?? "application/octet-stream", chatId: chatId)
                }
                attachments.append(file)
            } catch {
                uploadError = (error as? APIError)?.message ?? error.localizedDescription
            }
        }
    }
}

// MARK: - Pieces

struct MessageBubble: View {
    @Environment(AppModel.self) private var app
    let message: ChatMessage
    @State private var fullImage: String?

    private var mine: Bool { message.role == "user" }

    var body: some View {
        HStack(alignment: .bottom, spacing: 8) {
            if mine { Spacer(minLength: 48) } else {
                PixelOrb(size: 26, tint: message.onDevice ? Theme.mac : Theme.brand).padding(.bottom, 2)
            }
            VStack(alignment: mine ? .trailing : .leading, spacing: 6) {
                Text(message.speaker.uppercased())
                    .font(.system(size: 9.5, weight: .heavy, design: .monospaced)).tracking(0.8)
                    .foregroundStyle(message.onDevice ? Theme.mac : (mine ? .secondary : Theme.brandHot))
                if !message.attachments.isEmpty {
                    HStack(spacing: 6) {
                        ForEach(message.attachments, id: \.self) { a in
                            if a.media == "image", let url = a.url {
                                RemoteImage(path: url).frame(width: 90, height: 90).clipShape(RoundedRectangle(cornerRadius: 10))
                                    .onTapGesture { fullImage = url }
                            } else {
                                Label(a.filename ?? "file", systemImage: a.media == "video" ? "film" : "doc")
                                    .font(.caption).padding(8).glassEffect(.regular, in: .rect(cornerRadius: 12))
                            }
                        }
                    }
                }
                if !message.content.isEmpty {
                    Group {
                        if mine {
                            RichText(text: message.content)
                                .padding(.horizontal, 14).padding(.vertical, 10)
                                .background(Theme.brandGradient, in: UnevenRoundedRectangle(
                                    topLeadingRadius: 20, bottomLeadingRadius: 20, bottomTrailingRadius: 6, topTrailingRadius: 20, style: .continuous))
                                .shadow(color: Theme.brand.opacity(0.35), radius: 10, y: 4)
                                .foregroundStyle(.white)
                        } else {
                            RichText(text: message.content)
                                .padding(.horizontal, 14).padding(.vertical, 10)
                                .glassEffect(.regular.tint((message.onDevice ? Theme.mac : Theme.violet).opacity(0.08)),
                                             in: UnevenRoundedRectangle(topLeadingRadius: 20, bottomLeadingRadius: 6,
                                                                        bottomTrailingRadius: 20, topTrailingRadius: 20, style: .continuous))
                        }
                    }
                    .font(.body)
                        .contextMenu {
                            Button { UIPasteboard.general.string = message.content } label: { Label("Copy", systemImage: "doc.on.doc") }
                            ShareLink(item: message.content)
                        }
                }
                if let img = message.imageURL {
                    RemoteImage(path: img)
                        .frame(maxWidth: 300, maxHeight: 300)
                        .clipShape(RoundedRectangle(cornerRadius: 16))
                        .onTapGesture { fullImage = img }
                }
                if let audio = message.audioURL {
                    AudioPlayerView(path: audio, title: message.songTitle).frame(maxWidth: 320)
                }
                if let video = message.videoURL {
                    RemoteVideo(path: video).frame(maxWidth: 340)
                }
                if !mine, message.dbId != nil {
                    HStack(spacing: 14) {
                        let rating = Int(message.my_feedback?["rating"]?.number ?? message.my_feedback?.number ?? 0)
                        Button { Haptics.tap(); Task { await app.feedback(message, rating: rating == 1 ? 0 : 1) } } label: {
                            Image(systemName: rating == 1 ? "hand.thumbsup.fill" : "hand.thumbsup")
                                .foregroundStyle(rating == 1 ? Theme.ok : .secondary)
                                .symbolEffect(.bounce, value: rating == 1)
                        }
                        Button { Haptics.tap(); Task { await app.feedback(message, rating: rating == -1 ? 0 : -1) } } label: {
                            Image(systemName: rating == -1 ? "hand.thumbsdown.fill" : "hand.thumbsdown")
                                .foregroundStyle(rating == -1 ? Theme.brand : .secondary)
                                .symbolEffect(.bounce, value: rating == -1)
                        }
                    }
                    .font(.caption).foregroundStyle(.secondary).buttonStyle(.plain)
                }
            }
            if !mine { Spacer(minLength: 24) }
        }
        .transition(.asymmetric(insertion: .move(edge: mine ? .trailing : .leading).combined(with: .opacity), removal: .opacity))
        .fullScreenCover(item: Binding(get: { fullImage.map(IdentifiedPath.init) }, set: { fullImage = $0?.path })) { item in
            ImageViewer(path: item.path)
        }
    }
}

struct IdentifiedPath: Identifiable { let path: String; var id: String { path } }

struct ImageViewer: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    let path: String
    @State private var shareURL: URL?

    var body: some View {
        NavigationStack {
            RemoteImage(path: path, contentMode: .fit)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(.black)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                    ToolbarItem(placement: .primaryAction) {
                        if let shareURL { ShareLink(item: shareURL) }
                    }
                }
                .task { shareURL = try? await app.api.cachedFile(path) }
        }
    }
}

struct StreamingBubble: View {
    let text: String
    var body: some View {
        HStack(alignment: .bottom, spacing: 8) {
            PixelOrb(size: 26, active: true).padding(.bottom, 2)
            VStack(alignment: .leading, spacing: 6) {
                Text("PIXELBRO · WRITING").font(.system(size: 9.5, weight: .heavy, design: .monospaced)).tracking(0.8)
                    .foregroundStyle(Theme.brandHot)
                RichText(text: text + " ▍")
                    .padding(.horizontal, 14).padding(.vertical, 10)
                    .glassEffect(.regular.tint(Theme.violet.opacity(0.08)),
                                 in: UnevenRoundedRectangle(topLeadingRadius: 20, bottomLeadingRadius: 6,
                                                            bottomTrailingRadius: 20, topTrailingRadius: 20, style: .continuous))
            }
            Spacer(minLength: 24)
        }
    }
}

struct JobCard: View {
    @Environment(AppModel.self) private var app
    let job: JobInfo
    private var jobSymbol: String {
        switch job.kind ?? "" {
        case "image", "diffusion", "picture": return "photo.fill"
        case "music", "song": return "music.note"
        case "video", "movie": return "film.fill"
        case "coding": return "chevron.left.forwardslash.chevron.right"
        default: return "sparkles"
        }
    }
    var body: some View {
        HStack(spacing: 12) {
            ZStack {
                PixelOrb(size: 34, active: job.status == "working", tint: job.device?.lowercased().contains("legion") == true ? Theme.gpu : Theme.brand)
                Image(systemName: jobSymbol).font(.system(size: 13, weight: .bold)).foregroundStyle(.white)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(job.title?.isEmpty == false ? job.title! : (job.label ?? "Working")).font(.subheadline.weight(.semibold)).lineLimit(1)
                Text([job.stage, job.device.flatMap { $0.isEmpty ? nil : "on the \($0)" }].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer()
            Button("Stop", role: .destructive) { Haptics.warning(); Task { await app.stopJob(job) } }.font(.caption.weight(.semibold))
                .buttonStyle(.glass)
        }
        .padding(12)
        .glassEffect(.regular.tint(Theme.brand.opacity(0.08)), in: .rect(cornerRadius: 18))
    }
}

struct AttachmentChip: View {
    let file: LibraryFile
    var remove: () -> Void
    var body: some View {
        HStack(spacing: 6) {
            if file.media == "image", let url = file.url {
                RemoteImage(path: url).frame(width: 42, height: 42).clipShape(RoundedRectangle(cornerRadius: 8))
            } else {
                Image(systemName: file.media == "video" ? "film" : "doc").frame(width: 42, height: 42)
            }
            Text(file.filename ?? "file").font(.caption).lineLimit(1).frame(maxWidth: 110)
            Button(action: remove) { Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary) }
                .buttonStyle(.plain).accessibilityLabel("Remove attachment")
        }
        .padding(6)
        .glassEffect(.regular, in: .rect(cornerRadius: 12))
    }
}
