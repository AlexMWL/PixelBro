import Foundation
import Observation

/// Host controls: the pairing code, devices, the security gate, models and PixelBro's own settings.
/// What a device may use comes from the Mac (session context): show-code, admin, or OP mode (a second host).
@Observable
final class AdminStore {
    private let api: APIClient

    // Pairing code
    var code: CodeInfo?
    var codeExpiresAt = Date.distantPast
    var codeError: String?

    // Devices and guest codes
    var devices: [RemoteDevice] = []
    var profiles: [UserProfile] = []
    var guestCodes: [GuestCode] = []
    var freshGuestCodes: [GuestCode] = []

    // Security
    var gate: SecurityGate?
    var auditLogs: [AuditLog] = []
    var eventTypes: [EventTypeCount] = []
    var logFilter = ""

    // Models
    var settings: JSONValue?
    var installedModels: [String] = []
    var sanityLogs: [SanityLog] = []
    var storage: [String: [StorageItem]] = [:]
    var checking = false

    // PixelBro's mind
    var studio: StudioStatus?
    var elevation: ElevationOverview?
    var preferences: PreferencesResponse?

    // Legion
    var legion: LegionStatus?
    var legionUpdate: LegionUpdateStatus?
    var legionUpdating = false

    var lastError: String?
    var notice: String?

    init(api: APIClient) { self.api = api }

    func clear() {
        code = nil; devices = []; profiles = []; guestCodes = []; freshGuestCodes = []
        gate = nil; auditLogs = []; settings = nil; studio = nil; elevation = nil; preferences = nil; legion = nil
    }

    @discardableResult
    private func run(_ work: () async throws -> Void) async -> Bool {
        do { try await work(); lastError = nil; return true }
        catch {
            if (error as? URLError)?.code == .cancelled || error is CancellationError { return false }
            lastError = (error as? APIError)?.message ?? error.localizedDescription
            return false
        }
    }

    // MARK: Pairing code

    var secondsLeft: Int { max(0, Int(codeExpiresAt.timeIntervalSinceNow.rounded(.up))) }

    func absorbCode(_ info: CodeInfo?) {
        guard let info else { return }
        code = info
        codeExpiresAt = Date().addingTimeInterval(info.expires_in_sec ?? 45)
    }

