import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

/// Photo work done on the iPhone itself: converting HEIC to JPEG and shrinking big photos before they go to the Mac
/// (faster uploads and edits), reading the text in a picture (OCR), and naming what's in it. The text and labels go
/// to the Mac with the upload, so the picture is searchable and PixelBro knows what it says.
enum PhotoProcessor {
    struct Prepared {
        let data: Data
        let filename: String
        let mime: String
        let text: String       // what the iPhone read off the picture
        let labels: [String]   // what's in it
        var deviceText: String {
            var parts: [String] = []
            if !text.isEmpty { parts.append(text) }
            if !labels.isEmpty { parts.append("Detected in the picture: \(labels.joined(separator: ", "))") }
            return parts.joined(separator: "\n\n")
        }
    }

    static let maxSide: CGFloat = 3072

    /// Decodes any image format iOS reads (HEIC included), applying its orientation and downscaling.
    static func cgImage(from data: Data, maxSide: CGFloat = PhotoProcessor.maxSide) -> CGImage? {
        guard let src = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxSide,
        ]
        return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary)
    }

    static func jpeg(_ image: CGImage, quality: Double = 0.86) -> Data? {
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(dest) ? out as Data : nil
    }

    /// Ready for upload: a JPEG of at most 3072 px, plus the text and labels the iPhone found in it.
    static func prepare(_ data: Data, filename: String, readText: Bool) async -> Prepared? {
        guard let image = cgImage(from: data), let jpegData = jpeg(image) else { return nil }
        let base = (filename as NSString).deletingPathExtension
        var text = "", labels: [String] = []
        if readText {
            async let t = recognizeText(image)
            async let l = classify(image)
            text = await t
            labels = await l
        }
        return Prepared(data: jpegData, filename: "\(base.isEmpty ? "photo" : base).jpg", mime: "image/jpeg",
                        text: text, labels: labels)
    }

    /// OCR with Apple's Vision framework, on-device.
    static func recognizeText(_ image: CGImage) async -> String {
        var request = RecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        guard let observations = try? await request.perform(on: image) else { return "" }
        return observations.compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    }

    /// The few things Vision is confident are in the picture.
    static func classify(_ image: CGImage) async -> [String] {
        let request = ClassifyImageRequest()
        guard let results = try? await request.perform(on: image) else { return [] }
        return results.filter { $0.confidence > 0.35 }.prefix(6).map {
            $0.identifier.replacingOccurrences(of: "_", with: " ")
        }
    }

    static func recognizeText(in data: Data) async -> String {
        guard let image = cgImage(from: data, maxSide: 2048) else { return "" }
        return await recognizeText(image)
    }
}
