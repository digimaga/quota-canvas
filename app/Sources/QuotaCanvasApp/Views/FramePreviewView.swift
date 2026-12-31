import SwiftUI
import Combine
import AppKit

/// 「画面プレビュー」ウィンドウ: frame.png（1920x462）を幅に合わせて縮小表示し 10 秒ごとに再読込。
struct FramePreviewView: View {
    @ViewState private var external = false
    @AppStorage(AppEngineAgent.screenKey) private var screenEnabled = true
    @ViewState private var image: NSImage?
    @ViewState private var frameDate: Date?
    @ViewState private var missing = false
    @ViewState private var requests = ViewRequestTracker()

    private let timer = Timer.publish(every: 10, on: .main, in: .common).autoconnect()

    var body: some View {
        VStack(spacing: 6) {
            if screenEnabled || FileManager.default.fileExists(atPath: AppPaths.frameURL.path) {
                Picker("表示対象", selection: $external) {
                    Text("デスクトップ").tag(false)
                    Text("外部モニター (TURZX)").tag(true)
                }.pickerStyle(.segmented).frame(width: 300)
            }
            if let image {
                Image(nsImage: image)
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: .infinity)
                    .accessibilityLabel(external ? Text("外部モニターのフレーム") : Text("デスクトップのフレーム"))
                if let frameDate {
                    Text("最終描画: \(frameDate.formatted(date: .abbreviated, time: .shortened))")
                        .font(.caption).foregroundStyle(.secondary)
                }
            } else if missing {
                ContentUnavailableView("フレームがありません",
                                       systemImage: "display",
                                       description: Text("エンジンが 1 度も描画していないか、一時停止中です。"))
            } else {
                ProgressView("フレームを読み込み中…").frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            HStack {
                Spacer()
                Button {
                    load()
                } label: {
                    Label("再読み込み", systemImage: "arrow.clockwise")
                }
                .controlSize(.small)
            }
        }
        .padding(10)
        .navigationTitle("画面プレビュー")
        .task { load() }
        .onChange(of: external) { _, _ in image = nil; missing = false; load() }
        .onReceive(timer) { _ in load() }
        .onReceive(NotificationCenter.default.publisher(for: .engineArtifactsChanged)) { _ in
            load() // 設定保存 2 秒後などにすぐ追従させる
        }
    }

    /// Open once so replacement of the path cannot mix two different files.
    static func readFrame(_ url: URL, afterOpen: (() -> Void)? = nil) throws -> (Data, Date) {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        afterOpen?()
        var info = stat()
        guard fstat(handle.fileDescriptor, &info) == 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
        let data = try handle.readToEnd() ?? Data()
        let date = Date(timeIntervalSince1970: Double(info.st_mtimespec.tv_sec)
                        + Double(info.st_mtimespec.tv_nsec) / 1_000_000_000)
        return (data, date)
    }

    private func load() {
        let primaryURL = external ? AppPaths.frameURL : AppPaths.frameURL.deletingLastPathComponent().appendingPathComponent("desktop.png")
        let fallbackURL = external ? nil : AppPaths.frameURL
        let request = requests.begin()
        DispatchQueue.global(qos: .utility).async {
            let result = (try? Self.readFrame(primaryURL)) ?? fallbackURL.flatMap { try? Self.readFrame($0) }
            let loaded = result.flatMap { NSImage(data: $0.0) }
            DispatchQueue.main.async {
                guard requests.finish(request) else { return }
                guard let loaded, let result else {
                    if image == nil { missing = true }
                    return
                }
                image = loaded
                frameDate = result.1
                missing = false
            }
        }
    }
}

/// Tracks both the newest request and every request still in flight.
struct ViewRequestTracker {
    private var generation = 0
    private var active: Set<Int> = []
    var isLoading: Bool { !active.isEmpty }
    mutating func begin() -> Int {
        generation += 1
        active.insert(generation)
        return generation
    }
    mutating func finish(_ request: Int) -> Bool {
        guard active.remove(request) != nil else { return false }
        return request == generation
    }
}
