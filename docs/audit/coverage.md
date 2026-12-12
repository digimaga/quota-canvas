# 調査対象と到達範囲

[総覧](README.md) ｜ [実行結果](raw/checks.md) ｜ [個別テストの保証と限界](raw/test-contracts.md) ｜ [テスト関数・検査行一覧](raw/python-tests.md)

基準版の `git ls-tree -r --name-only 5b611ee` を分母とした。226件中221件がソース・設定・文書などの静的確認対象。残る5件はバイナリで、個別のソースレビューから除外した。以下は役割で分けた23領域と画像2群。ファイルは主担当に一度だけ数え、横断調査は別に加算しない。

各処理の入口と状態の流れは [実行経路](architecture-plan.md) に記載した。「調査済」はこの欄の観点を確認した範囲。「指摘」は主な修正位置で、リンク先が確度と再検証状況を示す。「動作」は実行した入口で、全分岐の通過を意味しない。対象の限定・追加検証・調査不能は各記録と末尾に記す。終了時に未調査・調査中のまま残した対象ファイルはない。

| 領域 | 数 | 何を確認したか |
|---|---:|---|
| Python試験 | 76 | 各機能の契約と代替境界、既存テストの成否と対象外の組合せ |
| 取得 | 18 | 13サービスとローカル枠の取得、HTTP、端末対話、型・鮮度・再試行 |
| 翻訳 | 15 | 言語選択と日英7組のキー・書式引数の照合 |
| アプリ検証・配布 | 12 | SwiftPM、署名と組立の順序、文言・画面・回帰検査 |
| アプリ中核 | 11 | アプリ起動、設定、子プロセス、読込、通知、常駐と終了 |
| アプリ画面 | 11 | 配置・サービス・利用設定とプレビューの状態遷移、Muse ログイン |
| 開始フック | 8 | ホスト別の登録と起動条件、出力・終了値・失敗時の扱い |
| 導入・規約 | 8 | 公開ルール、依存、設定例、導入前提と日英の差 |
| OS連携 | 8 | プロセス回収、鍵、ロック、パス、電源、言語環境 |
| opencode | 6 | 要求時の再判定、代替、モデル条件、導入と試験 |
| pi | 6 | 送信前確認、予約と更新・交代・解放、導入と試験 |
| 履歴・保存 | 6 | 追記、保留、整理、復旧、出力と競合 |
| orca | 5 | 起動と送信の判定差、同時数、一時許可、設定導入と試験 |
| 設置・更新 | 5 | 初期化、登録、解除、更新失敗の再試行と代役試験 |
| 常駐・CLI | 5 | 起動、取得、手動反映、時刻と監視、例外と終了 |
| 描画 | 3 | カード・配置・文字幅、画像比較とデスクトップ用出力 |
| 設定・検出 | 3 | 検証・保存、変更監視、検出情報と追加アカウント |
| 状態・診断 | 3 | 状態の組立、保存、障害情報と診断の公開範囲 |
| 判定・推奨 | 3 | 消費予測、利用可否、使い切り・監視、候補の順位 |
| USB | 3 | コマンド入口、機器選択、回転と送信・再接続 |
| 仕様 | 2 | アプリとのデータ境界と将来の移植計画の区別 |
| t3 | 2 | モデル選択の中継、異常入力、子の終了と試験 |
| 通知・イベント | 2 | 判定、抑止、実行前の記録、再試行・終了 |
| 基準画像 | 2 | 試験用PNG。ソースレビュー対象外。形式・寸法と画素比較での利用を確認 |
| 掲載見本 | 3 | 公開承認済みPNG。ソースレビュー対象外。形式・寸法のみ。再描画と画像内容の評価なし |

## ファイル単位の記録

各行の「記録」からファイル名を照合できる。指摘番号は主な位置だけを表示し、同じ修正が影響する呼出元は台帳・再検証記録で追える。Pythonの件数はパラメーター展開後でサブテストを含まない。

