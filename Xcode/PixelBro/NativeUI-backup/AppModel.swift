import Foundation
import LocalAuthentication
import Observation
import SwiftUI
import UIKit

/// A short message that slides in at the top of the app.
struct Toast: Identifiable, Equatable {
    let id = UUID()
    let text: String
    var symbol: String = "checkmark.circle.fill"
    var tint: Color = Theme.ok
}

/// Everything the app shows, kept up to date from the Mac's API and its live events.
@Observable
final class AppModel {
    let locator = HostLocator()
    let api: APIClient
    let events: LiveEvents
    let ai = PhoneAI()
    let worker: PhoneWorker
    let localChats = LocalChats()
    let admin: AdminStore

    // Connection and identity
    var paired: Bool
    var connected = false
    var session: SessionContext?
    var lastError: String?
    var toast: Toast?
    /// Why this iPhone was signed out (shown on the pairing screen)
    var signedOutReason: String?
    var opBusy = false

    // Chats
    var chats: [ChatThread] = []
    var messages: [String: [ChatMessage]] = [:]
    var streaming: [String: String] = [:]      // chat_id -> reply text so far
    var steps: [String: String] = [:]          // chat_id -> latest progress step
    var sending: Set<String> = []
    var jobs: [JobInfo] = []

    // Gallery and Life OS
    var images: [GalleryImage] = []
    var tracks: [Track] = []
    var videos: [Video] = []
    var creations: [Creation] = []
    var files: [LibraryFile] = []
    var tasks: [TaskItem] = []
    var memories: [MemoryItem] = []
    var briefing: String = ""
    var dossiers: [Dossier] = []
    var telemetry: Telemetry?

    // Preferences
    var answerOnPhoneWhenOffline: Bool {
        didSet { UserDefaults.standard.set(answerOnPhoneWhenOffline, forKey: "answerOnPhone") }
    }
    var processPhotos: Bool {
        didSet { UserDefaults.standard.set(processPhotos, forKey: "processPhotos") }
    }

    init() {
        api = APIClient(locator: locator)
        admin = AdminStore(api: api)
        events = LiveEvents(api: api)
        worker = PhoneWorker(api: api, ai: ai)
        paired = DeviceIdentity.shared.isPaired
        answerOnPhoneWhenOffline = UserDefaults.standard.object(forKey: "answerOnPhone") as? Bool ?? true
        processPhotos = UserDefaults.standard.object(forKey: "processPhotos") as? Bool ?? true
        events.onEvent = { [weak self] type, data in self?.handle(type, data) }
        api.onRevoked = { [weak self] in self?.signedOut("The Mac no longer recognises this iPhone (it was removed or its key changed). Pair it again with a new code.") }
        events.onState = { [weak self] on in
            guard let self else { return }
            self.connected = on
            if on { self.events.send(self.worker.hello); Task { await self.refreshAll() } }
        }
    }

    // MARK: Lifecycle

    func start() {
        locator.start()
        #if DEBUG
        // Test hook (debug builds only): `-pairCode XXXXXXXX -pairName NAME` pairs on launch, `-resetPairing YES` unpairs
        if UserDefaults.standard.bool(forKey: "resetPairing") { unpair() }
        if !paired, let code = UserDefaults.standard.string(forKey: "pairCode") {
            let name = UserDefaults.standard.string(forKey: "pairName") ?? "PixelBro app (simulator test)"
            Task { await pair(code: code, name: name); print("[test] paired:", paired, lastError ?? "") }
            return
        }
        #endif
        guard paired else { return }
        events.start()
        Task { await refreshAll() }
    }

    func becameActive() {
        locator.restart()
        if paired { events.start(); Task { await refreshAll() } }
    }

    func wentToBackground() {
        events.stop()  // iOS would suspend it anyway; reconnect cleanly on return
    }

    func refreshAll() async {
        async let a: Void = loadSession()
        async let b: Void = loadChats()
        async let c: Void = loadJobs()
        async let d: Void = loadTelemetry()
        _ = await (a, b, c, d)
    }

