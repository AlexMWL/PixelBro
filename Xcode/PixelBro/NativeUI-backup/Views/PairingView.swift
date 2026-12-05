import SwiftUI

struct PairingView: View {
    @Environment(AppModel.self) private var app
    @State private var code = ""
    @State private var name = "iPhone 17 Pro Max"
    @State private var busy = false
    @State private var showAdvanced = false
    @State private var remote = ""
    @State private var shake = 0
    @FocusState private var codeFocused: Bool

    private var cleaned: String { String(code.filter { $0.isLetter || $0.isNumber }.prefix(8)) }

    var body: some View {
        ScrollView {
            VStack(spacing: 22) {
                VStack(spacing: 14) {
                    PixelOrb(size: 92, active: busy)
                        .padding(.top, 40)
                    Text("PixelBro").font(.system(size: 40, weight: .heavy, design: .rounded))
                        .foregroundStyle(LinearGradient(colors: [.white, Theme.brandHot], startPoint: .top, endPoint: .bottom))
                    Text("Enter the 8-character code shown on the Mac, or a guest code.")
                        .font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
                }

                if let reason = app.signedOutReason {
                    Label(reason, systemImage: "exclamationmark.shield.fill")
                        .font(.footnote).foregroundStyle(Theme.warn)
                        .padding(14)
                        .glassEffect(.regular.tint(Theme.warn.opacity(0.12)), in: .rect(cornerRadius: 18))
                }

                // Code entry: eight tiles over a hidden text field
                ZStack {
                    TextField("", text: $code)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.asciiCapable)
                        .textContentType(.oneTimeCode)
                        .focused($codeFocused)
                        .opacity(0.02)
                        .onChange(of: code) { _, v in
                            let c = String(v.filter { $0.isLetter || $0.isNumber }.prefix(8))
                            if c != v { code = c }
                            if c.count == 8 { Haptics.soft() }
                        }
                        .onSubmit { Task { await pair() } }
                    CodeEntryTiles(text: cleaned, focused: codeFocused)
                        .modifier(Shake(animatableData: CGFloat(shake)))
                        .onTapGesture { codeFocused = true }
                }
                Text("Letters are case-sensitive").font(.caption2).foregroundStyle(.tertiary)

                Card {
                    MonoLabel("Device name")
                    TextField("Device name", text: $name).font(.body.weight(.medium))
                }

                Button {
                    Task { await pair() }
                } label: {
                    HStack {
                        Spacer()
                        if busy { ProgressView().tint(.white) } else { Label("Pair this iPhone", systemImage: "link") .font(.headline) }
                        Spacer()
                    }
                    .padding(.vertical, 6)
                }
                .buttonStyle(.glassProminent)
                .disabled(busy || cleaned.count < 8)

                if let err = app.lastError {
                    Label(err, systemImage: "exclamationmark.triangle.fill").foregroundStyle(Theme.brand).font(.footnote)
                }

                Card {
                    HStack {
                        Image(systemName: app.locator.localBase != nil ? "house.fill" : "globe").foregroundStyle(Theme.mac)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(app.locator.localBase.map { "Found the Mac at \($0.host() ?? "")" }
                                 ?? (app.locator.searching ? "Looking on this network…" : "Not on the home network"))
                                .font(.subheadline.weight(.medium))
                            Text("Away it uses \(app.api.remoteBase.host() ?? "")").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    DisclosureGroup("Server address", isExpanded: $showAdvanced) {
                        TextField("https://pixelbro.duckdns.org:6969", text: $remote)
                            .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                        Button("Use this address") {
                            if let url = URL(string: remote.trimmingCharacters(in: .whitespaces)), url.scheme == "https" {
                                app.api.remoteBase = url
                            }
                        }
                    }
                    .font(.footnote)
                    Text("This iPhone gets its own key in the Secure Enclave and only accepts the Mac's real certificate.")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 20)
            .padding(.bottom, 30)
        }
        .scrollDismissesKeyboard(.interactively)
        .background { AppBackground() }
        .onAppear { remote = app.api.remoteBase.absoluteString }
    }

    private func pair() async {
        guard cleaned.count == 8 else { return }
        busy = true
        await app.pair(code: cleaned, name: name.trimmingCharacters(in: .whitespaces).isEmpty ? "iPhone" : name)
        busy = false
        if app.paired { Haptics.success() } else { Haptics.error(); withAnimation(.default) { shake += 1 } }
    }
}

/// Eight glass tiles that fill in as the code is typed.
struct CodeEntryTiles: View {
    let text: String
    let focused: Bool

    var body: some View {
        let chars = Array(text)
        HStack(spacing: 12) {
            HStack(spacing: 6) { ForEach(0..<4, id: \.self) { tile($0, chars) } }
            HStack(spacing: 6) { ForEach(4..<8, id: \.self) { tile($0, chars) } }
        }
        .accessibilityElement()
        .accessibilityLabel("Code, \(text.count) of 8 characters")
    }

    private func tile(_ i: Int, _ chars: [Character]) -> some View {
        let filled = i < chars.count
        let current = focused && i == chars.count
        return Text(filled ? String(chars[i]) : "")
            .font(.system(size: 26, weight: .bold, design: .monospaced))
            .frame(width: 36, height: 48)
            .glassEffect(filled ? .regular.tint(Theme.brand.opacity(0.25)) : .regular, in: .rect(cornerRadius: 11))
            .overlay(RoundedRectangle(cornerRadius: 11).strokeBorder(current ? Theme.brand : .clear, lineWidth: 1.5))
            .scaleEffect(filled ? 1 : 0.96)
            .animation(.spring(duration: 0.25), value: filled)
    }
}

struct Shake: GeometryEffect {
    var animatableData: CGFloat
    func effectValue(size: CGSize) -> ProjectionTransform {
        ProjectionTransform(CGAffineTransform(translationX: 10 * sin(animatableData * .pi * 4), y: 0))
    }
}
