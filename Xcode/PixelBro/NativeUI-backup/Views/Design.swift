import SwiftUI
import UIKit

// MARK: - Palette

enum Theme {
    static let brand = Color(red: 1.0, green: 0.30, blue: 0.37)       // PixelBro crimson
    static let brandHot = Color(red: 1.0, green: 0.49, blue: 0.50)
    static let violet = Color(red: 0.49, green: 0.36, blue: 1.0)
    static let gpu = Color(red: 0.46, green: 0.85, blue: 0.20)
    static let cpu = Color(red: 0.29, green: 0.55, blue: 1.0)
    static let mem = Color(red: 0.65, green: 0.55, blue: 0.98)
    static let mac = Color(red: 0.37, green: 0.92, blue: 0.83)
    static let warn = Color(red: 1.0, green: 0.79, blue: 0.24)
    static let ok = Color(red: 0.20, green: 0.83, blue: 0.60)
    static let op = Color(red: 1.0, green: 0.72, blue: 0.20)          // OP mode gold

    static let bgDeep = Color(red: 0.043, green: 0.055, blue: 0.118)  // #0b0e1e, as on the web
    static let bgCore = Color(red: 0.055, green: 0.067, blue: 0.141)
    static let bgRaised = Color(red: 0.082, green: 0.102, blue: 0.2)

    static let brandGradient = LinearGradient(colors: [brandHot, brand, Color(red: 0.86, green: 0.16, blue: 0.36)],
                                              startPoint: .topLeading, endPoint: .bottomTrailing)
    static let opGradient = LinearGradient(colors: [Color(red: 1, green: 0.85, blue: 0.4), op, Color(red: 1, green: 0.45, blue: 0.2)],
                                           startPoint: .topLeading, endPoint: .bottomTrailing)
}

enum Haptics {
    static func tap() { UIImpactFeedbackGenerator(style: .light).impactOccurred() }
    static func soft() { UIImpactFeedbackGenerator(style: .soft).impactOccurred() }
    static func success() { UINotificationFeedbackGenerator().notificationOccurred(.success) }
    static func warning() { UINotificationFeedbackGenerator().notificationOccurred(.warning) }
    static func error() { UINotificationFeedbackGenerator().notificationOccurred(.error) }
}

// MARK: - Backdrop

/// Slowly drifting colour glow behind every screen (crimson, violet and teal on deep navy).
struct AppBackground: View {
    var accent: Color = Theme.brand
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 20, paused: reduceMotion)) { context in
            let t = reduceMotion ? 0 : context.date.timeIntervalSinceReferenceDate
            let a = Float(sin(t / 7) * 0.12), b = Float(cos(t / 9) * 0.12)
            MeshGradient(
                width: 3, height: 3,
                points: [
                    [0, 0], [0.5 + a, 0], [1, 0],
                    [0, 0.45 - b], [0.55 + b, 0.5 + a], [1, 0.4 + a],
                    [0, 1], [0.5 - a, 1], [1, 1],
                ],
                colors: [
                    accent.opacity(0.55), Theme.bgCore, Theme.violet.opacity(0.42),
                    Theme.bgDeep, Theme.bgCore, Theme.bgDeep,
                    Theme.mac.opacity(0.16), Theme.bgDeep, accent.opacity(0.22),
                ]
            )
        }
        .overlay(Theme.bgDeep.opacity(0.35))
        .ignoresSafeArea()
    }
}

extension View {
    /// The app's standard screen: drifting glow behind, system list/form backgrounds hidden.
    func pixelScreen(accent: Color = Theme.brand) -> some View {
        self.scrollContentBackground(.hidden)
            .background { AppBackground(accent: accent) }
    }
}

// MARK: - Surfaces

struct Card<Content: View>: View {
    var padding: CGFloat = 16
    var tint: Color? = nil
    @ViewBuilder var content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 12) { content }
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .glassEffect(tint.map { .regular.tint($0.opacity(0.18)) } ?? .regular, in: .rect(cornerRadius: 24))
    }
}

