import SwiftUI
import WebKit

/// 「muse.ai にログイン」ウィンドウ: 専用の永続データストアを持つ WKWebView で
/// muse.ai を開き、「完了」で利用枠の取得を始める。取得はログイン済みの WebKit が
/// muse.ai と同じ Server Action の fetch を実行し、その応答をエンジンの
/// `muse-ingest` に渡す。Cookie の値は読まず、ログ・画面・引数にも出さない。
struct MuseLoginView: View {
    static let windowID = "muse-login"

    @Environment(\.dismissWindow) private var dismissWindow
    @StateObject private var model = MuseLoginModel()
    @ObservedObject private var coordinator = MuseCredentialCoordinator.shared

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("muse.ai にログインしたら「完了」を押してください")
                    Text("このログインは Safari などのブラウザとは別の、アプリ専用の領域に保存されます。")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
                Button("キャンセル", role: .cancel) { close() }
                    .keyboardShortcut(.cancelAction)
                Button("完了") {
                    Task {
                        guard await model.canFinish() else { return }
                        close()
                        await MuseUsagePoller.shared.poll(reason: .loginCompleted) // 保存後は即時に取得する
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(model.busy || coordinator.deleting) // 削除中は完了できない
            }
            .padding(10)
            Divider()
            MuseWebView(model: model)
            if let message = model.message {
                Text(message)
                    .font(.caption).foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10).padding(.vertical, 6)
            }
        }
    }

    private func close() {
        dismissWindow(id: Self.windowID)
    }
}

/// Muse の Cookie 保存と削除の競合を防ぐ共有コーディネーター。
/// 保存中は設定側の「削除」を、削除中はログイン側の「保存」を無効化する。
/// 世代番号で、保存処理の途中に削除が走ったことを検出して保存を中止する。
/// 削除と取得（muse-ingest）もここで直列化する: 削除は実行中の取得の完了を
/// 待ってから始めるので、`muse-ingest --clear` の後に古い取得が着地して
/// muse-usage.json が復活することはない。
@MainActor
final class MuseCredentialCoordinator: ObservableObject {
    static let shared = MuseCredentialCoordinator()
    init() {}

    /// ポーリング実行中（設定側の「削除」を無効化する目印）。
    @Published private(set) var polling = false
    @Published private(set) var deleting = false
    private(set) var generation = 0
    /// 削除の開始を待っている待機者。endPoll で全員を起こす。
    private var deleteWaiters: [CheckedContinuation<Void, Never>] = []

    /// ポーリング開始。削除中・実行中は nil（重複して走らない）。
    /// 返した世代を ingest 直前に isCurrent で確認する。
    func beginPoll() -> Int? {
        guard !deleting, !polling else { return nil }
        polling = true
        return generation
    }

    func endPoll() {
        polling = false
        let waiters = deleteWaiters
        deleteWaiters.removeAll()
        for waiter in waiters { waiter.resume() }
    }

    /// muse-ingest の直前に呼ぶ。世代が進んでいれば（途中で削除された）false。
    func isCurrent(_ generation: Int) -> Bool {
        generation == self.generation && !deleting
    }

    /// 実行中のポーリング（最後の muse-ingest の着地を含む）の完了を待つ。
    /// 削除は必ずここを通ってから始める。待たずに消すと --clear の後に
    /// 進行中の取得が着地して、消したはずの muse-usage.json が復活する。
    /// ポーリングが無ければすぐ戻る。
    func waitForPollEnd() async {
        guard polling else { return }
        await withCheckedContinuation { deleteWaiters.append($0) }
    }

    /// 設定側の「削除」。実行中の取得があればその完了を待ってから、世代を
    /// 進め、残ったキー・専用 WebKit 領域・muse-usage.json（muse-ingest --clear）
    /// を消す。削除が始まると beginPoll は nil を返すので、clear の後に新しい
    /// 取得が着地することもない。
    func deleteCredential(client: EngineClient,
                          clearWebsiteData: (() async -> Void)? = nil,
                          clearPollState: () -> Void = {
                              MusePollStateStore.shared.clear()
                          }) async throws {
        try await deleteCredential(
            deleteKey: { try await client.deleteKey(provider: "muse") },
            clearWebsiteData: {
                if let clearWebsiteData { await clearWebsiteData() }
                else { await MuseLoginModel.clearMuseWebsiteData() }
            },
            clearUsage: { try await client.museIngestClear() },
            clearPollState: clearPollState)
    }

    func deleteCredential(deleteKey: () async throws -> Void,
                          clearWebsiteData: () async throws -> Void,
                          clearUsage: () async throws -> Void,
                          clearPollState: () -> Void = {
                              MusePollStateStore.shared.clear()
                          }) async throws {
        await waitForPollEnd()
        // Do not let another delete overlap this one after the poll wakes waiters.
        guard !deleting else { throw DeleteError(failures: [String(localized: "削除処理が実行中です。")]) }
        deleting = true
        generation += 1
        defer { deleting = false }
        var failures: [String] = []
        do { try await deleteKey() }
        catch { failures.append(String(localized: "旧キー") + ": " + error.localizedDescription) }
        do { try await clearWebsiteData() }
        catch { failures.append(String(localized: "ログイン情報") + ": " + error.localizedDescription) }
        do { try await clearUsage() }
        catch { failures.append(String(localized: "利用状況") + ": " + error.localizedDescription) }
        // 削除の成否にかかわらず、古い認証に対する停止・バックオフ状態は捨てる。
        clearPollState()
        NotificationCenter.default.post(name: .museUsageUpdated, object: nil)
        if !failures.isEmpty { throw DeleteError(failures: failures) }
    }

