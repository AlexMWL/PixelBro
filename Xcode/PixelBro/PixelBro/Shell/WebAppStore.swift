import CryptoKit
import Foundation
import Observation

/// The app's screens and logic are a web bundle (ios_app/web on the Mac). This keeps the installed versions, checks
/// and installs new ones the Mac publishes, and watches a new version start, going back to the previous one if it
/// doesn't. Only bundles signed with the Ed25519 key built into the app (Shell/update_key.pub, pinned by building in
/// Xcode) are accepted; the copy built into the app (FactoryWebApp.json) is trusted because the app itself is signed.
@Observable
final class WebAppStore {
    /// Bumped when the shell gains native features a bundle may rely on (manifests carry `min_shell`).
    static let shellVersion = 7  // 7: songs keep playing in the background (shell.audio), clear-glass tab bar; 4: notifications (notify.*); 5: the page asks about updates (shell.updateUI), fresh start after 10 min away; 6: PixelOS apps' sound and video stream as they arrive
    static let appID = "pixelbro-ios"
    static let maxBytes = 20 * 1024 * 1024

    nonisolated struct Manifest: Codable, Equatable {
        let format: Int
        let app: String
        let build: Int
        let version: String
        let min_shell: Int
        let files: [String: String]
        let code_hash: String
        let created_at: Int?
    }

    struct State: Codable {
        var active: Int?          // nil = the built-in version
        var previous: Int?
        var pending: Int?         // downloaded and verified, not started yet
        var trial: Int?           // started but not yet confirmed working
        var attempts = 0
        var bad: [Int] = []
        var reachedReady: Int?    // the trial version has reported in at least once
    }

    enum Phase: String { case idle, checking, downloading, ready, upToDate = "up to date", notSetUp = "not set up", failed }

    private(set) var phase: Phase = .idle
    private(set) var message = ""
    private(set) var manifest: Manifest?
    private(set) var directory: URL?
    private(set) var isFactory = true
    /// Set when a version failed to start and the app went back (shown once as a banner)
    var rolledBack: String?
    /// Set right after a new version started and stayed up
    var justUpdated: String?

    private let root: URL
    private var state = State()
    private var factory: Manifest?
    private var readyTimer: Task<Void, Never>?
    private var confirmTimer: Task<Void, Never>?
    private(set) var startedReady = false
    var lastJSError: String?
    /// Sends a report to the Mac (which version runs, or why one was refused)
    var report: (([String: Any]) -> Void)?

    let pinnedKey: Curve25519.Signing.PublicKey?

    init() {
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        root = support.appending(path: "WebApp")
        try? FileManager.default.createDirectory(at: root.appending(path: "builds"), withIntermediateDirectories: true)
        pinnedKey = WebAppStore.loadPinnedKey()
        if let data = try? Data(contentsOf: root.appending(path: "state.json")),
           let s = try? JSONDecoder().decode(State.self, from: data) {
            state = s
        }
    }

    var keyPinned: Bool { pinnedKey != nil }
    var build: Int { manifest?.build ?? 0 }
    var version: String { manifest?.version ?? "?" }
    var factoryBuild: Int { factory?.build ?? 0 }
    var hasPending: Bool { state.pending != nil }

    var statusDict: [String: Any] {
        ["state": hasPending ? Phase.ready.rawValue : phase.rawValue, "message": message, "pending": state.pending ?? 0]
    }

    private func save() {
        if let data = try? JSONEncoder().encode(state) {
            try? data.write(to: root.appending(path: "state.json"), options: .atomic)
        }
    }

    private func dir(_ build: Int) -> URL { root.appending(path: "builds/\(build)") }

    // MARK: Pinned key

    private static func loadPinnedKey() -> Curve25519.Signing.PublicKey? {
        guard let url = Bundle.main.url(forResource: "update_key", withExtension: "pub"),
              let pem = try? String(contentsOf: url, encoding: .utf8) else { return nil }
        let b64 = pem.split(separator: "\n").filter { !$0.hasPrefix("-----") }.joined()
        // SubjectPublicKeyInfo for Ed25519: a fixed 12-byte header, then the 32-byte key
        guard let der = Data(base64Encoded: b64), der.count == 44,
              der.prefix(12) == Data([0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00]) else { return nil }
        return try? Curve25519.Signing.PublicKey(rawRepresentation: der.suffix(32))
    }

    // MARK: Choosing what to run

    /// Picks the version to load: the newest working one, the built-in copy otherwise. Counts a start for a version
    /// on trial and gives up on it after two failed starts.
    func prepareLaunch() -> URL? {
        installFactoryIfNeeded()
        // A verified download waiting: switch to it now (a fresh start)
        if let p = state.pending { activate(p) }
        if let t = state.trial, t == state.active {
            if state.reachedReady == t {
                // It started and reported in last time (the app was just closed or suspended before the
                // confirmation delay ran out): that's a working version.
                confirm(t)
            } else {
                state.attempts += 1
                if state.attempts > 2 {
                    fail(t, why: "it never finished starting in 2 tries (\(lastJSError ?? "no error shown"))")
                }
            }
            save()
        }
        startedReady = false
        let fb = factory?.build ?? 0
        if let a = state.active, !state.bad.contains(a), a > fb, let m = readManifest(dir(a)) {
            manifest = m; directory = dir(a); isFactory = false
        } else {
            if state.active != nil { state.active = nil; state.trial = nil; save() }
            manifest = factory; directory = factory.map { dir($0.build) }; isFactory = true
        }
        return directory
    }

