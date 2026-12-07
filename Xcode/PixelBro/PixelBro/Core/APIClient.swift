import Foundation
import Observation

nonisolated struct APIError: LocalizedError {
    let status: Int
    let message: String
    var errorDescription: String? { message }
    var isAuth: Bool { status == 401 || status == 403 }
}

/// Every certificate must be the real (Let's Encrypt) one for the Mac's public name, even when the app connects to the
/// Mac's local address at home: the chain is checked against that name, not against the IP address in the URL.
nonisolated final class PinnedTrust: NSObject, URLSessionDelegate, URLSessionTaskDelegate, @unchecked Sendable {
    let hostname: String

    init(hostname: String) { self.hostname = hostname }

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        evaluate(challenge, completionHandler)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        evaluate(challenge, completionHandler)
    }

    private func evaluate(_ challenge: URLAuthenticationChallenge,
                          _ done: (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            done(.performDefaultHandling, nil)
            return
        }
        SecTrustSetPolicies(trust, SecPolicyCreateSSL(true, hostname as CFString))
        var error: CFError?
        if SecTrustEvaluateWithError(trust, &error) {
            done(.useCredential, URLCredential(trust: trust))
        } else {
            done(.cancelAuthenticationChallenge, nil)
        }
    }
}

/// Talks to the PixelBro server on the Mac.
@Observable
final class APIClient {
    static let defaultRemote: URL = {
        if let raw = Bundle.main.object(forInfoDictionaryKey: "PixelBroDefaultRemote") as? String,
           let u = URL(string: raw), !raw.isEmpty {
            return u
        }
        return URL(string: "https://your-server.example:6969")!
    }()

    let identity = DeviceIdentity.shared
    let locator: HostLocator
    private(set) var session: URLSession
    private var trust: PinnedTrust
    private var localFailedUntil = Date.distantPast
    private var refreshing: Task<Bool, Never>?
    private var keyRejections = 0
    /// Called when the Mac rejects this device's signed login twice in a row (it was removed, or the key changed).
    var onRevoked: (() -> Void)?
    let userAgent: String

    var remoteBase: URL {
        didSet { rebuildSession() }
    }

    /// Whether the last request went to the Mac's local address (true) or through the internet (false).
    private(set) var lastWasLocal = false

    init(locator: HostLocator) {
        self.locator = locator
        let saved = UserDefaults.standard.string(forKey: "remoteBase").flatMap(URL.init(string:))
        remoteBase = saved ?? APIClient.defaultRemote
        // The Mac binds each login to a device family by User-Agent: this has to say iPhone
        userAgent = "PixelBro-iOS/1.0 (iPhone; iOS \(ProcessInfo.processInfo.operatingSystemVersion.majorVersion))"
        let pinned = PinnedTrust(hostname: (saved ?? APIClient.defaultRemote).host() ?? "your-server.example")
        trust = pinned
        session = APIClient.makeSession(pinned)
    }

    private static func makeSession(_ trust: PinnedTrust) -> URLSession {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = nil
        cfg.httpShouldSetCookies = false
        cfg.httpCookieAcceptPolicy = .never
        cfg.timeoutIntervalForRequest = 300
        cfg.timeoutIntervalForResource = 1800
        cfg.waitsForConnectivity = false
        cfg.urlCache = nil
        return URLSession(configuration: cfg, delegate: trust, delegateQueue: nil)
    }

    private func rebuildSession() {
        UserDefaults.standard.set(remoteBase.absoluteString, forKey: "remoteBase")
        trust = PinnedTrust(hostname: remoteBase.host() ?? "your-server.example")
        session.invalidateAndCancel()
        session = APIClient.makeSession(trust)
        streamSession?.invalidateAndCancel()
        streamSession = nil
    }

    /// For sound and video PixelOS apps play (a live radio station never ends): the same pinned trust, no 30-minute cap.
    private var streamSession: URLSession?

    /// A GET whose body is read as it arrives (backend/pixelnet.py streams media through the server).
    func stream(_ path: String, headers: [String: String] = [:]) async throws -> (URLSession.AsyncBytes, HTTPURLResponse) {
        if streamSession == nil {
            let cfg = URLSessionConfiguration.default
            cfg.httpCookieStorage = nil
            cfg.httpShouldSetCookies = false
            cfg.httpCookieAcceptPolicy = .never
            cfg.timeoutIntervalForRequest = 60
            cfg.timeoutIntervalForResource = 6 * 3600
            cfg.urlCache = nil
            streamSession = URLSession(configuration: cfg, delegate: trust, delegateQueue: nil)
        }
        var req = try build(base, path: path, method: "GET", query: [:], json: nil, body: nil, contentType: nil, timeout: 60)
        for (k, v) in headers { req.setValue(v, forHTTPHeaderField: k) }
        let (bytes, response) = try await streamSession!.bytes(for: req)
        guard let http = response as? HTTPURLResponse else { throw APIError(status: 0, message: "No response") }
        return (bytes, http)
    }

