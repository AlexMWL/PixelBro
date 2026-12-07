import SwiftUI

/// Paired devices, their permissions and profiles, and one-time guest codes.
/// Admins can look; changing anything needs host controls (OP mode), like on the web.
struct DevicesView: View {
    @Environment(AppModel.self) private var app
    @State private var confirmRegenerate = false
    @State private var showMerge = false

    var body: some View {
        let admin = app.admin
        List {
            if !app.isHost {
                Section {
                    Label("You can see devices. Changing them needs OP mode.", systemImage: "eye")
                        .font(.footnote).foregroundStyle(.secondary)
                }
            }
            Section {
                ForEach(admin.devices) { d in
                    NavigationLink { DeviceDetail(deviceId: d.device_id) } label: { DeviceRow(device: d, isMe: d.device_id == app.session?.device_id) }
                }
                if admin.devices.isEmpty { Text("No paired devices").foregroundStyle(.secondary) }
            } header: {
                Text("Paired devices")
            }

            if app.isHost {
                Section {
                    Button { showMerge = true } label: {
                        Label("Merge devices into one person", systemImage: "person.2.badge.plus.fill")
                    }
                    .disabled(admin.devices.count < 2)
                } footer: {
                    Text("For someone with several devices: they share one profile, one dossier, and their chats and pictures.")
                }

                Section {
                    if !admin.freshGuestCodes.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Label("Shown only now. Copy them somewhere safe.", systemImage: "exclamationmark.triangle.fill")
                                .font(.caption).foregroundStyle(Theme.warn)
                            ForEach(admin.freshGuestCodes) { g in
                                HStack {
                                    Text(g.name).font(.caption).foregroundStyle(.secondary).frame(width: 64, alignment: .leading)
                                    Text(g.code ?? "").font(.system(.body, design: .monospaced).weight(.bold)).textSelection(.enabled)
                                    Spacer()
                                    Button { UIPasteboard.general.string = g.code; Haptics.success() } label: { Image(systemName: "doc.on.doc") }
                                        .buttonStyle(.borderless)
                                }
                            }
                        }
                    }
                    ForEach(admin.guestCodes) { g in
                        HStack {
                            Text(g.name)
                            Spacer()
                            if g.used == true {
                                Text(g.used_by?.isEmpty == false ? "Used by \(g.used_by!)" : "Used").font(.caption).foregroundStyle(.secondary)
                                    .strikethrough()
                            } else {
                                Badge(text: "Unused", color: Theme.ok)
                            }
                        }
                    }
                    Button { confirmRegenerate = true } label: { Label("Generate new set", systemImage: "wand.and.stars") }
                } header: {
                    Text("One-time guest codes")
                } footer: {
                    Text("Each works once, for one new device, and never expires. Generating a new set retires every unused code.")
                }
            }
        }
        .pixelScreen()
        .navigationTitle("Devices")
        .refreshable { await admin.loadDevices(); if app.isHost { await admin.loadGuestCodes() } }
        .task { await admin.loadDevices(); if app.isHost { await admin.loadGuestCodes() } }
        .onDisappear { admin.freshGuestCodes = [] }
        .sheet(isPresented: $showMerge) { MergeDevicesSheet() }
        .confirmationDialog("Generate new guest codes?", isPresented: $confirmRegenerate, titleVisibility: .visible) {
            Button("Generate", role: .destructive) { Task { await admin.regenerateGuestCodes() } }
        } message: {
            Text("Every unused guest code stops working.")
        }
        .overlay(alignment: .bottom) { ErrorBar(text: admin.lastError) { admin.lastError = nil } }
    }
}

struct DeviceRow: View {
    let device: RemoteDevice
    var isMe = false

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: device.symbol)
                .font(.title3)
                .frame(width: 40, height: 40)
                .foregroundStyle(device.opActive ? Theme.op : Theme.cpu)
                .background((device.opActive ? Theme.op : Theme.cpu).opacity(0.15), in: RoundedRectangle(cornerRadius: 11))
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(device.device_name).font(.headline).lineLimit(1)
                    if isMe { Badge(text: "This iPhone", color: Theme.mac) }
                }
                HStack(spacing: 5) {
                    if device.opActive { Badge(text: "OP", color: Theme.op, symbol: "crown.fill") }
                    else if device.opAllowed { Badge(text: "OP allowed", color: Theme.op) }
                    if device.admin { Badge(text: "Admin", color: Theme.violet) }
                    if device.showCode { Badge(text: "Code", color: Theme.brand) }
                    if !device.keyBound { Badge(text: "No key", color: Theme.warn) }
                }
                Text("Seen \(device.last_seen_at?.relativeDate ?? "never")").font(.caption2).foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 2)
    }
}