    private func activate(_ build: Int) {
        guard let m = readManifest(dir(build)) else { state.pending = nil; save(); return }
        setPhase(.idle, "Running \(m.version)")
        if state.active != build { state.previous = state.active }
        state.active = build
        state.trial = build
        state.attempts = 0
        state.pending = nil
        save()
    }

    /// The web app says it's running. Confirms a trial version after it stays up for 15 seconds, or on the next start if the app was closed first.
    func ready() {
        startedReady = true
        readyTimer?.cancel()
        report?(["build": build, "version": version, "shell": Self.shellVersion, "state": isFactory ? "running built-in" : "running"])
        guard let t = state.trial, t == state.active, !isFactory else { return }
        state.reachedReady = t
        save()
        confirmTimer?.cancel()
        confirmTimer = Task { [weak self] in
            try? await Task.sleep(for: .seconds(15))
            guard let self, !Task.isCancelled, self.state.trial == t else { return }
            self.confirm(t)
            self.save()
        }
    }

    private func confirm(_ t: Int) {
        state.trial = nil
        state.attempts = 0
        state.reachedReady = nil
        justUpdated = "PixelBro updated to \(readManifest(dir(t))?.version ?? version)"
        report?(["build": t, "version": readManifest(dir(t))?.version ?? version, "shell": Self.shellVersion, "state": "confirmed"])
    }

    /// Called when loading starts: if the page doesn't report in, the version is treated as broken.
    func watch(onTimeout: @escaping (Bool) -> Void) {
        readyTimer?.cancel()
        readyTimer = Task { [weak self] in
            try? await Task.sleep(for: .seconds(20))
            guard let self, !Task.isCancelled, !self.startedReady else { return }
            onTimeout(self.failTrialIfAny(why: "it didn't start within 20 seconds (\(self.lastJSError ?? "no error shown"))"))
        }
    }

    /// The page's process crashed or the page never started. Returns true when a trial version was dropped.
    @discardableResult
    func failTrialIfAny(why: String) -> Bool {
        guard let t = state.trial, t == state.active, !isFactory else { return false }
        fail(t, why: why)
        save()
        return true
    }

    private func fail(_ build: Int, why: String) {
        if !state.bad.contains(build) { state.bad.append(build) }
        state.active = (state.previous.flatMap { state.bad.contains($0) ? nil : $0 })
        state.previous = nil
        state.trial = nil
        state.attempts = 0
        state.reachedReady = nil
        rolledBack = "The new version didn't start, so PixelBro went back to the previous one."
        report?(["build": build, "version": readManifest(dir(build))?.version ?? "", "shell": Self.shellVersion,
                 "state": "rolled back", "why": why])
    }

    func resetToFactory() {
        state.active = nil; state.trial = nil; state.pending = nil; state.attempts = 0
        save()
    }

    // MARK: The built-in copy

    private func installFactoryIfNeeded() {
        guard let url = Bundle.main.url(forResource: "FactoryWebApp", withExtension: "json"),
              let data = try? Data(contentsOf: url),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let mobj = obj["manifest"], let mdata = try? JSONSerialization.data(withJSONObject: mobj),
              let m = try? JSONDecoder().decode(Manifest.self, from: mdata),
              let files = obj["files"] as? [String: String] else { return }
        factory = m
        let d = dir(m.build)
        if readManifest(d) == m { return }
        _ = try? install(manifest: m, manifestData: mdata, signature: nil, files: files, at: d)
    }

    // MARK: Updates from the Mac

    nonisolated struct Release: Decodable {
        let available: Bool
        let up_to_date: Bool?
        let build: Int?
        let version: String?
        let manifest: String?
        let signature: String?
        let files: [String: String]?
    }

    private var checking = false

