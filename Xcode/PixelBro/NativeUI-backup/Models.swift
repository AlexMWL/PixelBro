import Foundation

/// Any JSON value (message metadata is free-form).
nonisolated enum JSONValue: Codable, Hashable {
    case string(String), number(Double), bool(Bool), object([String: JSONValue]), array([JSONValue]), null

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let b = try? c.decode(Bool.self) { self = .bool(b) }
        else if let n = try? c.decode(Double.self) { self = .number(n) }
        else if let s = try? c.decode(String.self) { self = .string(s) }
        else if let a = try? c.decode([JSONValue].self) { self = .array(a) }
        else if let o = try? c.decode([String: JSONValue].self) { self = .object(o) }
        else { self = .null }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let s): try c.encode(s)
        case .number(let n): try c.encode(n)
        case .bool(let b): try c.encode(b)
        case .object(let o): try c.encode(o)
        case .array(let a): try c.encode(a)
        case .null: try c.encodeNil()
        }
    }

    var string: String? { if case .string(let s) = self { return s }; return nil }
    var number: Double? { if case .number(let n) = self { return n }; return nil }
    var bool: Bool? { if case .bool(let b) = self { return b }; return nil }
    var object: [String: JSONValue]? { if case .object(let o) = self { return o }; return nil }
    var array: [JSONValue]? { if case .array(let a) = self { return a }; return nil }
    subscript(_ key: String) -> JSONValue? { object?[key] }
}

nonisolated struct SessionContext: Decodable {
    let authenticated: Bool?
    /// True for the Mac itself, and for a device in OP mode (a second host)
    let is_host: Bool?
    let is_physical_host: Bool?
    let device_id: String?
    let device_name: String?
    let profile_id: String?
    let can_access_admin: Bool?
    let can_show_code: Bool?
    /// The host allows this device to switch OP mode on
    let can_op: Bool?
    let op_mode: Bool?
    let key_bound: Bool?
    let device_profile: String?
    let server_boot_id: String?
    let active_profile: JSONValue?
    let host_verification: CodeInfo?
    let security_gate: SecurityGate?
}

nonisolated struct ChatThread: Decodable, Identifiable, Hashable {
    var id: String { chat_id }
    let chat_id: String
    var title: String
    var icon: String?
    var is_locked: Bool?
    var is_ephemeral: Bool?
    var updated_at: Double?
    var message_count: Int?
    var owner_name: String?
}

nonisolated struct ChatsResponse: Decodable { let chats: [ChatThread] }

nonisolated struct Attachment: Decodable, Hashable {
    let file_id: String?
    let filename: String?
    let media: String?
    let url: String?
    let poster_url: String?
}

nonisolated struct ChatMessage: Decodable, Identifiable, Hashable {
    var id: String { "\(dbId ?? 0)-\(created_at ?? 0)-\(role)" }
    let dbId: Int?
    let role: String
    var content: String
    let metadata: [String: JSONValue]?
    let created_at: Double?
    let chat_id: String?
    var my_feedback: JSONValue?
    /// Made on this iPhone (on-device model), not by the Mac
    var onDevice: Bool = false

    enum CodingKeys: String, CodingKey { case dbId = "id", role, content, metadata, created_at, chat_id, my_feedback }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        dbId = try? c.decode(Int.self, forKey: .dbId)
        role = (try? c.decode(String.self, forKey: .role)) ?? "assistant"
        content = (try? c.decode(String.self, forKey: .content)) ?? ""
        metadata = try? c.decode([String: JSONValue].self, forKey: .metadata)
        created_at = try? c.decode(Double.self, forKey: .created_at)
        chat_id = try? c.decode(String.self, forKey: .chat_id)
        my_feedback = try? c.decode(JSONValue.self, forKey: .my_feedback)
    }

    init(role: String, content: String, chatId: String, onDevice: Bool = false) {
        dbId = nil
        self.role = role
        self.content = content
        metadata = nil
        created_at = Date().timeIntervalSince1970
        chat_id = chatId
        my_feedback = nil
        self.onDevice = onDevice
    }

    var imageURL: String? { metadata?["image_url"]?.string.flatMap { $0.isEmpty ? nil : $0 } }
    var audioURL: String? { metadata?["audio_url"]?.string.flatMap { $0.isEmpty ? nil : $0 } }
    var videoURL: String? { metadata?["video_url"]?.string.flatMap { $0.isEmpty ? nil : $0 } }
    var songTitle: String? { metadata?["song_title"]?.string }
    var attachments: [Attachment] {
        guard case .array(let items)? = metadata?["attachments"] else { return [] }
        return items.compactMap { v in
            guard let o = v.object else { return nil }
            return Attachment(file_id: o["file_id"]?.string, filename: o["filename"]?.string, media: o["media"]?.string,
                              url: o["url"]?.string, poster_url: o["poster_url"]?.string)
        }
    }
    var speaker: String {
        if role == "user" { return metadata?["profile_name"]?.string ?? "You" }
        if onDevice { return "PixelBro · on this iPhone" }
        let slot = metadata?["target_slot"]?.string ?? metadata?["handled_by"]?.string ?? "main"
        if metadata?["handled_by"]?.string == "phone" { return "PixelBro · answered on your iPhone" }
        return "PixelBro · \(slot)"
    }
}