### Python試験

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`tests/conftest.py`](../../tests/conftest.py) | 動作 検査で使用 | [python-tests](raw/python-tests.md)　指摘 [T06](tests.md#t06) |
| [`tests/test_advice_last_unit.py`](../../tests/test_advice_last_unit.py) | 動作 29件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_api_accounts.py`](../../tests/test_api_accounts.py) | 動作 40件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_app_watchdog.py`](../../tests/test_app_watchdog.py) | 動作 12件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_balance_providers.py`](../../tests/test_balance_providers.py) | 動作 43件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_base.py`](../../tests/test_base.py) | 動作 45件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_base_retry.py`](../../tests/test_base_retry.py) | 動作 34件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_bundle_environment.py`](../../tests/test_bundle_environment.py) | 動作 3件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_calendar.py`](../../tests/test_calendar.py) | 動作 56件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T07](tests.md#t07) |
| [`tests/test_claude_hardening.py`](../../tests/test_claude_hardening.py) | 動作 12件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_claude_keychain_guard.py`](../../tests/test_claude_keychain_guard.py) | 動作 29件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_claude_pty_screen.py`](../../tests/test_claude_pty_screen.py) | 動作 58件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_claude_refresh.py`](../../tests/test_claude_refresh.py) | 動作 33件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_claude_status_touch.py`](../../tests/test_claude_status_touch.py) | 動作 58件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_claude_usage.py`](../../tests/test_claude_usage.py) | 動作 26件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_cli.py`](../../tests/test_cli.py) | 動作 60件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T03](tests.md#t03) |
| [`tests/test_codex_app_server.py`](../../tests/test_codex_app_server.py) | 動作 53件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_codex_credits.py`](../../tests/test_codex_credits.py) | 動作 17件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_commandcode.py`](../../tests/test_commandcode.py) | 動作 58件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_config.py`](../../tests/test_config.py) | 動作 201件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_config_apply.py`](../../tests/test_config_apply.py) | 動作 7件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_desktop_frame.py`](../../tests/test_desktop_frame.py) | 動作 28件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_detect_cache.py`](../../tests/test_detect_cache.py) | 動作 16件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_devin.py`](../../tests/test_devin.py) | 動作 98件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_doctor.py`](../../tests/test_doctor.py) | 動作 35件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_gate.py`](../../tests/test_gate.py) | 動作 307件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_gemini.py`](../../tests/test_gemini.py) | 動作 69件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_glm.py`](../../tests/test_glm.py) | 動作 37件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_glm_credits.py`](../../tests/test_glm_credits.py) | 動作 7件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_grok.py`](../../tests/test_grok.py) | 動作 25件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_grok_codex_refresh.py`](../../tests/test_grok_codex_refresh.py) | 動作 58件中2除外 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_history.py`](../../tests/test_history.py) | 動作 20件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_history_cache.py`](../../tests/test_history_cache.py) | 動作 20件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_history_export.py`](../../tests/test_history_export.py) | 動作 57件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_hooks.py`](../../tests/test_hooks.py) | 動作 53件中1失敗 | [test-contracts](raw/test-contracts.md)　指摘 [T02](tests.md#t02) |
| [`tests/test_i18n_render.py`](../../tests/test_i18n_render.py) | 動作 7件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_keychain.py`](../../tests/test_keychain.py) | 動作 20件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_keychain_guard.py`](../../tests/test_keychain_guard.py) | 動作 28件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_language_switch.py`](../../tests/test_language_switch.py) | 動作 5件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_lastgood_part_of.py`](../../tests/test_lastgood_part_of.py) | 動作 3件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_layout_columns.py`](../../tests/test_layout_columns.py) | 動作 14件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T07](tests.md#t07) |
| [`tests/test_layout_five_columns.py`](../../tests/test_layout_five_columns.py) | 動作 2件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_local.py`](../../tests/test_local.py) | 動作 153件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T03](tests.md#t03) |
| [`tests/test_muse.py`](../../tests/test_muse.py) | 動作 94件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_muse_action_scan.py`](../../tests/test_muse_action_scan.py) | 動作 15件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_notifications.py`](../../tests/test_notifications.py) | 動作 47件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_opencode.py`](../../tests/test_opencode.py) | 動作 58件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_opendesign.py`](../../tests/test_opendesign.py) | 動作 95件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_pacing.py`](../../tests/test_pacing.py) | 動作 41件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_pacing_sleep.py`](../../tests/test_pacing_sleep.py) | 動作 58件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_part_windows.py`](../../tests/test_part_windows.py) | 動作 6件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_periods.py`](../../tests/test_periods.py) | 動作 21件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_pick.py`](../../tests/test_pick.py) | 動作 11件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_platform_support.py`](../../tests/test_platform_support.py) | 動作 26件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_poller.py`](../../tests/test_poller.py) | 動作 43件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_providers.py`](../../tests/test_providers.py) | 動作 38件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T05](tests.md#t05) |
| [`tests/test_recommend.py`](../../tests/test_recommend.py) | 動作 39件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_redirect_and_backoff.py`](../../tests/test_redirect_and_backoff.py) | 動作 15件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_refresh.py`](../../tests/test_refresh.py) | 動作 46件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_render_blocked.py`](../../tests/test_render_blocked.py) | 動作 86件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_render_error_panel.py`](../../tests/test_render_error_panel.py) | 動作 8件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_render_fresh_prev.py`](../../tests/test_render_fresh_prev.py) | 動作 28件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_render_parts.py`](../../tests/test_render_parts.py) | 動作 21件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T05](tests.md#t05) [T07](tests.md#t07) |
| [`tests/test_render_small_panel.py`](../../tests/test_render_small_panel.py) | 動作 5件成功 | [test-contracts](raw/test-contracts.md)　指摘 [L02](dependencies.md#l02) |
| [`tests/test_review_cli.py`](../../tests/test_review_cli.py) | 動作 17件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_review_persistence.py`](../../tests/test_review_persistence.py) | 動作 38件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_review_providers.py`](../../tests/test_review_providers.py) | 動作 58件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_review_render.py`](../../tests/test_review_render.py) | 動作 16件成功 | [test-contracts](raw/test-contracts.md)　指摘 [T01](tests.md#t01) |
| [`tests/test_review_scripts_misc.py`](../../tests/test_review_scripts_misc.py) | 動作 8件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_routing_cli.py`](../../tests/test_routing_cli.py) | 動作 101件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_routing_hook.py`](../../tests/test_routing_hook.py) | 動作 23件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_routing_models.py`](../../tests/test_routing_models.py) | 動作 50件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_second_bar.py`](../../tests/test_second_bar.py) | 動作 24件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_service_status.py`](../../tests/test_service_status.py) | 動作 57件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_stale_display.py`](../../tests/test_stale_display.py) | 動作 13件成功 | [test-contracts](raw/test-contracts.md) |
| [`tests/test_status.py`](../../tests/test_status.py) | 動作 59件成功 | [test-contracts](raw/test-contracts.md) |

