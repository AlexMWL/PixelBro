import Foundation
import FoundationModels
import Observation

/// Apple's on-device language model (Apple Intelligence). Used for chats that stay on this iPhone, for answers when
/// the Mac can't be reached, and for chat jobs the Mac hands to the phone while it's busy.
@Observable
final class PhoneAI {
    struct Turn { let role: String; let content: String }

    private let model = SystemLanguageModel.default

    var isAvailable: Bool { model.isAvailable }

    var statusText: String {
        switch model.availability {
        case .available:
            return "Ready (Apple's on-device model)"
        case .unavailable(let reason):
            switch reason {
            case .deviceNotEligible: return "This device can't run Apple Intelligence"
            case .appleIntelligenceNotEnabled: return "Turn on Apple Intelligence in Settings to use it"
            case .modelNotReady: return "The model is still downloading"
            @unknown default: return "Not available right now"
            }
        @unknown default:
            return "Not available right now"
        }
    }

    nonisolated static let persona = """
    You are PixelBro, a witty, warm and genuinely helpful personal AI. You're running on the user's iPhone, so you \
    can't make images, songs or videos, can't see their files, and don't know what's on their Mac: say so briefly if \
    asked. Answer clearly and keep it reasonably short.
    """

    /// The conversation squeezed into one prompt (the on-device model has a small context window).
    private func prompt(history: [Turn], latest: String) -> String {
        var lines: [String] = []
        var budget = 6000
        for t in history.reversed() {
            let line = "\(t.role == "user" ? "User" : "PixelBro"): \(t.content.prefix(800))"
            budget -= line.count
            if budget < 0 { break }
            lines.insert(line, at: 0)
        }
        let context = lines.isEmpty ? "" : "Conversation so far:\n\(lines.joined(separator: "\n"))\n\n"
        return "\(context)User: \(latest)"
    }

    func reply(system: String = PhoneAI.persona, history: [Turn], latest: String) async throws -> String {
        let session = LanguageModelSession(instructions: system)
        let response = try await session.respond(to: prompt(history: history, latest: latest))
        return response.content.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The reply as it's written (each value is the whole text so far).
    func stream(system: String = PhoneAI.persona, history: [Turn], latest: String) -> AsyncThrowingStream<String, Error> {
        let session = LanguageModelSession(instructions: system)
        let text = prompt(history: history, latest: latest)
        return AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    for try await snapshot in session.streamResponse(to: text) {
                        continuation.yield(snapshot.content)
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
