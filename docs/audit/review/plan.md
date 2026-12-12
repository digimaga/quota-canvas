# 実装計画（作業単位・順序・完了条件）

判定は [ledger.md](ledger.md)。各 WU は Codex 系ワーカー1本が担当し、`isolation: worktree`（基準コミットからの別作業ツリー・別ブランチ）で実装・試験・commit まで行う。統括者が main へ順に取り込み、取り込み後に全体検証する。ワーカーは push しない。

## 共通ルール（全 WU）

- 担当外のファイル・関数を変更しない。同じファイルを複数 WU が触る場合は担当関数を限定し、整形だけの変更をしない。
- 修正前に落ちる回帰テストを先に書き、修正後に通す。期待値の変更・スキップ・アサーション削除で通さない。
- テストは作業ツリーの `src` を使う: `PYTHONPATH=$PWD/src <本体>/.venv/bin/python -B -m pytest -p no:cacheprovider -q <対象>` を `~/.claude/bin/check-run --` 経由で実行。Swift は `bash app/scripts/test.sh`。Node は `node --test <対象>`。
- commit は機能ごと、日本語のタイトルと本文「変更理由／変更内容／検証」、末尾に `Co-Authored-By` 行。公開リポジトリなので絶対パス・ユーザー名・秘密を書かない。
- 報告は `.worker-memo/<WU>.md`（Git 管理外）と最終返答（変更ファイル、commit、検証結果、方針から変えた点）。

## 第1波（並列、基準コミットから）

