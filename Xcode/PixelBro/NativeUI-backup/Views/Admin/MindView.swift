import SwiftUI

/// PixelBro himself: what he makes in his free time, his study sessions, what he learned from your ratings,
/// and his persona.
struct MindView: View {
    @Environment(AppModel.self) private var app
    @State private var idea = ""
    @State private var ideaKind = "any"
    @State private var guide = ""
    @State private var editingGuide = false
    @State private var newTopic = ""

    static let kinds: [(String, String, String)] = [
        ("game", "Mini-games", "gamecontroller.fill"), ("gif", "Animated GIFs", "sparkles.tv"),
        ("art", "Artwork", "paintbrush.pointed.fill"), ("song", "Songs", "music.note"), ("picture", "Pictures", "photo.fill"),
    ]

    var body: some View {
        ScrollView {
            VStack(spacing: 16) {
                selfCard
                studioCard
                elevationCard
                preferencesCard
                NavigationLink { PersonaEditor() } label: {
                    NavTile(title: "Persona", subtitle: "Name, how he addresses you, and his core directive",
                            symbol: "theatermasks.fill", color: Theme.violet)
                }
                .buttonStyle(.plain)
            }
            .padding(16)
        }
        .pixelScreen()
        .navigationTitle("PixelBro's mind")
        .refreshable { await load() }
        .task { await load() }
        .overlay(alignment: .bottom) { ErrorBar(text: app.admin.lastError) { app.admin.lastError = nil } }
        .onChange(of: app.admin.notice) { _, n in if let n { app.show(n); app.admin.notice = nil } }
    }

    private func load() async {
        async let a: Void = app.admin.loadStudio()
        async let b: Void = app.admin.loadElevation()
        async let c: Void = app.admin.loadPreferences()
        _ = await (a, b, c)
        guide = app.admin.preferences?.preferences?.guide ?? ""
    }

    // MARK: Who he is

