import Foundation

/// The 8-character pairing code the Mac rotates (GET /api/v1/host/verification-code, `verification_code_rotated`).
nonisolated struct CodeInfo: Decodable, Equatable {
    let code: String
    let formatted_code: String?
    let expires_in_sec: Double?
    let interval_sec: Double?
    let lan_url: String?
    let public_url: String?
}

nonisolated struct SecurityGate: Decodable, Equatable {
    let failed_attempts: Int?
    let max_initial_attempts: Int?
    let attempts_remaining: Int?
    let is_locked: Bool?
    let cooldown_remaining_sec: Double?
    let next_cooldown_label: String?
    let last_failed_at: Double?
    let warning_message: String?
}

nonisolated struct AuditLog: Decodable, Identifiable, Hashable {
    let id: Int
    let event_type: String
    let client_ip: String?
    let user_agent: String?
    let detail: String?
    let created_at: Double?
}

nonisolated struct EventTypeCount: Decodable, Hashable {
    let event_type: String
    let count: Int
}

nonisolated struct SecurityOverview: Decodable {
    let security_gate: SecurityGate?
    let audit_logs: [AuditLog]?
    let event_types: [EventTypeCount]?
}

nonisolated struct RemoteDevice: Decodable, Identifiable, Hashable {
    var id: String { device_id }
    let device_id: String
    var device_name: String
    let user_agent: String?
    let last_ip: String?
    var allow_admin: Int?
    var allow_show_code: Int?
    var allow_op: Int?
    var op_mode: Int?
    var profile_id: String?
    let revoked: Int?
    let first_paired_at: Double?
    let last_seen_at: Double?
    let key_bound: Int?
    let profile_name: String?

    var admin: Bool { (allow_admin ?? 0) != 0 }
    var showCode: Bool { (allow_show_code ?? 0) != 0 }
    var opAllowed: Bool { (allow_op ?? 0) != 0 }
    var opActive: Bool { (op_mode ?? 0) != 0 && opAllowed && keyBound }
    var keyBound: Bool { (key_bound ?? 0) != 0 }
    var isRevoked: Bool { (revoked ?? 0) != 0 }

    /// A symbol for the kind of device, guessed from its user agent.
    var symbol: String {
        let ua = (user_agent ?? "").lowercased()
        if ua.contains("pixelbro-ios") || ua.contains("iphone") { return "iphone" }
        if ua.contains("ipad") { return "ipad" }
        if ua.contains("android") { return "candybarphone" }
        if ua.contains("macintosh") || ua.contains("mac os") { return "laptopcomputer" }
        if ua.contains("windows") { return "pc" }
        return "desktopcomputer"
    }
}

nonisolated struct UserProfile: Decodable, Identifiable, Hashable {
    var id: String { profile_id }
    let profile_id: String
    let display_name: String?
    let avatar_color: String?
    let role_relation: String?
}

nonisolated struct DevicesResponse: Decodable {
    let devices: [RemoteDevice]
    let profiles: [UserProfile]?
}

nonisolated struct GuestCode: Decodable, Identifiable, Hashable {
    let id: Int
    let label: JSONValue?
    let created_at: Double?
    let used_at: Double?
    let used_by: String?
    let used: Bool?
    /// Present only right after generating a new set (the Mac keeps salted hashes, never the codes).
    let code: String?

    var name: String {
        switch label {
        case .number(let n)?: return "Code \(Int(n))"
        case .string(let s)?: return s
        default: return "Code \(id)"
        }
    }
}

nonisolated struct SanityLog: Decodable, Identifiable, Hashable {
    let id: Int
    let slot: String?
    let model_id: String?
    let status: String?
    let raw_error: String?
    let ai_explanation: String?
    let created_at: Double?
}

nonisolated struct StorageItem: Decodable, Identifiable, Hashable {
    let id: String
    let downloaded: Bool?
    let size_bytes: Double?
}

nonisolated struct StudioStatus: Decodable {
    struct Settings: Decodable { var enabled: Bool?; var every_hours: Double?; var kinds: [String]? }
    struct SelfImage: Decodable {
        let summary: String?
        let traits: [String]?
        let interests: [String]?
        let likes_making: [String]?
        let mood: String?
        let creations: Int?
    }
    let settings: Settings?
    let running: Bool?
    let last_run_at: Double?
    let next_after: Double?
    let `self`: SelfImage?
    let count: Int?
}

