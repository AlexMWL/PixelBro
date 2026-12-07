import SwiftUI

enum ChatRoute: Hashable {
    case mac(String)
    case local(String)
}

struct ChatsView: View {
    @Environment(AppModel.self) private var app
    @State private var path: [ChatRoute] = []
    @State private var showNew = false
    @State private var showCode = false
    @State private var renaming: ChatThread?
    @State private var newTitle = ""

    var body: some View {
        NavigationStack(path: $path) {
            List {
                ChatsHero()
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                    .listRowInsets(EdgeInsets(top: 4, leading: 0, bottom: 8, trailing: 0))

                Section {
                    if app.chats.isEmpty {
                        HStack(spacing: 10) {
                            if !app.connected { ProgressView() }
                            Text(app.connected ? "No channels yet" : "Connecting to the Mac…").foregroundStyle(.secondary)
                        }
                    }
                    ForEach(app.chats) { chat in
                        NavigationLink(value: ChatRoute.mac(chat.chat_id)) {
                            ChatRow(chat: chat, live: app.streaming[chat.chat_id] != nil || app.steps[chat.chat_id] != nil)
                        }
                        .swipeActions {
                            if chat.chat_id != "chat-main" {
                                Button(role: .destructive) { Task { await app.deleteChat(chat) } } label: {
                                    Label("Delete", systemImage: "trash")
                                }
                            }
                            Button { renaming = chat; newTitle = chat.title } label: {
                                Label("Rename", systemImage: "pencil")
                            }.tint(.indigo)
                        }
                    }
                } header: {
                    MonoLabel("Channels")
                }

                Section {
                    ForEach(app.localChats.chats) { chat in
                        NavigationLink(value: ChatRoute.local(chat.id)) {
                            HStack(spacing: 12) {
                                Image(systemName: "lock.iphone").font(.system(size: 16, weight: .semibold))
                                    .frame(width: 40, height: 40)
                                    .background(Theme.mac.opacity(0.16), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                                    .foregroundStyle(Theme.mac)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(chat.title).font(.body.weight(.medium)).lineLimit(1)
                                    Text("\(chat.messages.count) messages · \(chat.updated.relativeDate)")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                        .swipeActions {
                            Button(role: .destructive) { app.localChats.delete(chat.id) } label: { Label("Delete", systemImage: "trash") }
                        }
                    }
                    Button {
                        Haptics.tap()
                        path.append(.local(app.localChats.create().id))
                    } label: {
                        Label("New chat on this iPhone", systemImage: "plus.bubble.fill").foregroundStyle(Theme.mac)
                    }
                    .disabled(!app.ai.isAvailable)
                } header: {
                    MonoLabel("On this iPhone", color: Theme.mac)
                } footer: {
                    Text(app.ai.isAvailable
                         ? "Answered by Apple's on-device model. These chats never leave the phone."
                         : app.ai.statusText)
                }
            }
            .listRowSpacing(6)
            .pixelScreen(accent: app.opActive ? Theme.op : Theme.brand)
            .navigationTitle("PixelBro")
            .refreshable { await app.loadChats() }
            #if DEBUG
            .task { await debugHooks() }
            #endif
            .toolbar {
                if app.canShowCode {
                    ToolbarItem(placement: .topBarLeading) { CodePill(showing: $showCode) }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button { Haptics.tap(); showNew = true } label: { Image(systemName: "square.and.pencil") }
                        .accessibilityLabel("New channel")
                }
            }
            .onChange(of: app.chats.map(\.chat_id)) { _, visible in
                // A chat that just became hidden (left OP mode, permissions changed) closes itself
                let ids = Set(visible)
                path.removeAll { if case .mac(let id) = $0 { return !ids.contains(id) } else { return false } }
            }
            .navigationDestination(for: ChatRoute.self) { route in
                switch route {
                case .mac(let id): ChatView(chatId: id)
                case .local(let id): LocalChatView(chatId: id)
                }
            }
            .sheet(isPresented: $showNew) {
                NewChatSheet { chat in if let chat { path.append(.mac(chat.chat_id)) } }
            }
            .sheet(isPresented: $showCode) { CodeSheet() }
            .alert("Rename channel", isPresented: Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })) {
                TextField("Name", text: $newTitle)
                Button("Save") { if let c = renaming { Task { await app.renameChat(c, title: newTitle) } } }
                Button("Cancel", role: .cancel) {}
            }
        }
    }
}

/// Greeting, PixelBro's orb and a live strip of what the Mac is doing.
struct ChatsHero: View {
    @Environment(AppModel.self) private var app

