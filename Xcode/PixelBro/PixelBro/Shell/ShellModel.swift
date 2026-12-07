import AVFoundation
import Foundation
import LocalAuthentication
import Observation
import SwiftUI
import UIKit
import WebKit

/// The native tab bar the page asks for (drawn with Liquid Glass by the shell).
struct Chrome: Equatable {
    struct Tab: Identifiable, Equatable { let id: String; let title: String; let symbol: String; let badge: String }
    var tabs: [Tab] = []
    var selected = ""
    var visible = false
    var accent = "brand"
    /// "auto", "light" or "dark" (the page's appearance setting) and the theme's background colour
    var scheme = "dark"
    var bg = ""
}

/// A short native notice at the top (update ready, went back after a failed update).
struct ShellBanner: Equatable {
    enum Kind { case ready, rolledBack, updated }
    let kind: Kind
    let text: String
}

/// The fixed native part of the app. It keeps what iOS only allows native code to do (the device key in the Secure
/// Enclave, the pinned connection to the Mac, Face ID, Apple's on-device model and Vision, the phone-helper jobs) and
/// runs the app's screens, a signed web bundle, in a web view, watching over its updates.
@Observable
final class ShellModel {
    let locator = HostLocator()
    let api: APIClient
    let events: LiveEvents
    let ai = PhoneAI()
    let images = PhoneImages()
    let worker: PhoneWorker
    let localChats = LocalChats()
    let store = WebAppStore()

    @ObservationIgnored let scheme = AppSchemeHandler()
    @ObservationIgnored private var coordinator: WebCoordinator!
    @ObservationIgnored private(set) var webView: WKWebView!
    @ObservationIgnored private(set) var pageLoaded = false
    @ObservationIgnored private var lastCheck = Date.distantPast
    @ObservationIgnored private var wasInBackground = false
    @ObservationIgnored private var backgroundedAt: Date?
    /// A song is playing (the page says so, shell 7): no fresh start (page reload) on return until it stops
    @ObservationIgnored private var audioPlaying = false
    /// The page asks "new version ready, restart?" itself (shell.updateUI), so the native banner stays away
    @ObservationIgnored private var pageHandlesUpdates = false
    /// Away at least this long counts as a fresh start: a downloaded version starts then. A shorter trip to another app
    /// comes back to the same session (the person may have chosen "next time I open the app").
    private static let freshStartAfter: TimeInterval = 600
    @ObservationIgnored private var debugTabUsed = false

    var chrome = Chrome()
    var paired: Bool
    var connected = false
    var signedOutReason: String?
    /// Shown instead of the page when it can't start
    var recovery: String?
    var banner: ShellBanner?
    var keyboardUp = false

    var answerOnPhone: Bool {
        didSet { UserDefaults.standard.set(answerOnPhone, forKey: "answerOnPhone") }
    }
    var processPhotos: Bool {
        didSet { UserDefaults.standard.set(processPhotos, forKey: "processPhotos") }
    }

    init() {
        api = APIClient(locator: locator)
        events = LiveEvents(api: api)
        worker = PhoneWorker(api: api, ai: ai, images: images)
        paired = DeviceIdentity.shared.isPaired
        answerOnPhone = UserDefaults.standard.object(forKey: "answerOnPhone") as? Bool ?? true
        processPhotos = UserDefaults.standard.object(forKey: "processPhotos") as? Bool ?? true
        scheme.shell = self
        coordinator = WebCoordinator(shell: self)
        webView = makeWebView()
        wire()
    }

    // MARK: Setup

