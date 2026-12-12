import Foundation
import Combine
import Darwin
import os.log

/// Manages only the app-specific LaunchAgents, never the repository agents.
final class AppEngineAgent: ObservableObject {
    static let shared = AppEngineAgent()
    static let enabledKey = "BundledEngineEnabled"
    static let screenKey = "BundledEngineScreen"
    private let queue = DispatchQueue(label: "jp.digimaga.quotacanvas.engine-agent", qos: .utility)
    private let labels = ["com.digimaga.quota-canvas.app", "com.digimaga.quota-canvas.app-headless"]
    private let legacyLabels = ["com.digimaga.quota-canvas", "com.digimaga.quota-canvas-headless"]
    @Published private(set) var conflict = false
    @Published private(set) var error: String?

    private let agentsDir: URL
    private let logDir: URL
    private let runner: (([String]) throws -> (Int32, String))?
    private let writer: (Data, URL) throws -> Void
    private let reportMissing: (String) -> Void

    init(agentsDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/LaunchAgents"),
         logDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/quota-canvas"),
         runner: (([String]) throws -> (Int32, String))? = nil,
         writer: @escaping (Data, URL) throws -> Void = { try $0.write(to: $1, options: .atomic) },
         reportMissing: @escaping (String) -> Void = { label in
             os_log("%{public}@", log: .default, type: .error,
                    String(localized: "以前の定義が見つからないため復旧できません: \(label)"))
         }) {
        self.agentsDir = agentsDir
        self.logDir = logDir
        self.runner = runner
        self.writer = writer
        self.reportMissing = reportMissing
    }
    private func plist(_ label: String) -> URL { agentsDir.appendingPathComponent("\(label).plist") }
    private var domain: String { "gui/\(getuid())" }

    @discardableResult private func launchctl(_ arguments: [String]) throws -> (Int32, String) {
        if let runner { return try runner(arguments) }
        return try Self.runCommand(URL(fileURLWithPath: "/bin/launchctl"), arguments: arguments, timeout: 10)
    }