    /// The local address when the Mac was found on this network and hasn't just failed, else the public one.
    var base: URL {
        if let local = locator.localBase, Date() > localFailedUntil { return local }
        return remoteBase
    }

    var webSocketURL: URL {
        var c = URLComponents(url: base, resolvingAgainstBaseURL: false)!
        c.scheme = "wss"
        c.path = "/ws"
        return c.url!
    }

    // MARK: Requests

    func request(_ path: String, method: String = "GET", query: [String: String] = [:], json: Any? = nil,
                 body: Data? = nil, contentType: String? = nil, timeout: TimeInterval = 60) async throws -> Data {
        try await send(path: path, method: method, query: query, json: json, body: body, contentType: contentType,
                       timeout: timeout, allowRefresh: true)
    }

    private func build(_ root: URL, path: String, method: String, query: [String: String], json: Any?, body: Data?,
                       contentType: String?, timeout: TimeInterval) throws -> URLRequest {
        var comps = URLComponents(url: root, resolvingAgainstBaseURL: false)!
        // `path` is percent-encoded (it may come straight from the web app's request) and may carry a query
        let parts = path.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        let rawPath = String(parts[0])
        comps.path = rawPath.removingPercentEncoding ?? rawPath
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&=+?#")
        let extra = query.sorted { $0.key < $1.key }.map {
            "\($0.key.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")=\($0.value.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")"
        }
        var given = parts.count > 1 ? String(parts[1]) : ""
        // Keep the page's query only if it's validly encoded (the setter below would trap otherwise)
        if !given.isEmpty, URLComponents(string: "?" + given) == nil { given = "" }
        let q = ([given] + extra).filter { !$0.isEmpty }.joined(separator: "&")
        comps.percentEncodedQuery = q.isEmpty ? nil : q
        var req = URLRequest(url: comps.url!, timeoutInterval: timeout)
        req.httpMethod = method
        req.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        if let cookie = identity.cookieHeader() { req.setValue(cookie, forHTTPHeaderField: "Cookie") }
        if let json {
            req.httpBody = try JSONSerialization.data(withJSONObject: json)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        } else if let body {
            req.httpBody = body
            if let contentType { req.setValue(contentType, forHTTPHeaderField: "Content-Type") }
        }
        return req
    }

    /// One request with session renewal and the home/away fallback. Doesn't throw on HTTP errors.
    func raw(_ path: String, method: String = "GET", query: [String: String] = [:], json: Any? = nil, body: Data? = nil,
             contentType: String? = nil, headers: [String: String] = [:], timeout: TimeInterval = 60) async throws -> (Data, HTTPURLResponse) {
        try await exchange(path: path, method: method, query: query, json: json, body: body, contentType: contentType,
                           headers: headers, timeout: timeout, allowRefresh: true)
    }

