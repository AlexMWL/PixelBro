import Foundation
import Observation

/// Chats that live only on this iPhone, answered by the on-device model. Nothing about them ever reaches the Mac.
@Observable
final class LocalChats {
    struct Chat: Codable, Identifiable, Hashable {
        var id: String
        var title: String
        var messages: [Line]
        var updated: Double
    }

    struct Line: Codable, Hashable {
        var role: String
        var content: String
        var at: Double
    }

    private(set) var chats: [Chat] = []
    private let url: URL

    init() {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        url = dir.appending(path: "local-chats.json")
        if let data = try? Data(contentsOf: url), let saved = try? JSONDecoder().decode([Chat].self, from: data) {
            chats = saved.sorted { $0.updated > $1.updated }
        }
    }

    private func save() {
        chats.sort { $0.updated > $1.updated }
        if let data = try? JSONEncoder().encode(chats) {
            try? data.write(to: url, options: [.atomic, .completeFileProtection])
        }
    }

    func create() -> Chat {
        let chat = Chat(id: "local-\(UUID().uuidString.prefix(8))", title: "On this iPhone", messages: [],
                        updated: Date().timeIntervalSince1970)
        chats.insert(chat, at: 0)
        save()
        return chat
    }

    func chat(_ id: String) -> Chat? { chats.first { $0.id == id } }

    func append(_ id: String, role: String, content: String) {
        guard let i = chats.firstIndex(where: { $0.id == id }) else { return }
        chats[i].messages.append(Line(role: role, content: content, at: Date().timeIntervalSince1970))
        chats[i].updated = Date().timeIntervalSince1970
        if chats[i].title == "On this iPhone", role == "user" {
            chats[i].title = String(content.prefix(40))
        }
        save()
    }

    func delete(_ id: String) {
        chats.removeAll { $0.id == id }
        save()
    }
}