/// Small uppercase monospaced label, as on the web app and the Legion dashboard.
struct MonoLabel: View {
    let text: String
    var color: Color = .secondary
    init(_ text: String, color: Color = .secondary) { self.text = text; self.color = color }
    var body: some View {
        Text(text.uppercased())
            .font(.system(size: 11, weight: .bold, design: .monospaced))
            .tracking(1.4)
            .foregroundStyle(color)
    }
}

struct Badge: View {
    let text: String
    var color: Color = Theme.brand
    var symbol: String? = nil
    var body: some View {
        HStack(spacing: 4) {
            if let symbol { Image(systemName: symbol).font(.system(size: 9, weight: .bold)) }
            Text(text.uppercased()).font(.system(size: 10, weight: .heavy, design: .monospaced)).tracking(0.8)
        }
        .foregroundStyle(color)
        .padding(.horizontal, 8).padding(.vertical, 4)
        .background(color.opacity(0.16), in: Capsule())
        .overlay(Capsule().strokeBorder(color.opacity(0.35), lineWidth: 0.5))
    }
}

struct StatusDot: View {
    let color: Color
    var pulsing = false
    @State private var on = false
    var body: some View {
        Circle().fill(color).frame(width: 8, height: 8)
            .background(Circle().fill(color.opacity(0.5)).scaleEffect(on ? 2.4 : 1).opacity(on ? 0 : 0.8))
            .onAppear {
                guard pulsing else { return }
                withAnimation(.easeOut(duration: 1.4).repeatForever(autoreverses: false)) { on = true }
            }
    }
}

/// A row that opens a detail screen: coloured symbol tile, title, subtitle.
struct NavTile: View {
    let title: String
    let subtitle: String
    let symbol: String
    let color: Color
    var badge: String? = nil

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: symbol)
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 42, height: 42)
                .background(LinearGradient(colors: [color, color.opacity(0.6)], startPoint: .topLeading, endPoint: .bottomTrailing),
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .shadow(color: color.opacity(0.45), radius: 8, y: 3)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.headline).foregroundStyle(.primary)
                Text(subtitle).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 4)
            if let badge { Badge(text: badge, color: color) }
            Image(systemName: "chevron.right").font(.caption.weight(.bold)).foregroundStyle(.tertiary)
        }
        .padding(14)
        .glassEffect(.regular.interactive(), in: .rect(cornerRadius: 22))
        .contentShape(Rectangle())
    }
}

extension Color {
    /// "#ff1744" → colour (profile accent colours from the Mac).
    init?(hex: String?) {
        guard var h = hex?.trimmingCharacters(in: .whitespaces), !h.isEmpty else { return nil }
        if h.hasPrefix("#") { h.removeFirst() }
        guard h.count == 6, let v = UInt32(h, radix: 16) else { return nil }
        self.init(red: Double((v >> 16) & 0xff) / 255, green: Double((v >> 8) & 0xff) / 255, blue: Double(v & 0xff) / 255)
    }
}

// MARK: - PixelBro orb

/// PixelBro's face in the app: a glowing orb that swirls faster while he's thinking.
struct PixelOrb: View {
    var size: CGFloat = 40
    var active = false
    var tint: Color = Theme.brand
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 30, paused: reduceMotion)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate * (active ? 2.6 : 0.6)
            ZStack {
                Circle().fill(AngularGradient(colors: [tint, Theme.violet, Theme.mac, tint], center: .center,
                                              angle: .radians(t)))
                Circle().fill(RadialGradient(colors: [.white.opacity(0.85), .clear], center: UnitPoint(x: 0.35, y: 0.3),
                                             startRadius: 0, endRadius: size * 0.45))
                    .blendMode(.screen)
                Circle().strokeBorder(.white.opacity(0.35), lineWidth: 1)
            }
            .frame(width: size, height: size)
            .scaleEffect(active ? 1 + 0.05 * sin(t * 2) : 1)
            .shadow(color: tint.opacity(active ? 0.8 : 0.45), radius: active ? size * 0.4 : size * 0.22)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// Three bouncing dots while a reply is on its way.