    private func makeWebView() -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.setURLSchemeHandler(scheme, forURLScheme: AppSchemeHandler.scheme)
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.preferences.javaScriptCanOpenWindowsAutomatically = false
        let ucc = WKUserContentController()
        ucc.addScriptMessageHandler(coordinator, contentWorld: .page, name: "pb")
        // Errors from the page's very first line on reach the shell, so a version that breaks says why
        ucc.addUserScript(WKUserScript(source: """
        window.addEventListener('error',function(e){try{window.webkit.messageHandlers.pb.postMessage({method:'shell.error',args:{message:String(e.message)+' ('+String(e.filename||'').split('/').pop()+':'+e.lineno+')'}}).catch(function(){})}catch(_){}});
        """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        #if DEBUG
        // Debug builds copy the page's console to Xcode's log (and `simctl launch --console`)
        ucc.add(coordinator, name: "log")
        ucc.addUserScript(WKUserScript(source: """
        (function(){var h=window.webkit.messageHandlers.log;['log','warn','error'].forEach(function(k){var o=console[k];console[k]=function(){var a=[].slice.call(arguments);try{h.postMessage(k+': '+a.map(function(x){try{return typeof x==='string'?x:JSON.stringify(x)}catch(e){return String(x)}}).join(' '))}catch(e){}o.apply(console,a)}});window.addEventListener('error',function(e){h.postMessage('error: '+e.message+' @'+(e.filename||'')+':'+e.lineno)})})();
        """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        #endif
        cfg.userContentController = ucc
        let wv = WKWebView(frame: .zero, configuration: cfg)
        wv.isOpaque = false
        wv.backgroundColor = UIColor(Theme.bgDeep)
        wv.scrollView.backgroundColor = UIColor(Theme.bgDeep)
        wv.scrollView.contentInsetAdjustmentBehavior = .never
        wv.scrollView.isScrollEnabled = false
        wv.scrollView.bounces = false
        wv.allowsBackForwardNavigationGestures = false
        wv.allowsLinkPreview = false
        wv.navigationDelegate = coordinator
        wv.uiDelegate = coordinator
        #if DEBUG
        wv.isInspectable = true
        #endif
        return wv
    }

    private func wire() {
        events.onEvent = { [weak self] type, data in self?.liveEvent(type, data) }
        events.onState = { [weak self] on in
            guard let self else { return }
            self.connected = on
            if on {
                self.events.send(self.worker.hello)
                if Date().timeIntervalSince(self.lastCheck) > 600 { Task { await self.checkUpdate() } }
            }
            self.emit("ws_state", ["connected": on, "local": self.api.lastWasLocal])
        }
        api.onRevoked = { [weak self] in
            self?.signedOut("PixelBro no longer recognises this iPhone (it was removed or its key changed). Pair it again with a new code.")
        }
        worker.onUpdate = { [weak self] in
            guard let self else { return }
            self.emit("worker", self.workerDict)
        }
        var lastImageModel = images.ready?.id
        images.onUpdate = { [weak self] in
            guard let self else { return }
            self.emit("images", self.images.status)
            if self.images.ready?.id != lastImageModel {  // tell the server this phone can (or can't) draw now
                lastImageModel = self.images.ready?.id
                if self.connected { self.events.send(self.worker.hello) }
            }
        }
        store.report = { [weak self] body in
            guard let self, self.paired else { return }
            Task { _ = try? await self.api.send("/api/v1/ios-app/report", json: body) }
        }
        NotificationCenter.default.addObserver(forName: UIResponder.keyboardWillShowNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.keyboardUp = true }
        }
        NotificationCenter.default.addObserver(forName: UIResponder.keyboardWillHideNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.keyboardUp = false }
        }
    }

    // MARK: Lifecycle

    func start() {
        locator.start()
        // PixelBro's songs keep playing with the screen locked or in another app (Info.plist UIBackgroundModes audio),
        // with the lock screen's controls; the session itself starts only when something plays
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .default, options: [])
        #if DEBUG
        let d = UserDefaults.standard
        if d.bool(forKey: "resetPairing") { DeviceIdentity.shared.reset(); paired = false }
        if !paired, let code = d.string(forKey: "pairCode") {
            let name = d.string(forKey: "pairName") ?? "PixelBro app (simulator test)"
            Task {
                do { try await api.pair(code: code, deviceName: name); paired = true; print("[test] paired") }
                catch { print("[test] pairing failed:", error.localizedDescription) }
                loadPage()
                if paired { events.start(); await checkUpdate() }
            }
            return
        }
        #endif
        loadPage()
        guard paired else { return }
        events.start()
        Task { await checkUpdate() }
    }