    private func exchange(path: String, method: String, query: [String: String], json: Any?, body: Data?,
                          contentType: String?, headers: [String: String] = [:], timeout: TimeInterval,
                          allowRefresh: Bool) async throws -> (Data, HTTPURLResponse) {
        let root = base
        let local = root != remoteBase
        var req = try build(root, path: path, method: method, query: query, json: json, body: body,
                            contentType: contentType, timeout: timeout)
        for (k, v) in headers { req.setValue(v, forHTTPHeaderField: k) }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: req)
        } catch {
            if local, (error as? URLError)?.code != .cancelled {
                // The local address stopped answering (left home?): use the public one for a while
                localFailedUntil = Date().addingTimeInterval(120)
                return try await exchange(path: path, method: method, query: query, json: json, body: body,
                                          contentType: contentType, headers: headers, timeout: timeout, allowRefresh: allowRefresh)
            }
            throw error
        }
        lastWasLocal = local
        guard let http = response as? HTTPURLResponse else { throw APIError(status: 0, message: "No response") }
        identity.absorb(http)
        if (http.statusCode == 401 || http.statusCode == 403), allowRefresh, identity.isPaired, !path.hasPrefix("/api/v1/auth/") {
            if await refreshSession() {
                return try await exchange(path: path, method: method, query: query, json: json, body: body,
                                          contentType: contentType, headers: headers, timeout: timeout, allowRefresh: false)
            }
        }
        return (data, http)
    }

    private func send(path: String, method: String, query: [String: String], json: Any?, body: Data?,
                      contentType: String?, timeout: TimeInterval, allowRefresh: Bool) async throws -> Data {
        let (data, http) = try await exchange(path: path, method: method, query: query, json: json, body: body,
                                              contentType: contentType, timeout: timeout, allowRefresh: allowRefresh)
        guard (200..<300).contains(http.statusCode) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw APIError(status: http.statusCode, message: detail ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode))
        }
        return data
    }

    func get<T: Decodable>(_ path: String, query: [String: String] = [:], as type: T.Type = T.self) async throws -> T {
        try JSONDecoder.pixelbro.decode(T.self, from: try await request(path, query: query))
    }

    func post<T: Decodable>(_ path: String, json: Any = [String: Any](), method: String = "POST", timeout: TimeInterval = 60,
                            as type: T.Type = T.self) async throws -> T {
        try JSONDecoder.pixelbro.decode(T.self, from: try await request(path, method: method, json: json, timeout: timeout))
    }

    @discardableResult
    func send(_ path: String, method: String = "POST", json: Any? = nil) async throws -> Data {
        try await request(path, method: method, json: json ?? [String: Any]())
    }

    // MARK: Pairing and the device key

    nonisolated struct PairResult: Decodable {
        struct Device: Decodable { let device_id: String?; let device_name: String?; let key_bound: Bool? }
        let ok: Bool?
        let device: Device?
    }

    func pair(code: String, deviceName: String) async throws {
        let data = try await send(path: "/api/v1/auth/pair", method: "POST", query: [:], json: [
            "code": code.trimmingCharacters(in: .whitespacesAndNewlines),
            "device_name": deviceName,
            "public_key": identity.publicKeySPKI,
        ], body: nil, contentType: nil, timeout: 30, allowRefresh: false)
        let res = try JSONDecoder.pixelbro.decode(PairResult.self, from: data)
        guard let id = res.device?.device_id else { throw APIError(status: 0, message: "PixelBro didn't confirm the pairing.") }
        identity.deviceId = id
    }

    /// Signs a one-time challenge with the device key to get a fresh session cookie (they last only minutes).
    func refreshSession() async -> Bool {
        if let refreshing { return await refreshing.value }
        let task = Task<Bool, Never> { [weak self] in
            guard let self, let id = self.identity.deviceId else { return false }
            do {
                let c = try JSONSerialization.jsonObject(with: try await self.send(
                    path: "/api/v1/auth/challenge", method: "POST", query: [:], json: ["device_id": id], body: nil,
                    contentType: nil, timeout: 20, allowRefresh: false)) as? [String: Any]
                guard let nonce = c?["nonce"] as? String else { return false }
                do {
                    _ = try await self.send(path: "/api/v1/auth/key-login", method: "POST", query: [:], json: [
                        "device_id": id, "nonce": nonce, "signature": try self.identity.sign(nonce),
                    ], body: nil, contentType: nil, timeout: 20, allowRefresh: false)
                } catch let e as APIError where e.status == 401 {
                    // A fresh nonce was just issued, so a 401 here means the Mac doesn't accept this key
                    self.keyRejections += 1
                    if self.keyRejections >= 2 { self.keyRejections = 0; self.onRevoked?() }
                    return false
                }
                self.keyRejections = 0
                return true
            } catch {
                return false
            }
        }
        refreshing = task
        let ok = await task.value
        refreshing = nil
        return ok
    }

    // MARK: Files

    /// Uploads a file to the Mac's library; returns the Mac's JSON answer ({"file": …}).
    func upload(_ data: Data, filename: String, mime: String, chatId: String, deviceText: String? = nil) async throws -> Data {
        let boundary = "pixelbro-\(UUID().uuidString)"
        var body = Data()
        func field(_ name: String, _ value: String) {
            body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n".data(using: .utf8)!)
        }
        field("chat_id", chatId)
        if let deviceText, !deviceText.isEmpty { field("device_text", String(deviceText.prefix(20000))) }
        let safeName = filename.replacingOccurrences(of: "\"", with: "")
        body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(safeName)\"\r\nContent-Type: \(mime)\r\n\r\n".data(using: .utf8)!)
        body.append(data)
        body.append("\r\n--\(boundary)--\r\n".data(using: .utf8)!)
        return try await request("/api/v1/uploads", method: "POST", body: body,
                                 contentType: "multipart/form-data; boundary=\(boundary)", timeout: 600)
    }

    /// Downloads a file the Mac serves (generated images, songs, videos) into the app's cache and returns its local URL.
    func cachedFile(_ path: String) async throws -> URL {
        // Library files are served at /api/v1/library/<id.ext>/content: keep <id.ext> so players see the extension
        let parts = path.split(separator: "?")[0].split(separator: "/").map(String.init)
        var name = parts.last ?? UUID().uuidString
        if (name == "content" || name == "poster"), parts.count >= 2 {
            let id = parts[parts.count - 2]
            name = name == "poster" ? "\(id)_poster.jpg" : id
        }
        let dir = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appending(path: "media")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appending(path: name)
        if FileManager.default.fileExists(atPath: dest.path()) { return dest }
        let data = try await request(path, timeout: 600)
        try data.write(to: dest, options: .atomic)
        return dest
    }
}

extension JSONDecoder {
    static let pixelbro: JSONDecoder = JSONDecoder()
}
