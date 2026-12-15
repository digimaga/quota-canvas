import Foundation
import WebKit

/// Muse の利用枠をアプリ側で取得するポーラー。
///
/// エンジン (urllib) からの Server Action POST はボット対策で 403 になるため、
/// 専用データストアの WebKit (muse.ai ログイン済み) でページと同じ fetch を
/// 実行し、応答を `quota-canvas muse-ingest` に渡す。アプリ起動時・ログイン
/// ウィンドウの「完了」後・以後 30 分ごとに 1 回動く。
@MainActor
final class MuseUsagePoller: ObservableObject {
    static let shared = MuseUsagePoller()
    private init() {}

    /// ポーリング間隔（30 分）。
    private static let pollInterval: TimeInterval = 1800
    /// ページ読み込みの打ち切り。
    private static let pageTimeout: TimeInterval = 30
    /// 応答本文は先頭 1MB まで（エンジンの INGEST_BODY_LIMIT と同じ）。
    private static let bodyLimit = 1_000_000
    private static let pageURL = URL(string: "https://muse.ai/")!

    private let client = EngineClient()
    private let stateStore = MusePollStateStore.shared
    private var timer: Timer?

    /// アプリ起動時に 1 回呼ぶ。即時 1 回 + 以後 30 分ごとに取得する。
    func start() {
        guard timer == nil else { return }
        timer = Timer.scheduledTimer(withTimeInterval: Self.pollInterval,
                                     repeats: true) { [weak self] _ in
            Task { @MainActor in await self?.poll(reason: .periodic) }
        }
        Task { await poll(reason: .startup) }
    }

    /// 1 回取得。停止・バックオフ中なら（ログイン完了・手動を除き）何もせず
    /// WebKit を起動しない。専用ストアに muse.ai の Cookie が無ければ
    /// ページも開かず何もしない。beginPoll が同時実行と削除中の実行を防ぐ。
    func poll(reason: MusePollReason = .periodic) async {
        let state = stateStore.load()
        guard state.shouldPoll(reason: reason, now: Date()) else { return }
        let cookies = MuseLoginModel.museCookies(
            from: await MuseLoginModel.dataStore.httpCookieStore.allCookies())
        guard !cookies.isEmpty else { return }
        guard let generation = MuseCredentialCoordinator.shared.beginPoll()
        else { return }
        defer { MuseCredentialCoordinator.shared.endPoll() }
        do {
            try await run(generation: generation)
        } catch {
            // run が扱わなかった想定外の失敗。段階を特定できないので通信失敗として
            // 記録する（削除競合で世代切れなら recordFailure 側で無視する）。
            await recordFailure(.fetchFailed, generation: generation)
        }
    }

    /// 1 回分の取得全体にかける上限（開始からの絶対期限として各待機に渡す。
    /// TaskGroup のキャンセルではなく、各ステップが deadline で必ず返るようにする）。
    private static let runTimeout: TimeInterval = 60

    /// 段階別の失敗をエンジンに記録し、状態遷移を保存して画面へ通知する。
    private func recordFailure(_ stage: MuseFailureStage, generation: Int) async {
        guard MuseCredentialCoordinator.shared.isCurrent(generation) else { return }
        try? await client.museIngestFailure(stage: stage.rawValue)
        var state = stateStore.load()
        let now = Date()
        switch stage {
        case .chunkProbe, .actionId:
            state.recordForbiddenOrSpecFailure(stage: stage.rawValue, now: now)
        case .pageLoad, .fetchFailed, .timeout:
            state.recordTransientFailure(stage: stage.rawValue, now: now)
        }
        stateStore.save(state)
        NotificationCenter.default.post(name: .museUsageUpdated, object: nil)
    }

    private struct PollTimeoutError: Error {}

    private static func isTimeoutError(_ error: Error) -> Bool {
        if error is PollTimeoutError { return true }
        let message = error.localizedDescription
        return message.contains("timed out") || message.contains("応答しない")
    }