    func becameActive() {
        locator.restart()
        guard wasInBackground else { return }
        wasInBackground = false
        let away = backgroundedAt.map { Date().timeIntervalSince($0) } ?? 0
        backgroundedAt = nil
        if store.hasPending && away >= Self.freshStartAfter && !audioPlaying {
            loadPage()  // away long enough to count as a fresh start: switch to the downloaded version now
        } else {
            emit("lifecycle", "active")
        }
        if paired {
            events.start()
            if Date().timeIntervalSince(lastCheck) > 600 { Task { await checkUpdate() } }
        }
    }

    func wentToBackground() {
        wasInBackground = true
        backgroundedAt = Date()
        events.stop()  // iOS would suspend it anyway; reconnect cleanly on return
    }

    // MARK: The page

    func loadPage() {
        pageLoaded = false
        guard store.prepareLaunch() != nil else {
            recovery = "PixelBro's screens are missing from this build. Build the app again in Xcode."
            return
        }
        recovery = nil
        if let note = store.rolledBack { banner = ShellBanner(kind: .rolledBack, text: note); store.rolledBack = nil }
        webView.load(URLRequest(url: URL(string: "\(AppSchemeHandler.scheme)://\(AppSchemeHandler.host)/index.html")!))
        store.watch { [weak self] droppedTrial in
            guard let self else { return }
            if droppedTrial { self.loadPage() }
            else { self.recovery = "PixelBro's screens didn't start. \(self.store.lastJSError.map { "(\($0))" } ?? "")" }
        }
    }

    func pageCrashed() {
        if store.failTrialIfAny(why: "the page crashed") { loadPage(); return }
        loadPage()
    }

    func pageReady() {
        pageLoaded = true
        debugTabUsed = true
        recovery = nil
        store.ready()
        #if DEBUG
        if let js = UserDefaults.standard.string(forKey: "evalJS") {
            UserDefaults.standard.removeObject(forKey: "evalJS")
            Task {
                try? await Task.sleep(for: .seconds(3))
                do {
                    let r = try await webView.callAsyncJavaScript(js, arguments: [:], in: nil, contentWorld: .page)
                    print("[test] evalJS:", r.map { "\($0)" } ?? "nil")
                } catch { print("[test] evalJS failed:", error) }
            }
        }
        #endif
        if let note = store.justUpdated { banner = ShellBanner(kind: .updated, text: note); store.justUpdated = nil }
    }

    /// Sends an event to the page (window.__pb.emit).
    func emit(_ type: String, _ data: Any) {
        guard pageLoaded else { return }
        webView.callAsyncJavaScript("window.__pb && window.__pb.emit(t, d)", arguments: ["t": type, "d": data], in: nil,
                                    in: .page) { result in
            #if DEBUG
            if case .failure(let e) = result { print("[shell] emit \(type) failed:", e) }
            #endif
        }
    }

    func selectTab(_ id: String) {
        chrome.selected = id
        #if DEBUG
        print("[shell] tab", id, "page loaded:", pageLoaded)
        #endif
        emit("tab", id)
    }

    @ObservationIgnored private var lastLocal: Bool?
    /// After each request to the Mac: tells the page when the connection switches between home and away.
    func noteRequest() {
        let local = api.lastWasLocal
        if lastLocal != local { lastLocal = local; emit("net", ["local": local]) }
    }

    // MARK: Updates

    func checkUpdate() async {
        guard paired else { return }
        lastCheck = Date()
        let status = await store.check(using: api)
        emit("update", status)
        if store.hasPending {
            if pageLoaded && !wasInBackground {
                // In use: ask (the page's own "restart now / next time" prompt when it has one, else the banner)
                if !pageHandlesUpdates { banner = ShellBanner(kind: .ready, text: store.message) }
            } else {
                loadPage()
            }
        }
    }

    func applyUpdate() {
        banner = nil
        if store.hasPending { loadPage() }
    }

    // MARK: Live events from the Mac

