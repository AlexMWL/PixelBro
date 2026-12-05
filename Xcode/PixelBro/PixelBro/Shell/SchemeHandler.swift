import CryptoKit
import Foundation
import UniformTypeIdentifiers
import WebKit

/// Serves pixelbro-app://app:
///  - the running bundle's files (from WebAppStore),
///  - /api/… and /static/… forwarded to the Mac through APIClient (pinned certificate, device-key sessions, home or
///    away address), with generated media cached on the phone and served with byte ranges for seeking,
///  - /_native/upload: an upload the shell prepares first (HEIC to JPEG, on-phone text reading).
/// The page never talks to the network itself, so it never holds the session cookie.
final class AppSchemeHandler: NSObject, WKURLSchemeHandler {
    static let scheme = "pixelbro-app"
    static let host = "app"

    weak var shell: ShellModel?
    private var running: [ObjectIdentifier: Task<Void, Never>] = [:]
    private var stopped: Set<ObjectIdentifier> = []

    func webView(_ webView: WKWebView, start task: any WKURLSchemeTask) {
        let id = ObjectIdentifier(task)
        guard let url = task.request.url, url.host() == Self.host, let shell else {
            fail(task, 400, "Bad request")
            return
        }
        let path = url.path(percentEncoded: false)
        if path.hasPrefix("/api/") || path.hasPrefix("/static/") {
            running[id] = Task { await self.proxy(task, url: url, shell: shell); self.finish(id) }
        } else if path == "/_native/upload" {
            running[id] = Task { await self.upload(task, shell: shell); self.finish(id) }
        } else {
            serveBundle(task, path: path, shell: shell)
        }
    }

    func webView(_ webView: WKWebView, stop task: any WKURLSchemeTask) {
        let id = ObjectIdentifier(task)
        stopped.insert(id)
        running[id]?.cancel()
        running[id] = nil
    }

    private func finish(_ id: ObjectIdentifier) { running[id] = nil; stopped.remove(id) }

    // MARK: Responding (never to a task WebKit already stopped: that would crash)

