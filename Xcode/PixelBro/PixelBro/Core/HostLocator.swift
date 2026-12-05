import Foundation
import Network
import Observation

/// Finds the Mac on the home network (it advertises `_pixelbro._tcp` over Bonjour) and resolves it to an IPv4 address.
/// The app connects there directly at home, still checking the real pixelbro.duckdns.org certificate, and goes through
/// pixelbro.duckdns.org when the Mac isn't on the local network.
@Observable
final class HostLocator {
    private(set) var localBase: URL?
    private(set) var searching = false

    private var browser: NWBrowser?
    private var resolver: NWConnection?

    func start() {
        guard browser == nil else { return }
        let params = NWParameters.tcp
        params.includePeerToPeer = false
        let b = NWBrowser(for: .bonjour(type: "_pixelbro._tcp", domain: nil), using: params)
        b.browseResultsChangedHandler = { [weak self] results, _ in
            #if DEBUG
            print("[bonjour] results:", results.map { "\($0.endpoint)" })
            #endif
            let first = results.first(where: {
                if case .service = $0.endpoint { return true }
                return false
            })
            Task { @MainActor in
                guard let self else { return }
                if let first { self.resolve(first.endpoint) } else { self.localBase = nil }
            }
        }
        b.stateUpdateHandler = { [weak self] state in
            #if DEBUG
            print("[bonjour] browser state:", state)
            #endif
            Task { @MainActor in
                guard let self else { return }
                switch state {
                case .failed, .cancelled:
                    self.searching = false
                    self.browser = nil
                case .ready:
                    self.searching = true
                default: break
                }
            }
        }
        browser = b
        searching = true
        b.start(queue: .main)
    }

    func stop() {
        browser?.cancel()
        browser = nil
        resolver?.cancel()
        resolver = nil
        searching = false
    }

    /// Re-browses (after the network changes: home Wi-Fi joined or left).
    func restart() {
        stop()
        localBase = nil
        start()
    }

    private func resolve(_ endpoint: NWEndpoint) {
        resolver?.cancel()
        let params = NWParameters.tcp
        if let ip = params.defaultProtocolStack.internetProtocol as? NWProtocolIP.Options {
            ip.version = .v4  // a plain IPv4 address makes a clean https:// URL (no IPv6 scope ids)
        }
        let conn = NWConnection(to: endpoint, using: params)
        conn.stateUpdateHandler = { [weak self, weak conn] state in
            guard let conn else { return }
            #if DEBUG
            print("[bonjour] resolve state:", state, conn.currentPath?.remoteEndpoint.map { "\($0)" } ?? "-")
            #endif
            switch state {
            case .ready:
                var url: URL?
                if case .hostPort(let host, let port)? = conn.currentPath?.remoteEndpoint {
                    let h: String
                    switch host {
                    case .ipv4(let a): h = "\(a)".split(separator: "%").first.map(String.init) ?? ""  // drop the "%en0" interface
                    case .name(let n, _): h = n
                    default: h = ""
                    }
                    if !h.isEmpty { url = URL(string: "https://\(h):\(port.rawValue)") }
                }
                conn.cancel()
                Task { @MainActor in self?.localBase = url }
            case .failed, .cancelled:
                conn.cancel()
            default: break
            }
        }
        resolver = conn
        conn.start(queue: .main)
    }
}