    @ViewBuilder private var selfCard: some View {
        if let me = app.admin.studio?.`self` {
            Card(tint: Theme.violet) {
                HStack(spacing: 14) {
                    PixelOrb(size: 52, active: app.admin.studio?.running == true)
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Feeling \(me.mood ?? "curious")").font(.headline)
                        Text("\(me.creations ?? 0) things made").font(.caption).foregroundStyle(.secondary)
                    }
                }
                if let s = me.summary { Text(s).font(.callout).foregroundStyle(.secondary) }
                FlowChips(items: (me.traits ?? []) + (me.interests ?? []), color: Theme.violet)
            }
        }
    }

    // MARK: Free time

    private var studioCard: some View {
        let st = app.admin.studio
        let enabled = st?.settings?.enabled ?? false
        let kinds = Set(st?.settings?.kinds ?? [])
        return Card {
            HStack {
                Label("Free time", systemImage: "paintpalette.fill").font(.headline)
                Spacer()
                if st?.running == true { Badge(text: "Making", color: Theme.brand, symbol: "sparkles") }
                Toggle("Free time", isOn: Binding(get: { enabled }, set: { v in Task { await app.admin.saveStudio(["enabled": v]) } }))
                    .labelsHidden()
            }
            Text("When nobody needs him, he makes things in a sandbox on the Mac: no internet, no access to your files.")
                .font(.caption).foregroundStyle(.secondary)
            if enabled {
                Stepper(value: Binding(get: { st?.settings?.every_hours ?? 3 },
                                       set: { v in Task { await app.admin.saveStudio(["every_hours": v]) } }), in: 1...24) {
                    Text("At most every **\(Int(st?.settings?.every_hours ?? 3)) h**").font(.subheadline)
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 100), spacing: 8)], spacing: 8) {
                    ForEach(Self.kinds, id: \.0) { k in
                        let on = kinds.contains(k.0)
                        Button {
                            Haptics.tap()
                            var next = kinds
                            if on { next.remove(k.0) } else { next.insert(k.0) }
                            Task { await app.admin.saveStudio(["kinds": Array(next)]) }
                        } label: {
                            Label(k.1, systemImage: on ? "checkmark" : k.2).font(.caption.weight(.semibold))
                                .foregroundStyle(on ? Color.white : Color.secondary)
                                .frame(maxWidth: .infinity).padding(.vertical, 9)
                                .background(on ? AnyShapeStyle(Theme.brandGradient) : AnyShapeStyle(Color.white.opacity(0.06)), in: Capsule())
                                .overlay(Capsule().strokeBorder(.white.opacity(on ? 0 : 0.12), lineWidth: 0.8))
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(on ? .isSelected : [])
                    }
                }
                if let next = st?.next_after, next > Date().timeIntervalSince1970 {
                    Text("Next idea \(next.relativeDate)").font(.caption2).foregroundStyle(.secondary)
                }
            }
            Divider().overlay(.white.opacity(0.1))
            HStack(spacing: 8) {
                TextField("Ask for something (optional)", text: $idea).textFieldStyle(.plain)
                    .padding(.horizontal, 12).padding(.vertical, 9)
                    .glassEffect(.regular, in: .capsule)
                Menu {
                    Picker("Kind", selection: $ideaKind) {
                        Text("Anything").tag("any")
                        ForEach(Self.kinds, id: \.0) { Label($0.1, systemImage: $0.2).tag($0.0) }
                    }
                } label: {
                    Image(systemName: Self.kinds.first { $0.0 == ideaKind }?.2 ?? "dice.fill").frame(width: 36, height: 36)
                }
                .glassEffect(.regular.interactive(), in: .circle)
            }
            Button {
                Haptics.tap()
                Task {
                    if await app.admin.createNow(kind: ideaKind == "any" ? nil : ideaKind, idea: idea) { idea = "" }
                }
            } label: {
                Label("Make something now", systemImage: "wand.and.stars").frame(maxWidth: .infinity)
            }
            .buttonStyle(.glassProminent)
            .disabled(st?.running == true)
        }
    }

    // MARK: Elevation Protocol

    private var elevationCard: some View {
        let el = app.admin.elevation
        let running = el?.status?.running == true
        return Card {
            HStack {
                Label("Study sessions", systemImage: "graduationcap.fill").font(.headline)
                Spacer()
                Toggle("Study sessions", isOn: Binding(get: { el?.settings?.enabled ?? false },
                                                       set: { v in Task { await app.admin.saveElevation(["enabled": v]) } }))
                    .labelsHidden()
            }
            Text("PixelBro reads the open web on a schedule and keeps notes in his Mindscape.")
                .font(.caption).foregroundStyle(.secondary)
            HStack(spacing: 10) {
                stat("\(el?.stats?.notes ?? 0)", "notes")
                stat("\(el?.stats?.sources_read ?? 0)", "pages read")
                stat("\(el?.stats?.sites ?? 0)", "sites")
            }
            Picker("What to study", selection: Binding(get: { el?.settings?.mode ?? "discovery" },
                                                       set: { v in Task { await app.admin.saveElevation(["mode": v]) } })) {
                Text("My topics").tag("topics"); Text("Mix").tag("mix"); Text("Discovery").tag("discovery")
            }
            .pickerStyle(.segmented)
            if (el?.settings?.mode ?? "") != "discovery" {
                FlowChips(items: el?.settings?.topics ?? [], color: Theme.mac) { topic in
                    let next = (el?.settings?.topics ?? []).filter { $0 != topic }
                    Task { await app.admin.saveElevation(["topics": next]) }
                }
                HStack {
                    TextField("Add a topic", text: $newTopic).submitLabel(.done).onSubmit(addTopic)
                    Button("Add", action: addTopic).disabled(newTopic.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                .font(.subheadline)
            }
            if running {
                HStack(spacing: 10) {
                    ProgressView()
                    VStack(alignment: .leading) {
                        Text(el?.status?.topic?.isEmpty == false ? el!.status!.topic! : "Researching…").font(.subheadline.weight(.semibold))
                        Text(el?.status?.step ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(2)
                    }
                }
            } else if let next = el?.status?.next_run_at, next > 0 {
                Text("Next session \(next.relativeDate)").font(.caption2).foregroundStyle(.secondary)
            }
            Button {
                Haptics.tap()
                Task { if running { await app.admin.stopElevation() } else { await app.admin.runElevation(mode: nil) } }
            } label: {
                Label(running ? "Stop" : "Study now", systemImage: running ? "stop.fill" : "play.fill").frame(maxWidth: .infinity)
            }
            .buttonStyle(.glass)
            if let runs = el?.runs, !runs.isEmpty {
                MonoLabel("Recent")
                ForEach(runs.prefix(4)) { r in
                    HStack(alignment: .top) {
                        Image(systemName: r.status == "done" || r.status == "ok" ? "checkmark.circle.fill" : r.status == "failed" ? "xmark.circle.fill" : "circle.dotted")
                            .foregroundStyle(r.status == "failed" ? Theme.brand : Theme.ok)
                        VStack(alignment: .leading) {
                            Text(r.topic?.isEmpty == false ? r.topic! : (r.mode ?? "Session").capitalized).font(.caption.weight(.semibold))
                            if let d = r.detail, !d.isEmpty { Text(d).font(.caption2).foregroundStyle(.secondary).lineLimit(2) }
                        }
                        Spacer()
                        Text(r.started_at?.relativeDate ?? "").font(.caption2).foregroundStyle(.tertiary)
                    }
                }
            }
        }
    }

    private func addTopic() {
        let t = newTopic.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty else { return }
        newTopic = ""
        let next = (app.admin.elevation?.settings?.topics ?? []) + [String(t.prefix(150))]
        Task { await app.admin.saveElevation(["topics": next]) }
    }

    private func stat(_ value: String, _ label: String) -> some View {
        VStack(spacing: 2) {
            Text(value).font(.title3.bold().monospacedDigit())
            Text(label).font(.caption2).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 8)
        .glassEffect(.regular, in: .rect(cornerRadius: 14))
    }

    // MARK: Learned preferences

    private var preferencesCard: some View {
        let p = app.admin.preferences
        return Card {
            HStack {
                Label("Learned from your ratings", systemImage: "hand.thumbsup.fill").font(.headline)
                Spacer()
                Text("👍 \(p?.stats?.up ?? 0)  👎 \(p?.stats?.down ?? 0)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
            if editingGuide {
                TextEditor(text: $guide).frame(minHeight: 140).scrollContentBackground(.hidden)
                    .padding(8).glassEffect(.regular, in: .rect(cornerRadius: 14))
                HStack {
                    Button("Cancel") { guide = p?.preferences?.guide ?? ""; editingGuide = false }.buttonStyle(.glass)
                    Spacer()
                    Button("Save") { Task { await app.admin.savePreferences(guide); editingGuide = false } }.buttonStyle(.glassProminent)
                }
            } else {
                Text(guide.isEmpty ? "No guide yet. Rate PixelBro's replies with 👍 or 👎 and he learns what you like." : guide)
                    .font(.callout).foregroundStyle(guide.isEmpty ? .secondary : .primary)
                HStack {
                    Button("Edit") { editingGuide = true }.buttonStyle(.glass)
                    Spacer()
                    Button { Task { await app.admin.rebuildPreferences(); guide = app.admin.preferences?.preferences?.guide ?? guide } } label: {
                        Label("Rebuild", systemImage: "arrow.triangle.2.circlepath")
                    }
                    .buttonStyle(.glass)
                }
            }
        }
    }
}

/// Wrapping row of capsules (traits, topics). With `remove`, each chip gets an ×.
struct FlowChips: View {
    let items: [String]
    var color: Color = Theme.brand
    var remove: ((String) -> Void)? = nil

    var body: some View {
        FlowLayout(spacing: 6) {
            ForEach(items, id: \.self) { item in
                HStack(spacing: 4) {
                    Text(item).lineLimit(1)
                    if let remove {
                        Button { remove(item) } label: { Image(systemName: "xmark").font(.system(size: 9, weight: .bold)) }
                            .buttonStyle(.plain).accessibilityLabel("Remove \(item)")
                    }
                }
                .font(.caption.weight(.medium))
                .foregroundStyle(color)
                .padding(.horizontal, 10).padding(.vertical, 5)
                .background(color.opacity(0.14), in: Capsule())
            }
        }
    }
}

struct FlowLayout: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, row: CGFloat = 0, maxX: CGFloat = 0
        for s in subviews {
            let size = s.sizeThatFits(.unspecified)
            if x + size.width > width, x > 0 { x = 0; y += row + spacing; row = 0 }
            x += size.width + spacing
            maxX = max(maxX, x)
            row = max(row, size.height)
        }
        return CGSize(width: min(maxX, width), height: y + row)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, row: CGFloat = 0
        for s in subviews {
            let size = s.sizeThatFits(.unspecified)
            if x + size.width > bounds.maxX, x > bounds.minX { x = bounds.minX; y += row + spacing; row = 0 }
            s.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            row = max(row, size.height)
        }
    }
}

/// Assistant name, what he calls you, and his core directive.
struct PersonaEditor: View {
    @Environment(AppModel.self) private var app
    @State private var name = ""
    @State private var userName = ""
    @State private var persona = ""
    @State private var saving = false

    var body: some View {
        Form {
            Section("Names") {
                TextField("Assistant name", text: $name)
                TextField("Calls you", text: $userName)
            }
            Section {
                TextEditor(text: $persona).frame(minHeight: 200)
            } header: {
                Text("Core directive")
            } footer: {
                Text("The instruction at the top of every conversation with the main brain.")
            }
            Section {
                Button {
                    saving = true
                    Task {
                        if await app.admin.saveSettings(["assistant_name": name, "user_name": userName, "system_persona": persona]) {
                            Haptics.success(); app.show("Persona saved")
                        }
                        saving = false
                    }
                } label: { HStack { Spacer(); if saving { ProgressView() } else { Text("Save").bold() }; Spacer() } }
                .disabled(saving || name.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .pixelScreen()
        .navigationTitle("Persona")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if app.admin.settings == nil { await app.admin.loadSettings() }
            let s = app.admin.settings
            name = s?["assistant_name"]?.string ?? "PixelBro"
            userName = s?["user_name"]?.string ?? ""
            persona = s?["system_persona"]?.string ?? ""
        }
        .overlay(alignment: .bottom) { ErrorBar(text: app.admin.lastError) { app.admin.lastError = nil } }
    }
}
