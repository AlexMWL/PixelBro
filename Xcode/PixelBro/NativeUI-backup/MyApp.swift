import SwiftUI

@main struct MyApp: App {
    @State private var app = AppModel()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environment(app)
                .tint(Theme.brand)
                .onAppear { app.start() }
                .onChange(of: phase) { _, new in
                    switch new {
                    case .active: app.becameActive()
                    case .background: app.wentToBackground()
                    default: break
                    }
                }
        }
    }
}