### 取得

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/providers/__init__.py`](../../src/quotacanvas/providers/__init__.py) | 調査済 | [providers](raw/providers.md)　指摘 [V03](development.md#v03) |
| [`src/quotacanvas/providers/_base.py`](../../src/quotacanvas/providers/_base.py) | 調査済 | [providers](raw/providers.md)　指摘 [RF04](refactoring.md#rf04) |
| [`src/quotacanvas/providers/_codex_rpc.py`](../../src/quotacanvas/providers/_codex_rpc.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/_pty_screen.py`](../../src/quotacanvas/providers/_pty_screen.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/claude.py`](../../src/quotacanvas/providers/claude.py) | 調査済 | [providers](raw/providers.md)　指摘 [O03](operations.md#o03) [AR02](architecture.md#ar02) |
| [`src/quotacanvas/providers/codex.py`](../../src/quotacanvas/providers/codex.py) | 調査済 | [providers](raw/providers.md)　指摘 [O03](operations.md#o03) |
| [`src/quotacanvas/providers/commandcode.py`](../../src/quotacanvas/providers/commandcode.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/deepseek.py`](../../src/quotacanvas/providers/deepseek.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/devin.py`](../../src/quotacanvas/providers/devin.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/gemini.py`](../../src/quotacanvas/providers/gemini.py) | 調査済 | [providers](raw/providers.md)　指摘 [B16](bugs.md#b16) [M06](documentation.md#m06) |
| [`src/quotacanvas/providers/glm.py`](../../src/quotacanvas/providers/glm.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/grok.py`](../../src/quotacanvas/providers/grok.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/kimi.py`](../../src/quotacanvas/providers/kimi.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/local.py`](../../src/quotacanvas/providers/local.py) | 調査済 | [providers](raw/providers.md)　指摘 [O04](operations.md#o04) [S01](security.md#s01) |
| [`src/quotacanvas/providers/muse.py`](../../src/quotacanvas/providers/muse.py) | 調査済 | [providers](raw/providers.md)　指摘 [O04](operations.md#o04) [RF04](refactoring.md#rf04) |
| [`src/quotacanvas/providers/opencode.py`](../../src/quotacanvas/providers/opencode.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/opendesign.py`](../../src/quotacanvas/providers/opendesign.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/providers/openrouter.py`](../../src/quotacanvas/providers/openrouter.py) | 調査済 | [providers](raw/providers.md) |

### 翻訳

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/i18n.py`](../../src/quotacanvas/i18n.py) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/cli.toml`](../../src/quotacanvas/locales/en/cli.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/config.toml`](../../src/quotacanvas/locales/en/config.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/providers.toml`](../../src/quotacanvas/locales/en/providers.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/recommend.toml`](../../src/quotacanvas/locales/en/recommend.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/render.toml`](../../src/quotacanvas/locales/en/render.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/routing.toml`](../../src/quotacanvas/locales/en/routing.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/en/service_status.toml`](../../src/quotacanvas/locales/en/service_status.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/cli.toml`](../../src/quotacanvas/locales/ja/cli.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/config.toml`](../../src/quotacanvas/locales/ja/config.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/providers.toml`](../../src/quotacanvas/locales/ja/providers.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/recommend.toml`](../../src/quotacanvas/locales/ja/recommend.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/render.toml`](../../src/quotacanvas/locales/ja/render.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/routing.toml`](../../src/quotacanvas/locales/ja/routing.toml) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/locales/ja/service_status.toml`](../../src/quotacanvas/locales/ja/service_status.toml) | 調査済 | [render](raw/render.md) |