    /// ページ読み込み → ページ内 fetch → muse-ingest への書き込み。
    /// 途中で削除が走ったり deadline を超えたら ingest で書き込まない。
    /// どの経路でも戻るので、呼び出し側（poll）の defer で必ず polling が解除される。
    private func run(generation: Int) async throws {
        let deadline = Date().addingTimeInterval(Self.runTimeout)
        let config = WKWebViewConfiguration()
        config.websiteDataStore = MuseLoginModel.dataStore
        let webView = WKWebView(frame: .zero, configuration: config)
        defer {
            webView.navigationDelegate = nil // 毎回作って使い捨てる
            webView.stopLoading()
        }
        switch await Self.loadPage(webView, deadline: deadline) {
        case .loaded:
            break
        case .timedOut:
            await recordFailure(.timeout, generation: generation)
            return
        case .failed:
            await recordFailure(.pageLoad, generation: generation)
            return
        }
        // 未ログインの HTML には該当 chunk が無いので、ページが実際に読み込んだ
        // chunk のパスを集めてエンジンに渡して解決させる。
        let rawURLs: [String]
        do {
            rawURLs = try await Self.withDeadline(deadline) { finish in
                webView.evaluateJavaScript(Self.chunkListProbe) { value, error in
                    if let error { finish(.failure(error)) }
                    else { finish(.success(value as? [String] ?? [])) }
                }
            }
        } catch {
            await recordFailure(.chunkProbe, generation: generation)
            return
        }
        let chunks = Self.extractMuseChunkPaths(from: rawURLs)
        guard !chunks.isEmpty else {
            await recordFailure(.chunkProbe, generation: generation)
            return
        }
        let actionId: String
        do {
            actionId = try await client.museActionId(
                refresh: false, chunks: chunks,
                timeout: deadline.timeIntervalSinceNow)
        } catch {
            await recordFailure(.actionId, generation: generation)
            return
        }
        var reply: ActionReply
        do {
            reply = try await Self.postAction(webView, actionId: actionId,
                                              deadline: deadline)
        } catch {
            await recordFailure(Self.isTimeoutError(error) ? .timeout : .fetchFailed,
                                generation: generation)
            return
        }
        if reply.status == 0 {
            await recordFailure(.fetchFailed, generation: generation)
            return
        }
        if Self.shouldRefreshActionId(status: reply.status,
                                      lastFailedRefresh: lastFailedRefresh,
                                      now: Date()) {
            // キャッシュの ID が古いかもしれない → 1 回だけ解決し直して再試行。
            // 抑制（lastFailedRefresh）を記録するのは「取り直しても直らなかった」
            // とき: ID を解決できなかった・同じ ID だった・新しい ID でも 4xx 等。
            do {
                let fresh = try await client.museActionId(
                    refresh: true, chunks: chunks,
                    timeout: deadline.timeIntervalSinceNow)
                if fresh == actionId {
                    lastFailedRefresh = Date()
                } else {
                    let retried: ActionReply
                    do {
                        retried = try await Self.postAction(
                            webView, actionId: fresh, deadline: deadline)
                    } catch {
                        await recordFailure(
                            Self.isTimeoutError(error) ? .timeout : .fetchFailed,
                            generation: generation)
                        return
                    }
                    if retried.status == 0 {
                        await recordFailure(.fetchFailed, generation: generation)
                        return
                    }
                    reply = retried
                    lastFailedRefresh = retried.status == 200 ? nil : Date()
                }
            } catch {
                await recordFailure(.actionId, generation: generation)
                return
            }
        } else if reply.status == 200 {
            lastFailedRefresh = nil
        }
        // 期限切れ・途中で削除済みなら ingest しない（消したデータの復活を防ぐ）。
        guard MuseCredentialCoordinator.shared.isCurrent(generation) else { return }
        guard Date() < deadline else {
            await recordFailure(.timeout, generation: generation)
            return
        }
        do {
            try await client.museIngest(status: reply.status, body: reply.text,
                                        timeout: deadline.timeIntervalSinceNow)
        } catch {
            await recordFailure(Self.isTimeoutError(error) ? .timeout : .fetchFailed,
                                generation: generation)
            return
        }
        let now = Date()
        var state = stateStore.load()
        switch reply.status {
        case 401:
            state.recordUnauthorized(now: now)
        case 403:
            state.recordForbiddenOrSpecFailure(stage: nil, now: now)
        case 429:
            state.recordRateLimited(retryAfterHeader: reply.retryAfter, now: now)
        case 200:
            // HTTP 200 でも muse-ingest が本文を解析できたかは muse-usage.json の
            // result が JSON オブジェクトかどうかで判断する（"error" は失敗）。
            if Self.museUsageParsedSuccessfully() {
                state.recordSuccess()
            } else {
                state.recordForbiddenOrSpecFailure(stage: nil, now: now)
            }
        default:
            state.recordTransientFailure(stage: nil, now: now)
        }
        stateStore.save(state)
        // サービス一覧（detect は muse-usage.json の有無を見る）を再検出させる。
        NotificationCenter.default.post(name: .museUsageUpdated, object: nil)
    }

