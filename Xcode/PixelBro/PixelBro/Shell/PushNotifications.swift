import UIKit
import UserNotifications

/// Notifications (2026-11-19): asks iOS for permission, registers with Apple's push service and hands the device token
/// to PixelBro's server, which sends the notifications itself (backend/notify.py, signed with its own APNs key). A tap
/// opens the chat it's about. Bridge: notify.status, notify.request, notify.disable.
final class PushNotifications: NSObject, UNUserNotificationCenterDelegate {
    static let shared = PushNotifications()
    weak var shell: ShellModel?
    private(set) var lastError = ""
    private var pendingOpen: [String: Any]?
    private let tokenKey = "apnsToken"

    var token: String { UserDefaults.standard.string(forKey: tokenKey) ?? "" }

    /// Tokens from Xcode-installed (development-signed) builds belong to Apple's sandbox; App Store/TestFlight to production
    private var environment: String {
        #if targetEnvironment(simulator)
        return "development"
        #else
        guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"),
              let raw = try? Data(contentsOf: url), let text = String(data: raw, encoding: .isoLatin1) else { return "production" }
        return text.range(of: #"<key>aps-environment</key>\s*<string>production</string>"#, options: .regularExpression) != nil
            ? "production" : "development"
        #endif
    }

    func setUp(shell: ShellModel) {
        self.shell = shell
        UNUserNotificationCenter.current().delegate = self
        Task { if await authorization() == "authorized" { UIApplication.shared.registerForRemoteNotifications() } }
    }

    func authorization() async -> String {
        switch await UNUserNotificationCenter.current().notificationSettings().authorizationStatus {
        case .authorized: return "authorized"
        case .provisional, .ephemeral: return "authorized"
        case .denied: return "denied"
        case .notDetermined: return "notDetermined"
        @unknown default: return "notDetermined"
        }
    }

    func status() async -> [String: Any] {
        ["supported": true, "permission": await authorization(), "registered": !token.isEmpty, "error": lastError,
         "platform": "ios"]
    }

    /// Shows iOS's permission prompt (only the first time; afterwards the Settings app decides) and registers.
    func request() async -> [String: Any] {
        let granted = (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        if granted { UIApplication.shared.registerForRemoteNotifications() }
        return await status()
    }

    func disable() async {
        UIApplication.shared.unregisterForRemoteNotifications()
        UserDefaults.standard.removeObject(forKey: tokenKey)
        _ = try? await shell?.api.send("/api/v1/notify/device", method: "DELETE")
    }

    func didRegister(_ data: Data) {
        let hex = data.map { String(format: "%02x", $0) }.joined()
        UserDefaults.standard.set(hex, forKey: tokenKey)
        lastError = ""
        Task { await sendToken() }
    }

    func didFail(_ error: Error) { lastError = error.localizedDescription }

    /// (Again after pairing: the server ties the token to this paired device.)
    func sendToken() async {
        guard !token.isEmpty, let shell, shell.paired else { return }
        do {
            _ = try await shell.api.send("/api/v1/notify/device", json: ["platform": "ios", "token": token, "env": environment])
        } catch { lastError = "Couldn't tell the server: \(error.localizedDescription)" }
    }

    /// The page asks once it's loaded, so a tap that launched the app still opens its chat.
    func takePendingOpen() -> [String: Any]? { defer { pendingOpen = nil }; return pendingOpen }

    // MARK: UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification)
        async -> UNNotificationPresentationOptions {
        // While the app is open its own screens already show replies; other events still get a banner
        let kind = notification.request.content.userInfo["kind"] as? String ?? ""
        return kind == "reply" ? [.list] : [.banner, .sound, .list]
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let info = response.notification.request.content.userInfo
        // message_id: the page opens the chat at that message (2026-11-29)
        let mid = (info["message_id"] as? NSNumber)?.intValue ?? Int(info["message_id"] as? String ?? "") ?? 0
        let open: [String: Any] = ["chat_id": info["chat_id"] as? String ?? "", "kind": info["kind"] as? String ?? "",
                                   "message_id": mid]
        await MainActor.run {
            if let shell = self.shell, shell.pageLoaded { shell.emit("notify_open", open) } else { self.pendingOpen = open }
        }
    }
}

/// UIKit callbacks SwiftUI doesn't offer (the APNs device token)
final class AppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        PushNotifications.shared.didRegister(deviceToken)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        PushNotifications.shared.didFail(error)
    }
}
