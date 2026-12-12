import SwiftUI

/// 「今すぐ画面に反映」ボタン（ポップオーバー・設定ウィンドウ共用）。
/// `quota-canvas refresh --json` を実行してエンジンの常駐ループに再描画を依頼する。
/// 押下中は ProgressView を出し、二重押しを防ぐ。
enum RefreshConfirmation {
    enum State { case waiting, current, unconfirmed }

    static func state(requestedAt: Date, updatedAt: Date?, refreshHandledAt: Date? = nil,
                      hasRefreshHandledAt: Bool = false, now: Date) -> State {
        let confirmedAt = hasRefreshHandledAt ? refreshHandledAt : updatedAt
        if let confirmedAt, confirmedAt > requestedAt, confirmedAt <= now { return .current }
        return now.timeIntervalSince(requestedAt) >= 45 ? .unconfirmed : .waiting
    }
}

struct EngineRefreshButton: View {
    /// status.json などの再読み込み（例: StatusStore.refresh）
    var reload: () async -> Void = {}

    @ViewState private var busy = false
    @ViewState private var alertMessage: String?
    @ViewState private var confirmation: RefreshConfirmation.State?

    var body: some View {
        Button {
            Task { await refreshNow() }
        } label: {
            HStack(spacing: 6) {
                Label("今すぐ画面に反映", systemImage: "arrow.clockwise")
                if busy {
                    ProgressView()
                        .controlSize(.small)
                }
                if let confirmation {
                    Text(confirmationText(confirmation)).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .disabled(busy)
        .alert("エラー", isPresented: Binding(
            get: { alertMessage != nil },
            set: { if !$0 { alertMessage = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(alertMessage ?? "")
        }
    }

    private func refreshNow() async {
        guard !busy else { return }   // 二重押し防止
        busy = true
        defer { busy = false }
        confirmation = nil
        let requestedAt = Date()
        do {
            try await EngineClient().refresh()
            confirmation = .waiting
            while true {
                await reload()
                let status = StatusStore.loadStatusSnapshot()
                let state = RefreshConfirmation.state(requestedAt: requestedAt,
                    updatedAt: status?.updatedAt, refreshHandledAt: status?.refreshHandledAt,
                    hasRefreshHandledAt: status?.hasRefreshHandledAt ?? false, now: Date())
                confirmation = state
                if state != .waiting { break }
                try await Task.sleep(nanoseconds: 1_000_000_000)
            }
        } catch {
            alertMessage = error.localizedDescription
        }
    }

    private func confirmationText(_ state: RefreshConfirmation.State) -> String {
        switch state {
        case .waiting: return String(localized: "更新依頼を受け付けました。確認中…")
        case .current: return String(localized: "状態の更新を確認しました")
        case .unconfirmed: return String(localized: "更新依頼を受け付けましたが、更新は未確認です")
        }
    }
}

/// 設定ウィンドウ全タブ共通の下部バー:「今すぐ画面に反映」ボタン + 最終更新時刻。
struct SettingsRefreshBar: View {
    /// status.json の updated_at（読めなければ nil）
    @ViewState private var lastUpdated: Date?

    var body: some View {
        HStack {
            EngineRefreshButton(reload: { await reloadNow() })
            Spacer()
            updatedText
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .task { await reloadNow() }
        .onReceive(NotificationCenter.default.publisher(for: .engineArtifactsChanged)) { _ in
            Task { await reloadNow() }
        }
    }

    @ViewBuilder
    private var updatedText: some View {
        if let lastUpdated {
            Text("最終更新 \(Self.format(lastUpdated))")
                .font(.caption).monospacedDigit().foregroundStyle(.secondary)
        } else {
            Text("最終更新: 不明")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    /// status.json を読み直して最終更新時刻を更新する
    private func reloadNow() async {
        lastUpdated = StatusStore.loadStatusSnapshot()?.updatedAt
    }

    /// "22:48:44" 形式
    private static func format(_ date: Date) -> String {
        let f = DateFormatter()
        f.dateStyle = .none
        f.timeStyle = .medium
        return f.string(from: date)
    }
}
