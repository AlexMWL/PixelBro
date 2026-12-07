import SwiftUI

/// "People" strip on Life OS: everyone PixelBro keeps a dossier on.
struct DossierStrip: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 12) {
                ForEach(sorted) { d in
                    NavigationLink { DossierDetail(profileId: d.profile_id) } label: { DossierCard(dossier: d, isMe: d.profile_id == app.session?.profile_id) }
                        .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 2)
            .padding(.vertical, 4)
        }
        .scrollClipDisabled()
    }

    /// You first, then the rest by how much they talk to PixelBro.
    private var sorted: [Dossier] {
        app.dossiers.sorted {
            if ($0.profile_id == app.session?.profile_id) != ($1.profile_id == app.session?.profile_id) {
                return $0.profile_id == app.session?.profile_id
            }
            return ($0.interaction_count ?? 0) > ($1.interaction_count ?? 0)
        }
    }
}

struct DossierAvatar: View {
    let dossier: Dossier
    var size: CGFloat = 54
    var body: some View {
        let color = Color(hex: dossier.avatar_color) ?? Theme.brand
        Text(dossier.initials.isEmpty ? "?" : dossier.initials)
            .font(.system(size: size * 0.36, weight: .bold, design: .rounded))
            .foregroundStyle(.white)
            .frame(width: size, height: size)
            .background(LinearGradient(colors: [color.opacity(0.95), color.opacity(0.45), Theme.violet.opacity(0.6)],
                                       startPoint: .topLeading, endPoint: .bottomTrailing), in: Circle())
            .overlay(Circle().strokeBorder(.white.opacity(0.3), lineWidth: 1))
            .shadow(color: color.opacity(0.45), radius: size * 0.18)
    }
}

struct DossierCard: View {
    let dossier: Dossier
    var isMe = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top) {
                DossierAvatar(dossier: dossier, size: 46)
                Spacer()
                if isMe { Badge(text: "You", color: Theme.mac) }
                else if dossier.limited == true { Image(systemName: "lock.fill").font(.caption2).foregroundStyle(.tertiary) }
            }
            Text(dossier.name).font(.headline).lineLimit(1)
            Text(dossier.role_relation ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(2)
            Spacer(minLength: 0)
            Text("\(dossier.interaction_count ?? 0) chats").font(.caption2.monospacedDigit()).foregroundStyle(.tertiary)
                .opacity(dossier.limited == true ? 0 : 1)
        }
        .padding(14)
        .frame(width: 150, height: 172, alignment: .topLeading)
        .glassEffect(.regular.tint((Color(hex: dossier.avatar_color) ?? Theme.brand).opacity(0.12)).interactive(),
                     in: .rect(cornerRadius: 22))
    }
}

/// One person's dossier: how PixelBro sees them and adapts to them. Editable for yourself, or anyone with host controls.
struct DossierDetail: View {
    @Environment(AppModel.self) private var app
    let profileId: String
    @State private var editing = false
    @State private var rescanning = false

    private var d: Dossier? { app.dossiers.first { $0.profile_id == profileId } }
    private var isMe: Bool { profileId == app.session?.profile_id }
    private var canEdit: Bool { isMe || app.isHost }

