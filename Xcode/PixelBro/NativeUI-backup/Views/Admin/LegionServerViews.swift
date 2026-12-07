import SwiftUI

/// The Legion GPU helper (host controls): which jobs it takes, private chats, and signed updates.
struct LegionAdminView: View {
    @Environment(AppModel.self) private var app
    @State private var confirmUpdate = false

    static let roles: [(String, String, String)] = [
        ("diffusion", "Images", "photo.fill"), ("music", "Songs and movie scores", "music.note"),
        ("coding", "Coding specialist", "chevron.left.forwardslash.chevron.right"),
        ("reasoning", "Deep reasoning", "brain"), ("standby", "Chat while the Mac is busy", "bubble.left.fill"),
    ]

    var body: some View {
        let admin = app.admin
        let lg = admin.legion
        Form {
            Section {
                HStack(spacing: 14) {
                    Image(systemName: "bolt.fill").font(.title).foregroundStyle(lg?.online == true ? Theme.gpu : .secondary)
                        .frame(width: 56, height: 56)
                        .background((lg?.online == true ? Theme.gpu : Color.gray).opacity(0.16), in: RoundedRectangle(cornerRadius: 16))
                        .symbolEffect(.pulse, isActive: lg?.online == true)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(lg?.name ?? "Legion").font(.title3.bold())
                        Badge(text: lg?.paired != true ? "Not paired" : lg?.online == true ? "Online" : "Offline",
                              color: lg?.online == true ? Theme.ok : Theme.warn)
                        if let v = lg?.version, !v.isEmpty { Text("Worker \(v)").font(.caption).foregroundStyle(.secondary) }
                    }
                }
                .listRowBackground(Color.clear)
                if let e = lg?.error, !e.isEmpty, lg?.online != true {
                    Text(e).font(.caption).foregroundStyle(.secondary)
                }
            }

            if lg?.paired == true {
                Section {
                    ForEach(Self.roles, id: \.0) { r in
                        Toggle(isOn: Binding(
                            get: { lg?.roles?[r.0] ?? false },
                            set: { v in
                                var roles = lg?.roles ?? [:]
                                roles[r.0] = v
                                Task { await admin.saveLegion(roles: roles) }
                            })) {
                            Label(r.1, systemImage: r.2)
                        }
                    }
                    Toggle(isOn: Binding(get: { lg?.allow_private ?? false },
                                         set: { v in Task { await admin.saveLegion(allowPrivate: v) } })) {
                        Label("Private chats too", systemImage: "eye.slash.fill")
                    }
                } header: {
                    Text("Jobs it takes")
                } footer: {
                    Text("When it's connected the Legion takes these first, since it's faster. Off for private chats keeps their jobs on the Mac.")
                }

                Section {
                    let up = admin.legionUpdate
                    LabeledContent("On the Legion", value: up?.legion_version?.isEmpty == false ? up!.legion_version! : "–")
                    LabeledContent("On the Mac", value: up?.local_version ?? "–")
                    if up?.update_available == true {
                        Button {
                            confirmUpdate = true
                        } label: {
                            HStack {
                                Label("Install the update", systemImage: "arrow.down.circle.fill")
                                Spacer()
                                if admin.legionUpdating { ProgressView() }
                            }
                        }
                        .disabled(admin.legionUpdating || up?.remembered != true || up?.busy == true)
                        if up?.remembered != true {
                            Text("The update passphrase isn't remembered on the Mac, so updates are sent from the web app.")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    } else {
                        Label(up?.online == true ? "Up to date" : "Checks when the Legion is online", systemImage: "checkmark.circle")
                            .foregroundStyle(.secondary)
                    }
                } header: {
                    Text("Software")
                } footer: {
                    Text("Updates are signed on the Mac and the Legion checks the signature before installing.")
                }
            }
        }
        .pixelScreen()
        .navigationTitle("Legion")
        .refreshable { await admin.loadLegion() }
        .task { await admin.loadLegion() }
        .confirmationDialog("Install the Legion update?", isPresented: $confirmUpdate, titleVisibility: .visible) {
            Button("Install") { Task { await admin.pushLegionUpdate() } }
        } message: {
            Text("The Legion restarts with the new version (about a minute). Jobs go to the Mac meanwhile.")
        }
        .onChange(of: admin.notice) { _, n in if let n { app.show(n); admin.notice = nil } }
        .overlay(alignment: .bottom) { ErrorBar(text: admin.lastError) { admin.lastError = nil } }
    }
}

/// Restart PixelBro on the Mac (host controls). Warns while jobs are running.
struct ServerView: View {
    @Environment(AppModel.self) private var app
    @State private var confirm = false
    @State private var restarting = false

    private var activeJobs: [JobInfo] { app.jobs.filter { $0.status == "working" || $0.status == "queued" } }

    var body: some View {
        ScrollView {
            VStack(spacing: 16) {
                Card(tint: Theme.op) {
                    HStack(spacing: 14) {
                        Image(systemName: "server.rack").font(.title).foregroundStyle(Theme.op)
                        VStack(alignment: .leading, spacing: 3) {
                            Text("PixelBro server").font(.headline)
                            Text(app.telemetry?.chip ?? "Mac").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        StatusDot(color: app.connected ? Theme.ok : Theme.warn, pulsing: app.connected)
                    }
                    if !activeJobs.isEmpty {
                        Label("\(activeJobs.count) job\(activeJobs.count == 1 ? "" : "s") running. Restarting now would stop \(activeJobs.count == 1 ? "it" : "them").",
                              systemImage: "exclamationmark.triangle.fill")
                            .font(.caption).foregroundStyle(Theme.warn)
                        ForEach(activeJobs) { JobCard(job: $0) }
                    }
                    Button(role: .destructive) { confirm = true } label: {
                        HStack { Spacer(); if restarting { ProgressView() } else { Label("Restart PixelBro", systemImage: "arrow.clockwise") }; Spacer() }
                    }
                    .buttonStyle(.glassProminent)
                    .tint(Theme.brand)
                    .disabled(restarting)
                    Text("Every connected device reloads. Private chats live only in the Mac's memory and are erased by a restart. Powering off works only on the Mac itself.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .padding(16)
        }
        .pixelScreen(accent: Theme.op)
        .navigationTitle("Server")
        .task { await app.loadJobs() }
        .confirmationDialog("Restart PixelBro?", isPresented: $confirm, titleVisibility: .visible) {
            Button(activeJobs.isEmpty ? "Restart" : "Restart and stop the jobs", role: .destructive) {
                restarting = true
                Task {
                    if await app.admin.restartServer() { app.show("Restarting… the app reconnects by itself", symbol: "arrow.clockwise") }
                    try? await Task.sleep(for: .seconds(4))
                    restarting = false
                }
            }
        } message: {
            Text(activeJobs.isEmpty ? "It takes about half a minute." : "Running jobs will be stopped.")
        }
        .overlay(alignment: .bottom) { ErrorBar(text: app.admin.lastError) { app.admin.lastError = nil } }
    }
}
