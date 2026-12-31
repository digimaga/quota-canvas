import SwiftUI
import Combine

/// デスクトップでは 1 パネルが 1 セルに対応する。
struct DesktopLayoutSettingsView: View {
    typealias Panel = ConfigDocument.PanelConfig
    typealias Choice = LayoutSettingsView.WindowChoice
    static let limit = 30
    private let client = EngineClient()
    @ViewState private var doc: ConfigDocument?
    @ViewState private var confirmed: ConfigDocument?
    @ViewState private var cells: [Panel] = []
    @ViewState private var windows: [Choice] = []
    @ViewState private var colors: [String: String] = [:]
    @ViewState private var selected: Int?
    @ViewState private var busy = false
    @ViewState private var loading = true
    @ViewState private var error: String?
    @ViewState private var awaitingStatus = false
    @ViewState private var resetTimestamp: String?
    private let tick = Timer.publish(every: 10, on: .main, in: .common).autoconnect()

    static func empty() -> Panel { Panel(main: "", subs: nil, size: "small") }
    static func trimmed(_ cells: [Panel]) -> [Panel] {
        var result = Array(cells.prefix(limit))
        while result.last?.main.isEmpty == true { result.removeLast() }
        return result.map { $0.main.isEmpty ? empty() : $0 }
    }
    static func displayCount(_ cells: [Panel], columns: Int) -> Int {
        let columns = min(6, max(1, columns))
        let count = trimmed(cells).count
        return min(limit, count == 0 ? columns : ((count - 1) / columns + 2) * columns)
    }
    static func drop(_ payload: String, at target: Int, cells: [Panel]) -> [Panel]? {
        guard (0..<limit).contains(target) else { return nil }
        var result = Array(cells.prefix(limit))
        while result.count <= target { result.append(empty()) }
        if payload.hasPrefix("palette:") {
            let id = String(payload.dropFirst("palette:".count))
            guard !id.isEmpty else { return nil }
            result[target] = Panel(main: id, subs: nil, size: "large")
        } else if payload.hasPrefix("cell:"), let source = Int(payload.dropFirst("cell:".count)),
                  source >= 0, source < cells.count, !cells[source].main.isEmpty {
            result.swapAt(source, target)
        } else { return nil }
        return trimmed(result)
    }
    static func remove(at index: Int, cells: [Panel]) -> [Panel] {
        guard cells.indices.contains(index) else { return trimmed(cells) }
        var result = cells
        result[index] = empty()
        return trimmed(result)
    }
    private var columns: Int { min(6, max(1, doc?.desktopColumns ?? 3)) }
    private var palette: [Choice] {
        var seen = Set<String>()
        return windows.filter { seen.insert(Self.group($0.id)).inserted }
    }
    static func group(_ id: String) -> String {
        if id.hasPrefix("local:") || id == "calendar" { return id }
        return String(id.split(separator: ":", maxSplits: 1).first ?? Substring(id))
    }
    private func panel(_ index: Int) -> Panel { cells.indices.contains(index) ? cells[index] : Self.empty() }
    private func label(_ id: String) -> String { windows.first(where: { $0.id == id })?.label ?? id }
    private func color(_ id: String) -> Color {
        HexColor.color(colors[id] ?? colors[Self.group(id)] ?? (id.hasPrefix("local:") ? colors["local"] : nil)) ?? .accentColor
    }