    private var greeting: String {
        let h = Calendar.current.component(.hour, from: .now)
        let part = h < 5 ? "Up late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening"
        return "\(part), \(app.profileName)"
    }

    private var busy: Bool { !app.streaming.isEmpty || !app.steps.isEmpty || app.jobs.contains { $0.status == "working" } }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 14) {
                PixelOrb(size: 50, active: busy, tint: app.opActive ? Theme.op : Theme.brand)
                VStack(alignment: .leading, spacing: 3) {
                    Text(greeting).font(.title3.bold()).lineLimit(1).minimumScaleFactor(0.7)
                    Text(statusLine).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            ScrollView(.horizontal, showsIndicators: false) { HStack(spacing: 8) {
                StatChip(symbol: app.connected ? (app.api.lastWasLocal ? "house.fill" : "globe") : "wifi.slash",
                         text: app.connected ? (app.api.lastWasLocal ? "Home" : "Remote") : "Offline",
                         color: app.connected ? Theme.ok : Theme.warn)
                if let cpu = app.telemetry?.cpu_percent {
                    StatChip(symbol: "cpu", text: "\(Int(cpu))%", color: Theme.cpu)
                }
                if let mem = app.telemetry?.unified_memory?.percent {
                    StatChip(symbol: "memorychip", text: "\(Int(mem))%", color: Theme.mem)
                }
                if app.telemetry?.legion?["online"]?.bool == true {
                    StatChip(symbol: "bolt.fill", text: "Legion", color: Theme.gpu)
                }
                if app.opActive { StatChip(symbol: "crown.fill", text: "OP", color: Theme.op) }
                if app.worker.enabled && app.worker.accepted {
                    StatChip(symbol: "bolt.horizontal.fill", text: "Helping", color: Theme.mac)
                }
            } }
            .scrollClipDisabled()
        }
        .padding(16)
        .glassEffect(.regular.tint((app.opActive ? Theme.op : Theme.brand).opacity(0.1)), in: .rect(cornerRadius: 26))
    }

    private var statusLine: String {
        if let job = app.jobs.first(where: { $0.status == "working" }) {
            return "Working on \(job.title?.isEmpty == false ? job.title! : (job.label ?? "a job"))"
        }
        if !app.streaming.isEmpty { return "Writing a reply…" }
        return app.connected ? "Ready when you are" : "Reconnecting to the Mac…"
    }
}

struct StatChip: View {
    let symbol: String
    let text: String
    let color: Color
    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: symbol).font(.system(size: 10, weight: .bold))
            Text(text).font(.system(size: 11, weight: .semibold, design: .rounded)).monospacedDigit()
                .lineLimit(1).fixedSize()
        }
        .foregroundStyle(color)
        .padding(.horizontal, 8).padding(.vertical, 5)
        .background(color.opacity(0.14), in: Capsule())
    }
}

