import SwiftUI

struct LifeView: View {
    @Environment(AppModel.self) private var app
    @State private var newTask = ""
    @State private var priority = "normal"
    @State private var newMemory = ""
    @State private var showBriefing = false

    private var open: [TaskItem] { app.tasks.filter { !$0.isDone } }
    private var done: [TaskItem] { app.tasks.filter(\.isDone) }

    var body: some View {
        NavigationStack {
            List {
                if !app.dossiers.isEmpty {
                    Section {
                        DossierStrip()
                            .listRowBackground(Color.clear)
                            .listRowInsets(EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: 0))
                    } header: {
                        MonoLabel("People & dossiers")
                    } footer: {
                        Text("PixelBro keeps a dossier on each person and adapts to them. Others see only a short summary of you.")
                    }
                }
                if !app.briefing.isEmpty {
                    Section {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack(spacing: 10) {
                                PixelOrb(size: 30)
                                Text("Daily briefing").font(.headline)
                                Spacer()
                                Text(Date.now.formatted(.dateTime.weekday(.wide).day().month())).font(.caption).foregroundStyle(.secondary)
                            }
                            Text(LocalizedStringKey(app.briefing)).font(.callout).lineLimit(showBriefing ? nil : 6)
                            Button(showBriefing ? "Show less" : "Read all") { withAnimation { showBriefing.toggle() } }.font(.footnote.weight(.semibold))
                        }
                        .padding(16)
                        .glassEffect(.regular.tint(Theme.violet.opacity(0.1)), in: .rect(cornerRadius: 24))
                        .listRowBackground(Color.clear)
                        .listRowInsets(EdgeInsets())
                    }
                }

                Section {
                    HStack {
                        TextField("Add a task", text: $newTask).submitLabel(.done).onSubmit(addTask)
                        Menu {
                            Picker("Priority", selection: $priority) {
                                Text("High").tag("high"); Text("Normal").tag("normal"); Text("Low").tag("low")
                            }
                        } label: {
                            Image(systemName: priority == "high" ? "exclamationmark.circle.fill" : "flag")
                                .foregroundStyle(priority == "high" ? Theme.brand : .secondary)
                        }
                        Button("Add", action: addTask).disabled(newTask.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                    ForEach(open) { task in TaskRow(task: task) }
                } header: {
                    Text("Tasks · \(open.count) open")
                }

                if !done.isEmpty {
                    Section("Done") { ForEach(done) { TaskRow(task: $0) } }
                }

                Section {
                    HStack {
                        TextField("Something PixelBro should remember", text: $newMemory).submitLabel(.done).onSubmit(addMemory)
                        Button("Add", action: addMemory).disabled(newMemory.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                    ForEach(app.memories) { m in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(m.content).font(.callout)
                            if let tag = m.tag { Text(tag.uppercased()).font(.system(size: 10, weight: .bold, design: .monospaced)).foregroundStyle(.secondary) }
                        }
                        .swipeActions { Button(role: .destructive) { Task { await app.delete(m) } } label: { Label("Forget", systemImage: "trash") } }
                    }
                } header: {
                    Text("Memories")
                }
            }
            .listRowSpacing(4)
            .pixelScreen()
            .navigationTitle("Life OS")
            .task { await app.loadLife() }
            .refreshable { await app.loadLife() }
        }
    }

    private func addTask() {
        let t = newTask.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty else { return }
        newTask = ""
        Task { await app.addTask(t, priority: priority) }
    }

    private func addMemory() {
        let m = newMemory.trimmingCharacters(in: .whitespaces)
        guard !m.isEmpty else { return }
        newMemory = ""
        Task { await app.addMemory(m) }
    }
}

struct TaskRow: View {
    @Environment(AppModel.self) private var app
    let task: TaskItem
    var body: some View {
        HStack(spacing: 12) {
            Button { Haptics.tap(); Task { await app.toggle(task) } } label: {
                Image(systemName: task.isDone ? "checkmark.circle.fill" : "circle")
                    .font(.title3).foregroundStyle(task.isDone ? Theme.ok : .secondary)
                    .contentTransition(.symbolEffect(.replace))
            }
            .buttonStyle(.plain)
            .accessibilityLabel(task.isDone ? "Mark as not done" : "Mark as done")
            VStack(alignment: .leading, spacing: 2) {
                Text(task.title).strikethrough(task.isDone).foregroundStyle(task.isDone ? .secondary : .primary)
                Text([task.category, task.due_date].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if task.priority == "high" { Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Theme.brand) }
        }
        .swipeActions { Button(role: .destructive) { Task { await app.delete(task) } } label: { Label("Delete", systemImage: "trash") } }
    }
}
