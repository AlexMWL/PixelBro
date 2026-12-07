import SwiftUI

struct SettingsView: View {
    @Environment(AppModel.self) private var app
    @State private var remote = ""
    @State private var confirmUnpair = false
    @State private var myName = ""
    @State private var deviceName = ""

    private var nameChanged: Bool {
        let n = myName.trimmingCharacters(in: .whitespaces)
        return !n.isEmpty && n != (app.session?.active_profile?["display_name"]?.string ?? "")
    }
    private var deviceChanged: Bool {
        let n = deviceName.trimmingCharacters(in: .whitespaces)
        return !n.isEmpty && n != (app.session?.device_name ?? "")
    }

    private func saveName() {
        guard nameChanged, let id = app.session?.profile_id else { return }
        let n = myName.trimmingCharacters(in: .whitespaces)
        Task { if await app.updateProfile(id, ["display_name": n]) { Haptics.success(); app.show("You're now \(n)") } }
    }

    private func saveDevice() {
        guard deviceChanged else { return }
        let n = deviceName.trimmingCharacters(in: .whitespaces)
        Task { if await app.renameDevice(n) { Haptics.success(); app.show("This iPhone is now “\(n)”") } }
    }

    private func fillNames() {
        myName = app.session?.active_profile?["display_name"]?.string ?? ""
        deviceName = app.session?.device_name ?? ""
    }

    var body: some View {
        @Bindable var app = app
        NavigationStack {
            Form {
                Section {
                    RoleHero()
                        .listRowBackground(Color.clear)
                        .listRowInsets(EdgeInsets())
                }
                if app.canOp || app.opActive {
                    Section {
                        OpModeCard()
                            .listRowBackground(Color.clear)
                            .listRowInsets(EdgeInsets())
                    } footer: {
                        Text("The Mac allows OP mode for this iPhone. Turning it on asks for Face ID and tells the Mac. Only the Mac itself can allow or remove OP mode, and powering off always needs the Mac.")
                    }
                }
                Section {
                    PermissionRow(title: "Pairing code", symbol: "key.fill",
                                  value: app.canShowCode ? "Allowed" : "Not allowed", on: app.canShowCode, color: Theme.ok)
                    PermissionRow(title: "Admin settings", symbol: "shield.lefthalf.filled",
                                  value: app.session?.can_access_admin == true ? "Allowed" : "Not allowed",
                                  on: app.session?.can_access_admin == true, color: Theme.ok)
                    PermissionRow(title: "OP mode", symbol: "crown.fill",
                                  value: app.opActive ? "On" : app.canOp ? "Allowed" : "Not allowed",
                                  on: app.opActive || app.canOp, color: app.opActive ? Theme.op : Theme.ok)
                } header: {
                    Text("What the Mac allows")
                } footer: {
                    Text("The host changes these on the Mac under Devices. They update here straight away.")
                }
                Section("Connection") {
                    LabeledContent("Status") {
                        Text(app.connected ? (app.api.lastWasLocal ? "Connected at home" : "Connected through the internet") : "Not connected")
                            .foregroundStyle(app.connected ? Theme.ok : .secondary)
                    }
                    LabeledContent("Mac on this network", value: app.locator.localBase?.host() ?? "Not found")
                    TextField("Server address", text: $remote)
                        .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                        .onSubmit {
                            if let url = URL(string: remote), url.scheme == "https" { app.api.remoteBase = url }
                        }
                    Button("Look for the Mac again") { app.locator.restart() }
                }

                Section {
                    Toggle("Help the Mac while the app is open", isOn: Binding(get: { app.worker.enabled }, set: { app.setHelping($0) }))
                    Toggle("Answer here when the Mac can't be reached", isOn: $app.answerOnPhoneWhenOffline)
                        .disabled(!app.ai.isAvailable)
                    Toggle("Read photos before sending", isOn: $app.processPhotos)
                    LabeledContent("On-device model", value: app.ai.statusText)
                } header: {
                    Text("On this iPhone")
                } footer: {
                    Text("Helping: while the app is open, the Mac can ask this iPhone to read the text in your pictures, or to answer your chats when it's busy with a big job. It only ever sends your own pictures and chats. Reading photos: text and what's in a photo are found on the iPhone and sent with it; big photos and HEIC are converted to a smaller JPEG first.")
                }

                Section {
                    HStack {
                        Label("Your name", systemImage: "person.fill")
                        TextField("Your name", text: $myName).multilineTextAlignment(.trailing)
                            .submitLabel(.done)
                            .onSubmit { saveName() }
                    }
                    HStack {
                        Label("Device name", systemImage: "iphone")
                        TextField("Device name", text: $deviceName).multilineTextAlignment(.trailing)
                            .submitLabel(.done)
                            .onSubmit { saveDevice() }
                    }
                    if nameChanged || deviceChanged {
                        Button("Save names") { if nameChanged { saveName() }; if deviceChanged { saveDevice() } }
                    }
                    if let id = app.session?.profile_id {
                        NavigationLink { DossierDetail(profileId: id) } label: { Label("Your dossier", systemImage: "doc.text.magnifyingglass") }
                    }
                } header: {
                    Text("Names")
                } footer: {
                    Text("Your name is how you appear to PixelBro and everyone in shared chats. The device name is how this iPhone shows up on the Mac.")
                }

                Section("This device") {
                    LabeledContent("Device key", value: DeviceIdentity.shared.usesSecureEnclave ? "Secure Enclave" : "Keychain (simulator)")
                    LabeledContent("Device id", value: String((DeviceIdentity.shared.deviceId ?? "–").prefix(14)))
                }

                Section {
                    Button("Unpair this iPhone", role: .destructive) { confirmUnpair = true }
                } footer: {
                    Text("Forgets the pairing and the device key. The Mac's host can also remove this iPhone under Devices.")
                }
            }
            .pixelScreen(accent: app.opActive ? Theme.op : Theme.brand)
            .navigationTitle("You")
            .overlay(alignment: .bottom) { ErrorBar(text: app.lastError) { app.lastError = nil } }
            .refreshable { await app.loadSession() }
            .onAppear { remote = app.api.remoteBase.absoluteString; fillNames() }
            .onChange(of: app.session?.device_name) { _, _ in fillNames() }
            #if DEBUG
            .task {
                // Test hook (debug builds only): -renameTest "Device name|Your name"
                guard let t = UserDefaults.standard.string(forKey: "renameTest") else { return }
                UserDefaults.standard.removeObject(forKey: "renameTest")
                try? await Task.sleep(for: .seconds(3))
                let parts = t.split(separator: "|").map(String.init)
                deviceName = parts[0]; saveDevice()
                if parts.count > 1 { myName = parts[1]; saveName() }
            }
            #endif
            .confirmationDialog("Unpair this iPhone?", isPresented: $confirmUnpair, titleVisibility: .visible) {
                Button("Unpair", role: .destructive) { app.unpair() }
            } message: {
                Text("You'll need a new code from the Mac to pair again.")
            }
        }
    }
}

struct PermissionRow: View {
    let title: String
    let symbol: String
    let value: String
    let on: Bool
    let color: Color
    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: symbol).foregroundStyle(on ? color : .secondary).frame(width: 22)
            Text(title)
            Spacer()
            Text(value).foregroundStyle(on ? color : .secondary)
        }
    }
}
