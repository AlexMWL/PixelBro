import SwiftUI

/// A chat answered entirely on this iPhone by Apple's on-device model.
struct LocalChatView: View {
    @Environment(AppModel.self) private var app
    let chatId: String
    @State private var draft = ""
    @State private var reply = ""
    @State private var thinking = false
    @State private var error: String?

    private var chat: LocalChats.Chat? { app.localChats.chat(chatId) }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    Label("Private: answered on this iPhone, never sent to the Mac", systemImage: "lock.iphone")
                        .font(.caption).foregroundStyle(Theme.mac)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 6)
                    ForEach(Array((chat?.messages ?? []).enumerated()), id: \.offset) { _, line in
                        let mine = line.role == "user"
                        HStack {
                            if mine { Spacer(minLength: 40) }
                            RichText(text: line.content)
                                .padding(.horizontal, 13).padding(.vertical, 9)
                                .background(mine ? AnyShapeStyle(Theme.mac.opacity(0.9)) : AnyShapeStyle(Color.white.opacity(0.07)),
                                            in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                                .foregroundStyle(mine ? .black : .primary)
                            if !mine { Spacer(minLength: 40) }
                        }
                    }
                    if thinking {
                        if reply.isEmpty {
                            HStack { ProgressView().controlSize(.small); Text("Thinking on the iPhone…").font(.caption).foregroundStyle(.secondary) }
                        } else {
                            StreamingBubble(text: reply)
                        }
                    }
                    if let error { Text(error).font(.caption).foregroundStyle(.red) }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .padding(14)
            }
            .defaultScrollAnchor(.bottom)
            .onChange(of: reply) { _, _ in proxy.scrollTo("bottom", anchor: .bottom) }
            .onChange(of: chat?.messages.count) { _, _ in withAnimation { proxy.scrollTo("bottom", anchor: .bottom) } }
            .safeAreaInset(edge: .bottom) {
                HStack(alignment: .bottom, spacing: 8) {
                    TextField("Message (stays on this iPhone)", text: $draft, axis: .vertical)
                        .lineLimit(1...6)
                        .padding(.horizontal, 16).padding(.vertical, 12)
                        .glassEffect(.regular.interactive(), in: .rect(cornerRadius: 22))
                    Button { Task { await send() } } label: {
                        Image(systemName: "arrow.up").font(.system(size: 17, weight: .bold)).foregroundStyle(.black)
                            .frame(width: 40, height: 40)
                            .background(canSend ? Theme.mac : Color.gray.opacity(0.5), in: Circle())
                    }
                    .disabled(!canSend)
                    .accessibilityLabel("Send")
                }
                .padding(.horizontal, 12).padding(.top, 14).padding(.bottom, 8)
                .background {
                    LinearGradient(colors: [Theme.bgDeep.opacity(0), Theme.bgDeep.opacity(0.92)], startPoint: .top, endPoint: .init(x: 0.5, y: 0.45))
                        .ignoresSafeArea()
                }
            }
        }
        .pixelScreen(accent: Theme.mac)
        .toolbar(.hidden, for: .tabBar)
        .navigationTitle(chat?.title ?? "On this iPhone")
        .navigationBarTitleDisplayMode(.inline)
    }

    private var canSend: Bool { !thinking && app.ai.isAvailable && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    private func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        draft = ""
        error = nil
        let history = (chat?.messages ?? []).map { PhoneAI.Turn(role: $0.role, content: $0.content) }
        app.localChats.append(chatId, role: "user", content: text)
        thinking = true
        reply = ""
        do {
            for try await partial in app.ai.stream(history: history, latest: text) { reply = partial }
            app.localChats.append(chatId, role: "assistant", content: reply)
        } catch {
            self.error = "The on-device model couldn't answer: \(error.localizedDescription)"
        }
        reply = ""
        thinking = false
    }
}