    struct DeleteError: LocalizedError {
        let failures: [String]
        var errorDescription: String? {
            String(localized: "削除できなかった項目があります。もう一度削除してください。")
                + "\n" + failures.joined(separator: "\n")
        }
    }

}

/// ログインウィンドウの状態（ページ確認と Cookie の有無）。
@MainActor
final class MuseLoginModel: ObservableObject {
    /// 固定 UUID の専用永続ストア（macOS 14 の forIdentifier）。
    /// Safari や他の WebView と共有しない。セッションが残るので次回の
    /// 「ログインし直す」では再入力が不要なことがある。
    static let dataStore = WKWebsiteDataStore(
        forIdentifier: UUID(uuidString: "3F6E0A1B-9C2D-4E5F-A6B7-C8D9E0F1A2B3")!)

    @Published var busy = false
    @Published var message: String?

    /// ログイン中の WKWebView（MuseWebView がセットする）。未ログイン判定に使う。
    weak var webView: WKWebView?

    /// 認証済みセッションであることを肯定的に確認する JS:
    /// 読み込み完了・ログイン入力欄なしに加え、未認証では 401 になる
    /// /subscriptions が 2xx で未ログイン画面へ遷移しないことを確かめる。
    private static let loginSessionProbe = """
        if (document.readyState !== 'complete') { return false; }
        var inputs = document.querySelectorAll(
            'input[type=email],input[type=tel],input[type=password],' +
            'input[autocomplete=username],input[name=email]');
        for (var i = 0; i < inputs.length; i++) {
            if (inputs[i].getClientRects().length > 0) { return false; }
        }
        var ctl = new AbortController();
        var timer = setTimeout(function () { ctl.abort(); }, 10000);
        try {
            var res = await fetch('/subscriptions', {
                method: 'GET',
                credentials: 'include',
                signal: ctl.signal
            });
            if (!res.ok) { return false; }
            var finalUrl = new URL(res.url || location.href, location.origin);
            if (finalUrl.origin !== 'https://muse.ai') { return false; }
            var p = finalUrl.pathname.toLowerCase();
            if (p === '/oidc/logged-out' || p.indexOf('/oidc/logged-out/') === 0 ||
                p === '/login' || p.indexOf('/login/') === 0 ||
                p === '/signin' || p.indexOf('/signin/') === 0 ||
                p === '/auth' || p.indexOf('/auth/') === 0) {
                return false;
            }
            return true;
        } catch (e) {
            return false;
        } finally {
            clearTimeout(timer);
        }
        """

    /// ログイン済み画面の候補 URL か。https://muse.ai かつ未ログイン専用パスでないこと。
    static func isAuthenticatedCandidateURL(_ url: URL?) -> Bool {
        guard let url, url.scheme == "https", url.host == "muse.ai" else { return false }
        let path = url.path.lowercased()
        let loggedOutPrefixes = ["/oidc/logged-out", "/login", "/signin", "/auth"]
        return !loggedOutPrefixes.contains(where: { path == $0 || path.hasPrefix($0 + "/") })
    }

    /// エンジンが https://muse.ai/ に送る Cookie だけに絞る:
    /// domain が muse.ai / .muse.ai、path は "/"（または空）、期限切れは除く。
    /// （secure 属性は https なので絞らない。）同名 Cookie は 1 つだけにし、
    /// domain がより具体的な "muse.ai"（host-only）を優先する。
    static func museCookies(from cookies: [HTTPCookie]) -> [HTTPCookie] {
        let now = Date()
        var byName: [String: HTTPCookie] = [:]
        for cookie in cookies {
            guard cookie.domain == "muse.ai" || cookie.domain == ".muse.ai",
                  cookie.path.isEmpty || cookie.path == "/",
                  cookie.expiresDate.map({ $0 > now }) ?? true else { continue }
            if byName[cookie.name]?.domain == "muse.ai" { continue }
            byName[cookie.name] = cookie
        }
        return byName.values.sorted { $0.name < $1.name }
    }

    /// ログイン済みかを肯定的に判定する: 読み込み中でなく、muse.ai の
    /// 未ログイン専用以外のページにいて、認証必須の /subscriptions が
    /// 2xx を返すこと。判定できないときは安全側（未ログイン扱い）に倒す。
    private func looksLoggedIn() async -> Bool {
        guard let webView,
              !webView.isLoading,
              Self.isAuthenticatedCandidateURL(webView.url) else { return false }
        let result = try? await webView.callAsyncJavaScript(
            Self.loginSessionProbe, arguments: [:], in: nil, contentWorld: .page
        )
        return (result as? Bool) == true
    }