    /// `muse-usage.json` の result が解析成功の JSON オブジェクトか。
    static func museUsageParsedSuccessfully(
        at url: URL = AppPaths.supportDir.appendingPathComponent("muse-usage.json")
    ) -> Bool {
        guard let data = try? Data(contentsOf: url),
              let raw = try? JSONSerialization.jsonObject(with: data),
              let object = raw as? [String: Any],
              let result = object["result"] else { return false }
        return result is [String: Any]
    }

    /// POST の応答が「キャッシュの Action ID が古い」可能性を示すか。
    ///
    /// muse.ai の更新後、古い ID への応答は 404 とは限らない（2026-11 の更新では
    /// 409 が返り続け、ID を取り直さないまま取得が止まった）。そこで 200 以外の
    /// 4xx は、ログイン切れ（401・403）と混雑（429）を除いてすべて取り直す。
    /// 5xx と通信失敗（0）は ID の問題ではないので取り直さない。
    /// 取り直しても直らなかった（lastFailedRefresh）後は、ID 以外が原因の 4xx が
    /// 続いても JS を 1 時間ごとにしか取り直さないよう refreshRetryInterval 空ける。
    static func shouldRefreshActionId(status: Int, lastFailedRefresh: Date?,
                                      now: Date) -> Bool {
        guard (400..<500).contains(status),
              ![401, 403, 429].contains(status) else { return false }
        guard let last = lastFailedRefresh else { return true }
        return now.timeIntervalSince(last) >= refreshRetryInterval
    }

    /// 取り直しても直らなかった後、次に取り直すまでの間隔（1 時間）。
    static let refreshRetryInterval: TimeInterval = 3600
    /// 直前の「取り直しても 200 にならなかった」時刻。200 を受けたら消す。
    private var lastFailedRefresh: Date?

    /// ページが読み込んだスクリプト・リソースの生 URL 一覧を返す JS。
    /// 同一オリジン・prefix・トラバーサル検証は Swift 側の extractMuseChunkPaths に統一する。
    private static let chunkListProbe = """
        (function () {
            var found = new Set();
            for (var i = 0; i < document.scripts.length; i++) {
                if (document.scripts[i].src) found.add(document.scripts[i].src);
            }
            performance.getEntriesByType('resource').forEach(function (entry) {
                if (entry.name) found.add(entry.name);
            });
            return Array.from(found);
        })()
        """

    /// muse.ai 同一オリジンの chunk URL から安全なパスだけを抽出する（本番・テスト共通）。
    /// URLComponents を使い、正規化前の生パスと復号後パスの双方で `..` と `\` を拒否する。
    static func museChunkPath(from urlString: String) -> String? {
        guard let components = URLComponents(string: urlString),
              components.scheme?.lowercased() == "https",
              components.host?.lowercased() == "muse.ai",
              components.port == nil || components.port == 443 else { return nil }
        let rawPath = components.percentEncodedPath
        let isChunkPrefix = rawPath.hasPrefix("/_next/static/chunks/")
            || rawPath.hasPrefix("/_next/static/immutable/chunks/")
        guard isChunkPrefix, rawPath.hasSuffix(".js") else { return nil }
        var cur = rawPath
        for _ in 0..<2 {
            if cur.contains("\\") || cur.split(separator: "/").contains("..") {
                return nil
            }
            guard let next = cur.removingPercentEncoding else { return nil }
            if next == cur { break }
            cur = next
        }
        if cur.contains("\\") || cur.split(separator: "/").contains("..") {
            return nil
        }
        return rawPath
    }

    /// 生 URL 一覧から muse.ai の chunk パスだけを重複除去・出現順で返す。
    static func extractMuseChunkPaths(from urlStrings: [String]) -> [String] {
        var seen = Set<String>()
        var result: [String] = []
        for raw in urlStrings {
            if let path = museChunkPath(from: raw), seen.insert(path).inserted {
                result.append(path)
            }
        }
        return result
    }

    private enum PageLoadOutcome {
        case loaded
        case failed
        case timedOut
    }

    /// didFinish / 失敗 / deadline（pageTimeout との早い方）のいずれかで返る。
    private static func loadPage(_ webView: WKWebView,
                                 deadline: Date) async -> PageLoadOutcome {
        let loader = PageLoader()
        webView.navigationDelegate = loader
        webView.load(URLRequest(url: pageURL))
        return await loader.wait(timeout: max(0.05,
            min(pageTimeout, deadline.timeIntervalSinceNow)))
    }

