# 取得、保存、判定、表示の境界を整える計画

[総覧](README.md) ｜ [設計上の指摘](architecture.md) ｜ [作業順と完了条件](roadmap.md) ｜ [依存の計測](raw/structure.md)

**最初に利用の可否を決める規則と、同じ保存先に書く処理を揃える。** 残量は同じでも起動と送信で結果が分かれ、書き手が別々に成功しても保存内容が欠ける。この2点は、ファイルの配置を変えるだけでは直らない。以下は基準版に対する提案で、移動・形式変更はまだ行っていない。

## 現在の配置と実行経路

主要ファイルを抜粋した。全パスは [調査範囲](coverage.md) を参照。

```text
src/
  quotacanvas/
    cli.py   config.py   accounts.py   detect_cache.py
    providers/   platform_support/   locales/
    history.py   periods.py   lastgood.py   history_export.py   filecache.py   atomic.py
    pacing.py   gate.py   recommend.py   refresh.py   status.py   doctor.py
    render.py   desktop_frame.py   service_status.py   hooks.py   notifications.py
    app_watchdog.py   macpower.py
  turzx/                         USB機器、回転、送画
app/
  Sources/QuotaCanvasApp/        設定、子プロセス、状態購読、通知、起動管理
    Views/                       配置、サービス、利用設定、プレビューなど
  scripts/                       配布、翻訳・画面接続・回帰の検査
integrations/{orca,opencode,pi,t3}/
plugins/quota-canvas-routing/    セッション開始時の情報提供
scripts/                         設置、定期更新、プレビュー
tests/                           Pythonの単体・結合検査、基準画像
docs/                            アプリ契約、移植計画、掲載画像
```