| WU | 担当ID | 主な変更対象（担当関数） | 依存 | 完了条件 |
|---|---|---|---|---|
| WU-A gate-core | B01 B18 B19 B27 T03 | gate.py `evaluate`・窓の解析・`load_status`、pacing.py `compute_pace` 周辺、config.py `_float_in` 等の数値変換、cli.py の routing check の例外処理と数値変換（118, 1196, 1539 付近） | なし | 各IDの反例テストが修正前に落ち修正後に通る。B01: 短期単独・両方・別提供元・片側残高なし・全解除可。B18: 異常窓の前後に正常停止を置き、異常対象だけ unknown・他は exit 3。T03: 合成取得→保存→再読込→check の結合試験。関連既存テスト全通過 |
| WU-B gate-modes | B17 B20 D07 | gate.py `off_providers`・burn の対象解決・`load_burn`/保存・`parse_until`、recommend.py の除外、cli.py のモード変更コマンド（1787 付近）と 748 付近 | なし（gate.py は WU-A と関数が別） | B17 前方一致 off が推薦・表示まで伝わる。B20 春秋の切替前後・存在しない時刻・重複時刻・明示オフセット。D07 読取不能で既存設定を消さない、2段目失敗で1段目を戻す |
| WU-C orca | AR01 B26 M03 | integrations/orca/（orca-agent-gate と試験、README）、plugins/quota-canvas-routing/README.md | なし | 同じ合成状態でリセット前後・直後に起動側と送信側の判定が一致。CLI 不在・タイムアウト時は現行の unknown/strict 規則。`.`/`..` を全入口で拒否し状態不変。README に入口別の表 |
| WU-D poll | T02 B05 B06 RF01 B21 B22 AR02 | tests/test_hooks.py、cli.py の run ループ（期限・待機候補）と `Poller.fetch` の境界の受け渡し・`ResetFetches`、refresh.py、config.py `is_stale`/`_fd_state`/`_file_state` | なし | T02 が両条件で通る。偽時計で interval 60/redraw 600 の次回取得が 60 秒。B06 過去境界の初回で境界後の再取得が1回だけ、65件で連続取得しない。B21 片方だけ True。B22 同時刻同サイズ置換を検出。抽出は動作不変の別コミット |
| WU-E storage-lock | D01 D02 D03 D04 D06 P01 | platform_support/config_lock.py（汎用化。既存名は互換で残す）、history.py、periods.py、lastgood.py、filecache.py、cli.py の `Poller` の記録・待機保存部分（`_save_backoff`/`_start_backoff`/`_clear_backoff`/`_backing_off`/記録呼出し） | なし（cli.py は WU-D と関数が別。`Poller.fetch` の記録呼出し付近は WU-D と近接するため最小変更） | 2プロセスで別期間2件・同期間1件。整理中の追記と保留再試行の交差で欠落なし。lastgood 別サービス逆順更新で両方残る、古い成功で新しい待機を消さない。改行欠け末尾の次行が残る。期間・保留とも保存失敗なら履歴を進めない。読取失敗を空成功にしない。一巡の全読込回数が減ったことを試験で確認 |
| WU-G providers | O03 O11 | providers/claude.py、providers/codex.py、platform_support/process.py `claude_refresh_dir` | なし | `{}` や主応答なしで失敗、0・残高のみ・明示無制限は成功、成功→空→復旧で直前値維持。2つの割当を交差させても先の領域が残る |
| WU-H http | O04 RF04 B23 S01 | providers/_base.py の本文読取、providers/muse.py、providers/local.py、service_status.py | なし | 分割受信で総期限を守る（保証できない経路は明記）。サイズ上限・途中切断の結果は不変。B23 初回欠落・成功→欠落で stale。S01 鍵付き非ループバック HTTP で値を含まない警告が1回、ループバック・HTTPS・鍵なしは警告なし |
| WU-J render | B07 RF02 B08 T01 L02 | render.py（副枠選択の共通関数、`_draw_balance_card`）、cli.py の手動配置の副枠選択（860 付近）、tests/test_review_render.py、tests/test_render_small_panel.py | なし | 週4枠＋5時間枠で5時間枠が両入口で選ばれる。明示指定・予約は不変。残高カードに障害印。T01 片側欠陥で片側だけ失敗。getdata 警告なし |
| WU-K1 app-settings | B02 B03 B09 B10 T04(一部) | Views/LayoutSettingsView.swift、Views/RoutingSettingsView.swift（保存・再同期部分）、Views/MenuPopoverView.swift、Views/SettingsView.swift、app/scripts/RegressionTests.swift（末尾に追記） | なし | 切り出した状態遷移の回帰テストが修正前に落ち修正後に通る。`bash app/scripts/test.sh` 成功 |
| WU-K2 app-engine | B04 O09 RF06 T04(一部) | EngineClient.swift、plugins/quota-canvas-routing/scripts/session-start.sh、RegressionTests.swift（末尾に追記） | なし | 実行先切替で旧基準の差分を新しい先へ送らない。`{}` の refresh・stdin 未読・上限超出力を失敗扱い。フックは部分出力後の失敗で無出力。test.sh 成功 |
| WU-L1 app-notify | B13 B14 B15 O06 | DesktopOverlay.swift、NotificationCoordinator.swift、NotificationPlanner.swift、StatusStore.swift、RoutingSettingsView.swift の鮮度判定（803 付近のみ）、RegressionTests.swift | なし | 各反例の回帰テスト、test.sh 成功 |
| WU-L2 app-views | B11 B12 S06 | FramePreviewView.swift、ServiceSettingsView.swift、MuseLoginView.swift、RegressionTests.swift | なし | 各反例の回帰テスト、test.sh 成功 |
| WU-M app-agent | O02 O05 | AppEngineAgent.swift、AppStateFile.swift、src/quotacanvas/app_watchdog.py、tests/test_app_watchdog.py、RegressionTests.swift | なし | 終了意思が先なら起動0、二監視で最大1。切替失敗で旧側復旧、launchctl 期限。test.sh と関連 pytest 成功 |
| WU-N install | O01 RF03 O08(一部) | scripts/install-agent.sh、scripts/install-auto-update.sh、integrations/pi/install.sh、integrations/opencode/install.sh、scripts/tests/ | なし | 代役 launchctl で未登録・停止拒否・登録拒否・復旧拒否・通常解除を両スクリプトで検証。install.sh は2件目失敗で旧版が残る。実 launchctl は実行しない |
| WU-O integrations | B24 B25 T05 | integrations/t3/acp_model_policy.py と試験、integrations/pi/quota-guard.ts・ds-gate-lease.test.ts、tests/test_providers.py の逆順試験、tests/test_render_parts.py の時刻帯固定 | なし | 不正ID→正常要求で応答継続。Pi の同期例外が unknown、SIGTERM を無視する子を強制終了。Pi 試験が時計制御で安定、Python 逆順試験が完了順を記録 |

## 第2波（第1波の取り込み後）

| WU | 担当ID | 変更対象 | 依存 |
|---|---|---|---|
| WU-F storage-small | D05 D08 RF05 S02 | history_export.py、history.py・periods.py・lastgood.py のデコーダと日時変換、atomic.py の利用箇所の mode | WU-E |
| WU-I sanitize | S03 M06 | status.py、cli.py の警告出力、config.py の例外文と `format_toml` の説明、config.example.toml | WU-A・WU-D（config.py・cli.py の取り込み後） |
| WU-P test-isolation | T06 | tests/conftest.py | 第1波全体（新規試験が隔離下でも通ること） |
| WU-Q docs | V01 V02 V03 M01 M02 M04 | README.md、README.ja.md、CLAUDE.md、docs/app-contract.md、app/README.md、scripts/setup.sh | 第1波（挙動変更を文書に反映） |

## 取り込みと全体検証

1. 完了した WU から、統括者が担当外ファイルの変更がないことと差分の範囲を確認し、main へ merge（`--no-ff`）。競合は担当関数が分かれている前提で統括者が解消し、解消が実装判断を伴う場合は担当ワーカーに再依頼する。
2. 取り込みごとに関連テスト、全取り込み後に Python 全体・Node・Swift（test.sh）を実行し、基準（`baseline.md`）と比較する。
3. 統合差分を実装系統（Codex）と別社のモデルで独立レビューする。
