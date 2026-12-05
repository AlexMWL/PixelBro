import SwiftUI

/// The Mac's live 8-character pairing code, with its countdown. Shown to devices the host allowed to see it.
struct CodeCard: View {
    @Environment(AppModel.self) private var app
    var compact = false
    @State private var hidden = false
    @State private var copied = false

    var body: some View {
        let admin = app.admin
        Card(tint: Theme.brand) {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 3) {
                    MonoLabel("Pairing code", color: Theme.brandHot)
                    Text("Enter it once on a new device").font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                TimelineView(.periodic(from: .now, by: 1)) { _ in
                    CountdownRing(seconds: admin.secondsLeft, total: admin.code?.interval_sec ?? 45, size: compact ? 38 : 46)
                        .task(id: admin.secondsLeft == 0) {
                            // Rotations arrive live; if one is missed, fetch the new code ourselves
                            if admin.secondsLeft == 0 { try? await Task.sleep(for: .seconds(1.2)); await admin.loadCode() }
                        }
                }
            }

            if let err = admin.codeError, admin.code == nil {
                Label(err, systemImage: "lock.fill").font(.callout).foregroundStyle(.secondary)
            } else {
                CodeTiles(code: admin.code?.code ?? "", hidden: hidden, tileWidth: compact ? 30 : 36)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                    .animation(.spring(duration: 0.5), value: admin.code?.code)
                    .onTapGesture { copy() }
            }

            HStack(spacing: 10) {
                Button { copy() } label: {
                    Label(copied ? "Copied" : "Copy", systemImage: copied ? "checkmark" : "doc.on.doc")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.glass)
                Button { withAnimation { hidden.toggle() } } label: {
                    Label(hidden ? "Show" : "Hide", systemImage: hidden ? "eye" : "eye.slash").frame(maxWidth: .infinity)
                }
                .buttonStyle(.glass)
                Button { Haptics.tap(); Task { await admin.rotateCode() } } label: {
                    Label("New code", systemImage: "arrow.triangle.2.circlepath").frame(maxWidth: .infinity)
                }
                .buttonStyle(.glassProminent)
            }
            .font(.footnote.weight(.semibold))
            .labelStyle(.titleAndIcon)
        }
        .task { if admin.code == nil || admin.secondsLeft == 0 { await admin.loadCode() } }
        .sensoryFeedback(.selection, trigger: admin.code?.code)
    }

    private func copy() {
        guard let code = app.admin.code?.code else { return }
        UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: code]],
                                      options: [.expirationDate: Date().addingTimeInterval(60), .localOnly: true])
        Haptics.success()
        withAnimation { copied = true }
        Task { try? await Task.sleep(for: .seconds(1.6)); withAnimation { copied = false } }
    }
}

/// Key button in the Chats toolbar: tap it to see the code from anywhere.
struct CodePill: View {
    @Environment(AppModel.self) private var app
    @Binding var showing: Bool

    var body: some View {
        Button { Haptics.tap(); showing = true } label: {
            TimelineView(.periodic(from: .now, by: 1)) { _ in
                HStack(spacing: 5) {
                    Image(systemName: "key.fill")
                    Text(app.admin.code == nil ? "Code" : "\(app.admin.secondsLeft)s")
                        .monospacedDigit()
                        .contentTransition(.numericText(countsDown: true))
                }
                .font(.footnote.weight(.bold))
            }
        }
        .accessibilityLabel("Show the pairing code")
    }
}

struct CodeSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(AppModel.self) private var app

    var body: some View {
        NavigationStack {
            VStack(spacing: 18) {
                CodeCard()
                if let url = app.admin.code?.public_url, !url.isEmpty {
                    Card {
                        MonoLabel("Connect at")
                        Text(url).font(.callout.monospaced()).textSelection(.enabled)
                        Text("Open this on the new device, then enter the code. Devices already paired stay signed in.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer()
            }
            .padding(16)
            .pixelScreen()
            .navigationTitle("Pair a device")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .task { await app.admin.loadCode() }
        }
        .presentationDetents([.medium, .large])
        .presentationBackground(.clear)
    }
}

/// OP mode switch: this iPhone becomes a second host (Face ID first). Only offered when the Mac allows it.
struct OpModeCard: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        let on = app.opActive
        Card(tint: on ? Theme.op : nil) {
            HStack(spacing: 14) {
                Image(systemName: on ? "crown.fill" : "crown")
                    .font(.system(size: 22, weight: .bold))
                    .foregroundStyle(on ? AnyShapeStyle(.black) : AnyShapeStyle(Theme.op))
                    .frame(width: 48, height: 48)
                    .background(on ? AnyShapeStyle(Theme.opGradient) : AnyShapeStyle(Theme.op.opacity(0.15)),
                                in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .shadow(color: Theme.op.opacity(on ? 0.6 : 0), radius: 12)
                    .symbolEffect(.bounce, value: on)
                VStack(alignment: .leading, spacing: 3) {
                    Text("OP mode").font(.headline)
                    Text(on ? "This iPhone has host controls. Turn it off when you're done."
                            : "Host controls on this iPhone: devices, guest codes, Legion, restart.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                if app.opBusy {
                    ProgressView()
                } else {
                    Toggle("OP mode", isOn: Binding(get: { on }, set: { v in Task { await app.setOpMode(v) } }))
                        .labelsHidden()
                        .tint(Theme.op)
                }
            }
            if !(app.session?.key_bound ?? true) {
                Label("Needs a device-key login: pair this iPhone again.", systemImage: "exclamationmark.triangle.fill")
                    .font(.caption).foregroundStyle(Theme.warn)
            }
        }
    }
}