| 入口 | 入力から利用先まで | 失敗時に見る境界 |
|---|---|---|
| [常駐 run と単発 once](../../src/quotacanvas/cli.py#L2209) | 設定 → 有効な取得先 → `Poller.fetch` → 成功値・待機期限・履歴 → 利用枠、推薦、表示。常駐側は更新要求、電源状態、描画期限も監視 | 複数の起動元が同じ保存先に書ける。表示のための推定時刻と次の実測予定を混ぜない。[取得](raw/verify-poll.md)・[保存](raw/verify-storage.md) |
| [取得先の登録](../../src/quotacanvas/providers/__init__.py#L49) | 標準13サービス、設定名ごとのローカル取得、対応する追加アカウント。通信・CLI・端末の各応答を取得先ごとに解釈 | 0、空、無制限、応答欠損、補助情報のみは別の状態。429の待機中は前回成功時刻を更新しない。[各取得先](raw/providers.md) |
| [表示と出力](../../src/quotacanvas/cli.py#L2479) | カード → 手動または自動の配置 → 画像、デスクトップ、USB。状態にも配置を出す。通常描画と表示停止中で経路が異なる | [自動配置](../../src/quotacanvas/render.py#L1109) は表示と状態で共有済み。手動側の副枠選択だけが別。補助画像の失敗やUSB再送失敗の波及を調べる |
| [利用可否と推薦](../../src/quotacanvas/cli.py#L1243) | `check/line` は保存状態・期限・モードから再判定。`pick` は保存された推薦を再利用でき、再取得時は `record=False`。開始フックは既存情報を文面にする | 鮮度判定の時刻、モードを変えた直後、予備の状態が必要な場合を区別する。`pick` の再取得を履歴の書き手に数えない |
| [外部の送信判定](../../integrations/orca/orca-agent-gate#L365) | Orca の起動側は CLI、照会・送信側は保存済みの判定を参照。Pi と OpenCode はその結果を参照。Pi の予約、T3 のモデル選択も各ホストで行う | 再判定する瞬間にリセットを越える場合、明示的な許可・予約数・不明時の挙動を別々に検査。[独立検証](raw/verify-routing.md) |
| [設定画面](../../app/Sources/QuotaCanvasApp/EngineClient.swift#L512) | Swift の読込結果と編集値 → CLI への変更要求 → [最新設定との合成](../../src/quotacanvas/config.py#L1701) → TOML → 更新要求 → エンジンの再読込 → 状態購読 | 読込中の操作、保存と再照会の二重失敗、実行先切替。更新要求の受付、取得完了、画面更新は異なる時点。[アプリ照合](raw/verify-app.md) |
| [通知・処理フック](../../src/quotacanvas/notifications.py#L273) | 新旧の観測から候補を作成し、アプリはOSへの配達を管理。外部フックは実行前の記録で重複実行を防ぐ | OS配達の失敗再試行と、再送しない外部処理を区別する。失敗の保持と通知無効化を一緒に検査する |
| [設置と更新](../../scripts/install-agent.sh#L65) | 端末での登録・解除、定期更新、同梱アプリの常駐モード変更は別の入口 | 定義の存在、登録状態、プロセスの起動、次の状態更新を別々に確認する。定期更新の再起動再試行は維持。[代役試験](raw/verify-delivery.md) |

## どの情報を基準にするか

| 情報 | 基準とする値 | 派生値や古い値を使うときの条件 |
|---|---|---|
| 利用量 | 取得先・アカウント・枠・観測時刻が一致する実測 | 直前成功は失敗理由と経過時間を伴って表示。推定した次回リセットで観測時刻や未完の再取得予定を変更しない |
| 利用可否 | `gate.evaluate` に同じ時刻、状態、設定、モードを与えた結果 | 古いコピーだけで許可を更新しない。不明時の続行、許可の適用先、期限切れは利用元ごとに現行仕様を明記して互換を試す |
| ユーザー設定 | エンジンが検証し保存した設定。変更要求には読込元を対応づける | Swiftの編集中・保存中・確認済み・確認不能を分ける。空の編集列を永続化形式と同一視しない |
| 履歴 | 保存できたサンプル、終了期間とその未反映分 | 表示状態、集計、キャッシュは再作成できるようにする。欠損、未作成、読取不能を区別する |
| 実行状態 | 登録先の照会、手動終了意思、最後に観測した更新 | 起動コマンドの終了値と実際の更新を区別する。データに時刻がなければ完了を推定しない |

## 推奨する配置

変更候補だけを示す。`+` は新設案。既存の公開コマンド、パッケージ名、配置先、設定形式、USBドライバー、各ホストの入口は維持する。1つの判断に関係する2つの呼出元が既にある箇所から進める。

```text
src/quotacanvas/
  cli.py                         コマンド選択、取得・保存・出力・終了の順序
  + poll_schedule.py             待機期限の計算
  + layout_selection.py          副枠の選択
  gate.py   recommend.py         利用可否・推薦の異なる判断
  config.py                      読込、検証、保存の入口
  history.py   periods.py        履歴と期間を更新する入口
  lastgood.py   detect_cache.py  個別取得先の保存と統合
  refresh.py   status.py         反映要求と表示状態
  platform_support/paths.py      データの基準ディレクトリ
  providers/_base.py             制限つき本文受信、各取得先での解釈
app/Sources/QuotaCanvasApp/
  EngineClient.swift             変更開始時の実行先と子の終了結果
  ConfigDocument.swift           読込元、確認済み値、送る差分
  Views/                         操作意図と未確定表示
scripts/
  + agent-registration.sh        既存登録を確認して切り替える共通手順
```

### 移動元、移動先、移行の判定

1. [RF02](refactoring.md#rf02) と [B07](bugs.md#b07) を1人が扱う。`cli.py:860` と `render.py:1109` の候補の優先と件数制限だけを `layout_selection.py` の `select_subwindows(candidates, limit)` に移す案。手動で予約した窓、主枠の決定、幅、明示指定は各呼出元に残す。抽出前後で同じ順序を確認してから、3件に絞る前に優先枠を選択する。手動、自動、画像、状態の4経路で確認する。
2. [RF01](refactoring.md#rf01) は [B05](bugs.md#b05)・[B06](bugs.md#b06) の修正と分ける。`cli.main` の待機候補だけを `poll_schedule.py` の `next_delay` に渡す。現在時刻と各期限を同じ時計に換算し、実測境界、30秒の最短間隔、停止・復帰、手動要求を例に固定する。戻り値は待機秒数と起床理由。実際の待機、プロセス終了、電源の監視は呼出元に残す。
3. [AR02](architecture.md#ar02) の依存を小さくする。`providers.claude → refresh → status → providers` のうち、`refresh.py:18` の `DATA_DIR` 参照を既存の [data_dir()](../../src/quotacanvas/platform_support/paths.py#L10) へ向ける。`status` 側の公開定数とテストの差替点は利用元の移行まで維持する。9モジュールの相互参照には型検査用と遅延読込も含まれ、起動不能を示す数値ではない。
4. [RF04](refactoring.md#rf04) は `providers/muse.py:194`、`providers/local.py:167`、`service_status.py:147` が必要とする本文の上限と期限だけを `providers/_base.py` の既存処理へ寄せる。接続、ヘッダー、再試行、転送、認証、空の応答の扱いを一括変更しない。送信頻度や有料通信の抑制を確認したうえで、1入口ずつ差し替える。
5. [AR01](architecture.md#ar01) は `gate.py` を評価元として、現行CLIの出力を固定時刻で保存し、`integrations/orca/orca-agent-gate` の `read_verdict` と突合する。利用可能なときは既存の評価入口を呼ぶ案を先に試す。CLIのない端末では評価時刻と有効期限を明記できる範囲だけ保存結果を採用する案を比較する。保存形式を増やす判断はこの比較後とする。送信のたびに外部の利用量を取得しない。Pi・OpenCodeの中断方法、Orcaの台数制限、一時許可、T3のモデル条件は各連携に残す。
6. [AR03](architecture.md#ar03) は `config._build` と `format_toml` の配置・サービス・振り分けを項目群ごとの関数へ順に切り出す。まず同じファイル内で1群ずつ実施し、公開の検証・保存入口を変えない。Swiftは `EngineClient` で読込元を固定し、`ConfigDocument` が保持する確定値から差分を作る。欠落・空・未知設定・配列競合を含む往復例を同じ内容で日英の手順と両言語の試験に使う。自動生成や新規ライブラリの導入は前提にしない。
7. [RF03](refactoring.md#rf03) は [O01](operations.md#o01) の障害例が通ってから、2つの設置スクリプトの登録照会・退避・復旧を `scripts/agent-registration.sh` へ集める案。単体コピーで補助ファイルが欠ける場合に既存定義へ触れず終了できることが条件。条件を満たせなければ、共通の障害試験だけを先に保つ。

8. [RF05](refactoring.md#rf05) は [D08](database.md#d08) の確認後に、履歴、期間、直前成功値で一致する3関数だけを新設候補の `src/quotacanvas/storage_time.py` に移す。データ形式に依存する必須項目の判断と利用者が指定する現地時刻の解釈は既存の入口に残す。

### 保存と復旧を先に安定させる

- [履歴](../../src/quotacanvas/history.py#L181) の保持は既定35日、[完了期間](../../src/quotacanvas/periods.py#L31) は枠ごとに20件、期間を保存できなかったときの保留は32件が上限。履歴全体を繰り返し読むコストは [合成5万行の検証](raw/verify-storage.md) を基準にする。上限を減らすだけでは同時更新の欠損を解消できない。
- 現行の `atomic_write` はファイル単体の置換途中を守る。読み直して変更する範囲は [検出キャッシュ](../../src/quotacanvas/detect_cache.py#L211) と同様、置換されない別名のロックで囲む。履歴と期間の両方が必要なら順番を履歴・保留 → 完了期間に固定し、期間単独の入口が逆に履歴を待たないようにする。外部取得、子プロセス待機、画像生成はロックの外に置く。
- 同じ窓・同じリセット時刻の履歴から期間を二重に作らない。保留の再読込、保存成功後の消込み、末尾の不完全な行、整理失敗時の再開を独立に試す。期間と保留が両方失敗したときに新しい観測を進めるかは [D04](database.md#d04) の仕様確認を先に行う。前回成功値と429待機は取得元ごとに新旧を比較する。設定からの恒久削除と一時的な未取得も区別する。
- 自前のリレーショナルDBはない。[Devin の SQLite 参照](../../src/quotacanvas/providers/devin.py#L118) は外部所有で、読取専用・待ち0.2秒・キーを引数にした1問合せ・1行取得・終了時に接続を閉じる。対象の経路に行ごとの追加照会やページ分割の必要性は見つからなかった。外部DBの索引、制約の変更、移行やバックアップは担当範囲外。実DBの実行計画は未確認。
- まず従来形式で競合と復旧を解決し、[P01](performance.md#p01) の読み直し回数、時間、最大メモリを同一入力で比較する。SQLiteへの一括移行や全件キャッシュの常駐は、この計測だけでは正当化できない。

## 移行と差し戻し

[ロードマップ](roadmap.md) の順で、各変更を「現状の反例を固定」「判断を修正」「同じ判断の置き場所を整理」に分ける。ファイルの移動だけなら前後で公開コマンドの出力、状態の項目、試験の結果が等しいことを求める。異なる場合は旧呼出先に戻し、意図的な挙動変更は独立して扱う。

設定・保存形式を将来変える場合は、旧データのコピーを一時領域で読めること、新旧混在時に未知項目を失わないこと、旧版へ戻しても新規の観測を失わないことを先に示す。復旧時に元ファイルを一括で戻すと、それ以降の正しい書込みまで失い得る。形式が同じ段階では処理だけを戻し、書込み済みデータを保全して件数と最終時刻を再確認する。

