import Foundation

/// Muse の取得（ポーリング）を始めた理由。
enum MusePollReason: String, Codable {
    case periodic
    case startup
    case loginCompleted
    case manual
}

/// Muse の取得失敗を記録する固定の段階。秘密・URL・例外文は含めない。
enum MuseFailureStage: String, Codable {
    case pageLoad = "page_load"
    case chunkProbe = "chunk_probe"
    case actionId = "action_id"
    case fetchFailed = "fetch_failed"
    case timeout = "timeout"
}

/// Muse 取得の停止・バックオフ状態（非秘密フィールドのみ）。
/// 状態遷移とバックオフ計算は値だけで決まる純粋なメソッドとして持つ。
struct MusePollState: Codable, Equatable {
    var consecutiveUnauthorized: Int = 0
    var pausedForRelogin: Bool = false
    var consecutiveFailures: Int = 0
    var nextAllowedAt: Date? = nil
    var lastFailureStage: String? = nil

    init(consecutiveUnauthorized: Int = 0, pausedForRelogin: Bool = false,
         consecutiveFailures: Int = 0, nextAllowedAt: Date? = nil,
         lastFailureStage: String? = nil) {
        self.consecutiveUnauthorized = consecutiveUnauthorized
        self.pausedForRelogin = pausedForRelogin
        self.consecutiveFailures = consecutiveFailures
        self.nextAllowedAt = nextAllowedAt
        self.lastFailureStage = lastFailureStage
    }

    private enum CodingKeys: String, CodingKey {
        case consecutiveUnauthorized
        case pausedForRelogin
        case consecutiveFailures
        case nextAllowedAt
        case lastFailureStage
    }

    /// 欠けたフィールドや古い形式でも既定値で読み込めるようにする。
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        consecutiveUnauthorized = try container.decodeIfPresent(
            Int.self, forKey: .consecutiveUnauthorized) ?? 0
        pausedForRelogin = try container.decodeIfPresent(
            Bool.self, forKey: .pausedForRelogin) ?? false
        consecutiveFailures = try container.decodeIfPresent(
            Int.self, forKey: .consecutiveFailures) ?? 0
        nextAllowedAt = try container.decodeIfPresent(
            Date.self, forKey: .nextAllowedAt)
        lastFailureStage = try container.decodeIfPresent(
            String.self, forKey: .lastFailureStage)
    }

    /// この理由で今 1 回取得を試みてよいか。
    /// ログイン完了・手動は停止やバックオフをバイパスして 1 回試す。
    func shouldPoll(reason: MusePollReason, now: Date) -> Bool {
        switch reason {
        case .loginCompleted, .manual:
            return true
        case .periodic, .startup:
            if pausedForRelogin { return false }
            if let next = nextAllowedAt, now < next { return false }
            return true
        }
    }

    /// 取得成功。全カウンタ・停止・バックオフ・失敗段階をリセットする。
    mutating func recordSuccess() {
        consecutiveUnauthorized = 0
        pausedForRelogin = false
        consecutiveFailures = 0
        nextAllowedAt = nil
        lastFailureStage = nil
    }

    /// 401 を記録する。2 回連続で再ログイン待ちとして定期取得を止める。
    mutating func recordUnauthorized(now: Date) {
        consecutiveUnauthorized += 1
        lastFailureStage = nil
        if consecutiveUnauthorized >= 2 {
            pausedForRelogin = true
            nextAllowedAt = nil
        }
    }

    /// 403 や解析失敗など、認証切れとは限らない仕様変更・失敗。
    /// 401 の連続回数と再ログイン待ち停止を解除し、バックオフへ移行する。
    mutating func recordForbiddenOrSpecFailure(stage: String?, now: Date) {
        consecutiveUnauthorized = 0
        pausedForRelogin = false
        consecutiveFailures += 1
        lastFailureStage = stage
        let delay = Self.cappedBackoff(base: 3600, failures: consecutiveFailures,
                                       cap: 86400)
        nextAllowedAt = now.addingTimeInterval(delay)
    }

    /// 429 Too Many Requests。Retry-After があれば尊重し、無ければ指数バックオフ。
    mutating func recordRateLimited(retryAfterHeader: String?, now: Date) {
        consecutiveUnauthorized = 0
        pausedForRelogin = false
        consecutiveFailures += 1
        lastFailureStage = nil
        let delay: TimeInterval
        if let parsed = Self.parseRetryAfter(retryAfterHeader, now: now) {
            delay = parsed
        } else {
            delay = Self.cappedBackoff(base: 1800, failures: consecutiveFailures,
                                       cap: 86400)
        }
        nextAllowedAt = now.addingTimeInterval(delay)
    }

    /// ページ読み込み失敗・通信失敗・タイムアウトなど一時的な失敗。
    mutating func recordTransientFailure(stage: String?, now: Date) {
        consecutiveUnauthorized = 0
        pausedForRelogin = false
        consecutiveFailures += 1
        lastFailureStage = stage
        let delay = Self.cappedBackoff(base: 1800, failures: consecutiveFailures,
                                       cap: 21600)
        nextAllowedAt = now.addingTimeInterval(delay)
    }

    /// `base * 2^(failures-1)` を上限 cap で丸めた秒数。
    private static func cappedBackoff(base: TimeInterval, failures: Int,
                                      cap: TimeInterval) -> TimeInterval {
        let exponent = min(max(failures - 1, 0), 20)
        return min(base * pow(2.0, Double(exponent)), cap)
    }

    /// Retry-After（整数秒または HTTP-date）を 300〜86400 秒に丸める。
    /// ヘッダが無い・解釈できないときは nil。
    static func parseRetryAfter(_ header: String?, now: Date) -> TimeInterval? {
        guard let raw = header?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty else { return nil }
        let seconds: TimeInterval
        if let value = Int(raw) {
            seconds = TimeInterval(value)
        } else if let date = httpDate(raw) {
            seconds = date.timeIntervalSince(now)
        } else {
            return nil
        }
        return min(max(seconds, 300), 86400)
    }

    private static func httpDate(_ value: String) -> Date? {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "EEE, dd MMM yyyy HH:mm:ss zzz"
        return formatter.date(from: value)
    }
}

/// `AppPaths.supportDir/muse-poll-state.json` の読み書き。
/// テスト用にファイル URL を注入できる。
final class MusePollStateStore {
    static let fileName = "muse-poll-state.json"
    static let shared = MusePollStateStore()

    let url: URL

    init(url: URL = AppPaths.supportDir.appendingPathComponent(fileName)) {
        self.url = url
    }

    func load() -> MusePollState {
        guard let data = try? Data(contentsOf: url),
              let state = try? JSONDecoder().decode(MusePollState.self, from: data)
        else { return MusePollState() }
        return state
    }

    /// ディレクトリを作り、一時ファイル経由で原子的に保存する。
    func save(_ state: MusePollState) {
        do {
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(),
                withIntermediateDirectories: true)
            let data = try JSONEncoder().encode(state)
            try data.write(to: url, options: .atomic)
        } catch {
            // 状態の保存に失敗しても取得自体は止めない（次回は既定状態から）。
        }
    }

    /// 保存した状態を消す（ファイルが無くても成功扱い）。
    func clear() {
        try? FileManager.default.removeItem(at: url)
    }
}
