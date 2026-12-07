import Foundation
import Observation

/// Takes jobs from the Mac while the app is open (iOS pauses it in the background): reading the text in the owner's
/// pictures (OCR) and answering their chats with the on-device model when the Mac is too busy. The Mac only ever
/// sends this phone its own owner's pictures and chats.
@Observable
final class PhoneWorker {
    private let api: APIClient
    private let ai: PhoneAI
    private let images: PhoneImages
    private(set) var accepted = false
    private(set) var jobsDone = 0
    private(set) var current: String?
    private(set) var lastError: String?
    /// Called when the status above changes (the shell passes it on to the page)
    var onUpdate: (() -> Void)?

    var enabled: Bool {
        didSet { UserDefaults.standard.set(enabled, forKey: "helpTheMac") }
    }

    init(api: APIClient, ai: PhoneAI, images: PhoneImages) {
        self.api = api
        self.ai = ai
        self.images = images
        enabled = UserDefaults.standard.object(forKey: "helpTheMac") as? Bool ?? true
    }

    var caps: [String] {
        var c = ["ocr"]
        if ai.isAvailable { c.append("chat") }
        if images.ready != nil { c.append("image") }
        return c
    }

    /// The WebSocket message that offers (or withdraws) help.
    var hello: [String: Any] {
        ["action": "phone_worker", "enabled": enabled, "caps": caps, "model": ai.isAvailable ? "Apple on-device model" : "Vision OCR",
         "image_model": images.ready?.name ?? ""]
    }

    func confirmed(_ on: Bool) { accepted = on; onUpdate?() }

    func handle(_ data: JSONValue?) {
        guard enabled, let job = data?.object, let id = job["job_id"]?.string, let kind = job["kind"]?.string else { return }
        Task { await run(id: id, kind: kind, job: job) }
    }

    private func run(id: String, kind: String, job: [String: JSONValue]) async {
        current = kind == "ocr" ? "Reading a picture" : kind == "image" ? "Drawing a picture" : "Answering a chat"
        onUpdate?()
        defer { current = nil; onUpdate?() }
        var result: [String: Any]
        do {
            switch kind {
            case "ocr":
                let input = try await api.request("/api/v1/phone/jobs/\(id)/input", timeout: 120)
                let text = await PhotoProcessor.recognizeText(in: input)
                result = ["ok": true, "text": text]
            case "chat":
                guard ai.isAvailable else { throw APIError(status: 0, message: "The on-device model isn't available") }
                let system = job["system"]?.string ?? PhoneAI.persona
                var turns: [PhoneAI.Turn] = (job["messages"]?.array ?? []).compactMap {
                    guard let r = $0["role"]?.string, let c = $0["content"]?.string else { return nil }
                    return PhoneAI.Turn(role: r, content: c)
                }
                let latest = turns.popLast()?.content ?? ""
                let text = try await ai.reply(system: system, history: turns, latest: latest)
                result = ["ok": true, "text": text]
            case "image":
                let started = Date()
                let (png, model) = try await images.generate(prompt: job["prompt"]?.string ?? "",
                                                             negative: job["negative_prompt"]?.string ?? "",
                                                             steps: job["steps"]?.number.map { Int($0) },
                                                             prefer: job["prefer_model"]?.string)
                result = ["ok": true, "image": png.base64EncodedString(), "model": model.name,
                          "elapsed_sec": Date().timeIntervalSince(started)]
            default:
                result = ["ok": false, "error": "This phone doesn't do \(kind) jobs"]
            }
            jobsDone += 1
            lastError = nil
        } catch {
            result = ["ok": false, "error": error.localizedDescription]
            lastError = error.localizedDescription
        }
        _ = try? await api.send("/api/v1/phone/jobs/\(id)/result", json: result)
    }
}