    private func liveEvent(_ type: String, _ data: JSONValue?) {
        switch type {
        case "device_revoked":
            if let me = DeviceIdentity.shared.deviceId, data?["device_id"]?.string == me {
                signedOut("The host removed this iPhone. Ask for a new code to pair it again.")
                return
            }
        case "phone_job": worker.handle(data)
        case "phone_worker": worker.confirmed(data?["enabled"]?.bool ?? false)
        case "ios_app_release": Task { await checkUpdate() }
        default: break
        }
        var payload: Any = NSNull()
        if let data, let enc = try? JSONEncoder().encode(data),
           let obj = try? JSONSerialization.jsonObject(with: enc, options: .fragmentsAllowed) { payload = obj }
        emit("ws", ["type": type, "data": payload])
    }

    func signedOut(_ reason: String) {
        guard paired else { return }
        events.stop()
        DeviceIdentity.shared.reset()
        paired = false
        signedOutReason = reason
        emit("signed_out", ["reason": reason])
    }

    // MARK: State for the page

    var workerDict: [String: Any] {
        ["enabled": worker.enabled, "accepted": worker.accepted, "jobsDone": worker.jobsDone, "current": worker.current ?? ""]
    }

    var thermal: String {
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: return "Normal"
        case .fair: return "Warm"
        case .serious: return "Hot"
        case .critical: return "Very hot"
        @unknown default: return "Unknown"
        }
    }

    var info: [String: Any] {
        var out: [String: Any] = [
            "shell": WebAppStore.shellVersion, "build": store.build, "version": store.version, "factory": store.isFactory,
            "factoryBuild": store.factoryBuild, "keyPinned": store.keyPinned, "update": store.statusDict,
            "model": UIDevice.current.model, "thermal": thermal, "secureEnclave": DeviceIdentity.shared.usesSecureEnclave,
            "deviceId": DeviceIdentity.shared.deviceId ?? "", "ai": ["available": ai.isAvailable, "status": ai.statusText],
            "worker": workerDict, "prefs": ["answerOnPhone": answerOnPhone, "processPhotos": processPhotos,
                                            "theme": UserDefaults.standard.string(forKey: "theme") ?? "",
                                            "appearance": UserDefaults.standard.string(forKey: "appearance") ?? ""],
            "connected": connected, "local": api.lastWasLocal, "localHost": locator.localBase?.host() ?? "",
            "remote": api.remoteBase.absoluteString, "remoteHost": api.remoteBase.host() ?? "", "searching": locator.searching,
            "nativeTabs": true, "images": images.status,
        ]
        #if DEBUG
        if !debugTabUsed {  // launch arguments `-tab x -screen y`: only for the first page load
            if let t = UserDefaults.standard.string(forKey: "tab") { out["debugTab"] = t }
            if let s = UserDefaults.standard.string(forKey: "screen") { out["debugScreen"] = s }
        }
        #endif
        return out
    }

    private func localChatsList() -> Any {
        guard let data = try? JSONEncoder().encode(localChats.chats),
              let obj = try? JSONSerialization.jsonObject(with: data) else { return [Any]() }
        return obj
    }

    // MARK: Bridge (window.webkit.messageHandlers.pb.postMessage({method, args}))

    struct BridgeError: LocalizedError { let message: String; var errorDescription: String? { message } }

    func handle(_ method: String, _ a: [String: Any]) async throws -> Any? {
        switch method {
        case "shell.info": return info
        case "shell.ready": pageReady(); return true
        case "shell.audio":
            audioPlaying = a["playing"] as? Bool ?? false
            return true
        case "shell.error":
            if !store.startedReady { store.lastJSError = String((a["message"] as? String ?? "").prefix(300)) }
            return true
        case "shell.chrome":
            let tabs = (a["tabs"] as? [[String: Any]] ?? []).map {
                Chrome.Tab(id: $0["id"] as? String ?? "", title: $0["title"] as? String ?? "", symbol: $0["symbol"] as? String ?? "circle",
                           badge: $0["badge"] as? String ?? "")
            }
            chrome = Chrome(tabs: tabs, selected: a["selected"] as? String ?? "", visible: a["visible"] as? Bool ?? false,
                            accent: a["accent"] as? String ?? "brand", scheme: a["scheme"] as? String ?? "dark", bg: a["bg"] as? String ?? "")
            if let c = Theme.hex(chrome.bg) { webView.backgroundColor = UIColor(c); webView.scrollView.backgroundColor = UIColor(c) }
            return true
        case "shell.haptic":
            switch a["kind"] as? String {
            case "success": Haptics.success()
            case "warning": Haptics.warning()
            case "error": Haptics.error()
            case "soft": Haptics.soft()
            default: Haptics.tap()
            }
            return true
        case "shell.biometric":
            let ctx = LAContext()
            var err: NSError?
            guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else { return true }  // no passcode set
            return (try? await ctx.evaluatePolicy(.deviceOwnerAuthentication,
                                                  localizedReason: a["reason"] as? String ?? "Confirm it's you")) ?? false
        case "shell.openURL":
            guard let s = a["url"] as? String, let url = URL(string: s), ["http", "https"].contains(url.scheme ?? "") else { return false }
            await UIApplication.shared.open(url)
            return true
        case "shell.copy":
            let text = a["text"] as? String ?? ""
            let secs = a["expires"] as? Double ?? 0
            var opts: [UIPasteboard.OptionsKey: Any] = [.localOnly: true]
            if secs > 0 { opts[.expirationDate] = Date().addingTimeInterval(secs) }
            UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: text]], options: opts)
            return true
        case "shell.share":
            var items: [Any] = []
            if let text = a["text"] as? String { items.append(text) }
            if let path = a["path"] as? String, path.hasPrefix("/") {
                guard let (file, _) = await scheme.cachedMedia(path, shell: self) else { throw BridgeError(message: "Couldn't load that file.") }
                items.append(file)
            }
            guard !items.isEmpty else { return false }
            present(UIActivityViewController(activityItems: items, applicationActivities: nil))
            return true
        case "shell.checkUpdate":
            await checkUpdate()
            return store.statusDict
        case "shell.applyUpdate": applyUpdate(); return true
        case "shell.updateUI":
            pageHandlesUpdates = (a["prompt"] as? Bool) ?? true
            if pageHandlesUpdates, banner?.kind == .ready { banner = nil }
            return true
        case "shell.resetToFactory": store.resetToFactory(); loadPage(); return true

        case "notify.status": return await PushNotifications.shared.status()
        case "notify.request": return await PushNotifications.shared.request()
        case "notify.disable": await PushNotifications.shared.disable(); return true
        case "notify.pending": return PushNotifications.shared.takePendingOpen() ?? [:]

        case "auth.state": return ["paired": paired, "reason": signedOutReason ?? ""]
        case "auth.pair":
            let code = (a["code"] as? String ?? "").trimmingCharacters(in: .whitespaces)
            let name = (a["name"] as? String ?? "iPhone").trimmingCharacters(in: .whitespaces)
            do { try await api.pair(code: code, deviceName: name.isEmpty ? "iPhone" : name) }
            catch { throw BridgeError(message: (error as? APIError)?.message ?? error.localizedDescription) }
            paired = true
            Task { await PushNotifications.shared.sendToken() }  // the notification token now belongs to this pairing
            signedOutReason = nil
            events.start()
            Task { await checkUpdate() }
            return true
        case "auth.unpair":
            events.stop()
            DeviceIdentity.shared.reset()
            paired = false
            signedOutReason = nil
            emit("signed_out", ["reason": ""])
            return true
        case "auth.setRemote":
            guard let s = (a["url"] as? String)?.trimmingCharacters(in: .whitespaces), let url = URL(string: s), url.scheme == "https", url.host() != nil else {
                throw BridgeError(message: "Use an https:// address.")
            }
            api.remoteBase = url
            return true
        case "net.relocate": locator.restart(); return true

        case "ws.send":
            events.send(a)
            return true

        case "ai.status": return ["available": ai.isAvailable, "status": ai.statusText]
        case "ai.stream":
            guard ai.isAvailable else { throw BridgeError(message: ai.statusText) }
            let id = a["id"] as? String ?? ""
            let history = (a["history"] as? [[String: Any]] ?? []).map { PhoneAI.Turn(role: $0["role"] as? String ?? "user", content: $0["content"] as? String ?? "") }
            let latest = a["latest"] as? String ?? ""
            let system = (a["system"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? PhoneAI.persona
            Task {
                var text = ""
                do {
                    for try await partial in ai.stream(system: system, history: history, latest: latest) {
                        text = partial
                        emit("ai_stream", ["id": id, "text": partial])
                    }
                    emit("ai_stream", ["id": id, "text": text, "done": true])
                } catch {
                    emit("ai_stream", ["id": id, "error": error.localizedDescription])
                }
            }
            return true

        case "local.list": return localChatsList()
        case "local.create":
            let c = localChats.create()
            return ["id": c.id, "title": c.title]
        case "local.append":
            localChats.append(a["id"] as? String ?? "", role: a["role"] as? String ?? "user", content: a["content"] as? String ?? "")
            return true
        case "local.delete": localChats.delete(a["id"] as? String ?? ""); return true

        case "images.status": return images.status
        case "images.download":
            images.download(a["id"] as? String ?? "")
            return images.status
        case "images.cancel": images.cancelDownload(); return true
        case "images.delete": images.delete(a["id"] as? String ?? ""); return images.status
        case "images.use":
            if let id = a["id"] as? String, images.installed.contains(id) { images.active = id }
            return images.status
        case "images.generate":
            // "Make it on this iPhone": the picture comes back as a data URL for the page to show or save
            let (png, model) = try await images.generate(prompt: a["prompt"] as? String ?? "", negative: a["negative"] as? String ?? "",
                                                         steps: a["steps"] as? Int)
            return ["image": "data:image/png;base64," + png.base64EncodedString(), "model": model.name]

        case "worker.set":
            worker.enabled = a["enabled"] as? Bool ?? true
            events.send(worker.hello)
            return workerDict
        case "prefs.set":
            if let v = a["answerOnPhone"] as? Bool { answerOnPhone = v }
            if let v = a["processPhotos"] as? Bool { processPhotos = v }
            if let v = a["theme"] as? String, v.count < 40 { UserDefaults.standard.set(v, forKey: "theme") }
            if let v = a["appearance"] as? String, ["auto", "light", "dark"].contains(v) { UserDefaults.standard.set(v, forKey: "appearance") }
            return true
        default:
            throw BridgeError(message: "Unknown request \(method)")
        }
    }

    private func present(_ vc: UIViewController) {
        guard let root = UIApplication.shared.connectedScenes.compactMap({ ($0 as? UIWindowScene)?.keyWindow }).first?.rootViewController else { return }
        var top = root
        while let p = top.presentedViewController { top = p }
        vc.popoverPresentationController?.sourceView = top.view
        top.present(vc, animated: true)
    }
}

