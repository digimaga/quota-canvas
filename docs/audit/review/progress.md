# 独立レビューと修復の進捗（再開用）

基準コミット `5b611ee`（先行レビューと同じ。台帳作成後のコード変更なし）。先行台帳は `docs/audit/*.md`、本レビューの成果は `docs/audit/review/` に置く。

## 現在の工程

第五工程（台帳の最終更新と完了報告）。第一〜第四工程は完了。全 WU とその追補を main に取り込み、統合後の独立レビュー（Python 側・アプリ側）の指摘のうち実害のあるものを修正済み。

### 第1波（各ワーカーが T3 の別 worktree・別ブランチで実装し commit。push しない）

| WU | 対象ID | モデル | 状態 |
|---|---|---|---|
| A gate-core | B01 B18 B19 B27 T03 | GPT-6.1 Terra high | 取込済み（b1d7f3e、関連579件成功） |
| B gate-modes | B17 B20 D07 | GPT-6.1 Terra high | 取込済み（8dfd883、test_gate.py 末尾追記の競合を両側保持で解消）。off 遷移失敗時に off を巻き戻す誤りを追加修正 ae3bded で是正し取込済み |
| C orca | AR01 B26 M03 | GPT-6.1 Terra high | 取込済み（7868513） |
| D poll | T02 B05 B06 RF01 B21 B22 AR02 | GPT-6.1 Terra high | 取込済み（236e9ee）。既存 test_run_loop_shares_one_burn_snapshot の失敗を追加修正 671759a（Poller 生成時に初期化）で解消し取込済み |
| E storage-lock | D01 D02 D03 D04 D06 P01 | GPT-6.2 Sol high | 取込済み（競合なし、保存関連 215 件成功） |
| G providers | O03 O11 | GPT-6.1 Terra high | 取込済み（6d3cfa9）。既存テストが O11 の仕様変更と矛盾して失敗 → 追加修正 ce7b6d0 を 62cecd0 で取込済み |
| H http | O04 RF04 B23 S01(部分) | GPT-6.1 Terra high | 取込済み（f7f8f1c）。全体試験で既存7件失敗 → 追加修正 5a1285d（既存動作を保つ）を 9f7ed4a で取込済み |
| J render | B07 RF02 B08 T01 L02 | GPT-6.1 Terra high | 取込済み（0955e8a） |
| K1 app-settings | B02 B03 B09 B10 T04 | GPT-6.1 Terra high | B02・B10 分を 14aa0c9、B03・B09 の追加実装 86d027f を f9a1b72 で取込済み（翻訳ファイルと回帰試験の追記競合を両側保持で解消） |
| K2 app-engine | B04 O09 RF06 T04 | GPT-6.1 Terra high | 取込済み（313b2d9、統合後レビューの追補 2c086b3・9f51613 を 431342d で取込。ワーカーが main 018cdda を取り込み K1 と両立させた ae25434）。旧: e278626・e83f6e4（B04 後半を含む）完了。K1 追加分と updateConfig・RoutingSettingsView が実装上で競合したため、K2 ワーカーに main（018cdda）の取り込みと両立を依頼中、未取込 |
| L1 app-notify | B13 B14 B15 O06 | GPT-6.1 Terra high | 取込済み（Swift 試験は全アプリ WU 取込後に一括実行） |
| L2 app-views | B11 B12 S06 | GPT-6.1 Terra high | 取込済み（ad61e3b、回帰試験ファイルの末尾追記競合を両側保持で解消） |
| M app-agent | O02 O05 | GPT-6.1 Terra high | 取込済み（d80eb4f、監視試験14件成功。追加修正 9117a62 で起動待ちをロック外・30秒に戻し、試験を spawn 化して取込済み） |
| N install | O01 RF03 O08(部分) | GPT-6.1 Terra high | 取込済み（92e2ebe、scripts/tests 19件成功） |
| O integrations | B24 B25 T05 | GPT-6.1 Terra high | 取込済み（aa9abb6）。Node 62/62 成功 |
| baseline | 修正前の全検査 → baseline.md | GPT-6 Luna medium | 完了（baseline.md） |

