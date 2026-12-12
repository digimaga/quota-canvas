import Foundation
import Combine
import UserNotifications

enum NotificationsGate {
    static var available: Bool { Bundle.main.bundleURL.pathExtension == "app" }
}

/// Owns OS delivery and acknowledged keys; Python owns candidate selection.
@MainActor
final class NotificationCoordinator: ObservableObject {
    static let shared = NotificationCoordinator()
    nonisolated static let enabledDefaultsKey = "NotificationsEnabled"
    nonisolated static let keysDefaultsKey = "NotifiedNotificationKeys"
    nonisolated private static let maxStoredKeys = 400

    nonisolated static var userEnabled: Bool {
        UserDefaults.standard.object(forKey: enabledDefaultsKey) as? Bool ?? true
    }

    @Published private(set) var error: String?
    private var planningError: String?
    private var formattingErrors: [String: String] = [:]
    private let client: EngineClient
    private let enabled: () -> Bool
    private let available: () -> Bool
    private let readKeys: () -> Set<String>
    private let recordKeys: ([String]) -> Void
    private let authorized: () async -> Bool
    private let post: (NotificationPresentation.Planned) async throws -> Void
    private struct Snapshot { let previous: Data?; let current: Data; let now: Date }
    private var queue: [Snapshot] = []
    private static let maxQueued = 30
    /// post に失敗して受理記録のない候補（キー単位）。同じ status の再読み取りでは
    /// 計画が候補を作り直さないので、ここから次の通常の読み取りで再送する。
    private struct DeliveryFailure {
        let notification: NotificationPresentation.Planned
        let message: String
        let recordedAt: Date
    }
    private var undelivered: [String: DeliveryFailure] = [:]

    nonisolated static func excessFailureKeys(_ timestamps: [String: Date], limit: Int) -> [String] {
        let ordered = timestamps.sorted {
            $0.value == $1.value ? $0.key < $1.key : $0.value < $1.value
        }
        return ordered.prefix(max(0, ordered.count - max(0, limit))).map(\.key)
    }
    private var processing = false
    private var authorizationRequested = false
    private var idleWaiters: [CheckedContinuation<Void, Never>] = []

    init(client: EngineClient = EngineClient(),
         enabled: @escaping () -> Bool = { NotificationCoordinator.userEnabled },
         available: @escaping () -> Bool = { NotificationsGate.available },
         readKeys: @escaping () -> Set<String> = { NotificationCoordinator.storedKeys() },
         recordKeys: @escaping ([String]) -> Void = { NotificationCoordinator.record(keys: $0) },
         authorized: @escaping () async -> Bool = {
             let settings = await UNUserNotificationCenter.current().notificationSettings()
             return [.authorized, .provisional].contains(settings.authorizationStatus)
         },
         post: @escaping (NotificationPresentation.Planned) async throws -> Void = { item in
             let content = UNMutableNotificationContent()
             content.title = item.title
             content.body = item.body
             try await UNUserNotificationCenter.current().add(
                 UNNotificationRequest(identifier: item.key, content: content, trigger: nil))
         }) {
        self.client = client
        self.enabled = enabled
        self.available = available
        self.readKeys = readKeys
        self.recordKeys = recordKeys
        self.authorized = authorized
        self.post = post
    }