#if DEBUG
extension ChatsView {
    /// Test hooks (debug builds only):
    ///   -testChat "text"   makes a private test channel, opens it and sends the text
    ///   -localTest "text"  opens a new on-iPhone chat and sends the text there
    ///   -openChat CHAT_ID  opens that channel
    func debugHooks() async {
        let d = UserDefaults.standard
        if let text = d.string(forKey: "testChat") {
            d.removeObject(forKey: "testChat")
            try? await Task.sleep(for: .seconds(2))
            if let chat = await app.createChat(title: "iPhone app test", icon: "🧪", locked: true, privateChat: true) {
                path.append(.mac(chat.chat_id))
                try? await Task.sleep(for: .seconds(1))
                let model = app
                Task {  // not tied to this list's lifetime (it goes away when the chat opens)
                    await model.send(text, chatId: chat.chat_id, attachments: [], route: "auto")
                    print("[test] sent; error:", model.lastError ?? "none", "| messages:", model.messages[chat.chat_id]?.count ?? 0)
                }
            } else {
                print("[test] couldn't create the channel:", app.lastError ?? "?")
            }
        } else if let text = d.string(forKey: "localTest") {
            d.removeObject(forKey: "localTest")
            let chat = app.localChats.create()
            path.append(.local(chat.id))
            let history: [PhoneAI.Turn] = []
            app.localChats.append(chat.id, role: "user", content: text)
            if let reply = try? await app.ai.reply(history: history, latest: text) {
                app.localChats.append(chat.id, role: "assistant", content: reply)
                print("[test] on-device reply:", reply)
            } else {
                print("[test] on-device model failed")
            }
        } else if let path = d.string(forKey: "uploadTest") {
            // -uploadTest PATH [-uploadMode mac]: "mac" sends it without the phone's text, so the Mac asks this
            // phone (as its helper) to read it instead
            d.removeObject(forKey: "uploadTest")
            let viaMac = d.string(forKey: "uploadMode") == "mac"
            let model = app
            Task {
                try? await Task.sleep(for: .seconds(3))
                guard let data = FileManager.default.contents(atPath: path) else { print("[test] can't read", path); return }
                let saved = model.processPhotos
                model.processPhotos = !viaMac
                do {
                    let f = try await model.uploadPhoto(data, filename: (path as NSString).lastPathComponent, chatId: "")
                    print("[test] uploaded:", f.file_id, "| on-phone OCR:", !viaMac)
                } catch {
                    print("[test] upload failed:", error.localizedDescription)
                }
                model.processPhotos = saved
                try? await Task.sleep(for: .seconds(40))
                print("[test] helper jobs done:", model.worker.jobsDone, "| last error:", model.worker.lastError ?? "none")
            }
        } else if let id = d.string(forKey: "openChat") {
            path.append(.mac(id))
        }
    }
}
#endif

struct ChatRow: View {
    let chat: ChatThread
    var live = false
    var body: some View {
        HStack(spacing: 12) {
            Text(chat.icon?.isEmpty == false ? chat.icon! : "💬")
                .font(.title3).frame(width: 40, height: 40)
                .background(LinearGradient(colors: [Theme.brand.opacity(0.28), Theme.violet.opacity(0.18)],
                                           startPoint: .topLeading, endPoint: .bottomTrailing),
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(alignment: .topTrailing) {
                    if live { StatusDot(color: Theme.brand, pulsing: true).offset(x: 3, y: -3) }
                }
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(chat.title).font(.body.weight(.medium)).lineLimit(1)
                    if chat.is_locked == true { Image(systemName: "lock.fill").font(.caption2).foregroundStyle(.secondary) }
                    if chat.is_ephemeral == true { Image(systemName: "eye.slash").font(.caption2).foregroundStyle(Theme.violet) }
                }
                Text(live ? "PixelBro is replying…" :
                        [chat.message_count.map { "\($0) messages" }, chat.updated_at?.relativeDate].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(live ? Theme.brand : .secondary)
            }
        }
    }
}

struct NewChatSheet: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    var done: (ChatThread?) -> Void
    @State private var title = ""
    @State private var icon = "💬"
    @State private var locked = false
    @State private var privateChat = false
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                TextField("Channel name", text: $title)
                TextField("Icon (emoji)", text: $icon)
                Toggle("Locked to me", isOn: $locked)
                Toggle(isOn: $privateChat) {
                    VStack(alignment: .leading) {
                        Text("Private")
                        Text("Kept in the Mac's memory only, and erased when it restarts").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            .navigationTitle("New channel")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Create") {
                        busy = true
                        Task {
                            let chat = await app.createChat(title: title.isEmpty ? "New Chat" : title, icon: String(icon.prefix(2)),
                                                            locked: locked, privateChat: privateChat)
                            busy = false
                            dismiss()
                            done(chat)
                        }
                    }.disabled(busy)
                }
            }
        }
        .presentationDetents([.medium])
    }
}