nonisolated struct ElevationOverview: Decodable {
    struct Settings: Decodable {
        let enabled: Bool?
        let mode: String?
        let topics: [String]?
        let times: [String]?
        let model: String?
        let share: String?
    }
    struct Status: Decodable {
        let running: Bool?
        let step: String?
        let topic: String?
        let question: String?
        let next_run_at: Double?
    }
    struct Run: Decodable, Identifiable {
        var id: String { run_id }
        let run_id: String
        let mode: String?
        let topic: String?
        let status: String?
        let detail: String?
        let pages_read: Int?
        let started_at: Double?
        let finished_at: Double?
    }
    struct Stats: Decodable { let notes: Int?; let sources_read: Int?; let sites: Int? }
    let settings: Settings?
    let status: Status?
    let models: [String]?
    let auto_model: String?
    let stats: Stats?
    let runs: [Run]?
}

nonisolated struct PreferencesResponse: Decodable {
    struct Prefs: Decodable { let guide: String?; let updated_at: Double?; let based_on: Int? }
    struct Stats: Decodable { let total: Int?; let up: Int?; let down: Int? }
    let preferences: Prefs?
    let stats: Stats?
}

nonisolated struct LegionStatus: Decodable {
    let paired: Bool?
    let online: Bool?
    let name: String?
    let url: String?
    let paused: Bool?
    let error: String?
    let roles: [String: Bool]?
    let models: [String: String]?
    let allow_private: Bool?
    let version: String?
    let ollama_models: [String]?
}

nonisolated struct LegionUpdateStatus: Decodable {
    let online: Bool?
    let legion_version: String?
    let legion_state: String?
    let update_available: Bool?
    let busy: Bool?
    let remembered: Bool?
    let key_set: Bool?
    let local_version: String?
}

/// One model role in the Mac's settings (main, coding, reasoning, standby, diffusion, music, video).
nonisolated struct ModelSlot: Identifiable, Hashable {
    let id: String
    var modelId: String
    var provider: String
    var temperature: Double?

    static let order = ["main", "standby", "coding", "reasoning", "diffusion", "music", "video"]

    var title: String {
        switch id {
        case "main": return "Main brain"
        case "standby": return "Standby chat"
        case "coding": return "Coding"
        case "reasoning": return "Deep reasoning"
        case "diffusion": return "Pictures"
        case "music": return "Songs"
        case "video": return "Videos"
        default: return id.capitalized
        }
    }

    var symbol: String {
        switch id {
        case "main": return "brain.head.profile"
        case "standby": return "bubble.left.and.text.bubble.right"
        case "coding": return "chevron.left.forwardslash.chevron.right"
        case "reasoning": return "point.3.connected.trianglepath.dotted"
        case "diffusion": return "photo.artframe"
        case "music": return "waveform"
        case "video": return "film.stack"
        default: return "cpu"
        }
    }

    /// Roles whose model is an Ollama chat model, so it can be swapped for any installed one.
    var isChatModel: Bool { provider == "ollama" || provider == "llama_cpp" }
}

/// A person PixelBro knows (GET /api/v1/profiles). Others' profiles come back `limited`: name, role and a short
/// summary from shared chats only; your own (and every one, for the host) is the full dossier.
nonisolated struct Dossier: Decodable, Identifiable, Hashable {
    var id: String { profile_id }
    let profile_id: String
    let display_name: String?
    let honorific: String?
    let role_relation: String?
    let humor_and_tone: String?
    let response_directive: String?
    let bio_summary: String?
    let learned_traits: [String]?
    let interaction_count: Int?
    let avatar_color: String?
    let public_summary: String?
    let linked_devices: [String]?
    let limited: Bool?
    let updated_at: Double?

    var name: String { display_name?.isEmpty == false ? display_name! : "Someone" }
    var initials: String {
        let parts = name.split(separator: " ").prefix(2)
        return parts.map { String($0.prefix(1)).uppercased() }.joined()
    }
}

nonisolated struct DossiersResponse: Decodable { let profiles: [Dossier] }