    func requestAuthorizationIfNeeded() async {
        guard available(), !authorizationRequested else { return }
        authorizationRequested = true
        _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert])
    }

    /// Queue snapshots in read order and wait for delivery acknowledgement before the next.
    func enqueue(previous: Data?, current: Data, now: Date) {
        queue.append(Snapshot(previous: previous, current: current, now: now))
        // While planning keeps failing, keep the waiting head and the newest snapshots only.
        if queue.count > Self.maxQueued {
            queue.removeSubrange(1...(queue.count - Self.maxQueued))
        }
        guard !processing else { return }
        processing = true
        Task { await drain() }
    }

    func waitUntilIdle() async {
        if !processing { return }
        await withCheckedContinuation { idleWaiters.append($0) }
    }

    /// 計画や配達に失敗してまだ処理できていない work があるか。
    /// StatusStore が内容無変化の読み取りでも再試行のために enqueue するかの判定に使う。
    var hasPendingWork: Bool { !queue.isEmpty || !undelivered.isEmpty }

    private func updateError() {
        error = planningError ?? formattingErrors.keys.sorted().first.flatMap { formattingErrors[$0] }
            ?? undelivered.keys.sorted().first.flatMap { undelivered[$0]?.message }
    }

    private func drain() async {
        var clearFormattingErrors = true
        while !queue.isEmpty {
            // Keep the head in place across suspension: enqueue can only append on MainActor.
            let item = queue[0]
            let candidates: [NotificationCandidate]
            do {
                candidates = try await client.notificationCandidates(previous: item.previous, current: item.current,
                                                                      now: item.now, notified: readKeys())
            } catch {
                planningError = error.localizedDescription
                updateError()
                // Leave this snapshot and any appended snapshots queued. A later normal
                // enqueue starts a new drain; do not spin or retry immediately.
                break
            }
            planningError = nil
            if clearFormattingErrors {
                formattingErrors.removeAll()
                clearFormattingErrors = false
            }
            var planned: [NotificationPresentation.Planned] = []
            for candidate in candidates {
                do {
                    planned.append(try NotificationPresentation.format(candidate, now: item.now))
                } catch {
                    let detail = error.localizedDescription
                    let message = String(localized: "通知候補 \(candidate.key) を表示できません: \(detail)")
                    formattingErrors[candidate.key] = message
                    NSLog("%@", message)
                    recordKeys([candidate.key])
                }
            }
            updateError()
            queue.removeFirst()
            await deliver(planned)
        }
        processing = false
        let waiters = idleWaiters
        idleWaiters.removeAll()
        for waiter in waiters { waiter.resume() }
    }

    /// 候補を配達し、受理できたキーを記録する。配達に失敗した候補は undelivered に
    /// 殻として保持し、計画が同じキーを作り直せない読み取り（同じ status の再読み取り）で
    /// 再送する。受理済み（記録済み）のキーは再送しない。
    private func deliver(_ planned: [NotificationPresentation.Planned]) async {
        if planned.isEmpty {
            guard enabled(), available() else {
                dropUndelivered()
                return
            }
            guard await authorized() else {
                dropUndelivered()
                return
            }
            for (_, item) in undelivered.sorted(by: { $0.key < $1.key }) {
                await deliverOne(item.notification)
            }
            return
        }
        // 先に enabled・available を見る。.app の外（swift run など）では
        // authorized() の UNUserNotificationCenter が落ちるので、available が
        // false のときは呼ばない。
        if !enabled() || !available() {
            recordWithoutDelivery(planned.map(\.key))
            dropUndelivered()
            return
        }
        guard await authorized() else {
            // 権限なし: 記録だけして、残っている古い未配達の候補も捨てる
            // （あとで許可しても古い遷移を出さない）。
            recordWithoutDelivery(planned.map(\.key))
            dropUndelivered()
            return
        }
        for notification in planned {
            await deliverOne(notification)
        }
    }

    /// 通知の無効時・権限なし時は配達せず、通知済みとして記録だけ行う。
    /// あとで許可しても古い遷移がまとめて出ないよう、未配達候補も捨てる。
    private func recordWithoutDelivery(_ keys: [String]) {
        recordKeys(keys)
        for key in keys {
            undelivered.removeValue(forKey: key)
        }
        updateError()
    }

    /// 未配達候補は役に立たないので、記録して捨てる。
    private func dropUndelivered() {
        let keys = undelivered.keys.sorted()
        if keys.isEmpty { return }
        recordWithoutDelivery(keys)
    }

    private func deliverOne(_ notification: NotificationPresentation.Planned) async {
        if readKeys().contains(notification.key) {
            // 受理済み。過去の失敗が残っていれば解決済みとして掃除する。
            undelivered.removeValue(forKey: notification.key)
            return
        }
        do {
            try await post(notification)
            recordKeys([notification.key])
            undelivered.removeValue(forKey: notification.key)
        } catch {
            let recordedAt = undelivered[notification.key]?.recordedAt ?? Date()
            undelivered[notification.key] = DeliveryFailure(
                notification: notification, message: error.localizedDescription, recordedAt: recordedAt)
            let timestamps = undelivered.mapValues(\.recordedAt)
            for key in Self.excessFailureKeys(timestamps, limit: Self.maxStoredKeys) {
                undelivered.removeValue(forKey: key)
            }
        }
        updateError()
    }

    nonisolated private static func storedKeys() -> Set<String> {
        Set(UserDefaults.standard.stringArray(forKey: keysDefaultsKey) ?? [])
    }
    nonisolated private static func record(keys: [String]) {
        var all = UserDefaults.standard.stringArray(forKey: keysDefaultsKey) ?? []
        all.append(contentsOf: keys)
        if all.count > maxStoredKeys { all = Array(all.suffix(maxStoredKeys)) }
        UserDefaults.standard.set(all, forKey: keysDefaultsKey)
    }
}
