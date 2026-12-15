import SwiftUI
import AppKit

/// 設定ウィンドウ: 「サービス」「配置」「表示」「デスクトップ」「振り分け」の 5 タブ + 全タブ共通の下部バー。
struct SettingsRootView: View {
    var body: some View {
        VStack(spacing: 0) {
            TabView {
                ServiceSettingsView()
                    .tabItem { Label("サービス", systemImage: "list.bullet.rectangle") }
                DesktopSettingsView()
                    .tabItem { Label("デスクトップ", systemImage: "desktopcomputer") }
                DisplaySettingsView()
                    .tabItem { Label("表示", systemImage: "slider.horizontal.3") }
                ExternalMonitorSettingsView()
                    .tabItem { Label("外部モニター", systemImage: "display") }
                RoutingSettingsView()
                    .tabItem { Label("振り分け", systemImage: "arrow.triangle.branch") }
            }
            Divider()
            SettingsRefreshBar()
        }
        .frame(width: 640, height: 588)
    }
}

// MARK: - 表示タブ

struct DisplaySettingsView: View {
    var externalMonitor = false
    @ViewState private var enginePathDraft = ""
    @AppStorage(AppEngineAgent.enabledKey) private var agentEnabled = true
    @AppStorage(AppEngineAgent.screenKey) private var agentScreen = true
    @StateObject private var agent = AppEngineAgent.shared
    // F4: macOS 通知を出すか（UserDefaults、既定オン）
    @AppStorage(NotificationCoordinator.enabledDefaultsKey) private var notificationsOn = true

    @ViewState private var doc: ConfigDocument?
    /// 基準値: 最後にエンジンで確認できた設定。保存は「基準値 → 編集中の値」の
    /// 差分で送るため、保存に失敗した変更が doc に残っていても、それを次の
    /// 保存の original に混ぜて消してしまうことがない。
    @ViewState private var synced: ConfigDocument?
    @ViewState private var loadFailed = false
    @ViewState private var busy = false
    @ViewState private var alertMessage: String?

    // UI 状態（doc 読み込み後に反映）
    @ViewState private var gaugeShowsUsed = false
    @ViewState private var language = "auto"
    @ViewState private var brightness: Double = 100
    @ViewState private var nightOn = false
    @ViewState private var nightStart = Date()
    @ViewState private var nightEnd = Date()
    @ViewState private var nightBrightness: Double = 20
    @ViewState private var sleepWithMac = true
    @ViewState private var percentColors = true
    @ViewState private var separator = ""
    @ViewState private var weekStart = "sunday"
    @ViewState private var loginOn = LoginItem.isEnabled

    /// 操作部品（トグル・スライダーなど）が参照する上記 @ViewState の値。
    /// 確認できた設定（読み込み成功・保存成功・保存失敗後の読み直し成功）を
    /// @ViewState に揃えるために使う。失敗した下書きを残すと画面が実設定と
    /// 食い違い、次の別項目の保存にも失敗分が混じらないままになる。
    struct DisplayControlState: Equatable {
        var gaugeShowsUsed = false
        var language = "auto"
        var brightness: Double = 100
        var nightOn = false
        var nightStart = DisplayControlState.defaultNightStart
        var nightEnd = DisplayControlState.defaultNightEnd
        var nightBrightness: Double = 20
        var sleepWithMac = true
        var percentColors = true
        var separator = ""
        var weekStart = "sunday"

        /// night の時刻が読み取れないときの既定（load と同じ 23:00 / 07:00）。
        static let defaultNightStart = DisplaySettingsView.parseHHMM("23:00")!
        static let defaultNightEnd = DisplaySettingsView.parseHHMM("07:00")!
    }

    /// 確認できた設定を操作部品用の値に変える。初回の読み込みと保存後の
    /// 確認で共通に使う。
    static func controlState(confirmed: ConfigDocument) -> DisplayControlState {
        var state = DisplayControlState()
        state.gaugeShowsUsed = confirmed.gauge == "used"
        state.language = confirmed.language
        state.brightness = confirmed.brightness
        state.nightOn = confirmed.night != nil
        state.sleepWithMac = confirmed.sleepWithMac ?? true
        state.percentColors = confirmed.percentColors
        state.separator = confirmed.separator
        state.weekStart = confirmed.weekStart
        if let night = confirmed.night {
            state.nightStart = Self.parseHHMM(night.start) ?? DisplayControlState.defaultNightStart
            state.nightEnd = Self.parseHHMM(night.end) ?? DisplayControlState.defaultNightEnd
            state.nightBrightness = night.brightness
        }
        return state
    }