    var body: some View {
        Group {
            if loading && doc == nil { ProgressView("設定を読み込み中…") }
            else if doc == nil { Text("設定を取得できませんでした") }
            else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        HStack {
                            Picker("列数", selection: Binding(get: { columns }, set: { value in
                                guard var next = doc else { return }
                                next.desktopColumns = value
                                persist(next)
                            })) { ForEach(1...6, id: \.self) { Text("\($0) 列").tag($0) } }
                            .frame(width: 130)
                            Spacer()
                            Button("自動配置に戻す") { reset() }
                        }
                        Text("配置できるサービス").font(.headline)
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 130), alignment: .leading)], alignment: .leading) {
                            ForEach(palette) { choice in
                                Button { add(choice.id) } label: {
                                    HStack {
                                        Circle().fill(color(choice.id)).frame(width: 8, height: 8)
                                        Text(choice.label).lineLimit(1)
                                        if cells.contains(where: { !$0.main.isEmpty && Self.group($0.main) == Self.group(choice.id) }) {
                                            Image(systemName: "checkmark").foregroundStyle(.secondary)
                                        }
                                    }.frame(maxWidth: .infinity, alignment: .leading)
                                }.draggable("palette:" + choice.id)
                            }
                        }
                        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8), count: columns), spacing: 8) {
                            ForEach(0..<Self.displayCount(cells, columns: columns), id: \.self) { index in
                                cell(index).dropDestination(for: String.self) { items, _ in
                                    guard let item = items.first, let next = Self.drop(item, at: index, cells: cells) else { return false }
                                    cells = next; selected = index; commit(); return true
                                }
                            }
                        }
                        if let index = selected, cells.indices.contains(index), !cells[index].main.isEmpty {
                            editor(index)
                        }
                    }.padding(16)
                }.disabled(busy)
            }
        }
        .task { await load() }
        .onReceive(tick) { _ in refreshStatus() }
        .onReceive(NotificationCenter.default.publisher(for: .engineArtifactsChanged)) { _ in refreshStatus() }
        .alert("エラー", isPresented: Binding(get: { error != nil }, set: { if !$0 { error = nil } })) {
            Button("OK", role: .cancel) { }
        } message: { Text(error ?? "") }
    }

    @ViewBuilder private func cell(_ index: Int) -> some View {
        let value = panel(index)
        if value.main.isEmpty {
            RoundedRectangle(cornerRadius: 8).strokeBorder(.secondary, style: StrokeStyle(lineWidth: 1, dash: [4]))
                .overlay(Text("ここにドロップ").font(.caption).foregroundStyle(.secondary))
                .frame(height: 105)
        } else {
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(label(value.main)).font(.caption.bold()).lineLimit(1)
                    Spacer(minLength: 0)
                    Button { cells = Self.remove(at: index, cells: cells); selected = nil; commit() } label: {
                        Image(systemName: "xmark.circle.fill")
                    }.buttonStyle(.plain).help("この枠を外す")
                }
                Text(summary(value)).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                Picker("サイズ", selection: Binding(get: { panel(index).size }, set: { size in edit(index) { $0.size = size } })) {
                    Text("大").tag("large"); Text("小").tag("small"); Text("スリム").tag("slim")
                }.labelsHidden().pickerStyle(.segmented).controlSize(.mini)
            }
            .padding(8).padding(.leading, 4).frame(maxWidth: .infinity, minHeight: 105, alignment: .topLeading)
            .background(RoundedRectangle(cornerRadius: 8).fill(color(value.main).opacity(value.size == "large" ? 0.18 : value.size == "small" ? 0.10 : 0.05)))
            .overlay(alignment: .leading) { RoundedRectangle(cornerRadius: 2).fill(color(value.main)).frame(width: 4).padding(.vertical, 4) }
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(selected == index ? Color.accentColor : .clear, lineWidth: 2))
            .contentShape(Rectangle()).onTapGesture { selected = index }
            .draggable("cell:\(index)")
        }
    }
    private func summary(_ value: Panel) -> String {
        if value.size == "slim" { return String(localized: "スリム") }
        if value.size == "small" { return value.secondWindow.map(label) ?? String(localized: "2本目の窓: 自動") }
        guard let subs = value.subs else { return String(localized: "サブ: 自動") }
        return subs.isEmpty ? String(localized: "サブなし") : subs.map(label).joined(separator: ", ")
    }
    private func editor(_ index: Int) -> some View {
        let value = panel(index)
        return VStack(alignment: .leading, spacing: 8) {
            Text("選択した枠").font(.headline)
            Picker("窓", selection: Binding(get: { panel(index).main }, set: { main in
                edit(index) { $0.main = main; $0.subs = nil; $0.secondBar = nil; $0.secondWindow = nil }
            })) {
                if !windows.contains(where: { $0.id == value.main }) { Text(value.main).tag(value.main) }
                ForEach(windows) { Text($0.label).tag($0.id) }
            }
            Picker("サイズ", selection: Binding(get: { panel(index).size }, set: { size in edit(index) { $0.size = size } })) {
                Text("大").tag("large"); Text("小").tag("small"); Text("スリム").tag("slim")
            }
            if value.size == "large" && LayoutSettingsView.acceptsSubs(value.main) {
                HStack {
                    Text("サブ窓（最大 3）")
                    Button("サブを自動に戻す") { edit(index) { $0.subs = nil } }.disabled(value.subs == nil)
                }
                ForEach(LayoutSettingsView.subCandidates(main: value.main, windows: windows, selected: value.subs ?? [])) { choice in
                    Toggle(choice.label, isOn: Binding(get: { (panel(index).subs ?? resolvedSubs(value.main)).contains(choice.id) }, set: { enabled in
                        edit(index) { p in
                            var subs = p.subs ?? resolvedSubs(p.main)
                            if enabled && !subs.contains(choice.id) && subs.count < 3 { subs.append(choice.id) }
                            if !enabled { subs.removeAll { $0 == choice.id } }
                            p.subs = subs
                        }
                    })).toggleStyle(.checkbox)
                }
            } else if value.size == "small" && LayoutSettingsView.acceptsSecondBar(value.main) {
                Picker("2本目のバー（短い窓）", selection: Binding(get: { panel(index).secondBar }, set: { v in edit(index) { $0.secondBar = v } })) {
                    Text("自動").tag(Bool?.none); Text("表示する").tag(Bool?.some(true)); Text("表示しない").tag(Bool?.some(false))
                }
                Picker("2本目の窓", selection: Binding(get: { panel(index).secondWindow }, set: { v in edit(index) { $0.secondWindow = v } })) {
                    Text("自動").tag(String?.none)
                    ForEach(LayoutSettingsView.secondWindowCandidates(main: value.main, windows: windows, selected: value.secondWindow)) { Text($0.label).tag(String?.some($0.id)) }
                }.disabled(value.secondBar == false)
            } else if value.size == "slim" {
                Text("サービス名・％・ゲージバー 1 本でコンパクトに表示します。").font(.caption).foregroundStyle(.secondary)
            }
            Button("この枠を外す") { cells = Self.remove(at: index, cells: cells); selected = nil; commit() }
        }.padding().frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(nsColor: .windowBackgroundColor)))
    }
    private func resolvedSubs(_ main: String) -> [String] {
        StatusStore.loadStatusSnapshot()?.desktopLayout?.first(where: { $0.main == main })?.subs ?? []
    }
    private func add(_ id: String) {
        let index = (0..<Self.limit).first { panel($0).main.isEmpty }
        guard let index, let next = Self.drop("palette:" + id, at: index, cells: cells) else { return }
        cells = next; selected = index; commit()
    }
    private func edit(_ index: Int, _ change: (inout Panel) -> Void) {
        guard cells.indices.contains(index) else { return }
        change(&cells[index]); commit()
    }
    private func commit() {
        guard var next = doc else { return }
        next.desktopPanels = Self.trimmed(cells)
        awaitingStatus = false
        persist(next)
    }
    private func reset() {
        guard var next = doc else { return }
        next.desktopPanels = []
        resetTimestamp = StatusStore.loadStatusSnapshot()?.updatedAtRaw
        awaitingStatus = true
        selected = nil
        persist(next)
    }
    private func persist(_ next: ConfigDocument) {
        guard let baseline = confirmed, !busy else { return }
        busy = true; doc = next
        Task {
            let outcome = await ServiceSettingsView.saveAndResync(
                save: { try await client.saveChanges(from: baseline, to: next) },
                reload: { try? await client.getConfig() })
            let actual = outcome.doc ?? baseline
            doc = actual; confirmed = actual
            if let failure = outcome.failure {
                awaitingStatus = false
                restore(actual, status: StatusStore.loadStatusSnapshot()?.desktopLayout ?? [])
                error = failure.localizedDescription
            }
            busy = false
        }
    }
    private func restore(_ config: ConfigDocument, status: [LayoutPanel]) {
        cells = config.desktopPanels.isEmpty ? status.prefix(Self.limit).map {
            Panel(main: $0.main ?? "", subs: nil, size: $0.size ?? "large")
        } : Array(config.desktopPanels.prefix(Self.limit))
    }
    private func refreshStatus() {
        guard !busy, awaitingStatus, confirmed?.desktopPanels.isEmpty == true,
              let snapshot = StatusStore.loadStatusSnapshot(), let timestamp = snapshot.updatedAtRaw,
              timestamp != resetTimestamp else { return }
        cells = (snapshot.desktopLayout ?? []).prefix(Self.limit).map { Panel(main: $0.main ?? "", subs: nil, size: $0.size ?? "large") }
        awaitingStatus = false
    }
    private func load() async {
        defer { loading = false }
        let snapshot = StatusStore.loadStatusSnapshot()
        do {
            let config = try await client.getConfig()
            doc = config; confirmed = config
            restore(config, status: snapshot?.desktopLayout ?? [])
            colors = snapshot?.colors ?? [:]
            do {
                let services = try await client.detectCached().services
                windows = services.flatMap { service in service.windowList.map {
                    Choice(id: "\(service.provider):\($0.key)", label: "\(service.displayName) \($0.displayLabel)")
                } }
            } catch { self.error = error.localizedDescription }
            for balance in snapshot?.balances ?? [] where !windows.contains(where: { Self.group($0.id) == balance.provider }) {
                windows.append(Choice(id: balance.provider, label: balance.name))
            }
            windows.append(contentsOf: LayoutSettingsView.localChoices(from: config, existing: windows))
            windows.append(Choice(id: "calendar", label: String(localized: "カレンダー")))
            let statusWindows = Dictionary((snapshot?.windows ?? []).compactMap { w -> (String, StatusWindow)? in
                guard let id = w.id else { return nil }; return (id, w)
            }, uniquingKeysWith: { first, _ in first })
            for i in windows.indices { windows[i].length = statusWindows[windows[i].id]?.length; windows[i].partOf = statusWindows[windows[i].id]?.partOf }
        } catch { self.error = error.localizedDescription }
    }
}