struct TypingDots: View {
    @State private var phase = 0.0
    var body: some View {
        HStack(spacing: 5) {
            ForEach(0..<3) { i in
                Circle().fill(Theme.brand).frame(width: 7, height: 7)
                    .offset(y: -4 * sin(phase + Double(i) * 0.8))
                    .opacity(0.5 + 0.5 * sin(phase + Double(i) * 0.8))
            }
        }
        .onAppear { withAnimation(.linear(duration: 1).repeatForever(autoreverses: false)) { phase = .pi * 2 } }
    }
}

// MARK: - Pairing code

/// The 8-character code as glowing glass tiles in two groups of four.
struct CodeTiles: View {
    let code: String
    var hidden = false
    var tileWidth: CGFloat = 34

    var body: some View {
        let chars = Array(code.isEmpty ? "--------" : code)
        HStack(spacing: tileWidth * 0.35) {
            group(Array(chars.prefix(4)))
            group(Array(chars.dropFirst(4)))
        }
        .accessibilityElement()
        .accessibilityLabel(hidden ? "Code hidden" : "Code \(code.map(String.init).joined(separator: " "))")
    }

    private func group(_ chars: [Character]) -> some View {
        HStack(spacing: 5) {
            ForEach(Array(chars.enumerated()), id: \.offset) { _, c in
                Text(hidden ? "•" : String(c))
                    .font(.system(size: tileWidth * 0.78, weight: .bold, design: .monospaced))
                    .contentTransition(.numericText())
                    .foregroundStyle(.white)
                    .frame(width: tileWidth, height: tileWidth * 1.3)
                    .background(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .fill(LinearGradient(colors: [.white.opacity(0.14), .white.opacity(0.04)], startPoint: .top, endPoint: .bottom))
                    )
                    .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(.white.opacity(0.18), lineWidth: 0.8))
            }
        }
    }
}

/// Ring that empties as the code's time runs out.
struct CountdownRing: View {
    let seconds: Int
    let total: Double
    var size: CGFloat = 44
    var color: Color { seconds <= 5 ? Theme.brand : seconds <= 15 ? Theme.warn : Theme.ok }

    var body: some View {
        ZStack {
            Circle().stroke(.white.opacity(0.12), lineWidth: 4)
            Circle().trim(from: 0, to: total > 0 ? min(1, Double(seconds) / total) : 0)
                .stroke(color, style: StrokeStyle(lineWidth: 4, lineCap: .round))
                .rotationEffect(.degrees(-90))
                .animation(.linear(duration: 1), value: seconds)
            Text("\(seconds)").font(.system(size: size * 0.32, weight: .bold, design: .rounded)).monospacedDigit()
                .contentTransition(.numericText(countsDown: true))
        }
        .frame(width: size, height: size)
        .accessibilityLabel("\(seconds) seconds left")
    }
}

// MARK: - Toast

struct ToastOverlay: ViewModifier {
    @Binding var toast: Toast?
    func body(content: Content) -> some View {
        content.overlay(alignment: .top) {
            ZStack {
            if let toast {
                HStack(spacing: 10) {
                    Image(systemName: toast.symbol).foregroundStyle(toast.tint)
                    Text(toast.text).font(.subheadline.weight(.semibold)).lineLimit(3)
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
                .glassEffect(.regular.tint(toast.tint.opacity(0.12)), in: .capsule)
                .padding(.horizontal, 20)
                .padding(.top, 6)
                .transition(.move(edge: .top).combined(with: .opacity))
                .onTapGesture { self.toast = nil }
                .task(id: toast.id) {
                    try? await Task.sleep(for: .seconds(3.2))
                    withAnimation(.spring) { self.toast = nil }
                }
            }
            }
            .animation(.spring(duration: 0.4), value: toast)  // only the toast animates, not the screen under it
        }
    }
}

extension View {
    func toast(_ toast: Binding<Toast?>) -> some View { modifier(ToastOverlay(toast: toast)) }
}