struct DeviceDetail: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    let deviceId: String
    @State private var name = ""
    @State private var confirmRevoke = false

    private var device: RemoteDevice? { app.admin.devices.first { $0.device_id == deviceId } }

    var body: some View {
        let editable = app.isHost
        Form {
            if let d = device {
                Section {
                    HStack(spacing: 14) {
                        Image(systemName: d.symbol).font(.system(size: 30)).foregroundStyle(Theme.cpu)
                            .frame(width: 60, height: 60).background(Theme.cpu.opacity(0.15), in: RoundedRectangle(cornerRadius: 16))
                        VStack(alignment: .leading, spacing: 3) {
                            Text(d.device_name).font(.title3.bold())
                            Text(d.keyBound ? "Signs in with its own device key" : "Cookie only (no device key)")
                                .font(.caption).foregroundStyle(d.keyBound ? Theme.ok : Theme.warn)
                        }
                    }
                    .listRowBackground(Color.clear)
                }

                Section("Name") {
                    TextField("Device name", text: $name).disabled(!editable)
                        .onSubmit { Task { await app.admin.updateDevice(deviceId, ["device_name": name]) } }
                }

                Section {
                    Toggle(isOn: binding(\.admin, key: "allow_admin")) {
                        Label("Admin settings", systemImage: "shield.lefthalf.filled")
                    }
                    Toggle(isOn: binding(\.showCode, key: "allow_show_code")) {
                        Label("See the pairing code", systemImage: "key.fill")
                    }
                    PermissionRow(title: "OP mode", symbol: "crown.fill",
                                  value: d.opAllowed ? (d.opActive ? "On now" : "Allowed") : "Not allowed",
                                  on: d.opAllowed, color: Theme.op)
                } header: {
                    Text("Permissions")
                } footer: {
                    Text(editable ? "Allowing OP mode can only be changed on the Mac itself."
                                  : "Changing permissions needs OP mode.")
                }
                .disabled(!editable)

                Section("Profile") {
                    Picker("Signed in as", selection: Binding(
                        get: { d.profile_id ?? "" },
                        set: { v in Task { await app.admin.updateDevice(deviceId, ["profile_id": v]) } })) {
                        ForEach(app.admin.profiles) { p in Text(p.display_name ?? p.profile_id).tag(p.profile_id) }
                    }
                    .disabled(!editable)
                }

                Section("Details") {
                    LabeledContent("Last address", value: d.last_ip ?? "–")
                    LabeledContent("Paired", value: d.first_paired_at?.relativeDate ?? "–")
                    LabeledContent("Last seen", value: d.last_seen_at?.relativeDate ?? "–")
                    Text(d.user_agent ?? "").font(.caption2.monospaced()).foregroundStyle(.secondary)
                }

                if editable {
                    Section {
                        Button("Remove this device", role: .destructive) { confirmRevoke = true }
                    } footer: {
                        Text("It is signed out right away and needs a new code to come back.")
                    }
                }
            } else {
                ContentUnavailableView("Device removed", systemImage: "iphone.slash")
            }
        }
        .pixelScreen()
        .navigationTitle(device?.device_name ?? "Device")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear { name = device?.device_name ?? "" }
        .confirmationDialog("Remove \(device?.device_name ?? "this device")?", isPresented: $confirmRevoke, titleVisibility: .visible) {
            Button("Remove", role: .destructive) {
                if let d = device { Task { await app.admin.revoke(d); dismiss() } }
            }
        }
        .overlay(alignment: .bottom) { ErrorBar(text: app.admin.lastError) { app.admin.lastError = nil } }
    }

    private func binding(_ path: KeyPath<RemoteDevice, Bool>, key: String) -> Binding<Bool> {
        Binding(
            get: { device?[keyPath: path] ?? false },
            set: { v in Haptics.tap(); Task { await app.admin.updateDevice(deviceId, [key: v]) } }
        )
    }
}

