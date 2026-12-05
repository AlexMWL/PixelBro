import SwiftUI

/// The pairing gate (failed-code lockouts) and the intrusion log.
struct SecurityView: View {
    @Environment(AppModel.self) private var app
    @State private var confirmClear = false
    @State private var expanded: Int?

    var body: some View {
        @Bindable var admin = app.admin
        ScrollView {
            VStack(spacing: 14) {
                gateCard
                filterChips
                LazyVStack(spacing: 8) {
                    ForEach(admin.auditLogs) { log in
                        LogRow(log: log, expanded: expanded == log.id)
                            .onTapGesture { withAnimation(.snappy) { expanded = expanded == log.id ? nil : log.id } }
                    }
                    if admin.auditLogs.isEmpty {
                        ContentUnavailableView("Nothing logged", systemImage: "checkmark.shield")
                    }
                }
            }
            .padding(16)
        }
        .pixelScreen()
        .navigationTitle("Security")
        .toolbar {
            if app.isHost {
                ToolbarItem(placement: .primaryAction) {
                    Menu {
                        Button("Reset the gate", systemImage: "lock.open") { Task { await admin.resetGate(); app.show("Gate reset") } }
                        Button("Clear the log", systemImage: "trash", role: .destructive) { confirmClear = true }
                    } label: { Image(systemName: "ellipsis.circle") }
                }
            }
        }
        .refreshable { await admin.loadSecurity() }
        .task { await admin.loadSecurity() }
        .onChange(of: admin.logFilter) { _, _ in Task { await admin.loadSecurity() } }
        .confirmationDialog("Clear the intrusion log?", isPresented: $confirmClear, titleVisibility: .visible) {
            Button("Clear", role: .destructive) { Task { await admin.clearLog() } }
        } message: {
            Text("One entry stays to record that it was cleared.")
        }
        .overlay(alignment: .bottom) { ErrorBar(text: admin.lastError) { admin.lastError = nil } }
    }

    private var gateCard: some View {
        let g = app.admin.gate
        let locked = g?.is_locked == true
        let left = g?.attempts_remaining ?? 0
        let maxTries = max(1, g?.max_initial_attempts ?? 5)
        return Card(tint: locked ? Theme.brand : Theme.ok) {
            HStack(spacing: 14) {
                Image(systemName: locked ? "lock.trianglebadge.exclamationmark.fill" : "checkmark.shield.fill")
                    .font(.system(size: 30))
                    .foregroundStyle(locked ? Theme.brand : Theme.ok)
                    .symbolEffect(.pulse, isActive: locked)
                VStack(alignment: .leading, spacing: 3) {
                    Text(locked ? "Pairing locked" : "Gate armed").font(.title3.bold())
                    Text(locked ? "Too many wrong codes. It opens again on its own\(g?.cooldown_remaining_sec.map { " in \(Int($0)) s" } ?? "")."
                                : "\(left) of \(maxTries) tries left before a lockout of \(g?.next_cooldown_label ?? "a while").")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            HStack(spacing: 4) {
                ForEach(0..<maxTries, id: \.self) { i in
                    Capsule().fill(i < left ? Theme.ok : Theme.brand.opacity(0.6)).frame(height: 6)
                }
            }
            if let last = g?.last_failed_at, last > 0 {
                Text("Last wrong code \(last.relativeDate)").font(.caption2).foregroundStyle(.secondary)
            }
        }
    }

    private var filterChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                chip("All", value: "", count: nil)
                ForEach(app.admin.eventTypes, id: \.self) { t in
                    chip(LogRow.readable(t.event_type), value: t.event_type, count: t.count)
                }
            }
        }
    }

    private func chip(_ title: String, value: String, count: Int?) -> some View {
        let on = app.admin.logFilter == value
        return Button {
            Haptics.tap()
            app.admin.logFilter = value
        } label: {
            HStack(spacing: 5) {
                Text(title)
                if let count { Text("\(count)").foregroundStyle(.secondary) }
            }
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 12).padding(.vertical, 7)
        }
        .buttonStyle(.plain)
        .foregroundStyle(on ? Color.white : Color.primary)
        .background(on ? AnyShapeStyle(Theme.brandGradient) : AnyShapeStyle(Color.white.opacity(0.07)), in: Capsule())
    }
}

struct LogRow: View {
    let log: AuditLog
    var expanded = false

    static func readable(_ type: String) -> String {
        type.replacingOccurrences(of: "_", with: " ").lowercased().capitalized
            .replacingOccurrences(of: "Ws", with: "WebSocket").replacingOccurrences(of: "Op Mode", with: "OP mode")
    }

    private var severity: Color {
        let t = log.event_type
        if t.contains("FAIL") || t.contains("BLOCKED") || t.contains("CLONE") || t.contains("LOCK") || t.contains("REVOKED") { return Theme.brand }
        if t.contains("OP_MODE") || t.contains("PERMISSION") || t.contains("RESTART") { return Theme.op }
        return Theme.ok
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Capsule().fill(severity).frame(width: 4)
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text(Self.readable(log.event_type)).font(.subheadline.weight(.semibold))
                    Spacer()
                    Text(log.created_at?.relativeDate ?? "").font(.caption2).foregroundStyle(.secondary)
                }
                Text(log.detail ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(expanded ? nil : 2)
                if expanded {
                    if let ip = log.client_ip, !ip.isEmpty { Label(ip, systemImage: "network").font(.caption2.monospaced()) }
                    if let ua = log.user_agent, !ua.isEmpty { Text(ua).font(.caption2.monospaced()).foregroundStyle(.tertiary) }
                }
            }
        }
        .padding(12)
        .glassEffect(.regular, in: .rect(cornerRadius: 16))
    }
}