nonisolated struct LibraryFile: Decodable, Identifiable, Hashable {
    var id: String { file_id }
    let file_id: String
    let filename: String?
    let media: String?
    let status: String?
    let description: String?
    let url: String?
    let poster_url: String?
    let created_at: Double?
}

nonisolated struct JobInfo: Decodable, Identifiable, Hashable {
    let id: String
    let kind: String?
    let title: String?
    let stage: String?
    let status: String?
    let device: String?
    let preview_url: String?
    let label: String?
    let chat_id: String?
    let created_at: Double?
    let started_at: Double?
    let preview_rev: Int?
    let profile_name: String?
}

nonisolated struct JobsResponse: Decodable { let jobs: [JobInfo] }

nonisolated struct GalleryImage: Decodable, Identifiable, Hashable {
    var id: String { image_id }
    let image_id: String
    let prompt: String?
    let description: String?
    let url: String
    let created_at: Double?
    let chat_title: String?
    let profile_name: String?
    let model_id: String?
}

nonisolated struct Track: Decodable, Identifiable, Hashable {
    var id: String { track_id }
    let track_id: String
    let title: String?
    let caption: String?
    let lyrics: String?
    let duration_sec: Double?
    let url: String
    let created_at: Double?
    let profile_name: String?
}

nonisolated struct Video: Decodable, Identifiable, Hashable {
    var id: String { video_id }
    let video_id: String
    let title: String?
    let prompt: String?
    let duration_sec: Double?
    let url: String
    let created_at: Double?
}

nonisolated struct Creation: Decodable, Identifiable, Hashable {
    let id: String
    let kind: String?
    let kind_label: String?
    let title: String?
    let idea: String?
    let note: String?
    let model: String?
    let mood: String?
    let url: String?
    let poster_url: String?
    let created_at: Double?
}

nonisolated struct TaskItem: Decodable, Identifiable, Hashable {
    let id: Int
    var title: String
    var category: String?
    var priority: String?
    var due_date: String?
    var completed: Int?
    var isDone: Bool { (completed ?? 0) != 0 }
}

nonisolated struct MemoryItem: Decodable, Identifiable, Hashable {
    let id: Int
    let content: String
    let tag: String?
    let created_at: Double?
}

/// The Mac's live state (the `telemetry` event / GET /api/v1/telemetry), only the parts the app shows.
nonisolated struct Telemetry: Decodable {
    struct Memory: Decodable { let total_gb: Double?; let used_gb: Double?; let percent: Double? }
    struct Resident: Decodable, Hashable { let name: String?; let runtime: String?; let memory_gb: Double? }
    let chip: String?
    let cpu_cores: Int?
    let cpu_percent: Double?
    let unified_memory: Memory?
    let bus_state: String?
    let heavy_task: String?
    let resident_models: [Resident]?
    let legion: JSONValue?
}
