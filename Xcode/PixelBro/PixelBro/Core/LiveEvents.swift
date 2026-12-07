import Foundation

/// The server's WebSocket (/ws): chat messages, streamed replies, job progress, gallery and task updates, telemetry,
/// and jobs the Mac gives this phone. Reconnects by itself, signing back in with the device key when needed.
final class LiveEvents {
    nonisolated struct Envelope: Decodable { let type: String; let data: JSONValue? }

    private let api: APIClient
    private var task: URLSessionWebSocketTask?
    private var loop: Task<Void, Never>?
    private var pinger: Task<Void, Never>?
    private(set) var connected = false
    var onEvent: ((String, JSONValue?) -> Void)?
    var onState: ((Bool) -> Void)?

    init(api: APIClient) { self.api = api }

    func start() {
        guard loop == nil else { return }
        loop = Task { [weak self] in await self?.run() }
    }

    func stop() {
        loop?.cancel(); loop = nil
        pinger?.cancel(); pinger = nil
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        setConnected(false)
    }

    /// Sends a JSON action (ping, phone_worker).
    func send(_ object: [String: Any]) {
        guard let task, let data = try? JSONSerialization.data(withJSONObject: object),
              let text = String(data: data, encoding: .utf8) else { return }
        task.send(.string(text)) { _ in }
    }

    private func setConnected(_ on: Bool) {
        guard connected != on else { return }
        connected = on
        onState?(on)
    }

    private func run() async {
        var backoff: UInt64 = 1
        while !Task.isCancelled {
            // A cheap authenticated call first: it renews an expired session cookie (key login) before the
            // handshake, which can't do that itself
            _ = try? await api.request("/api/v1/session-context", timeout: 15)
            var req = URLRequest(url: api.webSocketURL)
            req.setValue(api.userAgent, forHTTPHeaderField: "User-Agent")
            if let cookie = api.identity.cookieHeader() { req.setValue(cookie, forHTTPHeaderField: "Cookie") }
            let t = api.session.webSocketTask(with: req)
            task = t
            t.resume()
            startPinging()
            var gotAny = false
            do {
                while !Task.isCancelled {
                    let msg = try await t.receive()
                    gotAny = true
                    setConnected(true)
                    backoff = 1
                    let data: Data?
                    switch msg {
                    case .string(let s): data = s.data(using: .utf8)
                    case .data(let d): data = d
                    @unknown default: data = nil
                    }
                    if let data, let env = try? JSONDecoder.pixelbro.decode(Envelope.self, from: data) {
                        onEvent?(env.type, env.data)
                    }
                }
            } catch {
                // dropped: reconnect below
            }
            pinger?.cancel()
            setConnected(false)
            if !gotAny { _ = await api.refreshSession() }
            try? await Task.sleep(nanoseconds: backoff * 1_000_000_000)
            backoff = min(backoff * 2, 30)
        }
    }

    private func startPinging() {
        pinger?.cancel()
        pinger = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 25_000_000_000)
                self?.send(["action": "ping"])
            }
        }
    }
}

extension JSONValue {
    /// Decodes this value as a model type.
    func decode<T: Decodable>(_ type: T.Type) -> T? {
        guard let data = try? JSONEncoder().encode(self) else { return nil }
        return try? JSONDecoder.pixelbro.decode(T.self, from: data)
    }
}