    func setHelping(_ on: Bool) {
        worker.enabled = on
        events.send(worker.hello)
    }

    // MARK: What this device may do (decided by the Mac)

    var isHost: Bool { session?.is_host == true }
    var opActive: Bool { session?.op_mode == true }
    var canOp: Bool { session?.can_op == true }
    var canAdmin: Bool { session?.can_access_admin == true || isHost }
    var canShowCode: Bool { session?.can_show_code == true || canAdmin }
    var profileName: String { session?.active_profile?["display_name"]?.string ?? "there" }

    var roleTitle: String {
        if opActive { return "OP mode" }
        if isHost { return "Host" }
        if session?.can_access_admin == true { return "Admin" }
        if session?.can_show_code == true { return "Code keeper" }
        return "Companion"
    }

    var roleSymbol: String {
        if opActive { return "crown.fill" }
        if session?.can_access_admin == true { return "shield.lefthalf.filled" }
        if session?.can_show_code == true { return "key.fill" }
        return "person.fill"
    }

    func show(_ text: String, symbol: String = "checkmark.circle.fill", tint: Color = Theme.ok) {
        toast = Toast(text: text, symbol: symbol, tint: tint)
    }

    /// Switches OP mode (full host controls on this iPhone). Turning it on needs Face ID or the passcode first.
    func setOpMode(_ on: Bool) async {
        if on {
            let ctx = LAContext()
            var err: NSError?
            if ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) {
                let ok = (try? await ctx.evaluatePolicy(.deviceOwnerAuthentication,
                                                         localizedReason: "Turn on OP mode: host controls for PixelBro")) ?? false
                guard ok else { return }
            }
        }
        opBusy = true
        defer { opBusy = false }
        do {
            try await api.send("/api/v1/auth/op-mode", json: ["enabled": on])
            await accessChanged()
            Haptics.success()
            show(on ? "OP mode on: this iPhone has host controls" : "OP mode off",
                 symbol: on ? "crown.fill" : "crown", tint: on ? Theme.op : Theme.ok)
        } catch {
            Haptics.error()
            show((error as? APIError)?.message ?? error.localizedDescription, symbol: "exclamationmark.triangle.fill", tint: Theme.brand)
        }
    }

    // MARK: Pairing

    func pair(code: String, name: String) async {
        lastError = nil
        do {
            try await api.pair(code: code, deviceName: name)
            signedOutReason = nil
            paired = true
            events.start()
            await refreshAll()
        } catch {
            lastError = (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    func unpair() {
        events.stop()
        DeviceIdentity.shared.reset()
        paired = false
        session = nil
        chats = []; messages = [:]; jobs = []
        admin.clear()
    }

    /// The Mac removed this iPhone (or its key no longer matches): stop retrying and go back to pairing.
    func signedOut(_ reason: String) {
        guard paired else { return }
        unpair()
        signedOutReason = reason
    }

    // MARK: Loading

    func run(_ work: () async throws -> Void) async {
        do { try await work(); lastError = nil }
        catch let e as APIError where e.isAuth {
            lastError = "The Mac doesn't recognise this iPhone any more. Pair it again in Settings."
        } catch {
            if (error as? URLError)?.code != .cancelled { lastError = error.localizedDescription }
        }
    }

    func loadSession() async {
        await run {
            let s: SessionContext = try await api.get("/api/v1/session-context")
            session = s
            if let code = s.host_verification { admin.absorbCode(code) }
        }
    }
    func loadChats() async {
        await run { chats = try await api.get("/api/v1/chats", as: ChatsResponse.self).chats }
        pruneHiddenChats()
    }

    /// What this device may see changed (OP mode on/off, permissions edited on the Mac): reload
    /// everything permission-filtered so chats hidden from this profile disappear at once.
    func accessChanged() async {
        await loadSession()
        async let c: Void = loadChats()
        async let d: Void = loadDossiers()
        _ = await (c, d)
        if !images.isEmpty || !tracks.isEmpty || !files.isEmpty { await loadGallery() }
        if !canAdmin { admin.clear() }
    }

    /// Forgets cached messages of chats the Mac no longer lists for this device.
    func pruneHiddenChats() {
        let visible = Set(chats.map(\.chat_id))
        for id in messages.keys where !visible.contains(id) { messages[id] = nil }
        for id in streaming.keys where !visible.contains(id) { streaming[id] = nil }
        for id in steps.keys where !visible.contains(id) { steps[id] = nil }
    }
    func loadJobs() async { await run { jobs = try await api.get("/api/v1/jobs", as: JobsResponse.self).jobs } }
    func loadTelemetry() async { await run { telemetry = try await api.get("/api/v1/telemetry") } }

    func loadMessages(_ chatId: String) async {
        await run { messages[chatId] = try await api.get("/api/v1/messages", query: ["chat_id": chatId]) }
    }

    func loadGallery() async {
        nonisolated struct I: Decodable { let images: [GalleryImage] }
        nonisolated struct T: Decodable { let tracks: [Track] }
        nonisolated struct V: Decodable { let videos: [Video] }
        nonisolated struct C: Decodable { let creations: [Creation] }
        nonisolated struct F: Decodable { let files: [LibraryFile] }
        await run { images = try await api.get("/api/v1/gallery", as: I.self).images }
        await run { tracks = try await api.get("/api/v1/music", as: T.self).tracks }
        await run { videos = try await api.get("/api/v1/videos", as: V.self).videos }
        await run { creations = try await api.get("/api/v1/ai-gen", as: C.self).creations }
        await run { files = try await api.get("/api/v1/library", as: F.self).files }
    }

    func loadDossiers() async {
        await run { dossiers = try await api.get("/api/v1/profiles", as: DossiersResponse.self).profiles }
    }

    /// Edits a profile (your own; any profile with host controls). Empty fields are left as they are.
    func updateProfile(_ id: String, _ patch: [String: Any]) async -> Bool {
        var ok = false
        await run {
            try await api.send("/api/v1/profiles/\(id)", method: "PATCH", json: patch)
            ok = true
            await loadDossiers()
            if id == session?.profile_id { await loadSession() }
        }
        return ok
    }

    /// Has PixelBro reread this person's past messages and rewrite their dossier.
    func rescanProfile(_ id: String) async -> Bool {
        var ok = false
        await run {
            _ = try await api.request("/api/v1/profiles/\(id)/analyze", method: "POST", json: [String: Any](), timeout: 600)
            ok = true
            await loadDossiers()
        }
        return ok
    }

    func renameDevice(_ name: String) async -> Bool {
        var ok = false
        await run {
            try await api.send("/api/v1/devices/me", method: "PATCH", json: ["device_name": name])
            ok = true
            await loadSession()
        }
        return ok
    }

    func loadLife() async {
        nonisolated struct B: Decodable { let briefing: String? }
        await loadDossiers()
        await run { tasks = try await api.get("/api/v1/tasks") }
        await run { memories = try await api.get("/api/v1/memories") }
        await run { briefing = try await api.get("/api/v1/briefing", as: B.self).briefing ?? "" }
    }

    // MARK: Chats

    func createChat(title: String, icon: String, locked: Bool, privateChat: Bool) async -> ChatThread? {
        var made: ChatThread?
        await run {
            struct R: Decodable { let chat: ChatThread? }
            let data = try await api.request("/api/v1/chats", method: "POST",
                                             json: ["title": title, "icon": icon, "is_locked": locked, "is_ephemeral": privateChat])
            made = (try? JSONDecoder.pixelbro.decode(R.self, from: data))?.chat
                ?? (try? JSONDecoder.pixelbro.decode(ChatThread.self, from: data))
            await loadChats()
        }
        return made
    }

    func renameChat(_ chat: ChatThread, title: String) async {
        await run { try await api.send("/api/v1/chats/\(chat.chat_id)", method: "PATCH", json: ["title": title]); await loadChats() }
    }

    func deleteChat(_ chat: ChatThread) async {
        await run { try await api.send("/api/v1/chats/\(chat.chat_id)", method: "DELETE"); await loadChats() }
    }

    private func absorb(_ msg: ChatMessage, into chatId: String) {
        var list = messages[chatId] ?? []
        if let id = msg.dbId, list.contains(where: { $0.dbId == id }) { return }
        list.append(msg)
        messages[chatId] = list
        if msg.role == "assistant" { streaming[chatId] = nil; steps[chatId] = nil }
    }

    /// Sends a message to PixelBro on the Mac. Photos are processed on the phone first (see PhotoProcessor).
    func send(_ text: String, chatId: String, attachments: [LibraryFile], route: String) async {
        sending.insert(chatId)
        defer { sending.remove(chatId) }
        do {
            let data = try await api.request("/api/v1/chat", method: "POST", json: [
                "prompt": text, "chat_id": chatId, "route_override": route,
                "attachments": attachments.map(\.file_id), "detach_heavy": true,
            ], timeout: 600)
            if let msg = try? JSONDecoder.pixelbro.decode(ChatMessage.self, from: data), !msg.content.isEmpty || msg.imageURL != nil {
                absorb(msg, into: chatId)
            }
            lastError = nil
        } catch let e as URLError where answerOnPhoneWhenOffline && ai.isAvailable && attachments.isEmpty
            && [.notConnectedToInternet, .cannotConnectToHost, .timedOut, .networkConnectionLost, .cannotFindHost].contains(e.code) {
            // The Mac can't be reached: answer on the iPhone instead (kept on the phone, not sent to the Mac)
            await answerOnPhone(text, chatId: chatId, note: true)
        } catch {
            lastError = (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    func answerOnPhone(_ text: String, chatId: String, note: Bool) async {
        absorb(ChatMessage(role: "user", content: text, chatId: chatId, onDevice: true), into: chatId)
        let history = (messages[chatId] ?? []).suffix(12).map { PhoneAI.Turn(role: $0.role, content: $0.content) }
        streaming[chatId] = ""
        var reply = ""
        do {
            for try await partial in ai.stream(history: Array(history.dropLast()), latest: text) {
                reply = partial
                streaming[chatId] = partial
            }
        } catch {
            reply = "I couldn't answer on the iPhone: \(error.localizedDescription)"
        }
        streaming[chatId] = nil
        let suffix = note ? "\n\n_Answered on this iPhone: the Mac couldn't be reached._" : ""
        absorb(ChatMessage(role: "assistant", content: reply + suffix, chatId: chatId, onDevice: true), into: chatId)
    }

    func uploadPhoto(_ data: Data, filename: String, chatId: String) async throws -> LibraryFile {
        if let prepared = await PhotoProcessor.prepare(data, filename: filename, readText: processPhotos) {
            return try await api.upload(prepared.data, filename: prepared.filename, mime: prepared.mime, chatId: chatId,
                                        deviceText: prepared.deviceText)
        }
        return try await api.upload(data, filename: filename, mime: "application/octet-stream", chatId: chatId)
    }

    func uploadFile(_ data: Data, filename: String, mime: String, chatId: String) async throws -> LibraryFile {
        try await api.upload(data, filename: filename, mime: mime, chatId: chatId)
    }

    func feedback(_ msg: ChatMessage, rating: Int) async {
        guard let id = msg.dbId, let chat = msg.chat_id else { return }
        await run { try await api.send("/api/v1/chats/\(chat)/messages/\(id)/feedback", json: ["rating": rating]) }
    }

    func stopJob(_ job: JobInfo) async {
        await run { try await api.send("/api/v1/jobs/\(job.id)/stop"); await loadJobs() }
    }

    // MARK: Life OS

    func addTask(_ title: String, priority: String) async {
        await run { try await api.send("/api/v1/tasks", json: ["title": title, "priority": priority, "category": "iPhone"]); await loadLife() }
    }

    func toggle(_ task: TaskItem) async {
        await run { try await api.send("/api/v1/tasks/\(task.id)", method: "PATCH", json: ["completed": !task.isDone]); await loadLife() }
    }

    func delete(_ task: TaskItem) async {
        await run { try await api.send("/api/v1/tasks/\(task.id)", method: "DELETE"); await loadLife() }
    }

    func addMemory(_ content: String) async {
        await run { try await api.send("/api/v1/memories", json: ["content": content, "tag": "preference"]); await loadLife() }
    }

    func delete(_ memory: MemoryItem) async {
        await run { try await api.send("/api/v1/memories/\(memory.id)", method: "DELETE"); await loadLife() }
    }

    func deleteImage(_ img: GalleryImage) async {
        await run { try await api.send("/api/v1/gallery/\(img.image_id)", method: "DELETE"); await loadGallery() }
    }

    // MARK: Live events

    private func handle(_ type: String, _ data: JSONValue?) {
        switch type {
        case "chat_message":
            if let msg = data?.decode(ChatMessage.self), let chat = msg.chat_id { absorb(msg, into: chat) }
        case "chat_stream":
            guard let chat = data?["chat_id"]?.string else { return }
            switch data?["kind"]?.string ?? "delta" {
            case "delta": streaming[chat, default: ""] += data?["text"]?.string ?? ""
            case "abort": streaming[chat] = nil
            default: break
            }
        case "swap_step":
            if let chat = data?["chat_id"]?.string ?? data?["metadata"]?["chat_id"]?.string,
               let detail = data?["detail"]?.string ?? data?["step"]?.string {
                steps[chat] = detail
            }
        case "chats_updated":
            if let list = data?["chats"]?.decode([ChatThread].self) { chats = list; pruneHiddenChats() }
        case "jobs_updated":
            if let list = data?["jobs"]?.decode([JobInfo].self) { jobs = list }
        case "telemetry":
            if let t = data?.decode(Telemetry.self) { telemetry = t }
        case "tasks_updated":
            if let list = data?.decode([TaskItem].self) { tasks = list }
        case "memories_updated":
            if let list = data?.decode([MemoryItem].self) { memories = list }
        case "gallery_updated", "music_updated", "videos_updated", "ai_creation", "library_updated":
            if !images.isEmpty || !tracks.isEmpty || !files.isEmpty { Task { await loadGallery() } }
        case "messages_cleared", "force_reload":
            Task { await refreshAll() }
        case "verification_code_rotated":
            admin.absorbCode(data?.decode(CodeInfo.self))
        case "device_permissions_changed":
            Task { await accessChanged(); if canAdmin { await admin.loadDevices() } }
        case "device_revoked":
            if data?["device_id"]?.string == session?.device_id, session?.device_id != nil {
                signedOut("The Mac removed this iPhone. Ask for a new code to pair it again.")
            } else if canAdmin {
                Task { await admin.loadDevices() }
            }
        case "devices_updated":
            if canAdmin { Task { await admin.loadDevices() } }
        case "security_gate_updated":
            if let g = data?.decode(SecurityGate.self) { admin.gate = g }
        case "security_audit_changed":
            if !admin.auditLogs.isEmpty { Task { await admin.loadSecurity() } }
        case "security_alert":
            if let msg = data?["message"]?.string { show(msg, symbol: "exclamationmark.shield.fill", tint: Theme.warn); Haptics.warning() }
        case "guest_codes_updated":
            if let list = data?["guest_codes"]?.decode([GuestCode].self) { admin.guestCodes = list }
        case "settings_updated":
            if let s = data, s["models"] != nil { admin.settings = s }
        case "preferences_updated":
            if let p = data?.decode(PreferencesResponse.self) { admin.preferences = p }
        case "elevation_status":
            if admin.elevation != nil { Task { await admin.loadElevation() } }
        case "sanity_report":
            if canAdmin { Task { await admin.loadSanityLogs() } }
        case "models_storage_changed":
            if !admin.storage.isEmpty { Task { await admin.loadStorage() } }
        case "profiles_updated":
            // The Mac filters each copy to what this device may see
            if let list = data?["profiles"]?.decode([Dossier].self), !list.isEmpty { dossiers = list }
        case "phone_job":
            worker.handle(data)
        case "phone_worker":
            worker.confirmed(data?["enabled"]?.bool ?? false)
        default:
            break
        }
    }
}
