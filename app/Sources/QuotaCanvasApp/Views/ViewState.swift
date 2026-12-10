import SwiftUI

/// SwiftUI の `State` を property wrapper として使うための別名。
///
/// macOS 27 SDK（Swift 6.4）では `@State` と書くと SwiftUI のマクロ
/// （SwiftUIMacros.StateMacro）として解決される。マクロの実装は Xcode の中にしか無く、
/// Command Line Tools だけの Mac ではビルドに失敗する。`State` 構造体はこれまでどおり
/// property wrapper なので、別名を通して書けばマクロを経由せず、Xcode でも
/// Command Line Tools でも同じように動く。ビューの状態は `@State` ではなく `@ViewState` で書く。
typealias ViewState = SwiftUI.State