/// Web view delegates. The bridge answers only the app's own page in the main frame (never a game in a frame).
final class WebCoordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandlerWithReply, WKScriptMessageHandler {
    weak var shell: ShellModel?
    init(shell: ShellModel) { self.shell = shell }

    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
        let origin = message.frameInfo.securityOrigin
        guard message.frameInfo.isMainFrame, origin.protocol == AppSchemeHandler.scheme, origin.host == AppSchemeHandler.host,
              let body = message.body as? [String: Any], let method = body["method"] as? String, let shell else {
            return (nil, "Not allowed")
        }
        do {
            return (try await shell.handle(method, body["args"] as? [String: Any] ?? [:]) ?? NSNull(), nil)
        } catch {
            return (nil, error.localizedDescription)
        }
    }

    // Debug console forwarding
    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) {
        #if DEBUG
        print("[page]", message.body)
        #endif
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if url.scheme == AppSchemeHandler.scheme { return .allow }
        if url.scheme == "about" || url.scheme == "blob" { return action.targetFrame?.isMainFrame == true ? .cancel : .allow }
        if ["http", "https"].contains(url.scheme ?? ""), action.navigationType == .linkActivated {
            await UIApplication.shared.open(url)
        }
        return .cancel
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        shell?.pageCrashed()
    }

    // Links that try to open a new window open in Safari instead
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, ["http", "https"].contains(url.scheme ?? "") { UIApplication.shared.open(url) }
        return nil
    }
}
