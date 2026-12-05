import SwiftUI
import UIKit
import WebKit

enum Theme {
    static let brand = Color(red: 1.0, green: 0.30, blue: 0.37)
    static let brandHot = Color(red: 1.0, green: 0.49, blue: 0.50)
    static let violet = Color(red: 0.49, green: 0.36, blue: 1.0)
    static let mac = Color(red: 0.37, green: 0.92, blue: 0.83)
    static let ok = Color(red: 0.20, green: 0.83, blue: 0.60)
    static let warn = Color(red: 1.0, green: 0.79, blue: 0.24)
    static let op = Color(red: 1.0, green: 0.72, blue: 0.20)
    static let bgDeep = Color(red: 0.043, green: 0.055, blue: 0.118)

    static func accent(_ name: String) -> Color {
        if let c = hex(name) { return c }
        switch name { case "op": return op; case "mac": return mac; default: return brand }
    }

    /// "#rrggbb" from the page's theme, or nil.
    static func hex(_ s: String) -> Color? {
        guard s.count == 7, s.hasPrefix("#"), let v = UInt32(s.dropFirst(), radix: 16) else { return nil }
        return Color(red: Double((v >> 16) & 0xff) / 255, green: Double((v >> 8) & 0xff) / 255, blue: Double(v & 0xff) / 255)
    }

    /// The page's appearance: nil follows the iPhone's setting.
    static func scheme(_ s: String) -> ColorScheme? {
        switch s { case "light": return .light; case "auto": return nil; default: return .dark }
    }
}

enum Haptics {
    static func tap() { UIImpactFeedbackGenerator(style: .light).impactOccurred() }
    static func soft() { UIImpactFeedbackGenerator(style: .soft).impactOccurred() }
    static func success() { UINotificationFeedbackGenerator().notificationOccurred(.success) }
    static func warning() { UINotificationFeedbackGenerator().notificationOccurred(.warning) }
    static func error() { UINotificationFeedbackGenerator().notificationOccurred(.error) }
}

/// The page fills the screen (it draws its own safe-area padding) and moves up with the keyboard; the shell draws
/// the Liquid Glass tab bar, update notices, and a recovery screen if the page can't start.
struct ShellRootView: View {
    @Environment(ShellModel.self) private var shell

    var body: some View {
        ZStack(alignment: .bottom) {
            (Theme.hex(shell.chrome.bg) ?? Theme.bgDeep).ignoresSafeArea()
            WebAppView(webView: shell.webView)
                .ignoresSafeArea(.container)
            if shell.chrome.visible && !shell.keyboardUp && shell.recovery == nil {
                GlassTabBar()
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
            if let recovery = shell.recovery {
                RecoveryView(message: recovery).transition(.opacity)
            }
        }
        .overlay(alignment: .top) {
            if let b = shell.banner { BannerView(banner: b).transition(.move(edge: .top).combined(with: .opacity)) }
        }
        .animation(.spring(duration: 0.35), value: shell.chrome.visible)
        .animation(.spring(duration: 0.3), value: shell.keyboardUp)
        .animation(.spring(duration: 0.4), value: shell.banner)
        .preferredColorScheme(Theme.scheme(shell.chrome.scheme))
    }
}

struct WebAppView: UIViewRepresentable {
    let webView: WKWebView
    func makeUIView(context: Context) -> WKWebView { webView }
    func updateUIView(_ view: WKWebView, context: Context) {}
}

struct GlassTabBar: View {
    @Environment(ShellModel.self) private var shell
    @Environment(\.colorScheme) private var scheme
    @Namespace private var ns