    func loadCode() async {
        do {
            absorbCode(try await api.get("/api/v1/host/verification-code", as: CodeInfo.self))
            codeError = nil
        } catch {
            codeError = (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    func rotateCode() async {
        await run { absorbCode(try await api.post("/api/v1/host/verification-code/rotate", as: CodeInfo.self)) }
    }

    // MARK: Devices

    func loadDevices() async {
        await run {
            let r = try await api.get("/api/v1/devices", as: DevicesResponse.self)
            devices = r.devices.filter { !$0.isRevoked }
            profiles = r.profiles ?? []
        }
    }

    func updateDevice(_ id: String, _ patch: [String: Any]) async {
        await run {
            try await api.send("/api/v1/devices/\(id)", method: "PATCH", json: patch)
            await loadDevices()
        }
    }

    func revoke(_ device: RemoteDevice) async {
        await run {
            try await api.send("/api/v1/devices/\(device.device_id)", method: "DELETE")
            await loadDevices()
        }
    }

    /// Host controls: puts these devices on one profile and folds their other profiles into it.
    func merge(devices: [String], into target: String, foldProfiles: [String]) async -> Bool {
        await run {
            try await api.send("/api/v1/profiles/merge", json: [
                "target_profile_id": target, "device_ids": devices, "source_profile_ids": foldProfiles,
            ])
            await loadDevices()
        }
    }

    func loadGuestCodes() async {
        nonisolated struct R: Decodable { let guest_codes: [GuestCode] }
        await run { guestCodes = try await api.get("/api/v1/host/guest-codes", as: R.self).guest_codes }
    }

    func regenerateGuestCodes() async {
        nonisolated struct R: Decodable { let guest_codes: [GuestCode] }
        await run {
            let r = try await api.post("/api/v1/host/guest-codes/regenerate", as: R.self)
            freshGuestCodes = r.guest_codes
            guestCodes = r.guest_codes
        }
    }

    // MARK: Security

    func loadSecurity() async {
        await run {
            let q = logFilter.isEmpty ? [:] : ["event_type": logFilter]
            let r = try await api.get("/api/v1/host/security-gate", query: q, as: SecurityOverview.self)
            gate = r.security_gate
            auditLogs = r.audit_logs ?? []
            eventTypes = r.event_types ?? []
        }
    }

    func resetGate() async {
        await run { try await api.send("/api/v1/host/security-gate/reset"); await loadSecurity() }
    }

    func clearLog() async {
        await run { try await api.send("/api/v1/host/security-gate/clear-log"); logFilter = ""; await loadSecurity() }
    }

    // MARK: Models and persona

    var slots: [ModelSlot] {
        guard let models = settings?["models"]?.object else { return [] }
        return ModelSlot.order.compactMap { key in
            guard let m = models[key] else { return nil }
            return ModelSlot(id: key, modelId: m["model_id"]?.string ?? "", provider: m["provider"]?.string ?? "",
                             temperature: m["temperature"]?.number)
        }
    }

    func loadSettings() async { await run { settings = try await api.get("/api/v1/settings", as: JSONValue.self) } }

    func saveSettings(_ patch: [String: Any]) async -> Bool {
        await run {
            settings = try await api.post("/api/v1/settings", json: patch, as: JSONValue.self)
            notice = "Saved"
        }
    }

    func loadCatalog() async {
        nonisolated struct R: Decodable {
            struct M: Decodable { let name: String }
            let installed_ollama_models: [M]?
        }
        await run {
            installedModels = (try await api.get("/api/v1/catalog", as: R.self).installed_ollama_models ?? []).map(\.name).sorted()
        }
    }

    func loadSanityLogs() async {
        await run { sanityLogs = try await api.get("/api/v1/sanity-logs", as: [SanityLog].self) }
    }

    func runHealthCheck() async {
        checking = true
        defer { checking = false }
        await run {
            _ = try await api.request("/api/v1/sanity-check", method: "POST", json: [String: Any](), timeout: 900)
            await loadSanityLogs()
        }
    }

    func loadStorage() async {
        await run { storage = try await api.get("/api/v1/models/storage", as: [String: [StorageItem]].self) }
    }

    // MARK: Studio, Elevation, learned preferences

    func loadStudio() async { await run { studio = try await api.get("/api/v1/studio", as: StudioStatus.self) } }

    func saveStudio(_ patch: [String: Any]) async {
        await run { studio = try await api.post("/api/v1/studio/settings", json: patch, as: StudioStatus.self) }
    }

    func createNow(kind: String?, idea: String) async -> Bool {
        var body: [String: Any] = ["idea": idea]
        if let kind { body["kind"] = kind }
        return await run {
            studio = try await api.post("/api/v1/studio/create", json: body, as: StudioStatus.self)
            notice = "PixelBro is making something. It'll appear in Gallery › AI-Gen."
        }
    }

    func loadElevation() async {
        await run { elevation = try await api.get("/api/v1/elevation", as: ElevationOverview.self) }
    }

    func saveElevation(_ patch: [String: Any]) async {
        await run { elevation = try await api.post("/api/v1/elevation", json: patch, method: "PUT", as: ElevationOverview.self) }
    }

    func runElevation(mode: String?) async {
        await run {
            try await api.send("/api/v1/elevation/run", json: mode.map { ["mode": $0] } ?? [:])
            notice = "Study session started"
            await loadElevation()
        }
    }

    func stopElevation() async {
        await run { try await api.send("/api/v1/elevation/stop"); await loadElevation() }
    }

    func loadPreferences() async {
        await run { preferences = try await api.get("/api/v1/preferences", as: PreferencesResponse.self) }
    }

    func savePreferences(_ guide: String) async {
        await run {
            preferences = try await api.post("/api/v1/preferences", json: ["guide": guide], method: "PUT", as: PreferencesResponse.self)
            notice = "Saved"
        }
    }

    func rebuildPreferences() async {
        await run {
            preferences = try await api.post("/api/v1/preferences/rebuild", timeout: 600, as: PreferencesResponse.self)
            notice = "Rebuilt from your ratings"
        }
    }

    // MARK: Legion (host or OP mode)

    func loadLegion() async {
        await run { legion = try await api.get("/api/v1/legion", as: LegionStatus.self) }
        await run { legionUpdate = try await api.get("/api/v1/legion/update", as: LegionUpdateStatus.self) }
    }

    func saveLegion(roles: [String: Bool]? = nil, allowPrivate: Bool? = nil) async {
        var body: [String: Any] = [:]
        if let roles { body["roles"] = roles }
        if let allowPrivate { body["allow_private"] = allowPrivate }
        await run { try await api.send("/api/v1/legion/preferences", json: body); await loadLegion() }
    }

    func pushLegionUpdate() async {
        legionUpdating = true
        defer { legionUpdating = false }
        await run {
            _ = try await api.request("/api/v1/legion/update", method: "POST", json: ["passphrase": ""], timeout: 600)
            notice = "The Legion installed the update"
            await loadLegion()
        }
    }

    // MARK: Server

    func restartServer() async -> Bool {
        await run { try await api.send("/api/v1/system/restart") }
    }
}