    private struct ActionReply {
        let status: Int
        let text: String
        let retryAfter: String?
    }

    /// WebKit の完了コールバック型の呼び出しを、通常の完了と deadline の
    /// 早い方で 1 回だけ終わらせる（WebContent が応答しなくても必ず戻る）。
    /// 期限切れ後に届いた遅いコールバックは無視する。
    private static func withDeadline<T>(
        _ deadline: Date,
        _ start: (@escaping (Result<T, Error>) -> Void) -> Void
    ) async throws -> T {
        let remaining = deadline.timeIntervalSinceNow
        guard remaining > 0 else { throw PollTimeoutError() }
        return try await withCheckedThrowingContinuation { cont in
            var done = false // WebKit のコールバックとタイマーはどちらもメインキュー
            let finish: (Result<T, Error>) -> Void = { result in
                guard !done else { return }
                done = true
                cont.resume(with: result)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + remaining) {
                finish(.failure(PollTimeoutError()))
            }
            start(finish)
        }
    }

    /// ページ内で Server Action と同じ fetch を実行し {status, text} を受け取る。
    /// JS 側の AbortController（20 秒）に加え、Swift 側も deadline で必ず戻る
    /// （戻った後は run の defer で WebView を止めて捨てる）。
    private static func postAction(_ webView: WKWebView, actionId: String,
                                   deadline: Date) async throws -> ActionReply {
        // fetch が終わらなくても止まるよう AbortController（20 秒）を入れる。
        // 中断したときは {status:0} を返して呼び出し側の失敗にする。
        let result: Any = try await withDeadline(deadline) { finish in
            webView.callAsyncJavaScript(
            "return new Promise(function (resolve) {"
            + " var controller = new AbortController();"
            + " var timer = setTimeout(function () { controller.abort(); }, 20000);"
            + " fetch('/', {method: 'POST', signal: controller.signal,"
            + " headers: {'Next-Action': actionId, 'Accept': 'text/x-component',"
            + " 'Content-Type': 'text/plain;charset=UTF-8'},"
            + " body: '[{\"includeAgreement\":false}]'}).then(function (r) {"
            + " return r.text().then(function (t) {"
            + " return {status: r.status, text: t.slice(0, limit),"
            + " retryAfter: r.headers.get('Retry-After')}; }); })"
            + " .then(function (r) { clearTimeout(timer); resolve(r); })"
            + " .catch(function () { clearTimeout(timer);"
            + " resolve({status: 0, text: '', retryAfter: null}); }); });",
            arguments: ["actionId": actionId, "limit": bodyLimit],
            in: nil, in: .page) { result in finish(result) }
        }
        guard let dict = result as? [String: Any],
              let status = dict["status"] as? Int else {
            throw EngineError(message: "muse action response invalid")
        }
        return ActionReply(status: status,
                           text: dict["text"] as? String ?? "",
                           retryAfter: dict["retryAfter"] as? String)
    }

    /// didFinish / 失敗 / タイムアウトのどれか早い方で結果を返すローダー。
    private final class PageLoader: NSObject, WKNavigationDelegate {
        private var continuation: CheckedContinuation<PageLoadOutcome, Never>?

        func wait(timeout: TimeInterval) async -> PageLoadOutcome {
            await withCheckedContinuation { cont in
                continuation = cont
                Task { [weak self] in
                    try? await Task.sleep(
                        nanoseconds: UInt64(timeout * 1_000_000_000))
                    self?.resume(.timedOut)
                }
            }
        }

        private func resume(_ outcome: PageLoadOutcome) {
            continuation?.resume(returning: outcome)
            continuation = nil
        }

        private func failureOutcome(_ error: Error) -> PageLoadOutcome {
            let ns = error as NSError
            return ns.domain == NSURLErrorDomain && ns.code == NSURLErrorTimedOut
                ? .timedOut : .failed
        }

        func webView(_ webView: WKWebView,
                     didFinish navigation: WKNavigation!) {
            resume(.loaded)
        }
        func webView(_ webView: WKWebView,
                     didFail navigation: WKNavigation!, withError error: Error) {
            resume(failureOutcome(error))
        }
        func webView(_ webView: WKWebView,
                     didFailProvisionalNavigation navigation: WKNavigation!,
                     withError error: Error) {
            resume(failureOutcome(error))
        }
    }
}
