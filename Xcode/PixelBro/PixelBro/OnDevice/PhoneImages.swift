import CoreML
import Foundation
import Observation
import UIKit

/// Pictures drawn on this iPhone with a Core ML Stable Diffusion model (Apple's ml-stable-diffusion, vendored in
/// Vendor/StableDiffusion). The models come from a small library of Apple's own compiled iPhone builds on Hugging Face,
/// downloaded file by file into Application Support (kept out of iCloud backups). Used for picture jobs the Mac hands
/// to the phone while it and the GPU helpers are busy, and for the page's own "make it on this iPhone".
@Observable
final class PhoneImages {
    struct Model: Sendable {
        let id: String
        let name: String
        let detail: String
        let repo: String
        let folder: String
        let approxBytes: Int64
        let xl: Bool
        let resolution: Int
        let steps: Int
    }

    /// Only the builds listed here: the downloader refuses anything else. Apple's own, plus Realistic Vision 5.1 (an
    /// SD 1.5 photoreal fine-tune that also draws adult nudity correctly, which the base models were trained to avoid),
    /// converted to Core ML by TokForge with Apple's ml-stable-diffusion tools.
    static let catalog: [Model] = [
        Model(id: "sd21-base", name: "Stable Diffusion 2.1",
              detail: "Quick sketches and simple scenes. 512 × 512, about 15–30 s on a recent iPhone.",
              repo: "apple/coreml-stable-diffusion-2-1-base-palettized", folder: "split_einsum_v2/compiled",
              approxBytes: 1_050_000_000, xl: false, resolution: 512, steps: 20),
        Model(id: "sdxl-ios", name: "Stable Diffusion XL",
              detail: "Much more detailed and realistic. 768 × 768, about a minute on an iPhone 15 Pro or newer.",
              repo: "apple/coreml-stable-diffusion-xl-base-ios", folder: "coreml-stable-diffusion-xl-base-ios_split_einsum_compiled",
              approxBytes: 3_053_000_000, xl: true, resolution: 768, steps: 20),
        Model(id: "rv51", name: "Realistic Vision 5.1 (adult)",
              detail: "Photoreal people and adult scenes, uncensored. 512 × 512, about 15–30 s on a recent iPhone.",
              repo: "darkmaniac7/TokForge-RealisticVision-5.1-CoreML-6bit", folder: "Resources",
              approxBytes: 889_000_000, xl: false, resolution: 512, steps: 25),
    ]

    private(set) var installed: Set<String> = []
    private(set) var downloading: String?
    private(set) var receivedBytes: Int64 = 0
    private(set) var totalBytes: Int64 = 0
    private(set) var downloadError: String?
    private(set) var generating: String?   // what it's drawing right now
    private(set) var step = 0
    private(set) var stepCount = 0
    /// Called whenever the state above changes (the shell passes it on to the page and to the server)
    var onUpdate: (() -> Void)?

    var active: String? {
        didSet { UserDefaults.standard.set(active, forKey: "imageModel"); onUpdate?() }
    }
    /// The model jobs use: the chosen one if it's downloaded, else any downloaded one
    var ready: Model? {
        let pick = active.flatMap { id in installed.contains(id) ? id : nil } ?? installed.sorted().first
        return pick.flatMap { id in Self.catalog.first { $0.id == id } }
    }

    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var current: URLSessionDownloadTask?
    @ObservationIgnored private var cancelled = false

    init() {
        active = UserDefaults.standard.string(forKey: "imageModel")
        installed = Set(Self.catalog.map(\.id).filter { FileManager.default.fileExists(atPath: Self.marker($0).path) })
    }

    // MARK: Where models live

