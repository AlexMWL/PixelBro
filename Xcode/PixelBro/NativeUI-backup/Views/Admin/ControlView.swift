import SwiftUI

/// The Control tab: who this iPhone is to the Mac, OP mode, the pairing code, live system cards, and (for admins)
/// the host controls. What appears follows the permissions the Mac gives this device.
struct ControlView: View {
    @Environment(AppModel.self) private var app

    enum Page: String, Hashable { case devices, security, models, mind, legion, server }
    @State private var path: [Page] = []

    var body: some View {
        NavigationStack(path: $path) {
            ScrollView {
                VStack(spacing: 16) {
                    RoleHero()
                    if app.canOp || app.opActive { OpModeCard() }
                    if app.canShowCode { CodeCard() }

                    if app.canAdmin {
                        sectionTitle("Host controls")
                        GlassEffectContainer(spacing: 10) {
                            VStack(spacing: 10) {
                                NavigationLink(value: Page.devices) {
                                    NavTile(title: "Devices", subtitle: deviceSubtitle, symbol: "iphone.gen3.radiowaves.left.and.right",
                                            color: Theme.cpu)
                                }
                                NavigationLink(value: Page.security) {
                                    NavTile(title: "Security", subtitle: securitySubtitle, symbol: "lock.shield.fill",
                                            color: app.admin.gate?.is_locked == true ? Theme.brand : Theme.ok,
                                            badge: app.admin.gate?.is_locked == true ? "Locked" : nil)
                                }
                                NavigationLink(value: Page.models) {
                                    NavTile(title: "Models", subtitle: "Brains, health check and storage", symbol: "cpu.fill",
                                            color: Theme.mem)
                                }
                                NavigationLink(value: Page.mind) {
                                    NavTile(title: "PixelBro's mind", subtitle: "Free time, study sessions, preferences, persona",
                                            symbol: "sparkles", color: Theme.brand)
                                }
                                if app.isHost {
                                    NavigationLink(value: Page.legion) {
                                        NavTile(title: "Legion", subtitle: "GPU helper: jobs it takes, updates", symbol: "bolt.fill",
                                                color: Theme.gpu)
                                    }
                                    NavigationLink(value: Page.server) {
                                        NavTile(title: "Server", subtitle: "Restart PixelBro", symbol: "server.rack", color: Theme.op)
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                        }
                    }

                    sectionTitle("Live")
                    SystemCards()
                }
                .padding(16)
                .padding(.bottom, 20)
            }
            .pixelScreen(accent: app.opActive ? Theme.op : Theme.brand)
            .navigationTitle(app.canAdmin ? "Control" : "System")
            .navigationDestination(for: Page.self) { page in
                switch page {
                case .devices: DevicesView()
                case .security: SecurityView()
                case .models: ModelsAdminView()
                case .mind: MindView()
                case .legion: LegionAdminView()
                case .server: ServerView()
                }
            }
            .refreshable {
                await app.loadSession()
                await app.loadTelemetry()
                if app.canAdmin { await app.admin.loadSecurity() }
            }
            .task {
                #if DEBUG
                // Test hooks (debug builds only): -controlPage devices|security|models|mind|legion|server, -opTest on|off
                if let op = UserDefaults.standard.string(forKey: "opTest") {
                    UserDefaults.standard.removeObject(forKey: "opTest")
                    try? await Task.sleep(for: .seconds(2))
                    await app.setOpMode(op == "on")
                    print("[test] op mode:", app.opActive)
                }
                if let p = UserDefaults.standard.string(forKey: "controlPage").flatMap(Page.init(rawValue:)) {
                    UserDefaults.standard.removeObject(forKey: "controlPage")
                    path = [p]
                }
                #endif
                await app.loadSession()
                if app.canAdmin {
                    async let a: Void = app.admin.loadSecurity()
                    async let b: Void = app.admin.loadDevices()
                    _ = await (a, b)
                }
            }
        }
    }

    private var deviceSubtitle: String {
        let n = app.admin.devices.count
        return n == 0 ? "Paired phones and computers" : "\(n) paired · permissions, profiles, guest codes"
    }

    private var securitySubtitle: String {
        guard let g = app.admin.gate else { return "Pairing gate and intrusion log" }
        if g.is_locked == true { return "Pairing locked after failed codes" }
        return "Gate armed · \(g.attempts_remaining ?? 0) tries left"
    }

    private func sectionTitle(_ t: String) -> some View {
        MonoLabel(t).frame(maxWidth: .infinity, alignment: .leading).padding(.top, 6).padding(.leading, 4)
    }
}

/// Top of the Control tab: this iPhone, its role, and the connection.
struct RoleHero: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        let accent = app.opActive ? Theme.op : Theme.brand
        HStack(spacing: 16) {
            ZStack {
                PixelOrb(size: 58, active: app.opActive, tint: accent)
                Image(systemName: app.roleSymbol).font(.system(size: 20, weight: .bold)).foregroundStyle(.white)
                    .shadow(radius: 3)
            }
            VStack(alignment: .leading, spacing: 5) {
                Text(app.session?.device_name ?? "This iPhone").font(.title3.bold()).lineLimit(1)
                HStack(spacing: 6) {
                    Badge(text: app.roleTitle, color: accent, symbol: app.roleSymbol)
                    Badge(text: app.connected ? (app.api.lastWasLocal ? "Home" : "Internet") : "Offline",
                          color: app.connected ? Theme.ok : Theme.warn,
                          symbol: app.connected ? (app.api.lastWasLocal ? "house.fill" : "globe") : "wifi.slash")
                }
                Text("Signed in as \(app.profileName)").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
        }
        .padding(18)
        .glassEffect(.regular.tint(accent.opacity(0.12)), in: .rect(cornerRadius: 28))
    }
}