    private func respond(_ task: any WKURLSchemeTask, status: Int, headers: [String: String], body: Data) {
        let id = ObjectIdentifier(task)
        guard !stopped.contains(id), let url = task.request.url else { return }
        var h = headers
        h["Content-Length"] = String(body.count)
        guard let res = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: h) else { return }
        task.didReceive(res)
        if !body.isEmpty { task.didReceive(body) }
        task.didFinish()
    }

    private func fail(_ task: any WKURLSchemeTask, _ status: Int, _ detail: String, offline: Bool = false) {
        var obj: [String: Any] = ["detail": detail]
        if offline { obj["offline"] = true }
        let body = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data()
        respond(task, status: status, headers: ["Content-Type": "application/json"], body: body)
    }

    static func mime(_ ext: String) -> String {
        switch ext.lowercased() {
        case "html": return "text/html; charset=utf-8"
        case "js", "mjs": return "text/javascript; charset=utf-8"
        case "css": return "text/css; charset=utf-8"
        case "json": return "application/json"
        case "svg": return "image/svg+xml"
        case "woff2": return "font/woff2"
        case "txt": return "text/plain; charset=utf-8"
        default: return UTType(filenameExtension: ext)?.preferredMIMEType ?? "application/octet-stream"
        }
    }

    // MARK: The bundle

    private func serveBundle(_ task: any WKURLSchemeTask, path: String, shell: ShellModel) {
        guard let file = shell.store.file(for: path), let data = try? Data(contentsOf: file) else {
            fail(task, 404, "Not found")
            return
        }
        respond(task, status: 200, headers: ["Content-Type": Self.mime(file.pathExtension), "Cache-Control": "no-store"], body: data)
    }

    // MARK: The Mac

    private static let mediaExt: Set<String> = ["png", "jpg", "jpeg", "webp", "gif", "heic", "mp3", "wav", "m4a", "aac", "flac", "ogg",
                                                "mp4", "mov", "m4v", "webm"]

    private func isMedia(_ path: String) -> Bool {
        let ext = (path as NSString).pathExtension.lowercased()
        if Self.mediaExt.contains(ext) { return true }
        return path.hasPrefix("/api/v1/library/") && (path.hasSuffix("/content") || path.hasSuffix("/poster"))
    }

    private func body(of request: URLRequest) -> Data? {
        if let b = request.httpBody { return b }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 64 * 1024)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n <= 0 { break }
            out.append(buf, count: n)
        }
        return out
    }

    private func proxy(_ task: any WKURLSchemeTask, url: URL, shell: ShellModel) async {
        let req = task.request
        let method = req.httpMethod ?? "GET"
        let path = url.path(percentEncoded: true) + (url.query(percentEncoded: true).map { "?\($0)" } ?? "")
        let plain = url.path(percentEncoded: false)
        if method == "GET", plain.hasPrefix("/api/v1/pixelos/net/"), plain.hasSuffix("/stream") {
            // Sound and video for a PixelOS app: passed on as it arrives (live radio never finishes downloading)
            await streamMedia(task, path: path, range: req.value(forHTTPHeaderField: "Range"), shell: shell)
            return
        }
        if method == "GET", isMedia(url.path(percentEncoded: false)) {
            await serveMedia(task, path: path, range: req.value(forHTTPHeaderField: "Range"), shell: shell)
            return
        }
        var headers: [String: String] = [:]
        if let accept = req.value(forHTTPHeaderField: "Accept") { headers["Accept"] = accept }
        do {
            let (data, http) = try await shell.api.raw(path, method: method, body: method == "GET" ? nil : body(of: req),
                                                       contentType: req.value(forHTTPHeaderField: "Content-Type"),
                                                       headers: headers, timeout: path.hasPrefix("/api/v1/chat") ? 600 : 300)
            if Task.isCancelled { return }
            shell.noteRequest()
            var out: [String: String] = ["Cache-Control": "no-store"]
            let type = http.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"
            out["Content-Type"] = type
            // Pages the Mac serves (PixelBro's games) run sandboxed: no access to this app or its storage
            if type.hasPrefix("text/html") { out["Content-Security-Policy"] = "sandbox allow-scripts allow-pointer-lock" }
            respond(task, status: http.statusCode, headers: out, body: data)
        } catch {
            if Task.isCancelled { return }
            fail(task, 502, "PixelBro can't be reached right now.", offline: true)
        }
    }

    private static var mediaDir: URL = {
        let d = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appending(path: "media")
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }()

    static func cacheURL(for path: String) -> URL {
        let hash = SHA256.hash(data: Data(path.utf8)).prefix(16).map { String(format: "%02x", $0) }.joined()
        var ext = (path.split(separator: "?")[0] as NSString).pathExtension
        if ext.isEmpty { ext = path.contains("/poster") ? "jpg" : "bin" }
        return mediaDir.appending(path: "\(hash).\(ext)")
    }

    private var inflight: [String: Task<(URL, String)?, Never>] = [:]

    /// Downloads a media file once into the cache (shared by concurrent requests); returns its file and type.
    func cachedMedia(_ path: String, shell: ShellModel) async -> (URL, String)? {
        let dest = Self.cacheURL(for: path)
        let typeFile = dest.appendingPathExtension("type")
        if FileManager.default.fileExists(atPath: dest.path()) {
            return (dest, (try? String(contentsOf: typeFile, encoding: .utf8)) ?? Self.mime(dest.pathExtension))
        }
        if let t = inflight[path] { return await t.value }
        let t = Task<(URL, String)?, Never> {
            guard let (data, http) = try? await shell.api.raw(path, timeout: 900), http.statusCode == 200 else { return nil }
            let type = http.value(forHTTPHeaderField: "Content-Type") ?? Self.mime(dest.pathExtension)
            try? data.write(to: dest, options: .atomic)
            try? type.write(to: typeFile, atomically: true, encoding: .utf8)
            return (dest, type)
        }
        inflight[path] = t
        let out = await t.value
        inflight[path] = nil
        return out
    }

    private func serveMedia(_ task: any WKURLSchemeTask, path: String, range: String?, shell: ShellModel) async {
        guard let (file, type) = await cachedMedia(path, shell: shell) else {
            if !Task.isCancelled { fail(task, 404, "Couldn't load that file from PixelBro.") }
            return
        }
        if Task.isCancelled { return }
        guard let handle = try? FileHandle(forReadingFrom: file) else { fail(task, 500, "Cache error"); return }
        defer { try? handle.close() }
        let size = Int((try? FileManager.default.attributesOfItem(atPath: file.path())[.size] as? NSNumber)?.intValue ?? 0)
        var headers = ["Content-Type": type, "Accept-Ranges": "bytes", "Cache-Control": "no-store"]
        if let range, range.hasPrefix("bytes="), size > 0 {
            let parts = range.dropFirst(6).split(separator: "-", omittingEmptySubsequences: false)
            var start = Int(parts.first ?? "") ?? 0
            var end = parts.count > 1 ? (Int(parts[1]) ?? size - 1) : size - 1
            if parts.first?.isEmpty == true, let suffix = Int(parts.count > 1 ? parts[1] : "") { start = max(0, size - suffix); end = size - 1 }
            end = min(end, size - 1)
            guard start <= end else {
                respond(task, status: 416, headers: ["Content-Range": "bytes */\(size)"], body: Data())
                return
            }
            try? handle.seek(toOffset: UInt64(start))
            let data = (try? handle.read(upToCount: end - start + 1)) ?? Data()
            headers["Content-Range"] = "bytes \(start)-\(start + data.count - 1)/\(size)"
            respond(task, status: 206, headers: headers, body: data)
        } else {
            respond(task, status: 200, headers: headers, body: (try? handle.readToEnd()) ?? Data())
        }
    }

    // MARK: Streams (PixelOS apps' radio, music and video)

    /// Reads a body off the main actor and hands it on in chunks: about 16 KB, or whatever arrived in the last quarter
    /// second, so a low-bitrate station starts quickly.
    nonisolated private static func chunks(_ bytes: URLSession.AsyncBytes) -> AsyncThrowingStream<Data, Error> {
        AsyncThrowingStream { cont in
            let reader = Task.detached {
                do {
                    var buf = Data()
                    buf.reserveCapacity(16384)
                    var last = Date()
                    var n = 0
                    for try await b in bytes {
                        buf.append(b)
                        n += 1
                        if buf.count >= 16384 || (n & 1023 == 0 && Date().timeIntervalSince(last) > 0.25) {
                            cont.yield(buf)
                            buf = Data()
                            buf.reserveCapacity(16384)
                            last = Date()
                        }
                    }
                    if !buf.isEmpty { cont.yield(buf) }
                    cont.finish()
                } catch {
                    cont.finish(throwing: error)
                }
            }
            cont.onTermination = { _ in reader.cancel() }
        }
    }

    private func streamMedia(_ task: any WKURLSchemeTask, path: String, range: String?, shell: ShellModel) async {
        let id = ObjectIdentifier(task)
        var headers: [String: String] = [:]
        if let range { headers["Range"] = range }
        var started = false
        do {
            let (bytes, http) = try await shell.api.stream(path, headers: headers)
            if Task.isCancelled || stopped.contains(id) { return }
            guard let url = task.request.url else { return }
            var h = ["Cache-Control": "no-store", "Content-Type": http.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"]
            for k in ["Content-Range", "Accept-Ranges", "Content-Length"] {
                if let v = http.value(forHTTPHeaderField: k) { h[k] = v }
            }
            guard let res = HTTPURLResponse(url: url, statusCode: http.statusCode, httpVersion: "HTTP/1.1", headerFields: h) else { return }
            task.didReceive(res)
            started = true
            shell.noteRequest()
            for try await chunk in Self.chunks(bytes) {
                if Task.isCancelled || stopped.contains(id) { return }
                task.didReceive(chunk)
            }
            if Task.isCancelled || stopped.contains(id) { return }
            task.didFinish()
        } catch {
            if Task.isCancelled || stopped.contains(id) { return }
            if started { task.didFailWithError(error) } else { fail(task, 502, "Couldn't play that stream.") }
        }
    }

    // MARK: Uploads (prepared on the phone)

    private func upload(_ task: any WKURLSchemeTask, shell: ShellModel) async {
        let req = task.request
        guard let data = body(of: req), !data.isEmpty else { fail(task, 400, "The file was empty."); return }
        let name = (req.value(forHTTPHeaderField: "X-Filename")?.removingPercentEncoding ?? "file")
            .replacingOccurrences(of: "/", with: "_")
        let chat = req.value(forHTTPHeaderField: "X-Chat-Id") ?? ""
        var mime = req.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"
        if mime == "application/octet-stream", let t = UTType(filenameExtension: (name as NSString).pathExtension)?.preferredMIMEType { mime = t }
        do {
            let out: Data
            if mime.hasPrefix("image/"), let prepared = await PhotoProcessor.prepare(data, filename: name, readText: shell.processPhotos) {
                out = try await shell.api.upload(prepared.data, filename: prepared.filename, mime: prepared.mime, chatId: chat,
                                                 deviceText: prepared.deviceText)
            } else {
                out = try await shell.api.upload(data, filename: name, mime: mime, chatId: chat)
            }
            if Task.isCancelled { return }
            respond(task, status: 200, headers: ["Content-Type": "application/json"], body: out)
        } catch let e as APIError {
            fail(task, e.status == 0 ? 500 : e.status, e.message)
        } catch {
            fail(task, 502, error.localizedDescription, offline: true)
        }
    }
}