    var body: some View {
        ScrollView {
            if let d {
                VStack(spacing: 14) {
                    VStack(spacing: 10) {
                        DossierAvatar(dossier: d, size: 88)
                        Text(d.name).font(.title.bold())
                        if let h = d.honorific, !h.isEmpty, h != d.name {
                            Text("PixelBro calls \(isMe ? "you" : "them") “\(h)”").font(.subheadline).foregroundStyle(.secondary)
                        }
                        if let r = d.role_relation, !r.isEmpty { Badge(text: r, color: Color(hex: d.avatar_color) ?? Theme.brand) }
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 10)

                    if d.limited == true {
                        Card {
                            MonoLabel("What PixelBro shares")
                            Text(d.public_summary?.isEmpty == false ? d.public_summary! : "Nothing yet.").font(.callout)
                            Label("Their full dossier is private to them and the host.", systemImage: "lock.fill")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    } else {
                        section("Dossier", d.bio_summary, symbol: "doc.text.magnifyingglass")
                        section("Humour and tone", d.humor_and_tone, symbol: "theatermasks")
                        section("How PixelBro answers \(isMe ? "you" : "them")", d.response_directive, symbol: "text.bubble")
                        if let traits = d.learned_traits, !traits.isEmpty {
                            Card {
                                Label("Learned traits and running gags", systemImage: "sparkles").font(.subheadline.weight(.semibold))
                                FlowChips(items: traits, color: Color(hex: d.avatar_color) ?? Theme.violet)
                            }
                        }
                        if let devs = d.linked_devices, !devs.isEmpty {
                            Card {
                                Label("Devices", systemImage: "iphone.and.arrow.forward").font(.subheadline.weight(.semibold))
                                ForEach(devs, id: \.self) { Text($0).font(.callout).foregroundStyle(.secondary) }
                            }
                        }
                        if let p = d.public_summary, !p.isEmpty { section("What others see", p, symbol: "person.2") }
                        if canEdit {
                            Button {
                                rescanning = true
                                Task {
                                    if await app.rescanProfile(profileId) { Haptics.success(); app.show("Dossier rebuilt from past chats") }
                                    rescanning = false
                                }
                            } label: {
                                HStack { Spacer(); if rescanning { ProgressView() } else { Label("Reread past chats", systemImage: "arrow.triangle.2.circlepath") }; Spacer() }
                            }
                            .buttonStyle(.glass)
                            .disabled(rescanning)
                        }
                    }
                }
                .padding(16)
            }
        }
        .pixelScreen(accent: Color(hex: d?.avatar_color) ?? Theme.brand)
        .navigationTitle(isMe ? "Your dossier" : "Dossier")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if canEdit, d?.limited != true {
                ToolbarItem(placement: .primaryAction) { Button("Edit") { editing = true } }
            }
        }
        .sheet(isPresented: $editing) { if let d { ProfileEditor(dossier: d) } }
        .overlay(alignment: .bottom) { ErrorBar(text: app.lastError) { app.lastError = nil } }
    }

    @ViewBuilder private func section(_ title: String, _ text: String?, symbol: String) -> some View {
        if let text, !text.isEmpty {
            Card {
                Label(title, systemImage: symbol).font(.subheadline.weight(.semibold))
                Text(text).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
            }
        }
    }
}

/// Edit a profile: name, how PixelBro addresses them, role, accent colour and the response directive.
struct ProfileEditor: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    let dossier: Dossier
    @State private var name = ""
    @State private var honorific = ""
    @State private var role = ""
    @State private var directive = ""
    @State private var color = Theme.brand
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                Section("Name") {
                    TextField("Display name", text: $name)
                    TextField("PixelBro calls them", text: $honorific)
                    TextField("Role or relationship", text: $role)
                    ColorPicker("Accent colour", selection: $color, supportsOpacity: false)
                }
                Section {
                    TextEditor(text: $directive).frame(minHeight: 110)
                } header: {
                    Text("How PixelBro should answer")
                } footer: {
                    Text("PixelBro keeps the dossier itself up to date from your chats.")
                }
            }
            .pixelScreen(accent: color)
            .navigationTitle("Edit profile")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        saving = true
                        Task {
                            let ok = await app.updateProfile(dossier.profile_id, [
                                "display_name": name.trimmingCharacters(in: .whitespaces),
                                "honorific": honorific.trimmingCharacters(in: .whitespaces),
                                "role_relation": role.trimmingCharacters(in: .whitespaces),
                                "response_directive": directive,
                                "avatar_color": color.hexString,
                            ])
                            saving = false
                            if ok { Haptics.success(); app.show("Profile saved"); dismiss() }
                        }
                    }
                    .disabled(saving || name.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            .onAppear {
                name = dossier.display_name ?? ""
                honorific = dossier.honorific ?? ""
                role = dossier.role_relation ?? ""
                directive = dossier.response_directive ?? ""
                color = Color(hex: dossier.avatar_color) ?? Theme.brand
            }
        }
    }
}

extension Color {
    var hexString: String {
        let c = UIColor(self).resolvedColor(with: .current)
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        c.getRed(&r, green: &g, blue: &b, alpha: &a)
        func h(_ v: CGFloat) -> Int { Int((min(max(v, 0), 1) * 255).rounded()) }
        return String(format: "#%02x%02x%02x", h(r), h(g), h(b))
    }
}