    static func runCommand(_ executable: URL, arguments: [String], timeout: TimeInterval) throws -> (Int32, String) {
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        // A file avoids a full pipe blocking the child before it exits.
        let output = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        guard FileManager.default.createFile(atPath: output.path, contents: nil) else { throw AgentError(String(localized: "コマンド出力を保存できません。"), kind: .outputUnavailable) }
        defer { try? FileManager.default.removeItem(at: output) }
        let handle = try FileHandle(forWritingTo: output)
        defer { try? handle.close() }
        process.standardOutput = handle
        process.standardError = handle
        let finished = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in finished.signal() }
        try process.run()
        if finished.wait(timeout: .now() + timeout) == .timedOut {
            kill(process.processIdentifier, SIGKILL)
            if finished.wait(timeout: .now() + 2) == .timedOut {
                throw AgentError(String(localized: "launchctl が時間切れになり、停止できませんでした。"), kind: .timeoutUnstoppable, uncertain: true)
            }
            throw AgentError(String(localized: "launchctl の実行が時間切れになりました。"), kind: .timeout, uncertain: true)
        }
        let data = try Data(contentsOf: output)
        return (process.terminationStatus, String(decoding: data, as: UTF8.self))
    }

    private func remove(_ label: String) throws {
        let path = plist(label)
        if try launchctl(["print", "\(domain)/\(label)"]).0 == 0 {
            let result = try launchctl(["bootout", "\(domain)/\(label)"])
            guard result.0 == 0 else { throw AgentError(result.1) }
        }
        if FileManager.default.fileExists(atPath: path.path) {
            try FileManager.default.removeItem(at: path)
        }
    }

    /// reconcile の判定。テスト用の純粋関数。
    /// - `.none`: 何もしない（.app バンドルの外での起動。swift run など）
    /// - `.removeAll`: 同梱エンジンの LaunchAgent をすべて外す
    /// - `.run(screen:)`: 指定の形で常駐エンジンをインストールする
    enum AgentAction: Equatable {
        case none
        case removeAll
        case run(screen: Bool)
    }

    static func agentAction(enabled: Bool, bundledEngine: String?, selectedEngine: String,
                            hasConflict: Bool, screen: Bool, inAppBundle: Bool) -> AgentAction {
        // 開発起動（swift run など .app の外）では bundledEnginePath が nil になるが、
        // それを「無効化」と誤認して常駐エンジンを bootout してはいけない。
        guard inAppBundle else { return .none }
        let selected = (selectedEngine as NSString).expandingTildeInPath
        guard enabled, let bundledEngine, selected == bundledEngine, !hasConflict else {
            return .removeAll
        }
        return .run(screen: screen)
    }

    func reconcile(completion: (() -> Void)? = nil) {
        queue.async {
            self.reconcileOnQueue(completion: completion)
        }
    }

    /// Blocks until queued reconcile work is done, so quitting right after a toggle still applies it.
    func waitForPendingWork() {
        queue.sync {}
    }

    private func reconcileOnQueue(completion: (() -> Void)?) {
        // .app バンドルの外（swift run など開発起動）では LaunchAgent を一切調整しない。
        guard Bundle.main.bundleURL.pathExtension == "app" else {
            DispatchQueue.main.async { completion?() }
            return
        }
        let hasConflict = legacyLabels.contains { FileManager.default.fileExists(atPath: plist($0).path) }
        var message: String?
        defer {
            DispatchQueue.main.async {
                self.conflict = hasConflict
                self.error = message
                completion?()
            }
        }
        do {
            let defaults = UserDefaults.standard
            let enabled = defaults.object(forKey: Self.enabledKey) == nil || defaults.bool(forKey: Self.enabledKey)
            let screen = defaults.object(forKey: Self.screenKey) == nil || defaults.bool(forKey: Self.screenKey)
            let bundle = AppDefaults.bundledEnginePath
            let selected = defaults.string(forKey: AppDefaults.enginePathKey).flatMap { $0.isEmpty ? nil : $0 } ?? AppDefaults.enginePath
            switch Self.agentAction(enabled: enabled, bundledEngine: bundle, selectedEngine: selected,
                                    hasConflict: hasConflict, screen: screen, inAppBundle: true) {
            case .none:
                return
            case .removeAll:
                for label in labels { try remove(label) }
                return
            case .run:
                break
            }
            try install(screen: screen, bundle: bundle!)
        } catch {
            message = String(localized: "エンジンの常駐設定に失敗しました: \(error.localizedDescription)")
        }
    }
    /// Save both definitions and registrations before changing either one.
    func install(screen: Bool, bundle: String) throws {
        let label = screen ? labels[0] : labels[1]
        let snapshots = try labels.map { label -> (String, Data?, Bool) in
            let path = plist(label)
            let data = FileManager.default.fileExists(atPath: path.path) ? try Data(contentsOf: path) : nil
            let running = try launchctl(["print", "\(domain)/\(label)"]).0 == 0
            if running && data == nil {
                guard label == (screen ? labels[0] : labels[1]) else {
                    throw AgentError(String(localized: "以前の定義が見つからないため復旧できません: \(label)"), kind: .missingDefinition)
                }
                reportMissing(label)
            }
            return (label, data, running)
        }
        do {
            let other = screen ? labels[1] : labels[0]
            try remove(other)
            try FileManager.default.createDirectory(at: agentsDir, withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
            let args = screen ? [bundle, "run"] : [bundle, "--no-screen", "run"]
            let suffix = screen ? "app" : "app-headless"
            let content: [String: Any] = ["Label": label, "ProgramArguments": args, "RunAtLoad": true,
                "KeepAlive": true, "ThrottleInterval": 30,
                "StandardOutPath": logDir.appendingPathComponent("\(suffix).out.log").path,
                "StandardErrorPath": logDir.appendingPathComponent("\(suffix).err.log").path]
            let data = try PropertyListSerialization.data(fromPropertyList: content, format: .xml, options: 0)
            let path = plist(label)
            let existing = try? Data(contentsOf: path)
            let existingPlist = existing.flatMap { try? PropertyListSerialization.propertyList(from: $0, format: nil) as? NSDictionary }
            if existingPlist != (content as NSDictionary) {
                try remove(label)
                try writer(data, path)
            }
            if try launchctl(["print", "\(domain)/\(label)"]).0 != 0 {
                let result = try launchctl(["bootstrap", domain, path.path])
                guard result.0 == 0 else { throw AgentError(result.1) }
            }
        } catch {
            let original = error.localizedDescription
            if let failure = error as? AgentError, failure.uncertain {
                throw AgentError(String(localized: "\(original) コマンドが実行中の可能性があるため、復旧を見送りました。"), kind: .restorationSkipped)
            }
            do {
                // Never restore an old registration while a replacement may still run.
                for label in labels { try remove(label) }
                var missing: String?
                for (label, data, running) in snapshots {
                    if let data { try data.write(to: plist(label), options: .atomic) }
                    if running {
                        guard data != nil else { missing = label; continue }
                        let result = try launchctl(["bootstrap", domain, plist(label).path])
                        guard result.0 == 0 else { throw AgentError(result.1) }
                    }
                }
                if let missing {
                    throw AgentError(String(localized: "以前の定義が見つからないため復旧できません: \(missing)"), kind: .missingDefinition)
                }
            } catch {
                let detail = error.localizedDescription
                throw AgentError(String(localized: "\(original) 復旧にも失敗しました: \(detail)"), kind: .restorationFailed)
            }
            throw AgentError(original)
        }
    }

}

struct AgentError: LocalizedError {
    enum Kind { case commandFailed, outputUnavailable, timeout, timeoutUnstoppable, missingDefinition, restorationSkipped, restorationFailed }
    let message: String
    let kind: Kind
    let uncertain: Bool
    init(_ message: String, kind: Kind = .commandFailed, uncertain: Bool = false) {
        self.message = message; self.kind = kind; self.uncertain = uncertain
    }
    var errorDescription: String? { message }
}
