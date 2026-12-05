import SwiftUI

/// The native shell: it runs PixelBro's screens (a signed, remotely updated web bundle) and keeps the device key,
/// the pinned connection, Face ID and the on-device AI. See Shell/ShellModel.swift.
@main struct MyApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var shell = ShellModel()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            ShellRootView()
                .environment(shell)
                .onAppear { shell.start(); PushNotifications.shared.setUp(shell: shell) }
                .onChange(of: phase) { _, new in
                    switch new {
                    case .active: shell.becameActive()
                    case .background: shell.wentToBackground()
                    default: break
                    }
                }
        }
    }
}
