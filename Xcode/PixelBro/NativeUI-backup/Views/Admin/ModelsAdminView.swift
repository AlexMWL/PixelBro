import SwiftUI

/// Which model handles each job, a health check of all of them, and what's downloaded.
struct ModelsAdminView: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        let admin = app.admin
        ScrollView {
            VStack(spacing: 14) {
                MonoLabel("Roles").frame(maxWidth: .infinity, alignment: .leading).padding(.leading, 4)
                ForEach(admin.slots) { slot in
                    NavigationLink { SlotEditor(slotId: slot.id) } label: { SlotRow(slot: slot, health: health(slot)) }
                        .buttonStyle(.plain)
                }

                Card {
                    HStack {
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Health check").font(.headline)
                            Text("Loads each model and asks it a question. Takes a few minutes.").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button {
                            Haptics.tap()
                            Task { await admin.runHealthCheck(); app.show("Health check finished") }
                        } label: {
                            if admin.checking { ProgressView() } else { Text("Run") }
                        }
                        .buttonStyle(.glassProminent)
                        .disabled(admin.checking)
                    }
                    ForEach(latestLogs) { log in
                        HStack(alignment: .top, spacing: 10) {
                            Image(systemName: log.status == "PASS" ? "checkmark.circle.fill" : "xmark.octagon.fill")
                                .foregroundStyle(log.status == "PASS" ? Theme.ok : Theme.brand)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(log.slot?.capitalized ?? "") · \(log.model_id ?? "")").font(.caption.weight(.semibold))
                                if log.status != "PASS", let e = log.ai_explanation ?? log.raw_error {
                                    Text(e).font(.caption2).foregroundStyle(.secondary).lineLimit(3)
                                }
                            }
                            Spacer()
                            Text(log.created_at?.relativeDate ?? "").font(.caption2).foregroundStyle(.tertiary)
                        }
                    }
                }

                Card {
                    MonoLabel("Storage")
                    ForEach(admin.storage.keys.sorted(), id: \.self) { kind in
                        ForEach(admin.storage[kind] ?? []) { item in
                            HStack {
                                Image(systemName: item.downloaded == true ? "internaldrive.fill" : "icloud.and.arrow.down")
                                    .foregroundStyle(item.downloaded == true ? Theme.ok : .secondary)
                                VStack(alignment: .leading) {
                                    Text(item.id).font(.callout).lineLimit(1)
                                    Text(kind.capitalized).font(.caption2).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Text(ByteCountFormatter.string(fromByteCount: Int64(item.size_bytes ?? 0), countStyle: .file))
                                    .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            }
                        }
                    }
                    if admin.storage.isEmpty { Text("Loading…").foregroundStyle(.secondary) }
                }
            }
            .padding(16)
        }
        .pixelScreen()
        .navigationTitle("Models")
        .refreshable { await load() }
        .task { await load() }
        .overlay(alignment: .bottom) { ErrorBar(text: admin.lastError) { admin.lastError = nil } }
    }

    private func load() async {
        async let a: Void = app.admin.loadSettings()
        async let b: Void = app.admin.loadSanityLogs()
        async let c: Void = app.admin.loadStorage()
        async let d: Void = app.admin.loadCatalog()
        _ = await (a, b, c, d)
    }

    /// The newest check result per role.
    private var latestLogs: [SanityLog] {
        var seen = Set<String>()
        return app.admin.sanityLogs.filter { seen.insert($0.slot ?? "").inserted }
    }

    private func health(_ slot: ModelSlot) -> SanityLog? {
        app.admin.sanityLogs.first { $0.slot == slot.id }
    }
}

struct SlotRow: View {
    let slot: ModelSlot
    var health: SanityLog?

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: slot.symbol).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.mem)
                .frame(width: 40, height: 40).background(Theme.mem.opacity(0.15), in: RoundedRectangle(cornerRadius: 11))
            VStack(alignment: .leading, spacing: 2) {
                Text(slot.title).font(.headline)
                Text(slot.modelId).font(.caption.monospaced()).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
            if let h = health {
                Image(systemName: h.status == "PASS" ? "checkmark.seal.fill" : "exclamationmark.triangle.fill")
                    .foregroundStyle(h.status == "PASS" ? Theme.ok : Theme.brand)
            }
            Image(systemName: "chevron.right").font(.caption.weight(.bold)).foregroundStyle(.tertiary)
        }
        .padding(14)
        .glassEffect(.regular.interactive(), in: .rect(cornerRadius: 20))
    }
}

/// Change one role's model (chat roles: any installed Ollama model) and its creativity.
struct SlotEditor: View {
    @Environment(AppModel.self) private var app
    let slotId: String
    @State private var model = ""
    @State private var temperature = 0.6
    @State private var saving = false

    private var slot: ModelSlot? { app.admin.slots.first { $0.id == slotId } }

    var body: some View {
        Form {
            if let slot {
                Section {
                    HStack(spacing: 14) {
                        Image(systemName: slot.symbol).font(.title2).foregroundStyle(Theme.mem)
                        VStack(alignment: .leading) {
                            Text(slot.title).font(.title3.bold())
                            Text(slot.provider).font(.caption.monospaced()).foregroundStyle(.secondary)
                        }
                    }
                    .listRowBackground(Color.clear)
                }
                if slot.isChatModel {
                    Section {
                        Picker("Model", selection: $model) {
                            ForEach(choices(slot), id: \.self) { Text($0).tag($0) }
                        }
                        .pickerStyle(.navigationLink)
                        if slot.temperature != nil {
                            VStack(alignment: .leading) {
                                HStack { Text("Creativity"); Spacer(); Text(String(format: "%.2f", temperature)).monospacedDigit().foregroundStyle(.secondary) }
                                Slider(value: $temperature, in: 0...1.5, step: 0.05)
                            }
                        }
                    } footer: {
                        Text("Models installed in Ollama on the Mac. New ones are downloaded from the web app's Models page.")
                    }
                    Section {
                        Button {
                            saving = true
                            Task {
                                var patch: [String: Any] = ["model_id": model]
                                if slot.temperature != nil { patch["temperature"] = temperature }
                                if await app.admin.saveSettings(["models": [slot.id: patch]]) {
                                    Haptics.success(); app.show("\(slot.title) now uses \(model)")
                                }
                                saving = false
                            }
                        } label: {
                            HStack { Spacer(); if saving { ProgressView() } else { Text("Save").bold() }; Spacer() }
                        }
                        .disabled(saving || (model == slot.modelId && temperature == (slot.temperature ?? temperature)))
                    }
                } else {
                    Section {
                        LabeledContent("Model", value: slot.modelId)
                    } footer: {
                        Text("Picture, song and video models are chosen and downloaded on the web app's Models page.")
                    }
                }
            }
        }
        .pixelScreen()
        .navigationTitle(slot?.title ?? "Model")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            model = slot?.modelId ?? ""
            temperature = slot?.temperature ?? 0.6
        }
        .overlay(alignment: .bottom) { ErrorBar(text: app.admin.lastError) { app.admin.lastError = nil } }
    }

    private func choices(_ slot: ModelSlot) -> [String] {
        var list = app.admin.installedModels
        if !slot.modelId.isEmpty, !list.contains(slot.modelId) { list.insert(slot.modelId, at: 0) }
        return list
    }
}