    /// Asks the Mac for a newer signed version; downloads, verifies and stages it. Returns the status for the page.
    @discardableResult
    func check(using api: APIClient) async -> [String: Any] {
        guard let key = pinnedKey else {
            setPhase(.notSetUp, "Remote updates aren't set up yet: create the update key on the Mac, then build the app in Xcode once.")
            return statusDict
        }
        guard !checking else { return statusDict }
        checking = true
        defer { checking = false }
        if hasPending { return statusDict }
        setPhase(.checking, "Checking…")
        do {
            let (data, http) = try await api.raw("/api/v1/ios-app/release", query: ["have": String(build)], timeout: 120)
            guard http.statusCode == 200 else { throw APIError(status: http.statusCode, message: "PixelBro answered \(http.statusCode)") }
            let rel = try JSONDecoder().decode(Release.self, from: data)
            guard rel.available else { setPhase(.upToDate, "Nothing published yet"); return statusDict }
            if rel.up_to_date == true { setPhase(.upToDate, "Up to date (\(version))"); return statusDict }
            guard let mb64 = rel.manifest, let mdata = Data(base64Encoded: mb64),
                  let sb64 = rel.signature, let sig = Data(base64Encoded: sb64), let files = rel.files else {
                throw APIError(status: 0, message: "The update was incomplete")
            }
            setPhase(.downloading, "Checking the new version…")
            guard key.isValidSignature(sig, for: mdata) else { throw refuse(rel.build, "its signature doesn't match the key built into this app") }
            let m = try JSONDecoder().decode(Manifest.self, from: mdata)
            guard m.app == Self.appID, m.format == 1 else { throw refuse(m.build, "it isn't a PixelBro iPhone bundle") }
            guard m.build > build else { throw refuse(m.build, "it isn't newer than what's running") }
            guard !state.bad.contains(m.build) else {
                setPhase(.upToDate, "Build \(m.build) failed here before; waiting for a newer one")
                return statusDict
            }
            guard m.min_shell <= Self.shellVersion else {
                setPhase(.failed, "Version \(m.version) needs a newer app: build it in Xcode on the Mac.")
                report?(["build": m.build, "version": m.version, "shell": Self.shellVersion, "state": "needs new shell"])
                return statusDict
            }
            try install(manifest: m, manifestData: mdata, signature: sig, files: files, at: dir(m.build))
            state.pending = m.build
            save()
            setPhase(.ready, "Version \(m.version) is ready")
            report?(["build": m.build, "version": m.version, "shell": Self.shellVersion, "state": "downloaded"])
        } catch let e as APIError {
            setPhase(.failed, e.message)
        } catch {
            setPhase(.failed, error.localizedDescription)
        }
        return statusDict
    }

    private func refuse(_ build: Int?, _ why: String) -> APIError {
        report?(["build": build ?? 0, "shell": Self.shellVersion, "state": "rejected", "why": why])
        return APIError(status: 0, message: "Refused an update: \(why).")
    }

    private func setPhase(_ p: Phase, _ m: String) { phase = p; message = m }

    /// Writes a bundle to a temporary folder, checking every file against the manifest, then moves it into place.
    private func install(manifest m: Manifest, manifestData: Data, signature: Data?, files: [String: String], at dest: URL) throws {
        guard m.files["index.html"] != nil else { throw APIError(status: 0, message: "The bundle has no index.html") }
        guard Set(files.keys) == Set(m.files.keys) else { throw APIError(status: 0, message: "The bundle's files don't match its manifest") }
        let fm = FileManager.default
        let tmp = root.appending(path: "builds/.tmp-\(UUID().uuidString)")
        try fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tmp) }
        var total = 0
        for (path, b64) in files {
            guard Self.safe(path), let data = Data(base64Encoded: b64) else { throw APIError(status: 0, message: "Bad file in the bundle: \(path)") }
            total += data.count
            guard total <= Self.maxBytes else { throw APIError(status: 0, message: "The bundle is too big") }
            let hash = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            guard hash == m.files[path] else { throw APIError(status: 0, message: "\(path) doesn't match the signed manifest") }
            let url = tmp.appending(path: path)
            try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try data.write(to: url)
        }
        try manifestData.write(to: tmp.appending(path: ".manifest.json"))
        if let signature { try signature.write(to: tmp.appending(path: ".signature")) }
        try? fm.removeItem(at: dest)
        try fm.moveItem(at: tmp, to: dest)
        pruneOld(also: m.build)
    }

    private func readManifest(_ d: URL) -> Manifest? {
        guard let data = try? Data(contentsOf: d.appending(path: ".manifest.json")) else { return nil }
        return try? JSONDecoder().decode(Manifest.self, from: data)
    }

    static func safe(_ path: String) -> Bool {
        guard !path.isEmpty, !path.hasPrefix("/"), !path.hasPrefix("."), path.count < 200 else { return false }
        let ok = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-./")
        guard path.unicodeScalars.allSatisfy(ok.contains) else { return false }
        return !path.split(separator: "/").contains { $0 == ".." || $0 == "." || $0.isEmpty }
    }

    /// Keeps the running, previous, pending and built-in versions; removes the rest.
    private func pruneOld(also: Int) {
        let keep = Set([state.active, state.previous, state.pending, state.trial, factory?.build, manifest?.build, also].compactMap { $0 }.map(String.init))
        let builds = root.appending(path: "builds")
        for name in (try? FileManager.default.contentsOfDirectory(atPath: builds.path())) ?? [] where !name.hasPrefix(".") && !keep.contains(name) {
            if Int(name) != nil { try? FileManager.default.removeItem(at: builds.appending(path: name)) }
        }
    }

    /// The file for a path in the running bundle (never outside it).
    func file(for path: String) -> URL? {
        guard let directory else { return nil }
        var p = path
        while p.hasPrefix("/") { p.removeFirst() }
        if p.isEmpty { p = "index.html" }
        guard Self.safe(p), manifest?.files[p] != nil else { return nil }
        return directory.appending(path: p)
    }
}