### 第2波（Python 側の第1波取込後に起動。各ワーカーは最初に `git merge --ff-only main` で統合結果に合わせる）

| WU | 対象ID | モデル | 状態 |
|---|---|---|---|
| F storage-small | D05 D08 RF05 S02 | GPT-6.1 Terra high | 取込済み（7ee3008） |
| I sanitize | S03 M06 | GPT-6.1 Terra high | 取込済み（5e6334b） |
| P test-isolation | T06 | GPT-6.1 Terra high | 取込済み（911992d） |
| Q docs | V01 V02 V03 M01 M02 M04 | GPT-6.1 Terra high | 取込済み（018cdda） |

## 統合後の全体試験

- 2026-12-12 12:15 頃（WU-A,B,C,D,G,H,J,N,O 取込後）: Python 3380 成功・11 失敗（WU-B 3件は ae3bded で解消、WU-D 1件・WU-H 7件は追加修正待ち）。Node 62/62 成功。
- 2026-12-12 12:28 頃（9f7ed4a）: Python 3417 成功・1 失敗・2 スキップ。失敗は tests/test_claude_status_touch.py::test_partial_control_or_utf8_at_quiet_holds_enter[\x1b[]。同ファイル単独5回はすべて 58 件成功のため、高負荷時だけ出る時間依存の不安定さとして引き継ぐ。
- 2026-12-12 12:45 頃（018cdda、K2 以外の全 WU 取込後）: Python 3437 成功・0 失敗・2 スキップ・subtests 257 成功（基準 3300 成功・1 失敗）。Node 62/62 成功。

- 2026-12-12 13:00 頃（313b2d9、全 WU 取込後）: Python 3449 成功・0 失敗・2 スキップ・subtests 257 成功。Swift（app/scripts/test.sh）画面配線 10・回帰 456 成功（基準 回帰 391）。
- 2026-12-12 13:45 頃（bf81689、WU-M 24bb2e3・K1 6dc7b79・L1 153a1ca の追加修正を取込後）: Swift 画面配線 10・回帰 487 成功。途中 13:31 頃に Mac が再起動し、ワーカー側のアプリ試験が中断されたため統括者が実行した。
- 2026-12-12 14:15 頃（431342d、全 WU と全追補の取込後・最終）: Python 3449 成功・0 失敗・2 スキップ・subtests 257 成功（基準 3300 成功・1 失敗）。Node 62/62 成功（並列・`--test-concurrency=1` とも、基準 60）。Swift 翻訳キー 314 件/言語一致（基準 292）・画面配線 10・回帰 493 成功（基準 391）。コンパイラ警告は基準からある5種（Combine 未 import 4・srFailedStash 1）で新規なし。

## 統合差分の独立レビュー

- Python・スクリプト・連携（5b611ee..018cdda、Claude Sonnet、読み取り専用）: 必須修正なし。推奨3・軽微4。
  - B17 の status.json 側未対応、`--until HH:MM` の時刻帯取得失敗で例外、burn・off 状態の権限、壊れた状態ファイル時の案内 → WU-B の追補 be5a271・f49e080（状態ファイルの案内を日英翻訳化）で修正し取込済み。
  - 設定エラーの行番号と場所が伏せられる → WU-I の追補 9d61e0f で修正し取込済み。
  - status.json の不正な窓要素1つで全ワーカーが unknown（fail-open）になる点、手動取得成功で待機が解除されない可能性（推測）→ 引き継ぎ事項。
  - 上記 WU-I の追加修正 9d61e0f、WU-B の追加修正 be5a271・f49e080 を取込済み。
- アプリ（5b611ee..313b2d9 の app/、Claude Opus、読み取り専用）: 必須修正なし。推奨6・軽微8。マージの継ぎ目（updateConfig、RoutingSyncTracker、停止切替）は正常と確認。
  - K2（2c086b3・9f51613 → 431342d で取込済み。照合基準を表示値にすると自動再読込で切替先に置き換わる穴を統括者が見つけ、下書き専用の取得元に改めさせた）: 入力送信失敗がエンジン自身のエラーや期限切れを隠す（O09）、ワーカー下書き保存の実行先照合漏れ（B04 の残り）、エラー文の直書き、試験の readTimeout の戻し忘れと開始フックの場所 → 追加修正を依頼中。
  - K1（6dc7b79 → 06791ec で取込済み）: 確定済みの停止状態が古い表示を固定する（B09）、「設定を再確認」の失敗が無表示、B02 の読込順序の試験（T04）→ 依頼中。
  - L1（153a1ca → bf81689 で取込済み）: 通知の整形エラー警告が消えない・英語直書き（O06）→ 依頼中。
  - M（24bb2e3 で取込済み）: plist 欠損かつ登録済みの状態から自己修復できない退行（O02）、AgentError の英語直書き → 依頼中。
  - 引き継ぎ: 起動・終了時の flock に期限がない、Process の pid 再利用の短い競合、requiresExplicitReload が残り得る点。

## 反映（2026-12-12 14:16）

- main を origin/main へ通常 push（5b611ee..982f15b）し、`git ls-remote` でリモートとローカルの SHA の一致を確認した。
- 常駐エンジン（LaunchAgent com.digimaga.quota-canvas-headless）を `launchctl kickstart -k` で再起動し、プロセスが入れ替わったこと（14:16:00 起動）、status.json が新しいプロセスで書き直されたこと（権限 0600）、`quota-canvas routing line` が応答することを確認した。取得エラー4件は API キー未設定3件と muse.ai 未ログイン1件で、設定に起因する。

## 利用者の方針決定後の追加作業（2026-12-12 15:00〜16:00）

利用者が仕様確認待ち・要検証の15件の方針を決めた後、実装する11件を Codex 系 GPT-6.1 Terra のワーカーが別 worktree で実装し、統括者が main へ `--no-ff` で取り込んだ。

| WU | ID | 取り込み |
|---|---|---|
| R1 | X05・O10 | c727dcd、追補 d63d94a |
| R2 | S04 | 07c2865、追補 1e3b0e2・71d410d |
| R3 | B16 | 2e0753e |
| R4 | O07（部分対応） | d2a4d2f |
| R5 | L01 | 3c4f8ad、追補 b026726 |
| R6 | X03・P03 | 16e9c41、追補 ac4e415（X03） |
| D09 | D09・X01 | 799a5cb、追補 71d410d |
| R7・R8 | P02（測定と実装） | 0274127 |

- 統括者の差し戻し: D09 の最初の実装は、任意の値を消したときの自動の説明コメントを利用者のコメントの消失と数え、試験の側でその誤りを隠していた。再現して差し戻し、394ad7a で直した。
- 独立レビュー（Claude Opus、読み取り専用）2回: 1回目（a360152..3c4f8ad）は必須1件（S04 で once や --config の実行でも本物の控えが消える）と推奨・軽微を追補で直した。2回目（3c4f8ad..0274127）は必須なし。推奨5件と軽微2件を ac4e415・71d410d で直した。
- 全体試験（71d410d、最終）: Python 3504 成功・0 失敗・2 スキップ・subtests 257 成功（方針決定前 3449）。Node 63/63 成功（同 62）。Swift 画面配線 10・回帰 511 成功（同 493）、翻訳キー 323 件/言語一致（同 314）、コンパイルの最大メモリー 40GB。コンパイラ警告は以前からある3種（Combine 未 import 4・srFailedStash 1）だけ。

## 引き継ぎ事項

- 方針決定後の追加作業で残した点:
  - アプリ試験のコンパイル（swiftc に全ソースと RegressionTests.swift を一度に渡す）が1回で約40GBのメモリーを使う（作業前の f3e13a4 でも同じ）。並行して2本動かすと64GBの Mac が再起動した。RegressionTests の分割などを検討する。
  - B16: Gemini のプラン名の判定で、キーチェーンの読み取りが取得のたびに起きる（以前は6時間に1回）。プラン名の再取得もおよそ1時間ごとになる。実機での負荷の確認が必要。
  - S04: detect-cache.json の削除は、現在のキャッシュの形では実際には何も消さない（害はない）。`--config` か `--history` を付けた起動では、メモリー上の控えからも外したアカウントを取り除かない（表示は設定したサービス名で引くので実害は小さい）。
  - O07: Pi 1.10.0 の拡張 API では BeforeProviderRequestEvent に要求 ID がなく、AfterProviderResponseEvent はストリームの終了前に発火するため、並行送信の予約保護は対応していない。
  - X03: Muse のログイン画面で、ログイン後の取得の成否を表示する部分は未対応。`detect --service muse` は detect-cache.json を書き換えない。
  - D09: `[[routing.workers]]` のような配列形式で書いた表の未知のキーは損失として報告しない。以前の版が書いた自動コメントは、文面が違えば利用者のコメントとして数える（安全な側への誤報）。壊れた TOML への `--set-json` は `--accept-loss` を付けても書けない（アプリは `--apply-json` を使うので影響なし）。確認ダイアログは `runModal` で、メニューバーだけのアプリでは他のウィンドウの後ろに隠れるかもしれない（推測）。
  - 作業中にワーカーが scripts/setup.sh を実行し、Homebrew が libusb を入れて highway を自動で削除した。必要なら `brew install highway` で戻す。
- 部分対応の残り: S01（HTTP 送信の既定拒否は現行構成を壊し得るため警告のみ）、O08（Pi・OpenCode の install.sh のみ。app/scripts/build.sh と DMG 作成の段階的切替は次回）。
- O11: 割当時の一括削除をやめたため、更新処理が異常終了したときに残る作業領域は自動回収されない。
- 時間依存の不安定な試験: tests/test_claude_status_touch.py::test_partial_control_or_utf8_at_quiet_holds_enter[\x1b[] が高負荷時に1回失敗した（単独5回はすべて成功）。
- 統合後レビューで保留した点:
  - status.json の窓に dict でない要素が1つあると全ワーカーが unknown（起動は許可）になる。識別できない窓の影響先を決められないための割り切り（B18）。
  - 手動取得で待機を迂回して成功した場合に待機が解除されない可能性（推測、未確認）。
  - D07 により状態ファイルが壊れていると `routing mode X standard` も止まる。場所と復旧手順は案内するようにした。
  - アプリ: 起動・終了時の `.app-state.json.lock` の flock に期限がない。AppEngineAgent の期限切れ時の SIGKILL に pid 再利用の短い競合が理論上残る。RoutingSettingsView の requiresExplicitReload が未確認項目なしで残り得る（自動再同期が止まるだけで警告は出る）。
- WU-C（AR01）: Orca 送信側が `routing check --json` を呼ぶ所要時間の実測は未確認。
- S02 は新規作成時に 0600 とする方針のため、既存の history.jsonl は追記だけでは 0644 のまま残り、書き直し（atomic_write）時に 0600 になる。detect-cache.json と frame.png は S02 の対象外。
- アプリ（Swift）の変更は再ビルドしないと利用中のアプリに反映されない。2026-12-12 時点でこの Mac ではメニューバーアプリは起動しておらず、常駐は画面なしのエンジンだけ。

## 再開方法

1. T3 の各ワーカーのスレッド（タイトル「WU-x ...」）で完了状況とブランチ名を確認する。`git worktree list` でも worktree とブランチが分かる。
2. 完了したブランチを統括者が main へ `git merge --no-ff` で取り込み、関連テストを `~/.claude/bin/check-run` 経由で実行する。この表の状態を「取込済み」に更新する。
3. 第1波の取り込み後に第2波を起動し、最後に全体検証（Python・Node・Swift）と別社モデルでの独立レビューを行う。
4. `ledger.md` の状態列を更新し、docs/audit を含めて機能ごとに commit・push する。