    /// 「完了」で閉じてよい状態か。古い Cookie が残っているだけでは通さず、
    /// ページの見た目からログイン済みと判定できたときだけ true にする。
    func canFinish() async -> Bool {
        busy = true
        message = nil
        defer { busy = false }
        if await looksLoggedIn() { return true }
        message = String(localized: "まだログインしていないようです")
        return false
    }

    /// キーの「削除」に合わせて、専用データストアの全データを消す
    /// （ログアウト相当。OAuth 先の Cookie も残さない）。
    static func clearMuseWebsiteData() async {
        let types = WKWebsiteDataStore.allWebsiteDataTypes()
        await dataStore.removeData(ofTypes: types, modifiedSince: .distantPast)
    }
}

/// muse.ai 表示用の WKWebView。Meta 系への遷移を含む同一フレームの遷移はそのまま
/// 許可し、新規ウィンドウ要求は同じビューで開き、ファイルダウンロードは行わない。
private struct MuseWebView: NSViewRepresentable {
    let model: MuseLoginModel

    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = MuseLoginModel.dataStore
        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        model.webView = webView
        webView.load(URLRequest(url: URL(string: "https://muse.ai/")!))
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator() }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        /// window.open 系の子 WebView に対応する小ウィンドウ。
        private struct ChildPopup {
            weak var webView: WKWebView?
            let window: NSWindow
        }
        private var childWindows: [ObjectIdentifier: ChildPopup] = [:]
        /// 閉じたとき子も閉じるために監視中の親ウィンドウ。
        private let observedParents = NSHashTable<NSWindow>.weakObjects()

        func webView(_ webView: WKWebView,
                     decidePolicyFor navigationAction: WKNavigationAction
        ) async -> WKNavigationActionPolicy {
            if navigationAction.shouldPerformDownload { return .cancel }
            // 新規ウィンドウ要求は許可し、createWebViewWith が子ウィンドウを作る。
            return .allow
        }

        /// window.open / target=_blank: 渡された構成で子 WebView を作り、
        /// 小さな別ウィンドウに出して返す（返した WebView に元の遷移が続く。
        /// window.open の戻り値を使うページでも壊れない）。
        func webView(_ webView: WKWebView,
                     createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction,
                     windowFeatures: WKWindowFeatures) -> WKWebView? {
            let child = WKWebView(frame: .zero, configuration: configuration)
            child.navigationDelegate = self
            child.uiDelegate = self
            let window = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 520, height: 680),
                styleMask: [.titled, .closable, .resizable],
                backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = child
            childWindows[ObjectIdentifier(child)] = ChildPopup(webView: child, window: window)
            // 赤い閉じるボタンで直接閉じられても後片付けできるよう監視する。
            NotificationCenter.default.addObserver(
                self, selector: #selector(childWindowWillClose(_:)),
                name: NSWindow.willCloseNotification, object: window)
            if let parent = webView.window {
                window.title = parent.title
                parent.addChildWindow(window, ordered: .above)
                // ログインウィンドウを閉じたら子も閉じる。
                if !observedParents.contains(parent) {
                    observedParents.add(parent)
                    NotificationCenter.default.addObserver(
                        self, selector: #selector(parentWindowWillClose(_:)),
                        name: NSWindow.willCloseNotification, object: parent)
                }
            }
            window.makeKeyAndOrderFront(nil)
            return child
        }

        /// 子ポップアップの後片付けを 1 か所に: 監視を外し、親から切り離し、
        /// 保持辞書から外して WebView の委譲も外す（JS・赤ボタン・親クローズの
        /// どの経路でも呼ぶ。閉じ済みのウィンドウに対しても無害）。
        private func detachChild(_ key: ObjectIdentifier) {
            guard let popup = childWindows.removeValue(forKey: key) else { return }
            NotificationCenter.default.removeObserver(
                self, name: NSWindow.willCloseNotification, object: popup.window)
            popup.window.parent?.removeChildWindow(popup.window)
            popup.webView?.navigationDelegate = nil
            popup.webView?.uiDelegate = nil
            popup.window.close()
        }

        /// 子ウィンドウが（赤い閉じるボタンなどで）直接閉じられたとき。
        @objc private func childWindowWillClose(_ note: Notification) {
            guard let window = note.object as? NSWindow,
                  let key = childWindows.first(where: { $0.value.window === window })?.key
            else { return }
            detachChild(key)
        }

        /// JS の window.close(): 対応する子ウィンドウを閉じる。
        func webViewDidClose(_ webView: WKWebView) {
            detachChild(ObjectIdentifier(webView))
        }

        /// 親（ログイン）ウィンドウが閉じたら子ウィンドウも全部閉じる。
        @objc private func parentWindowWillClose(_ note: Notification) {
            for key in Array(childWindows.keys) { detachChild(key) }
        }

        func webView(_ webView: WKWebView,
                     decidePolicyFor navigationResponse: WKNavigationResponse
        ) async -> WKNavigationResponsePolicy {
            navigationResponse.canShowMIMEType ? .allow : .cancel
        }
    }
}