    var body: some View {
        let accent = Theme.accent(shell.chrome.accent)
        let dark = scheme == .dark
        GlassEffectContainer(spacing: 8) {
            HStack(spacing: 2) {
                ForEach(shell.chrome.tabs) { tab in
                    let on = tab.id == shell.chrome.selected
                    Button {
                        Haptics.tap()
                        withAnimation(.spring(duration: 0.35, bounce: 0.3)) { shell.selectTab(tab.id) }
                    } label: {
                        VStack(spacing: 3) {
                            Image(systemName: tab.symbol)
                                .font(.system(size: 19, weight: .semibold))
                                .symbolEffect(.bounce, value: on)
                                .frame(height: 24)
                                .overlay(alignment: .topTrailing) {
                                    if !tab.badge.isEmpty {
                                        Text(tab.badge).font(.system(size: 10, weight: .heavy)).foregroundStyle(.white)
                                            .padding(.horizontal, 5).frame(minWidth: 16, minHeight: 16)
                                            .background(Theme.brand, in: Capsule())
                                            .offset(x: 10, y: -6)
                                    }
                                }
                            Text(tab.title).font(.system(size: 10, weight: .semibold)).lineLimit(1)
                        }
                        .foregroundStyle(on ? accent : Color.primary.opacity(dark ? 0.84 : 0.74))
                        .frame(maxWidth: .infinity)
                        .frame(height: 54)
                        .background {
                            if on {
                                TabDroplet(accent: accent, dark: dark)
                                    .matchedGeometryEffect(id: "sel", in: ns)
                            }
                        }
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(tab.title)
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
            }
            .padding(4)
            // Clear glass (2026-12-03, matching the page's Clear Glass look): the screen shows through, and a faint
            // tint keeps the labels readable over any wallpaper
            .glassEffect(.clear.tint(dark ? Color.black.opacity(0.16) : Color.white.opacity(0.2)).interactive(), in: .capsule)
        }
        .padding(.horizontal, 14)
        .padding(.bottom, 2)
    }
}

/// The open tab's glass droplet: a lens tinted with the theme colour, a bright sheen on top and a thin specular rim.
private struct TabDroplet: View {
    let accent: Color
    let dark: Bool

    var body: some View {
        Capsule()
            .fill(accent.opacity(dark ? 0.2 : 0.13))
            .overlay {
                Capsule().fill(LinearGradient(colors: [Color.white.opacity(dark ? 0.24 : 0.72), Color.white.opacity(0)],
                                              startPoint: .top, endPoint: .center))
            }
            .overlay {
                Capsule().strokeBorder(LinearGradient(colors: [Color.white.opacity(dark ? 0.5 : 0.95), Color.white.opacity(dark ? 0.06 : 0.3),
                                                               Color.white.opacity(dark ? 0.2 : 0.6)], startPoint: .top, endPoint: .bottom),
                                       lineWidth: 0.8)
            }
            .shadow(color: (dark ? Color.black : accent).opacity(dark ? 0.3 : 0.18), radius: 6, y: 3)
    }
}

struct BannerView: View {
    @Environment(ShellModel.self) private var shell
    let banner: ShellBanner

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: banner.kind == .rolledBack ? "arrow.uturn.backward.circle.fill" : banner.kind == .ready ? "arrow.down.circle.fill" : "checkmark.seal.fill")
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(banner.kind == .rolledBack ? Theme.warn : Theme.mac)
            Text(banner.text).font(.subheadline.weight(.medium)).lineLimit(2)
            Spacer(minLength: 4)
            if banner.kind == .ready {
                Button("Restart") { Haptics.tap(); shell.applyUpdate() }
                    .font(.subheadline.weight(.bold))
                    .buttonStyle(.glassProminent)
                    .tint(Theme.mac)
            }
            Button { shell.banner = nil } label: { Image(systemName: "xmark").font(.caption.weight(.bold)) }
                .buttonStyle(.plain).foregroundStyle(.secondary)
                .accessibilityLabel("Dismiss")
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .glassEffect(.regular, in: .capsule)
        .padding(.horizontal, 12)
        .padding(.top, 4)
        .task(id: banner) {
            guard banner.kind != .ready else { return }
            try? await Task.sleep(for: .seconds(6))
            if shell.banner == banner { shell.banner = nil }
        }
    }
}

/// Shown when the page can't start: always reachable, since it's native.
struct RecoveryView: View {
    @Environment(ShellModel.self) private var shell
    let message: String
    @State private var busy = false

    var body: some View {
        VStack(spacing: 18) {
            Spacer()
            Image(systemName: "exclamationmark.arrow.triangle.2.circlepath")
                .font(.system(size: 54, weight: .semibold))
                .foregroundStyle(Theme.brand)
                .symbolEffect(.pulse)
            Text("PixelBro needs a moment").font(.title2.bold())
            Text(message).font(.callout).foregroundStyle(.secondary).multilineTextAlignment(.center)
            VStack(spacing: 10) {
                Button { shell.loadPage() } label: { Label("Try again", systemImage: "arrow.clockwise").frame(maxWidth: .infinity) }
                    .buttonStyle(.glassProminent).tint(Theme.brand)
                if !shell.store.isFactory {
                    Button { shell.store.resetToFactory(); shell.loadPage() } label: {
                        Label("Use the built-in version", systemImage: "shippingbox").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.glass)
                }
                if shell.paired {
                    Button {
                        busy = true
                        Task { await shell.checkUpdate(); busy = false }
                    } label: {
                        HStack { if busy { ProgressView() } else { Label("Check for an update", systemImage: "arrow.down.circle") } }.frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.glass)
                }
            }
            .controlSize(.large)
            .padding(.top, 8)
            Spacer()
            Text("App \(shell.store.version) · build \(shell.store.build) · shell \(WebAppStore.shellVersion)")
                .font(.caption2.monospaced()).foregroundStyle(.tertiary)
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Theme.bgDeep.ignoresSafeArea())
    }
}