    private func applyControlState(_ state: DisplayControlState) {
        gaugeShowsUsed = state.gaugeShowsUsed
        language = state.language
        brightness = state.brightness
        nightOn = state.nightOn
        nightStart = state.nightStart
        nightEnd = state.nightEnd
        nightBrightness = state.nightBrightness
        sleepWithMac = state.sleepWithMac
        percentColors = state.percentColors
        separator = state.separator
        weekStart = state.weekStart
    }

    private let client = EngineClient()

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let doc {
                Form {
                    if externalMonitor {
                        brightnessSection(doc: doc)
                        nightSection(doc: doc)
                    } else {
                        gaugeSection(doc: doc)
                        languageSection(doc: doc)
                        notificationSection
                        loginSection
                    }
                }
                .formStyle(.grouped)
                .disabled(busy)
            } else if loadFailed {
                Text("設定を取得できませんでした").padding()
            } else {
                ProgressView("設定を読み込み中…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .safeAreaInset(edge: .bottom) { if !externalMonitor { Form { engineSection }.formStyle(.grouped).frame(height: 220) } }
        .task {
            enginePathDraft = UserDefaults.standard.string(forKey: AppDefaults.enginePathKey) ?? ""
            await load()
        }
        .alert("エラー", isPresented: Binding(
            get: { alertMessage != nil },
            set: { if !$0 { alertMessage = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(alertMessage ?? "")
        }
    }

    // MARK: sections

    private func gaugeSection(doc: ConfigDocument) -> some View {
        Section("ゲージの表示方式") {
            Picker("方式", selection: Binding(get: { gaugeShowsUsed }, set: { value in
                gaugeShowsUsed = value
                commit { $0.gauge = value ? "used" : "remaining" }
            })) {
                Text("残量で表示（Codex 方式）").tag(false)
                Text("使用量で表示（Claude 方式）").tag(true)
            }
            .pickerStyle(.radioGroup)
            Text("メニューバーのポップオーバーの残り % にも同じ方式が使われます。")
                .font(.caption).foregroundStyle(.secondary)
            Toggle("利用状況に合わせて % の文字色を変える", isOn: Binding(get: { percentColors }, set: { value in
                percentColors = value
                commit { $0.percentColors = value }
            }))
            Text("超過・枯渇は赤、余裕ありは緑。オフにすると全部白になります。")
                .font(.caption).foregroundStyle(.secondary)
            Picker("区切り文字", selection: Binding(get: { separator }, set: { value in
                separator = value
                commit { $0.separator = value }
            })) {
                ForEach(Self.separatorChoices(current: separator), id: \.self) { value in
                    Text(Self.separatorLabel(value)).tag(value)
                }
            }
            Text("「言語に合わせる」では日本語表示のとき ／、英語表示のとき \" · \" になります。")
                .font(.caption).foregroundStyle(.secondary)
            Picker("週の始まり", selection: Binding(get: { weekStart }, set: { value in
                weekStart = value
                commit { $0.weekStart = value }
            })) {
                Text("日曜").tag("sunday")
                Text("月曜").tag("monday")
            }
            Text("カレンダーパネルを置いたときの週の先頭列です。")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func languageSection(doc: ConfigDocument) -> some View {
        Section("言語") {
            Picker("言語", selection: Binding(get: { language }, set: { value in
                language = value
                commit { $0.language = value }
            })) {
                Text("自動（macOS に合わせる）").tag("auto")
                Text("日本語").tag("ja")
                Text("English").tag("en")
            }
            Text("アプリの表示は再起動後に切り替わります")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    /// 表示言語の即時反映用。アプリ自身の言語は再起動後に AppleLanguages で切り替わる。
    static func applyAppleLanguages(_ value: String?, defaults: UserDefaults = .standard) {
        guard let value else { return }
        if value == "auto" {
            defaults.removeObject(forKey: "AppleLanguages")
        } else {
            defaults.set([value], forKey: "AppleLanguages")
        }
    }

    private func brightnessSection(doc: ConfigDocument) -> some View {
        Section("画面の明るさ") {
            HStack {
                Slider(value: $brightness, in: 0...100, step: 1) {
                    Text("明るさ")
                } onEditingChanged: { editing in
                    if !editing { commit { $0.brightness = brightness } }
                }
                Text("\(Int(brightness))").monospacedDigit().frame(width: 34, alignment: .trailing)
            }
        }
    }

    private func nightSection(doc: ConfigDocument) -> some View {
        Section("夜間の減光") {
            Toggle("夜間は暗くする", isOn: Binding(get: { nightOn }, set: { on in
                    nightOn = on
                    commit { d in
                        d.night = on ? ConfigDocument.Night(
                            start: Self.hhmm(nightStart),
                            end: Self.hhmm(nightEnd),
                            brightness: nightBrightness
                        ) : nil
                    }
                }))
            if nightOn {
                HStack {
                    DatePicker("開始", selection: Binding(get: { nightStart }, set: { value in
                        nightStart = value; commitNight()
                    }), displayedComponents: .hourAndMinute)
                    DatePicker("終了時刻", selection: Binding(get: { nightEnd }, set: { value in
                        nightEnd = value; commitNight()
                    }), displayedComponents: .hourAndMinute)
                }
                HStack {
                    Slider(value: $nightBrightness, in: 0...100, step: 1) {
                        Text("夜間の明るさ")
                    } onEditingChanged: { editing in
                        if !editing { commitNight() }
                    }
                    Text("\(Int(nightBrightness))").monospacedDigit().frame(width: 34, alignment: .trailing)
                }
                Text("開始 > 終了 のときは日付をまたぎます（例: 23:00 → 07:00）。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Toggle("Mac のスリープ時に画面も消す", isOn: Binding(get: { sleepWithMac }, set: { on in
                sleepWithMac = on
                commit { $0.sleepWithMac = on }
            }))
            Text("スリープやディスプレイの自動消灯に合わせてパネルを消し、復帰で戻します。")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private var notificationSection: some View {
        Section("通知") {
            Toggle("通知を出す", isOn: $notificationsOn)
            Text("枠の枯渇・リセット・加速・リセット権の期限・認証切れ・リセット前の余りを macOS 通知で知らせます。")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private var engineSection: some View {
        Section("エンジン") {
            VStack(alignment: .leading, spacing: 4) {
                LabeledContent("quota-canvas のパス") {
                    TextField(AppDefaults.enginePath, text: $enginePathDraft)
                        .textFieldStyle(.squareBorder)
                        .onSubmit { applyEnginePath() }
                }
                HStack {
                    Button("適用") { applyEnginePath() }
                    Button("規定に戻す") {
                        enginePathDraft = ""
                        applyEnginePath()
                    }
                    Button("再読み込み") { Task { await load() } }
                    Spacer()
                }
                .controlSize(.small)
                if AppDefaults.bundledEnginePath != nil {
                    Toggle("エンジンを常駐させる", isOn: $agentEnabled)
                        .onChange(of: agentEnabled) { _, _ in agent.reconcile() }
                    if agent.conflict {
                        Text("既存のリポジトリ版 LaunchAgent があるため、同梱エンジンの常駐は開始しません。")
                            .foregroundStyle(.orange)
                    }
                    if let error = agent.error { Text(error).foregroundStyle(.red) }
                }
                Text("この CLI が検出・設定・キー保存を行います。アプリはここで指定する以外の通信をしません。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func applyEnginePath() {
        let defaults = UserDefaults.standard
        if enginePathDraft.isEmpty {
            defaults.removeObject(forKey: AppDefaults.enginePathKey)
        } else {
            defaults.set(enginePathDraft, forKey: AppDefaults.enginePathKey)
        }
        agent.reconcile { Task { await load() } }
    }

    private var loginSection: some View {
        Section("アプリ") {
            Toggle("ログイン時に起動", isOn: $loginOn)
                .onChange(of: loginOn) { _, on in
                    do {
                        try LoginItem.setEnabled(on)
                    } catch {
                        loginOn = LoginItem.isEnabled
                        alertMessage = String(localized: "ログイン時起動の設定に失敗しました: \(error.localizedDescription)")
                    }
                }
            Text(LoginItem.statusText).font(.caption).foregroundStyle(.secondary)
        }
    }

    // MARK: load / commit

    private func load() async {
        do {
            let fetched = try await client.getConfig()
            doc = fetched
            synced = fetched
            loadFailed = false
            applyControlState(Self.controlState(confirmed: fetched))
            Self.applyAppleLanguages(fetched.language)
        } catch {
            doc = nil
            loadFailed = true
            alertMessage = error.localizedDescription
        }
    }

    private func commit(_ mutate: (inout ConfigDocument) -> Void) {
        guard var updated = doc else { return }
        mutate(&updated)
        doc = updated
        Task { await save(updated) }
    }

    private func commitNight() {
        commit { d in
            d.night = ConfigDocument.Night(
                start: Self.hhmm(nightStart),
                end: Self.hhmm(nightEnd),
                brightness: nightBrightness
            )
        }
    }

    /// ServiceSettingsView と同じ方針: 失敗したら実際の設定を読み直して
    /// 画面と基準値を一致させ、読み直しも失敗したら編集中の値と基準値を
    /// そのまま残す（未保存の編集は次の保存の差分に含まれて送られる）。
    private func save(_ docToSave: ConfigDocument) async {
        guard let baseline = synced else { return }
        busy = true
        defer { busy = false }
        let outcome = await ServiceSettingsView.saveAndResync(
            save: { try await client.saveChanges(from: baseline, to: docToSave) },
            reload: { try? await self.client.getConfig() })
        let next = ServiceSettingsView.nextDocumentsAfterSave(
            edited: docToSave, baseline: baseline, outcome: outcome)
        doc = next.doc
        synced = next.synced
        // 確認できた設定（保存成功・失敗後の読み直し成功）は操作部品の @ViewState にも
        // 反映する。doc / synced だけを変えると画面に失敗した下書きが残り、
        // 実設定と食い違ったまま次の保存に出る。
        if let confirmed = outcome.doc {
            applyControlState(Self.controlState(confirmed: confirmed))
            Self.applyAppleLanguages(confirmed.language)
        }
        if let error = outcome.failure {
            alertMessage = error.localizedDescription
        } else {
            EngineClient.scheduleArtifactReload() // 2 秒後に status.json / frame.png を読み直させる
        }
    }

    // MARK: separator choices

    private static let presetSeparators = ["", "／", " · ", " / ", " | "]

    /// 保存中の値が既定の選択肢にない（手で書いた値）ときは、その値も選択肢に含める。
    private static func separatorChoices(current: String) -> [String] {
        presetSeparators.contains(current) ? presetSeparators : presetSeparators + [current]
    }

    private static func separatorLabel(_ value: String) -> String {
        switch value {
        case "": String(localized: "言語に合わせる")
        case "／": String(localized: "／（全角スラッシュ）")
        case " · ": String(localized: "·（中黒）")
        case " / ": String(localized: "/（半角スラッシュ）")
        case " | ": String(localized: "|")
        default: "\"\(value)\""
        }
    }

    // MARK: time helpers

    private static let hhmmFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX") // 保存/パース用の固定書式
        f.dateFormat = "HH:mm"
        return f
    }()

    private static func hhmm(_ date: Date) -> String { hhmmFormatter.string(from: date) }

    static func parseHHMM(_ s: String) -> Date? { hhmmFormatter.date(from: s) } // テストから時刻の比較に使う
}

struct DesktopSettingsView: View {
    @AppStorage(DesktopOverlayController.enabledKey) private var enabled = false
    @ViewState private var section = 0

    var body: some View {
        VStack {
            HStack {
                Toggle("デスクトップに表示", isOn: $enabled)
                Picker("設定", selection: $section) {
                    Text("配置").tag(0)
                    Text("位置・サイズ").tag(1)
                }.pickerStyle(.segmented).frame(width: 220)
            }.padding([.horizontal, .top])
            if section == 0 { LayoutSettingsView(desktop: true) }
            else { DesktopOverlaySettingsView() }
        }
        .onChange(of: enabled) { _, _ in DesktopOverlayController.shared.settingsChanged() }
    }
}

struct ExternalMonitorSettingsView: View {
    @AppStorage(AppEngineAgent.screenKey) private var enabled = true
    @ViewState private var section = 0
    @StateObject private var agent = AppEngineAgent.shared

    private var canToggleScreen: Bool {
        AppDefaults.bundledEnginePath != nil && !agent.conflict
    }

    private var showControls: Bool {
        enabled || !canToggleScreen
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Toggle("TURZX USB 画面を使う", isOn: $enabled)
                    .disabled(!canToggleScreen)
                Spacer()
                if showControls {
                    Picker("設定", selection: $section) {
                        Text("配置").tag(0)
                        Text("明るさ・スリープ").tag(1)
                    }.pickerStyle(.segmented).frame(width: 250)
                }
            }.padding([.horizontal, .top])
            if agent.conflict {
                Text("既存のリポジトリ版 LaunchAgent があるため、同梱エンジンの常駐は開始しません。")
                    .font(.caption).foregroundStyle(.orange).padding(.horizontal)
            } else if AppDefaults.bundledEnginePath == nil {
                Text("外部エンジンを使用中のため、USB 画面の切り替えは常駐設定側で行ってください。")
                    .font(.caption).foregroundStyle(.secondary).padding(.horizontal)
            }
            if let error = agent.error {
                Text(error).font(.caption).foregroundStyle(.red).padding(.horizontal)
            }
            if showControls {
                if section == 0 { LayoutSettingsView() }
                else { DisplaySettingsView(externalMonitor: true) }
            } else {
                Text("外部モニターはオプションです。デスクトップ表示だけでも使えます。")
                    .foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .onChange(of: enabled) { _, _ in
            guard canToggleScreen else { return }
            agent.reconcile()
        }
    }
}