### アプリ検証・配布

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`app/.gitignore`](../../app/.gitignore) | 調査済 | [app](raw/app.md) |
| [`app/Package.swift`](../../app/Package.swift) | 調査済・ビルド成功 | [app](raw/app.md) |
| [`app/Packaging/Info.plist`](../../app/Packaging/Info.plist) | 調査済 | [app](raw/app.md) |
| [`app/README.md`](../../app/README.md) | 調査済 | [app](raw/app.md)　指摘 [M02](documentation.md#m02) |
| [`app/Resources/en.lproj/Localizable.strings`](../../app/Resources/en.lproj/Localizable.strings) | 調査済 | [app](raw/app.md) |
| [`app/Resources/ja.lproj/Localizable.strings`](../../app/Resources/ja.lproj/Localizable.strings) | 調査済 | [app](raw/app.md) |
| [`app/scripts/RegressionTests.swift`](../../app/scripts/RegressionTests.swift) | 動作 検査で使用 | [test-contracts](raw/test-contracts.md)　指摘 [T04](tests.md#t04) |
| [`app/scripts/build.sh`](../../app/scripts/build.sh) | 調査済・構文確認 | [app](raw/app.md)　指摘 [O08](operations.md#o08) [L01](dependencies.md#l01) |
| [`app/scripts/check-localizations.py`](../../app/scripts/check-localizations.py) | 動作 検査で使用 | [app](raw/app.md) |
| [`app/scripts/check-ui-regressions.py`](../../app/scripts/check-ui-regressions.py) | 動作 検査で使用 | [app](raw/app.md)　指摘 [T04](tests.md#t04) |
| [`app/scripts/make-dmg.sh`](../../app/scripts/make-dmg.sh) | 調査済・構文確認 | [app](raw/app.md) |
| [`app/scripts/test.sh`](../../app/scripts/test.sh) | 動作 検査で使用 | [app](raw/app.md) |

### アプリ中核

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`app/Sources/QuotaCanvasApp/AppEngineAgent.swift`](../../app/Sources/QuotaCanvasApp/AppEngineAgent.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [O02](operations.md#o02) |
| [`app/Sources/QuotaCanvasApp/AppStateFile.swift`](../../app/Sources/QuotaCanvasApp/AppStateFile.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [O05](operations.md#o05) |
| [`app/Sources/QuotaCanvasApp/ConfigDocument.swift`](../../app/Sources/QuotaCanvasApp/ConfigDocument.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [AR03](architecture.md#ar03) |
| [`app/Sources/QuotaCanvasApp/DesktopOverlay.swift`](../../app/Sources/QuotaCanvasApp/DesktopOverlay.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B13](bugs.md#b13) |
| [`app/Sources/QuotaCanvasApp/EngineClient.swift`](../../app/Sources/QuotaCanvasApp/EngineClient.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B04](bugs.md#b04) [O09](operations.md#o09) [RF06](refactoring.md#rf06) [RF06](refactoring.md#rf06) |
| [`app/Sources/QuotaCanvasApp/Models.swift`](../../app/Sources/QuotaCanvasApp/Models.swift) | 調査済・ビルド成功 | [app](raw/app.md) |
| [`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift`](../../app/Sources/QuotaCanvasApp/NotificationCoordinator.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B14](bugs.md#b14) [O06](operations.md#o06) [P02](performance.md#p02) |
| [`app/Sources/QuotaCanvasApp/NotificationPlanner.swift`](../../app/Sources/QuotaCanvasApp/NotificationPlanner.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [O06](operations.md#o06) |
| [`app/Sources/QuotaCanvasApp/QuotaCanvasApp.swift`](../../app/Sources/QuotaCanvasApp/QuotaCanvasApp.swift) | 調査済・ビルド成功 | [app](raw/app.md) |
| [`app/Sources/QuotaCanvasApp/RoutingModeModel.swift`](../../app/Sources/QuotaCanvasApp/RoutingModeModel.swift) | 調査済・ビルド成功 | [app](raw/app.md) |
| [`app/Sources/QuotaCanvasApp/StatusStore.swift`](../../app/Sources/QuotaCanvasApp/StatusStore.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B15](bugs.md#b15) |

### アプリ画面

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`app/Sources/QuotaCanvasApp/Views/DesktopOverlaySettingsView.swift`](../../app/Sources/QuotaCanvasApp/Views/DesktopOverlaySettingsView.swift) | 調査済・ビルド成功 | [app](raw/app.md) |
| [`app/Sources/QuotaCanvasApp/Views/EngineRefreshButton.swift`](../../app/Sources/QuotaCanvasApp/Views/EngineRefreshButton.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [X03](technical-debt.md#x03) |
| [`app/Sources/QuotaCanvasApp/Views/FramePreviewView.swift`](../../app/Sources/QuotaCanvasApp/Views/FramePreviewView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B11](bugs.md#b11) |
| [`app/Sources/QuotaCanvasApp/Views/LayoutSettingsView.swift`](../../app/Sources/QuotaCanvasApp/Views/LayoutSettingsView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B02](bugs.md#b02) [X02](technical-debt.md#x02) |
| [`app/Sources/QuotaCanvasApp/Views/MenuPopoverView.swift`](../../app/Sources/QuotaCanvasApp/Views/MenuPopoverView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B09](bugs.md#b09) |
| [`app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift`](../../app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [S06](security.md#s06) [X03](technical-debt.md#x03) |
| [`app/Sources/QuotaCanvasApp/Views/MuseUsagePoller.swift`](../../app/Sources/QuotaCanvasApp/Views/MuseUsagePoller.swift) | 調査済・ビルド成功 | [app](raw/app.md) |
| [`app/Sources/QuotaCanvasApp/Views/RoutingSettingsView.swift`](../../app/Sources/QuotaCanvasApp/Views/RoutingSettingsView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B03](bugs.md#b03) [B15](bugs.md#b15) |
| [`app/Sources/QuotaCanvasApp/Views/ServiceSettingsView.swift`](../../app/Sources/QuotaCanvasApp/Views/ServiceSettingsView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B11](bugs.md#b11) [B12](bugs.md#b12) [P03](performance.md#p03) |
| [`app/Sources/QuotaCanvasApp/Views/SettingsView.swift`](../../app/Sources/QuotaCanvasApp/Views/SettingsView.swift) | 調査済・ビルド成功 | [app](raw/app.md)　指摘 [B10](bugs.md#b10) |
| [`app/Sources/QuotaCanvasApp/Views/ViewState.swift`](../../app/Sources/QuotaCanvasApp/Views/ViewState.swift) | 調査済・ビルド成功 | [app](raw/app.md) |

### 開始フック

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`.agents/plugins/marketplace.json`](../../.agents/plugins/marketplace.json) | 調査済 | [routing](raw/routing.md) |
| [`.claude-plugin/marketplace.json`](../../.claude-plugin/marketplace.json) | 調査済 | [routing](raw/routing.md) |
| [`plugins/quota-canvas-routing/.claude-plugin/plugin.json`](../../plugins/quota-canvas-routing/.claude-plugin/plugin.json) | 調査済 | [routing](raw/routing.md) |
| [`plugins/quota-canvas-routing/.codex-plugin/plugin.json`](../../plugins/quota-canvas-routing/.codex-plugin/plugin.json) | 調査済 | [routing](raw/routing.md) |
| [`plugins/quota-canvas-routing/README.md`](../../plugins/quota-canvas-routing/README.md) | 調査済 | [routing](raw/routing.md)　指摘 [M03](documentation.md#m03) |
| [`plugins/quota-canvas-routing/hooks/claude.json`](../../plugins/quota-canvas-routing/hooks/claude.json) | 調査済 | [routing](raw/routing.md) |
| [`plugins/quota-canvas-routing/hooks/codex.json`](../../plugins/quota-canvas-routing/hooks/codex.json) | 調査済 | [routing](raw/routing.md) |
| [`plugins/quota-canvas-routing/scripts/session-start.sh`](../../plugins/quota-canvas-routing/scripts/session-start.sh) | 調査済・構文確認 | [routing](raw/routing.md)　指摘 [O09](operations.md#o09) |

### 導入・規約

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`.gitignore`](../../.gitignore) | 調査済 | [distribution](raw/distribution.md) |
| [`AGENTS.md`](../../AGENTS.md) | 調査済 | [distribution](raw/distribution.md)　指摘 [V02](development.md#v02) |
| [`CLAUDE.md`](../../CLAUDE.md) | 調査済 | [distribution](raw/distribution.md)　指摘 [V02](development.md#v02) |
| [`LICENSE`](../../LICENSE) | 調査済 | [distribution](raw/distribution.md) |
| [`README.ja.md`](../../README.ja.md) | 調査済 | [distribution](raw/distribution.md)　指摘 [M01](documentation.md#m01) [M04](documentation.md#m04) |
| [`README.md`](../../README.md) | 調査済 | [distribution](raw/distribution.md)　指摘 [V01](development.md#v01) [M01](documentation.md#m01) |
| [`config.example.toml`](../../config.example.toml) | 調査済 | [distribution](raw/distribution.md)　指摘 [M06](documentation.md#m06) |
| [`pyproject.toml`](../../pyproject.toml) | 調査済 | [distribution](raw/distribution.md)　指摘 [L01](dependencies.md#l01) [V01](development.md#v01) |

### OS連携

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/keychain.py`](../../src/quotacanvas/keychain.py) | 調査済 | [providers](raw/providers.md) |
| [`src/quotacanvas/macpower.py`](../../src/quotacanvas/macpower.py) | 調査済 | [engine](raw/engine.md)　指摘 [O10](operations.md#o10) |
| [`src/quotacanvas/platform_support/__init__.py`](../../src/quotacanvas/platform_support/__init__.py) | 調査済 | [engine](raw/engine.md) |
| [`src/quotacanvas/platform_support/appearance.py`](../../src/quotacanvas/platform_support/appearance.py) | 調査済 | [engine](raw/engine.md) |
| [`src/quotacanvas/platform_support/config_lock.py`](../../src/quotacanvas/platform_support/config_lock.py) | 調査済 | [engine](raw/engine.md) |
| [`src/quotacanvas/platform_support/paths.py`](../../src/quotacanvas/platform_support/paths.py) | 調査済 | [engine](raw/engine.md) |
| [`src/quotacanvas/platform_support/process.py`](../../src/quotacanvas/platform_support/process.py) | 調査済 | [engine](raw/engine.md)　指摘 [O11](operations.md#o11) |
| [`src/quotacanvas/platform_support/security.py`](../../src/quotacanvas/platform_support/security.py) | 調査済 | [providers](raw/providers.md) |

### opencode

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`integrations/opencode/README.md`](../../integrations/opencode/README.md) | 調査済 | [routing](raw/routing.md) |
| [`integrations/opencode/install.sh`](../../integrations/opencode/install.sh) | 調査済・構文確認 | [routing](raw/routing.md)　指摘 [O08](operations.md#o08) |
| [`integrations/opencode/quota-guard.js`](../../integrations/opencode/quota-guard.js) | 調査済 | [routing](raw/routing.md) |
| [`integrations/opencode/quota-guard.test.js`](../../integrations/opencode/quota-guard.test.js) | 動作 成功 | [test-contracts](raw/test-contracts.md) |
| [`integrations/opencode/t3-go-model-policy.js`](../../integrations/opencode/t3-go-model-policy.js) | 調査済 | [routing](raw/routing.md) |
| [`integrations/opencode/t3-go-model-policy.test.js`](../../integrations/opencode/t3-go-model-policy.test.js) | 動作 成功 | [test-contracts](raw/test-contracts.md) |

### pi

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`integrations/pi/README.md`](../../integrations/pi/README.md) | 調査済 | [routing](raw/routing.md) |
| [`integrations/pi/ds-gate-lease.test.ts`](../../integrations/pi/ds-gate-lease.test.ts) | 動作 再実行成功 | [test-contracts](raw/test-contracts.md)　指摘 [T05](tests.md#t05) |
| [`integrations/pi/ds-gate-lease.ts`](../../integrations/pi/ds-gate-lease.ts) | 調査済 | [routing](raw/routing.md)　指摘 [O07](operations.md#o07) |
| [`integrations/pi/install.sh`](../../integrations/pi/install.sh) | 調査済・構文確認 | [routing](raw/routing.md)　指摘 [O08](operations.md#o08) |
| [`integrations/pi/quota-guard.test.ts`](../../integrations/pi/quota-guard.test.ts) | 動作 成功 | [test-contracts](raw/test-contracts.md) |
| [`integrations/pi/quota-guard.ts`](../../integrations/pi/quota-guard.ts) | 調査済 | [routing](raw/routing.md)　指摘 [B25](bugs.md#b25) |

### 履歴・保存

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/atomic.py`](../../src/quotacanvas/atomic.py) | 調査済 | [engine](raw/engine.md)　指摘 [S02](security.md#s02) [X01](technical-debt.md#x01) |
| [`src/quotacanvas/filecache.py`](../../src/quotacanvas/filecache.py) | 調査済 | [engine](raw/engine.md)　指摘 [B22](bugs.md#b22) [D06](database.md#d06) |
| [`src/quotacanvas/history.py`](../../src/quotacanvas/history.py) | 調査済 | [engine](raw/engine.md)　指摘 [D01](database.md#d01) [D03](database.md#d03) [D04](database.md#d04) [D06](database.md#d06) [D08](database.md#d08) [S02](security.md#s02) [P01](performance.md#p01) [RF05](refactoring.md#rf05) |
| [`src/quotacanvas/history_export.py`](../../src/quotacanvas/history_export.py) | 調査済 | [engine](raw/engine.md)　指摘 [D05](database.md#d05) [P03](performance.md#p03) |
| [`src/quotacanvas/lastgood.py`](../../src/quotacanvas/lastgood.py) | 調査済 | [engine](raw/engine.md)　指摘 [D02](database.md#d02) [D08](database.md#d08) [S04](security.md#s04) [RF05](refactoring.md#rf05) |
| [`src/quotacanvas/periods.py`](../../src/quotacanvas/periods.py) | 調査済 | [routing](raw/routing.md)　指摘 [D01](database.md#d01) [D04](database.md#d04) [D08](database.md#d08) [RF05](refactoring.md#rf05) |

### orca

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`integrations/orca/README.md`](../../integrations/orca/README.md) | 調査済 | [routing](raw/routing.md)　指摘 [M03](documentation.md#m03) |
| [`integrations/orca/install.sh`](../../integrations/orca/install.sh) | 調査済・構文確認 | [routing](raw/routing.md) |
| [`integrations/orca/orca-agent-gate`](../../integrations/orca/orca-agent-gate) | 調査済 | [routing](raw/routing.md)　指摘 [B26](bugs.md#b26) [AR01](architecture.md#ar01) |
| [`integrations/orca/test_install.py`](../../integrations/orca/test_install.py) | 動作 16件成功 | [test-contracts](raw/test-contracts.md) |
| [`integrations/orca/test_orca_agent_gate.py`](../../integrations/orca/test_orca_agent_gate.py) | 動作 70件成功 | [test-contracts](raw/test-contracts.md) |

### 設置・更新

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`scripts/auto-update.sh`](../../scripts/auto-update.sh) | 調査済・構文確認 | [distribution](raw/distribution.md) |
| [`scripts/install-agent.sh`](../../scripts/install-agent.sh) | 調査済・構文確認 | [distribution](raw/distribution.md)　指摘 [O01](operations.md#o01) [RF03](refactoring.md#rf03) |
| [`scripts/install-auto-update.sh`](../../scripts/install-auto-update.sh) | 調査済・構文確認 | [distribution](raw/distribution.md)　指摘 [O01](operations.md#o01) [RF03](refactoring.md#rf03) |
| [`scripts/setup.sh`](../../scripts/setup.sh) | 調査済・構文確認 | [distribution](raw/distribution.md)　指摘 [V01](development.md#v01) [M04](documentation.md#m04) |
| [`scripts/tests/test_scripts.py`](../../scripts/tests/test_scripts.py) | 動作 14件成功 | [test-contracts](raw/test-contracts.md) |

### 常駐・CLI

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/__init__.py`](../../src/quotacanvas/__init__.py) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/app_watchdog.py`](../../src/quotacanvas/app_watchdog.py) | 調査済 | [engine](raw/engine.md)　指摘 [O05](operations.md#o05) |
| [`src/quotacanvas/cli.py`](../../src/quotacanvas/cli.py) | 調査済 | [engine](raw/engine.md)　指摘 [B05](bugs.md#b05) [B06](bugs.md#b06) [B07](bugs.md#b07) [B18](bugs.md#b18) [B19](bugs.md#b19) [B27](bugs.md#b27) [D02](database.md#d02) [D07](database.md#d07) [O10](operations.md#o10) [T02](tests.md#t02) [S02](security.md#s02) [S03](security.md#s03) [S05](security.md#s05) [P01](performance.md#p01) [RF01](refactoring.md#rf01) [RF01](refactoring.md#rf01) [RF02](refactoring.md#rf02) [X04](technical-debt.md#x04) [M01](documentation.md#m01) [X05](technical-debt.md#x05) [M06](documentation.md#m06) |
| [`src/quotacanvas/models.py`](../../src/quotacanvas/models.py) | 調査済 | [engine](raw/engine.md) |
| [`src/quotacanvas/refresh.py`](../../src/quotacanvas/refresh.py) | 調査済 | [engine](raw/engine.md)　指摘 [B21](bugs.md#b21) [AR02](architecture.md#ar02) |

### 描画

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`scripts/preview_render.py`](../../scripts/preview_render.py) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/desktop_frame.py`](../../src/quotacanvas/desktop_frame.py) | 調査済 | [render](raw/render.md) |
| [`src/quotacanvas/render.py`](../../src/quotacanvas/render.py) | 調査済 | [render](raw/render.md)　指摘 [B07](bugs.md#b07) [B08](bugs.md#b08) [RF02](refactoring.md#rf02) |

### 設定・検出

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/accounts.py`](../../src/quotacanvas/accounts.py) | 調査済 | [providers](raw/providers.md)　指摘 [V03](development.md#v03) |
| [`src/quotacanvas/config.py`](../../src/quotacanvas/config.py) | 調査済 | [engine](raw/engine.md)　指摘 [B19](bugs.md#b19) [B22](bugs.md#b22) [D09](database.md#d09) [S01](security.md#s01) [S03](security.md#s03) [AR03](architecture.md#ar03) [AR03](architecture.md#ar03) [X01](technical-debt.md#x01) [V03](development.md#v03) [M06](documentation.md#m06) |
| [`src/quotacanvas/detect_cache.py`](../../src/quotacanvas/detect_cache.py) | 調査済 | [providers](raw/providers.md)　指摘 [S04](security.md#s04) |

### 状態・診断

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/doctor.py`](../../src/quotacanvas/doctor.py) | 調査済 | [engine](raw/engine.md)　指摘 [M05](documentation.md#m05) |
| [`src/quotacanvas/service_status.py`](../../src/quotacanvas/service_status.py) | 調査済 | [engine](raw/engine.md)　指摘 [B23](bugs.md#b23) [O04](operations.md#o04) |
| [`src/quotacanvas/status.py`](../../src/quotacanvas/status.py) | 調査済 | [engine](raw/engine.md)　指摘 [S03](security.md#s03) [AR02](architecture.md#ar02) |

### 判定・推奨

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/gate.py`](../../src/quotacanvas/gate.py) | 調査済 | [routing](raw/routing.md)　指摘 [B01](bugs.md#b01) [B17](bugs.md#b17) [B18](bugs.md#b18) [B20](bugs.md#b20) [B27](bugs.md#b27) [D07](database.md#d07) [S05](security.md#s05) [AR01](architecture.md#ar01) [X05](technical-debt.md#x05) |
| [`src/quotacanvas/pacing.py`](../../src/quotacanvas/pacing.py) | 調査済 | [routing](raw/routing.md)　指摘 [B19](bugs.md#b19) [X05](technical-debt.md#x05) |
| [`src/quotacanvas/recommend.py`](../../src/quotacanvas/recommend.py) | 調査済 | [routing](raw/routing.md)　指摘 [B17](bugs.md#b17) |

### USB

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/turzx/__init__.py`](../../src/turzx/__init__.py) | 調査済 | [render](raw/render.md) |
| [`src/turzx/cli.py`](../../src/turzx/cli.py) | 調査済 | [render](raw/render.md) |
| [`src/turzx/screen.py`](../../src/turzx/screen.py) | 調査済 | [render](raw/render.md)　指摘 [X04](technical-debt.md#x04) |

### 仕様

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`docs/app-contract.md`](../../docs/app-contract.md) | 調査済 | [app](raw/app.md)　指摘 [M02](documentation.md#m02) |
| [`docs/cross-platform.md`](../../docs/cross-platform.md) | 調査済 | [distribution](raw/distribution.md) |

### t3

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`integrations/t3/acp_model_policy.py`](../../integrations/t3/acp_model_policy.py) | 調査済 | [routing](raw/routing.md)　指摘 [B24](bugs.md#b24) |
| [`integrations/t3/test_acp_model_policy.py`](../../integrations/t3/test_acp_model_policy.py) | 動作 2件成功 | [test-contracts](raw/test-contracts.md) |

### 通知・イベント

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`src/quotacanvas/hooks.py`](../../src/quotacanvas/hooks.py) | 調査済 | [engine](raw/engine.md)　指摘 [P02](performance.md#p02) |
| [`src/quotacanvas/notifications.py`](../../src/quotacanvas/notifications.py) | 調査済 | [engine](raw/engine.md)　指摘 [M05](documentation.md#m05) |

### 基準画像

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`tests/reference_noparts_remaining.png`](../../tests/reference_noparts_remaining.png) | 対象外・寸法確認 | [python-tests](raw/python-tests.md) |
| [`tests/reference_noparts_used.png`](../../tests/reference_noparts_used.png) | 対象外・寸法確認 | [python-tests](raw/python-tests.md) |

### 掲載見本

| ファイル | 確認状態 | 記録・主な指摘 |
|---|---|---|
| [`docs/images/desktop-ja.png`](../../docs/images/desktop-ja.png) | 対象外・寸法確認 | [checks](raw/checks.md) |
| [`docs/images/sample-en.png`](../../docs/images/sample-en.png) | 対象外・寸法確認 | [checks](raw/checks.md) |
| [`docs/images/sample-ja.png`](../../docs/images/sample-ja.png) | 対象外・寸法確認 | [checks](raw/checks.md) |

## 検証の境界

- 未使用候補、試験補助、互換設定、保存日時の重複は [追加照合](raw/maintainability.md) を参照。
- 詳細は [取得と期限](raw/verify-poll.md)、[保存](raw/verify-storage.md)、[アプリ](raw/verify-app.md)、[判定](raw/verify-routing.md)、[配布・描画](raw/verify-delivery.md)、[時計・公開範囲](raw/verify-boundaries.md)、[プライバシー](raw/privacy.md)、[依存](raw/dependency-check.md)、[構造](raw/structure.md) に記録した。
- PNG 5件の寸法は desktop-ja が1233×490、他4件が1920×462。画像の承認状態や内容は変更していない。テスト用2件の画素一致は既存テストで検査した。
- 追加検証が必要なのは実機表示、ログインを伴う応答、GUI操作とOS通知、スリープ、実際のサービス登録や再起動、配布版の署名・同梱物、実ホストでの並列送信、長期のメモリ量、電源断とWindows。今回の非干渉条件、別OS・長期観測の必要性から実施していない。代役による再現は実環境の発生頻度を示さない。
- 未追跡の既存作業、仮想環境・ビルド中間物・外部ライブラリ本体、個人用設定、実利用履歴は基準版の分母外。外部パッケージは宣言、導入版、公開情報と利用箇所を確認した。
