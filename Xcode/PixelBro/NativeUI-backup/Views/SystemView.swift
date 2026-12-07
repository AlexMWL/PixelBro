import SwiftUI

/// Live cards for the Mac, the Legion, this iPhone and running jobs (used on the Control tab).
struct SystemCards: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(spacing: 14) {
            macCard
            legionCard
            phoneCard
            jobsCard
        }
        .task {
            await app.loadTelemetry()
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(5))
                app.events.send(["action": "ping"])  // asks the Mac for fresh telemetry
            }
        }
    }

    private var macCard: some View {
        Card {
            HStack {
                Text("HOST").font(.system(size: 10.5, weight: .bold, design: .monospaced)).foregroundStyle(Theme.mac)
                    .padding(.horizontal, 7).padding(.vertical, 3).background(Theme.mac.opacity(0.14), in: RoundedRectangle(cornerRadius: 6))
                Text(app.telemetry?.chip ?? "Mac").font(.headline)
                Spacer()
                StatusDot(color: app.connected ? Theme.ok : Theme.warn)
            }
            let t = app.telemetry
            HStack(spacing: 18) {
                Gauge(title: "CPU", value: t?.cpu_percent, unit: "%", color: Theme.cpu)
                Gauge(title: "Memory", value: t?.unified_memory?.percent, unit: "%", color: Theme.mem,
                      detail: t?.unified_memory.flatMap { m in m.used_gb.map { String(format: "%.1f of %.0f GB", $0, m.total_gb ?? 0) } })
            }
            LabeledContent("Doing", value: t?.heavy_task?.isEmpty == false ? t!.heavy_task! : readable(t?.bus_state))
            if let models = t?.resident_models, !models.isEmpty {
                MonoLabel("Loaded")
                ForEach(models, id: \.self) { m in
                    HStack { Text(m.name ?? "model").font(.callout); Spacer()
                        Text(m.memory_gb.map { String(format: "%.1f GB", $0) } ?? "").font(.caption.monospacedDigit()).foregroundStyle(.secondary) }
                }
            }
        }
    }

    private func readable(_ bus: String?) -> String {
        guard let bus, !bus.isEmpty, bus != "IDLE", !bus.hasSuffix("_READY") else { return "Idle" }
        return bus.replacingOccurrences(of: "_", with: " ").capitalized
    }

    @ViewBuilder private var legionCard: some View {
        if let lg = app.telemetry?.legion, lg["paired"]?.bool == true {
            Card {
                HStack {
                    Text("GPU HELPER").font(.system(size: 10.5, weight: .bold, design: .monospaced)).foregroundStyle(Theme.gpu)
                        .padding(.horizontal, 7).padding(.vertical, 3).background(Theme.gpu.opacity(0.14), in: RoundedRectangle(cornerRadius: 6))
                    Text(lg["name"]?.string ?? "Legion").font(.headline)
                    Spacer()
                    let online = lg["online"]?.bool == true
                    Text(online ? (lg["busy"]?.object != nil ? "WORKING" : "READY") : "OFFLINE")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundStyle(online ? Theme.ok : .secondary)
                }
                if lg["online"]?.bool == true {
                    let gpu = lg["gpu"]
                    HStack(spacing: 18) {
                        Gauge(title: "GPU", value: gpu?["util_percent"]?.number, unit: "%", color: Theme.gpu,
                              detail: gpu?["temp_c"]?.number.map { "\(Int($0))°C" })
                        let total = gpu?["vram_total_gb"]?.number, free = gpu?["vram_free_gb"]?.number
                        Gauge(title: "Video memory", value: total.flatMap { t in free.map { (t - $0) / t * 100 } }, unit: "%", color: Theme.gpu,
                              detail: total.flatMap { t in free.map { String(format: "%.1f of %.0f GB", t - $0, t) } })
                    }
                    if let busy = lg["busy"]?["label"]?.string { LabeledContent("Doing", value: busy) }
                } else {
                    Text(lg["error"]?.string ?? "Not reachable: jobs run on the Mac.").font(.callout).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var phoneCard: some View {
        Card {
            HStack {
                Text("THIS IPHONE").font(.system(size: 10.5, weight: .bold, design: .monospaced)).foregroundStyle(Theme.brand)
                    .padding(.horizontal, 7).padding(.vertical, 3).background(Theme.brand.opacity(0.14), in: RoundedRectangle(cornerRadius: 6))
                Text(UIDevice.current.model).font(.headline)
                Spacer()
            }
            LabeledContent("On-device AI", value: app.ai.statusText)
            LabeledContent("Helping the Mac") {
                Text(!app.worker.enabled ? "Off" : app.worker.accepted ? (app.worker.current ?? "Ready for jobs") : "Waiting for the Mac")
                    .foregroundStyle(app.worker.accepted ? Theme.ok : .secondary)
            }
            LabeledContent("Jobs done this session", value: "\(app.worker.jobsDone)")
            LabeledContent("Memory", value: ByteCountFormatter.string(fromByteCount: Int64(ProcessInfo.processInfo.physicalMemory), countStyle: .memory))
            LabeledContent("Temperature", value: thermal)
        }
    }

    private var thermal: String {
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: return "Normal"
        case .fair: return "Warm"
        case .serious: return "Hot"
        case .critical: return "Very hot"
        @unknown default: return "Unknown"
        }
    }

    private var jobsCard: some View {
        Card {
            MonoLabel("Jobs")
            let active = app.jobs.filter { $0.status == "working" || $0.status == "queued" }
            if active.isEmpty {
                Text("Nothing running").font(.callout).foregroundStyle(.secondary)
            }
            ForEach(active) { JobCard(job: $0) }
        }
    }
}

struct Gauge: View {
    let title: String
    let value: Double?
    let unit: String
    let color: Color
    var detail: String?

    var body: some View {
        HStack(spacing: 10) {
            ZStack {
                Circle().stroke(Color.secondary.opacity(0.2), lineWidth: 7)
                Circle().trim(from: 0, to: min(1, max(0, (value ?? 0) / 100)))
                    .stroke(color, style: StrokeStyle(lineWidth: 7, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                    .animation(.easeOut(duration: 0.6), value: value)
                Text(value.map { "\(Int($0.rounded()))" } ?? "--").font(.system(.callout, design: .monospaced).weight(.bold))
            }
            .frame(width: 54, height: 54)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.weight(.semibold))
                Text(detail ?? (value != nil ? unit : " ")).font(.caption).foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }
}
