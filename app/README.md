# QuotaCanvas.app（メニューバー常駐アプリ）

quota-canvas エンジン（Python CLI / LaunchAgent）のフロントエンド。SwiftUI + SwiftPM、
配布ビルドには Command Line Tools が必要。アプリは AI サービスや USB 画面と直接通信しない。
やり取りは `docs/app-contract.md` の CLI（`detect --json` / `config --json` /
`config --set-json` / `set-key`）と `~/Library/Application Support/quota-canvas/` の
`status.json`・`frame.png` の 2 ファイルのみ。

## DMG からインストール

Apple Silicon、macOS 14 以上で [Releases](https://github.com/digimaga/quota-canvas/releases) の DMG を開き、QuotaCanvas.app を Applications にドラッグする。Homebrew と Python は不要。ad-hoc 署名のため初回は右クリックして「開く」、または「システム設定 > プライバシーとセキュリティ」から許可する。

設定の「表示」で同梱エンジンの常駐と TURZX 画面の使用を切り替える。リポジトリ版 LaunchAgent がある場合、同梱版は自動起動しない。

アンインストールは、設定で「エンジンを常駐させる」をオフにしてからアプリを削除する。オフにせず削除した場合は `~/Library/LaunchAgents/com.digimaga.quota-canvas.app*.plist` の各ラベルを `launchctl bootout` で停止してから plist を削除する。

## ビルド

```sh
cd app && ./scripts/build.sh && ./scripts/make-dmg.sh  # → build/QuotaCanvas-<version>.dmg
# ./scripts/build.sh --no-engine  # エンジン無しの開発用ビルド
```

Swift 6.2+ / swift-tools-version 6.0 / macOS 14 以上 / `swiftLanguageModes: [.v5]`。
SwiftPM で実行ファイルをビルドし、リソースと Info.plist を .app にまとめて ad-hoc 署名する。

## 機能

- メニューバー（MenuBarExtra .window）: gauge 系 SF シンボル + 最も悪いカード状態の色の点
  （over/exhausted=赤, tight/on_track=紫, spare/fresh=緑, unknown=灰。
  status.json が 5 分以上古いときは停止を表す灰色）。ポップオーバーには
  「今使う先」の推奨（`recommendation.text`、F1）、各カードの残り %（gauge=used なら使用量 %）・
  状態ラベル（`fresh` =「リセット直後」も緑系、F5）・リセットまで・advice・
  前回の期間の結果（`previous_used` →「前回 36% 余り」/「前回 64% 使用」、F3）・
  取得失敗中の理由（`stale_error` →「取得失敗中（最後の値）: …」、F7）、
  リセット権（`reset_credits`: 残り回数と最短の期限。24 時間未満は赤・2 日未満は黄）、
  更新時刻、errors。`status.json` は 10 秒ごとに再読込し、5 分以上古いと
  「エンジンが動いていません」を表示。一時停止/再開（`display.paused` を
  `config --set-json` で切替）、画面プレビュー、設定、終了。
  Codex のカードか残高があるときは「Codex の上限到達後もクレジットを使う（有料）」
  トグルも出す（`routing.use_credits` の "codex" を出し入れ。設定の振り分けタブと同じ設定）。
- 通知（F4）は、枠の超過・枯渇、リセット、利用ペースの加速、24 時間以内に
  失効するリセット権、設定済み認証情報の認証切れ、リセット前の余りを知らせる。
  自動更新中の失敗は 15 分続くと再ログイン通知の対象になる。余り通知は
  窓の長さが 1 日以上でリセットまで 24 時間以内、予測残量が既定で 20% 以上の
  場合に、同じリセットにつき 1 回出る。追加 API キーアカウントは通知対象外。
  アプリは初回読み込みをカード遷移の基準にし、リセット権・認証切れ・余りはその時点から判定する。
  OS が受理した通知キーを UserDefaults に保存する。通知がオフ、配信機能が利用不可、
  または権限がない場合は、通知キーだけを記録する。
  判定は共通 Python エンジンの `notifications-plan`（前回 status・今回 status・
  通知済みキーから通知リストを返す）。判定に失敗した状態は順序を保って保持し、次の
  通常読込で再試行する。判定の復旧と通知投稿の失敗は別に表示する。設定「表示」タブの「通知を出す」でオフにできる
  （UserDefaults、既定オン）。種別ごとの有効・無効と余り通知の閾値は
  エンジン設定の `[notifications]` で指定する。
  status.json の定期読み込みはアプリ起動時に始めるので、メニューを閉じている間も
  通知とメニューバーの点の変化が動く。
  ポップオーバーはエンジン停止（5 分以上更新なし）のときも直前のカードとリセット権を
  残して表示し、警告を上に出す。
  新フィールド（`recommendation` / `reset_credits` / `previous_used` / `stale_error` /
  `exhausts_at` / `burst_exhausts_at` / status `fresh`）はすべて Optional で受け、
  型が違ったり無かったりしても status 全体のデコードは壊れない（エンジンがまだ書いていない場合も表示は従来どおり）。
- 設定（タブ 4 枚）:
  - サービス: `detect --json` の一覧。有効トグル（最大 5 サービス）、検出状態、プラン、
    窓チェックボックス（全チェック = `[]` として保存）、`needs_key` サービスの
    SecureField + 保存/削除（`set-key`、キーは stdin 経由で引数に載せない）。
    Muse だけは API キー欄の代わりに「muse.ai にログイン」ボタンが出る。アプリ内の
    WebKit ウィンドウ（専用の永続 `WKWebsiteDataStore`、Safari とは共有しない）で
    ログインして「完了」を押すと、MuseUsagePoller が起動時・完了後・5 分ごとに
    同じ WebKit セッションで Server Action を呼び、応答を `muse-ingest` に渡す
    （「削除」でログインと `muse-usage.json` を消す）。「再検出」ボタン。
  - 表示: ゲージ方式（remaining/used）、明るさ 0-100、夜間減光（開始/終了/明るさ）、
    通知を出す（F4）、エンジンのパス（UserDefaults、既定
    同梱エンジン、無ければ `~/dev/quota-canvas/.venv/bin/quota-canvas`）、ログイン時に起動（SMAppService.mainApp）。
  - 振り分け: AI ワーカー振り分け判定（config.toml の `[routing]`、既定オフ）。
    「AI ワーカーの振り分け判定を使う」トグル（`routing.enabled`）、
    「止める下限（残り %）」Stepper（`routing.floor_percent` 0-50）と
    「古いとみなす（分）」Stepper（`routing.stale_minutes` 5-120）、
    「Codex の上限到達後もクレジットを使う（有料）」トグル（`routing.use_credits` に `"codex"`）。
    「現在の判定」は status.json の `routing.workers` の一覧（判定ラベルは色付き:
    stop=赤 / reserve=黄 / go=紫 / boost=緑 / unknown=灰、残り %、理由の短い文）。
    表示中は 60 秒ごとに読み直し、判定時刻が 5 分より古いか不明なら警告する。
    この 5 分はエンジン停止の判定（status.json の 5 分）と同じ固定値で、判定の材料が
    古いとみなす `routing.stale_minutes` とは別のもの（設定を変えても連動しない）。
    行ごとの Picker で「標準」「使い切り」「監視のみ」を選ぶ。`routing mode --json`
    の一覧を真実値とし、変更後は `refresh` と 2 秒後の再読込で判定を更新する。
    使い切りの既定期限は次の 23:59。監視のみは取得を続け、振り分けでは stop にする。
    判定オフまたは判定なしでも全ワーカーのモード一覧と Picker を表示し、
    使い切り・監視のみには「解除」も表示する。
    「ワーカーの設定」は `routing.workers` のエディタ。追加ボタンで行を作り、名前は
    `^[A-Za-z0-9._-]{1,40}$` をアプリ側でも検証する。窓 id はカンマ区切り・末尾 `*`
    で前方一致し、上下ボタンで並べ替える。1 文字ごとの自動保存はせず「保存」ボタン
    （空行・不正な名前・重複・窓なしのときは無効と理由表示）と「元に戻す」。
    行を消すのはゴミ箱と「既定に戻す（サービスごと）」（確認ダイアログ付きで
    workers を空にする）だけ。保存は 1 本に直列化し、そのたびに `config --json`
    を取り直して変更した項目だけを反映して送る（他のタブの保存を壊さない）。
    JSON のオブジェクトはキー順を保てないため、 workers は
    `[{"name", "windows"}]` の配列で送り、読み込み時は `worker_order` の順。
    「Claude Code / Codex への組み込み」はプラグインのインストールコマンドの
    コピーボタン（設定ファイルは書き換えない旨の注記つき）。
  - 設定変更は `config --json` の現在値に反映して全体を `config --set-json` で保存。
    エラー JSON はアラート表示。
- 画面プレビュー: `frame.png` を幅に合わせて縮小表示、10 秒ごとに再読込。

## 構成

- `Models.swift` — Codable モデル（status.json / detect）+ 共有ヘルパ
- `ConfigDocument.swift` — 設定 JSON の編集用ラッパ
- `EngineClient.swift` — Process で CLI を呼ぶ（stdout を JSON、キーは stdin）
- `StatusStore.swift` — status.json の 10 秒ポーリング + ログイン時起動（SMAppService）
- `NotificationPlanner.swift` — Python の通知候補をローカライズされた表示文に変換
- `NotificationCoordinator.swift` — 通知の投稿（UNUserNotificationCenter）+ 通知済みキーの保存（UserDefaults）
- `Views/` — MenuPopoverView / SettingsView（表示タブ）/ ServiceSettingsView（サービスタブ）/ RoutingSettingsView（振り分けタブ）/ FramePreviewView
