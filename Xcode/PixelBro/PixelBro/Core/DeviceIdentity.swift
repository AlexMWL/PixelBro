import CryptoKit
import Foundation

/// This iPhone's identity with PixelBro: a P-256 signing key (in the Secure Enclave on a real phone, so it can never
/// be copied off the device), the device id the Mac gave it when it paired, and its session cookies.
///
/// The Mac binds the pairing to the public key. Its session cookie lasts only minutes; to keep going the app signs a
/// one-time challenge with the private key (`/api/v1/auth/key-login`), exactly like the web app's WebCrypto key.
final class DeviceIdentity {
    static let shared = DeviceIdentity()

    private enum K {
        static let enclaveKey = "device.key.enclave"
        static let softwareKey = "device.key.software"
        static let deviceId = "device.id"
        static let cookies = "session.cookies"
    }

    private let lock = NSLock()
    private var cachedCookies: [String: String]?

    // MARK: Signing key

    private enum Key {
        case enclave(SecureEnclave.P256.Signing.PrivateKey)
        case software(P256.Signing.PrivateKey)

        var publicKey: P256.Signing.PublicKey {
            switch self {
            case .enclave(let k): return k.publicKey
            case .software(let k): return k.publicKey
            }
        }

        func sign(_ data: Data) throws -> Data {
            switch self {
            case .enclave(let k): return try k.signature(for: data).rawRepresentation
            case .software(let k): return try k.signature(for: data).rawRepresentation
            }
        }
    }

    private lazy var key: Key = loadOrCreateKey()

    private func loadOrCreateKey() -> Key {
        if let blob = Keychain.data(K.enclaveKey),
           let k = try? SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: blob) {
            return .enclave(k)
        }
        if let blob = Keychain.data(K.softwareKey), let k = try? P256.Signing.PrivateKey(rawRepresentation: blob) {
            return .software(k)
        }
        // A real iPhone: the key is created inside the Secure Enclave and only an encrypted handle is stored.
        if SecureEnclave.isAvailable, let k = try? SecureEnclave.P256.Signing.PrivateKey() {
            Keychain.set(k.dataRepresentation, for: K.enclaveKey)
            return .enclave(k)
        }
        // The simulator has no Secure Enclave: a software key kept in the Keychain.
        let k = P256.Signing.PrivateKey()
        Keychain.set(k.rawRepresentation, for: K.softwareKey)
        return .software(k)
    }

    var usesSecureEnclave: Bool {
        if case .enclave = key { return true }
        return false
    }

    /// Base64 SubjectPublicKeyInfo (DER), the format the Mac expects at pairing.
    var publicKeySPKI: String { key.publicKey.derRepresentation.base64EncodedString() }

    /// ECDSA P-256 / SHA-256 signature, raw r||s (64 bytes), base64.
    func sign(_ message: String) throws -> String {
        try key.sign(Data(message.utf8)).base64EncodedString()
    }

    // MARK: Pairing state

    var deviceId: String? {
        get { Keychain.string(K.deviceId) }
        set { Keychain.set(newValue, for: K.deviceId) }
    }

    var isPaired: Bool { deviceId != nil }

    /// Forgets the pairing (and makes a fresh key, so the old pairing can never be used again).
    func reset() {
        deviceId = nil
        setCookies([:])
        Keychain.set(nil as Data?, for: K.enclaveKey)
        Keychain.set(nil as Data?, for: K.softwareKey)
        key = loadOrCreateKey()
    }

    // MARK: Cookies

    /// The app keeps the cookies itself (instead of URLSession's per-host cookie jar) so the same login works whether
    /// it reaches the Mac at home by its local address or away through the configured remote domain.
    func cookies() -> [String: String] {
        lock.lock(); defer { lock.unlock() }
        if let c = cachedCookies { return c }
        let c = Keychain.data(K.cookies).flatMap { try? JSONDecoder().decode([String: String].self, from: $0) } ?? [:]
        cachedCookies = c
        return c
    }

    func setCookies(_ c: [String: String]) {
        lock.lock(); defer { lock.unlock() }
        cachedCookies = c
        Keychain.set(try? JSONEncoder().encode(c), for: K.cookies)
    }

    func cookieHeader() -> String? {
        let c = cookies()
        guard !c.isEmpty else { return nil }
        return c.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: "; ")
    }

    /// Takes in Set-Cookie headers from a response (rotated session cookie, gate seal, or a deletion).
    func absorb(_ response: HTTPURLResponse) {
        guard let url = response.url else { return }
        var fields: [String: String] = [:]
        for (k, v) in response.allHeaderFields {
            if let k = k as? String, let v = v as? String { fields[k] = v }
        }
        let incoming = HTTPCookie.cookies(withResponseHeaderFields: fields, for: url)
        guard !incoming.isEmpty else { return }
        var c = cookies()
        for cookie in incoming {
            if let exp = cookie.expiresDate, exp < Date() || cookie.value.isEmpty {
                c.removeValue(forKey: cookie.name)
            } else {
                c[cookie.name] = cookie.value
            }
        }
        setCookies(c)
    }
}
