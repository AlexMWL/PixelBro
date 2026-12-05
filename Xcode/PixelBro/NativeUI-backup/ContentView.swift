import SwiftUI

/// Pairing until this iPhone is paired with the Mac, then the app.
struct ContentView: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        @Bindable var app = app
        Group {
            if app.paired {
                MainTabs()
            } else {
                PairingView()
            }
        }
        .tint(app.opActive ? Theme.op : Theme.brand)
        .toast($app.toast)
        .preferredColorScheme(.dark)
        .animation(.smooth, value: app.paired)
    }
}

struct MainTabs: View {
    @Environment(AppModel.self) private var app
    @State private var tab = MainTabs.initialTab

    var body: some View {
        TabView(selection: $tab) {
            Tab("Chats", systemImage: "bubble.left.and.bubble.right.fill", value: "chats") { ChatsView() }
            Tab("Gallery", systemImage: "photo.stack.fill", value: "gallery") { GalleryView() }
            Tab("Life OS", systemImage: "checklist", value: "life") { LifeView() }
            Tab(app.canAdmin ? "Control" : "System", systemImage: app.opActive ? "crown.fill" : "dial.medium.fill",
                value: "control") { ControlView() }
                .badge(app.admin.gate?.is_locked == true ? Text("!") : nil)
            Tab("You", systemImage: "person.crop.circle.fill", value: "settings") { SettingsView() }
        }
        .tabBarMinimizeBehavior(.onScrollDown)
    }

    /// Debug builds: `-tab gallery` opens on that tab (for automated screenshots).
    static var initialTab: String {
        #if DEBUG
        let t = UserDefaults.standard.string(forKey: "tab") ?? "chats"
        return t == "system" ? "control" : t
        #else
        return "chats"
        #endif
    }
}

#Preview {
    ContentView().environment(AppModel())
}