/// A dismissible error line pinned to the bottom of admin screens.
struct ErrorBar: View {
    let text: String?
    var dismiss: () -> Void
    var body: some View {
        if let text {
            HStack(spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Theme.brand)
                Text(text).font(.footnote).lineLimit(3)
                Spacer()
                Button(action: dismiss) { Image(systemName: "xmark") }.accessibilityLabel("Dismiss")
            }
            .padding(14)
            .glassEffect(.regular.tint(Theme.brand.opacity(0.15)), in: .rect(cornerRadius: 18))
            .padding(16)
            .transition(.move(edge: .bottom).combined(with: .opacity))
        }
    }
}

/// Host controls: pick devices that belong to one person, choose which profile to keep, and fold the others in.
struct MergeDevicesSheet: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    @State private var picked: Set<String> = []
    @State private var target = ""
    @State private var confirm = false
    @State private var working = false

    static let protected: Set<String> = ["usr-host", "usr-guest"]

    private var devices: [RemoteDevice] { app.admin.devices }
    private var pickedDevices: [RemoteDevice] { devices.filter { picked.contains($0.device_id) } }
    /// The selected devices' current profiles: the candidates to keep.
    private var candidateProfiles: [UserProfile] {
        let ids = Set(pickedDevices.compactMap(\.profile_id))
        return app.admin.profiles.filter { ids.contains($0.profile_id) }
    }
    /// Profiles that disappear into the kept one (never the Host or Guest profile).
    private var folding: [UserProfile] {
        candidateProfiles.filter { $0.profile_id != target && !Self.protected.contains($0.profile_id) }
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    ForEach(devices) { d in
                        Button {
                            Haptics.tap()
                            if picked.contains(d.device_id) { picked.remove(d.device_id) } else { picked.insert(d.device_id) }
                            if !candidateProfiles.contains(where: { $0.profile_id == target }) {
                                target = candidateProfiles.first?.profile_id ?? ""
                            }
                        } label: {
                            HStack(spacing: 12) {
                                Image(systemName: picked.contains(d.device_id) ? "checkmark.circle.fill" : "circle")
                                    .font(.title3).foregroundStyle(picked.contains(d.device_id) ? Theme.brand : .secondary)
                                    .contentTransition(.symbolEffect(.replace))
                                Image(systemName: d.symbol).foregroundStyle(Theme.cpu).frame(width: 24)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(d.device_name).foregroundStyle(.primary)
                                    Text(name(of: d.profile_id)).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                } header: {
                    Text("1 · Devices that belong to one person")
                }

                if picked.count >= 1 {
                    Section {
                        Picker("Keep", selection: $target) {
                            ForEach(app.admin.profiles) { p in
                                Text(p.display_name ?? p.profile_id).tag(p.profile_id)
                            }
                        }
                        .pickerStyle(.navigationLink)
                    } header: {
                        Text("2 · Profile to keep")
                    } footer: {
                        Text("All the chosen devices sign in as this profile.")
                    }
                }

                if !folding.isEmpty {
                    Section {
                        ForEach(folding) { p in
                            Label(p.display_name ?? p.profile_id, systemImage: "arrow.turn.down.right").foregroundStyle(.secondary)
                        }
                    } header: {
                        Text("Merged in and removed")
                    } footer: {
                        Text("Their chats, pictures, songs, videos, files and ratings move to \(name(of: target)), and their learned traits are combined. The Host and Guest profiles are never removed.")
                    }
                }
            }
            .pixelScreen()
            .navigationTitle("Merge devices")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Merge") { confirm = true }
                        .disabled(working || picked.isEmpty || target.isEmpty)
                }
            }
            .confirmationDialog("Merge into \(name(of: target))?", isPresented: $confirm, titleVisibility: .visible) {
                Button(folding.isEmpty ? "Move \(picked.count) device\(picked.count == 1 ? "" : "s")" : "Merge and remove \(folding.count) profile\(folding.count == 1 ? "" : "s")",
                       role: .destructive) {
                    working = true
                    Task {
                        let ok = await app.admin.merge(devices: Array(picked), into: target, foldProfiles: folding.map(\.profile_id))
                        working = false
                        if ok {
                            Haptics.success()
                            app.show("Merged into \(name(of: target))", symbol: "person.2.fill")
                            await app.loadDossiers()
                            dismiss()
                        }
                    }
                }
            } message: {
                Text(folding.isEmpty ? "The devices switch to this profile." : "This can't be undone.")
            }
            .overlay(alignment: .bottom) { ErrorBar(text: app.admin.lastError) { app.admin.lastError = nil } }
        }
    }

    private func name(of id: String?) -> String {
        guard let id else { return "No profile" }
        return app.admin.profiles.first { $0.profile_id == id }?.display_name ?? id
    }
}