    nonisolated static var root: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("ImageModels", isDirectory: true)
    }
    nonisolated static func dir(_ id: String) -> URL { root.appendingPathComponent(id, isDirectory: true) }
    nonisolated static func marker(_ id: String) -> URL { dir(id).appendingPathComponent(".complete") }

    func size(of id: String) -> Int64 {
        guard let e = FileManager.default.enumerator(at: Self.dir(id), includingPropertiesForKeys: [.fileSizeKey]) else { return 0 }
        var n: Int64 = 0
        for case let u as URL in e { n += Int64((try? u.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0) }
        return n
    }

    var status: [String: Any] {
        [
            "models": Self.catalog.map { m -> [String: Any] in
                ["id": m.id, "name": m.name, "detail": m.detail, "size": installed.contains(m.id) ? size(of: m.id) : m.approxBytes,
                 "installed": installed.contains(m.id), "resolution": m.resolution, "xl": m.xl]
            },
            "active": ready?.id ?? "",
            "downloading": downloading ?? "",
            "received": receivedBytes, "total": totalBytes,
            "error": downloadError ?? "",
            "generating": generating ?? "", "step": step, "steps": stepCount,
        ]
    }

    // MARK: Downloading

    private struct RemoteFile: Decodable { let type: String; let path: String; let size: Int64? }

    func download(_ id: String) {
        guard downloading == nil, let model = Self.catalog.first(where: { $0.id == id }) else { return }
        downloading = id
        downloadError = nil
        receivedBytes = 0
        totalBytes = model.approxBytes
        cancelled = false
        onUpdate?()
        UIApplication.shared.isIdleTimerDisabled = true  // a locked screen would suspend the download
        task = Task {
            do {
                try await fetch(model)
                installed.insert(id)
                if active == nil || !installed.contains(active ?? "") { active = id }
            } catch {
                if !cancelled { downloadError = error.localizedDescription }
            }
            downloading = nil
            current = nil
            UIApplication.shared.isIdleTimerDisabled = false
            onUpdate?()
        }
    }

    func cancelDownload() {
        cancelled = true
        current?.cancel()
        task?.cancel()
    }

    func delete(_ id: String) {
        guard downloading != id, generating == nil else { return }
        try? FileManager.default.removeItem(at: Self.dir(id))
        installed.remove(id)
        if active == id { active = installed.sorted().first }
        onUpdate?()
    }

    private func fetch(_ model: Model) async throws {
        // The file list, straight from Hugging Face's API (compiled models are folders of many files)
        var comps = URLComponents(string: "https://huggingface.co/api/models/\(model.repo)/tree/main/\(model.folder)")!
        comps.queryItems = [URLQueryItem(name: "recursive", value: "true")]
        let (listData, listResp) = try await URLSession.shared.data(from: comps.url!)
        guard (listResp as? HTTPURLResponse)?.statusCode == 200 else { throw APIError(status: 0, message: "Couldn't list the model's files") }
        let files = try JSONDecoder().decode([RemoteFile].self, from: listData).filter { f in
            // Only what drawing from a prompt needs (no image-to-image encoder, no uncompiled packages)
            f.type == "file" && !f.path.contains("/VAEEncoder.mlmodelc/") && !f.path.contains("/packages/") && !f.path.contains("..")
        }
        guard !files.isEmpty else { throw APIError(status: 0, message: "The model has no files") }
        totalBytes = files.reduce(0) { $0 + ($1.size ?? 0) }
        let dest = Self.dir(model.id)
        try FileManager.default.createDirectory(at: dest, withIntermediateDirectories: true)
        var root = Self.root
        var rv = URLResourceValues()
        rv.isExcludedFromBackup = true
        try? root.setResourceValues(rv)
        let prefix = model.folder + "/"
        var done: Int64 = 0
        for f in files {
            try Task.checkCancellation()
            let rel = f.path.hasPrefix(prefix) ? String(f.path.dropFirst(prefix.count)) : (f.path as NSString).lastPathComponent
            let out = dest.appendingPathComponent(rel)
            // Resume: a file already here at the right size is kept
            if let have = try? out.resourceValues(forKeys: [.fileSizeKey]).fileSize, let want = f.size, Int64(have) == want {
                done += want; receivedBytes = done; onUpdate?(); continue
            }
            try FileManager.default.createDirectory(at: out.deletingLastPathComponent(), withIntermediateDirectories: true)
            let url = URL(string: "https://huggingface.co/\(model.repo)/resolve/main/\(f.path.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? f.path)")!
            try await downloadFile(url, to: out, base: done)
            done += f.size ?? 0
            receivedBytes = done
            onUpdate?()
        }
        try Data().write(to: Self.marker(model.id))
    }

    private func downloadFile(_ url: URL, to out: URL, base: Int64) async throws {
        try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Void, Error>) in
            let t = URLSession.shared.downloadTask(with: url) { tmp, resp, err in
                if let err { cont.resume(throwing: err); return }
                guard let tmp, (resp as? HTTPURLResponse)?.statusCode == 200 else {
                    cont.resume(throwing: APIError(status: (resp as? HTTPURLResponse)?.statusCode ?? 0, message: "Download failed"))
                    return
                }
                do {
                    try? FileManager.default.removeItem(at: out)
                    try FileManager.default.moveItem(at: tmp, to: out)
                    cont.resume()
                } catch { cont.resume(throwing: error) }
            }
            current = t
            t.resume()
            // Progress for the big weight files
            Task { [weak self] in
                while t.state == .running {
                    try? await Task.sleep(for: .milliseconds(500))
                    guard let self else { return }
                    self.receivedBytes = base + t.countOfBytesReceived
                    self.onUpdate?()
                }
            }
        }
    }

    // MARK: Drawing

    /// Draws a picture; returns PNG data. Runs off the main thread; one at a time.
    /// `prefer`: a model to use instead of the chosen one when it's downloaded (the server asks for the adult model on
    /// adult prompts).
    func generate(prompt: String, negative: String = "", steps: Int? = nil, seed: UInt32? = nil,
                  prefer: String? = nil) async throws -> (Data, Model) {
        let preferred = prefer.flatMap { id in installed.contains(id) ? Self.catalog.first { $0.id == id } : nil }
        guard let model = preferred ?? ready else { throw APIError(status: 0, message: "No picture model is downloaded on this iPhone") }
        guard generating == nil else { throw APIError(status: 0, message: "This iPhone is already drawing a picture") }
        generating = String(prompt.prefix(80))
        step = 0
        stepCount = max(4, min(50, steps ?? model.steps))
        onUpdate?()
        defer { generating = nil; onUpdate?() }
        let dir = Self.dir(model.id)
        let n = max(4, min(50, steps ?? model.steps))
        let s = seed ?? UInt32.random(in: 0...UInt32.max)
        let png = try await Task.detached(priority: .userInitiated) {
            try Self.render(dir: dir, xl: model.xl, prompt: prompt, negative: negative, steps: n, seed: s) { done, total in
                Task { @MainActor [weak self] in self?.step = done; self?.stepCount = total; self?.onUpdate?() }
            }
        }.value
        return (png, model)
    }

    nonisolated private static func render(dir: URL, xl: Bool, prompt: String, negative: String, steps: Int, seed: UInt32,
                                           progress: @escaping @Sendable (Int, Int) -> Void) throws -> Data {
        let cfg = MLModelConfiguration()
        #if targetEnvironment(simulator)
        cfg.computeUnits = .cpuOnly  // no Neural Engine in the Simulator
        #else
        cfg.computeUnits = .cpuAndNeuralEngine  // these are split-einsum builds, made for the Neural Engine
        #endif
        var conf = PipelineConfiguration(prompt: prompt)
        conf.negativePrompt = negative
        conf.stepCount = steps
        conf.seed = seed
        conf.guidanceScale = 7.0
        conf.schedulerType = .dpmSolverMultistepScheduler
        conf.disableSafety = true
        let onStep: (PipelineProgress) -> Bool = { p in progress(p.step + 1, p.stepCount); return true }
        let images: [CGImage?]
        if xl {
            let pipe = try StableDiffusionXLPipeline(resourcesAt: dir, configuration: cfg, reduceMemory: true)
            try pipe.loadResources()
            conf.originalSize = 768
            conf.targetSize = 768
            images = try pipe.generateImages(configuration: conf, progressHandler: onStep)
            pipe.unloadResources()
        } else {
            let pipe = try StableDiffusionPipeline(resourcesAt: dir, controlNet: [], configuration: cfg, disableSafety: true, reduceMemory: true)
            try pipe.loadResources()
            images = try pipe.generateImages(configuration: conf, progressHandler: onStep)
            pipe.unloadResources()
        }
        guard let cg = images.compactMap({ $0 }).first, let png = UIImage(cgImage: cg).pngData() else {
            throw APIError(status: 0, message: "The picture model returned no image")
        }
        return png
    }
}
