# Python テスト監査（静的調査）

対象は `tests/*.py` と同ディレクトリの PNG 基準画像。テスト実行、USB、実ネットワーク、実資格情報への接続は行っていない。以下の一覧は構文木による全関数・assert・フィクスチャ・置換の棚卸しであり、各 assertion の正しさを手作業で全件検証したことを意味しない。`pytest.raises`、ヘルパー内の assertion、パラメータ展開は assert 文の個数に含まれない。

## 優先する指摘

1. 中・確度高: `tests/test_review_render.py:69` の `test_render_nonfinite_percent_shows_unknown_not_zero` は `:81-83` で通常と small を連続して同じ `text_calls` に記録し、`:85-88` で一括判定する。片方が `?` を出していればもう片方が無表示でも検出できず、表示回帰を見逃す。サイズをパラメータ化し各描画を単独で確認する。`0%` と `100%` 禁止は両描画に一括で効いている。

2. 中・確度高: `tests/test_cli.py:692` の run ループ試験は `:724-735` で取得、推薦、状態保存、画像出力を置換し、`:745-747` は同一オブジェクトが引数として渡ることを確認する。保存した状態から実際の推薦・表示まで一貫する保証ではない。別の統合試験で一時ディレクトリの実状態ファイルと決定論的な偽 provider を用い、1 周の保存結果と再読込・推薦を検証する。既存試験は引数の一貫性を切り分けるので残す。

3. 中・確度高: `tests/conftest.py:95-123` は特定 provider のキーチェーン項目と環境変数を隠すが、対象外は元の読み取りに委譲する。`:212-224` は `service_status._open` のみを遮断する。テスト全体のネットワークや全認証情報が一律遮断される仕組みではない。既存の子プロセス試験を壊さない形で、外向き通信と実ホームの利用を拒否する共通境界を設け、必要な例だけ明示的に許可する。現時点で実接続が発生したとは確認していない。

4. 低〜中・確度高: `tests/test_providers.py:398-412` は sleep の長さで完了順の逆転を意図するが、完了順自体を記録していない。順序が逆転しない環境でも結果順だけ正しければ通る。`:434-452` と `:455-481` も固定 sleep に並行の成立・終了を依存するため、負荷時に不安定になる余地がある。Event / Barrier と完了記録に置換し、完了順と返却順を両方確認する。

5. 低・確度高: `tests/test_render_parts.py:301-320,327-332` は同梱フォントに固定した完全一致の画像比較で、既存画素の変化は守るが、実際の日本語フォントの字欠けや OS ごとの字形・クリッピングを保証しない。固定フォントの一致検証は残し、実使用フォントが利用できる環境では日本語文字の矩形・はみ出しを別途検証する。Pillow の異なる版での完全一致には差異の可能性があり未検証。

6. 低・確度高: `tests/test_gemini.py:484-505` は子孫が遅延して実行したかを 1.5 秒待ってファイル不存在で確認する。子孫が極端に遅くまだ開始していない場合も同じ結果となる。開始・終了を観測可能な同期手段を使い、プロセス終了の確認と外部 `open` の不実行を独立に確認する。実際の不安定化は未再現。

## 最小限の補強方針

表示ルールは `render` の既存入口、取得から保存・推薦への受け渡しは CLI の 1 周入口を使用する。値の判定は純粋な関数の単体テストに置き、HTTP・鍵管理・プロセス・USB は境界で偽物にする。統合試験は実パーサと実保存を通し、外部依存だけを差し替える。実行は既存の pytest 入口で関連ファイルから開始し、全件は親が担当する。端末・OS 認証・実 API・ネットワーク・実 USB はこれらで実証されない。

以下の自動棚卸しでは `assert` 列はその関数内の構文上の行番号、`置換` は monkeypatch / patch / mock 呼び出しがあるテスト関数の数、引数は名前であり、直接 fixture とは限らない。`assert` がない関数でも例外検証やヘルパー内部の検証があり得る。各ファイルの「限界」は静的な置換・入口に基づく確認範囲で、欠落の完全な証明ではない。

## ファイル別棚卸し

### tests/conftest.py

テスト関数 0 件、構文上の assert 0 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.accounts, quotacanvas.platform_support。
直接呼び出し例: 共通 fixture が各テストへ自動適用される。
定義 fixture: _reset_security_keychain_state:7, _no_real_grok_login:25, _no_real_devin_free_limit:31, _no_real_opencode_free_limit:37, _no_real_gemini_login:44, _no_real_agy:56, _no_mac_power:66, _japanese_ui:76, _no_real_routing_environment:86, _no_real_api_credentials:96, mocked_keychain_transport:127, _no_real_opencode_login:142, _no_real_commandcode_login:152, _no_real_devin_login:162, _no_real_opendesign_login:174, _no_real_detect_cache:181, _no_real_muse_cache:191, _no_real_app_state:201, _no_real_service_status:213。
確認範囲・限界: 自動適用される初期化と選択的な遮断を定義する。全外部接続・全実データ領域を塞ぐ保証はない。

### tests/test_advice_last_unit.py

テスト関数 18 件、構文上の assert 49 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: i18n.set_language, i18n.current_language, text.startswith。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_5h_last_unit_spare_compact`（test_advice_last_unit.py:34、assert 行 36,38,40,41、引数 なし）
- `test_5h_last_unit_spare_normal`（test_advice_last_unit.py:44、assert 行 47,49,50、引数 なし）
- `test_5h_spare_shows_rest_and_time_to_reset`（test_advice_last_unit.py:56、assert 行 59,60,62、引数 なし）
- `test_5h_over_full_keeps_slow_down_head`（test_advice_last_unit.py:66、assert 行 69,70,72、引数 なし）
- `test_5h_tight_and_on_track_heads`（test_advice_last_unit.py:76、assert 行 81,82、引数 なし）
- `test_5h_bedtime_deadline_shows_until_bed`（test_advice_last_unit.py:85、assert 行 94,96、引数 なし）
- `test_5h_bedtime_over_keeps_heads`（test_advice_last_unit.py:100、assert 行 103,105,107、引数 なし）
- `test_5h_bedtime_tight_keeps_heads`（test_advice_last_unit.py:111、assert 行 113,115,117、引数 なし）
- `test_weekly_keeps_per_day_allowance_wording`（test_advice_last_unit.py:124、assert 行 126,127,128,131,132,133、引数 なし）
- `test_weekly_last_unit_compact`（test_advice_last_unit.py:140、assert 行 142,144,146、引数 なし）
- `test_weekly_last_unit_normal`（test_advice_last_unit.py:149、assert 行 152,154、引数 なし）
- `test_5h_last_unit_wording_per_status`（test_advice_last_unit.py:168、assert 行 170,171,172、引数 used, compact_expected, normal_expected）
- `test_spare_forecast_in_english`（test_advice_last_unit.py:175、assert 行 181、引数 なし）
- `test_weekly_over_compact_omits_badge_word`（test_advice_last_unit.py:186、assert 行 189,191,192,193、引数 なし）
- `test_over_without_allowance_omits_badge_word`（test_advice_last_unit.py:200、assert 行 213,214、引数 lang, expected_compact, expected_full）
- `test_over_compact_english_omits_badge_word`（test_advice_last_unit.py:224、assert 行 231,232、引数 used, resets_in, length, expected）
- `test_tight_compact_omits_badge_word`（test_advice_last_unit.py:246、assert 行 253,254、引数 lang, used, resets_in, length, expected）
- `test_tight_compact_without_tail_uses_non_badge_wording`（test_advice_last_unit.py:262、assert 行 273、引数 lang, expected）

### tests/test_api_accounts.py

テスト関数 15 件、構文上の assert 73 件、置換呼び出しを直接含む関数 7 件。
入口・依存: quotacanvas, quotacanvas.accounts, quotacanvas.config, quotacanvas.history, quotacanvas.models, quotacanvas.notifications, quotacanvas.platform_support, quotacanvas.render, quotacanvas.status。
直接呼び出し例: poller.fetch, glm.fetch_reset_credits, subprocess.CompletedProcess, tokens.index, gate.evaluate, result.worker, cfg.providers.windows_for, capsys.readouterr, cli._cmd_set_key, providers.fetch_all, keychain.read, cli.Poller。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_account_config_roundtrip`（test_api_accounts.py:36、assert 行 46,47,48,49,50,52,54、引数 tmp_path）
- `test_account_label_is_not_configurable`（test_api_accounts.py:57、assert 行 59,60,61、引数 caplog）
- `test_invalid_account_names`（test_api_accounts.py:66、assert 行 67、引数 name）
- `test_no_accounts_on_other_provider_types`（test_api_accounts.py:73、assert 行 74、引数 provider）
- `test_duplicates_rejected_in_toml_and_cli_json`（test_api_accounts.py:79、assert 行 86,87、引数 tmp_path, monkeypatch, capsys、置換あり）
- `test_keychain_accounts_roundtrip_and_cooldown`（test_api_accounts.py:90、assert 行 96,101,105,121,122,123,126,127,128,129,130,131、引数 monkeypatch, capsys, mocked_keychain_transport、置換あり）
- `test_unmocked_api_provider_credentials_never_reach_keychain_or_network`（test_api_accounts.py:135、assert 行 146,147,148,150、引数 pid, monkeypatch、置換あり）
- `test_poller_fetches_all_eight_account_types_in_parallel`（test_api_accounts.py:153、assert 行 160,201,202,212,213,215,216,217,219,220,221、引数 tmp_path, monkeypatch、置換あり）
- `test_default_and_extra_do_not_share_credentials_or_backoff`（test_api_accounts.py:224、assert 行 232,233,237,253,254、引数 tmp_path, monkeypatch、置換あり）
- `test_glm_accounts_keep_separate_reset_credit_caches`（test_api_accounts.py:257、assert 行 272、引数 monkeypatch、置換あり）
- `test_commandcode_account_relogin_clears_only_its_cache`（test_api_accounts.py:275、assert 行 289,290、引数 monkeypatch、置換あり）
- `test_status_and_layout_keep_account_ids_and_inherited_colors`（test_api_accounts.py:293、assert 行 306,308,309,311,312,313,314,316,317,318,319,320,321,322、引数 tmp_path）
- `test_error_providers_matches_exact_ids_after_legacy_base_id_normalization`（test_api_accounts.py:325、assert 行 329、引数 なし）
- `test_routing_requires_explicit_account_and_isolates_errors`（test_api_accounts.py:332、assert 行 341,343,344,347,348,351,352、引数 なし）
- `test_menu_bar_planner_ignores_account_cards_and_credits`（test_api_accounts.py:355、assert 行 363,364、引数 なし）

### tests/test_app_watchdog.py

テスト関数 12 件、構文上の assert 15 件、置換呼び出しを直接含む関数 11 件。
入口・依存: quotacanvas。
直接呼び出し例: app_watchdog.check, bundle.mkdir, (tmp_path / 'app-state.json').write_text, calls.append, blocker.write_text, mark.exists, (blocker / 'app-relaunch-at').exists, caplog.at_level。
定義 fixture: _watchdog_env:23, calls:33。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_not_macos_does_nothing`（test_app_watchdog.py:67、assert 行 72、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_missing_file_and_broken_json_do_not_raise`（test_app_watchdog.py:75、assert 行 81、引数 tmp_path, monkeypatch, calls）
- `test_user_quit_true_does_not_relaunch`（test_app_watchdog.py:84、assert 行 88、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_alive_app_process_does_not_relaunch`（test_app_watchdog.py:91、assert 行 95,96、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_dead_pid_relaunches`（test_app_watchdog.py:99、assert 行 105、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_pid_reused_by_other_process_relaunches`（test_app_watchdog.py:108、assert 行 122、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_relaunch_rate_limited`（test_app_watchdog.py:125、assert 行 132,134、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_relaunch_rate_limited_when_marker_cannot_be_written`（test_app_watchdog.py:137、assert 行 149,150、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_marker_failure_retries_after_interval`（test_app_watchdog.py:153、assert 行 168、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_bad_bundle_path_does_not_relaunch`（test_app_watchdog.py:171、assert 行 177、引数 tmp_path, monkeypatch, calls、置換あり）
- `test_open_failure_logs_warning_and_does_not_raise`（test_app_watchdog.py:180、assert 行 195、引数 tmp_path, monkeypatch, calls, caplog、置換あり）
- `test_ps_failure_counts_as_alive`（test_app_watchdog.py:198、assert 行 213、引数 tmp_path, monkeypatch, calls、置換あり）

### tests/test_balance_providers.py

テスト関数 22 件、構文上の assert 64 件、置換呼び出しを直接含む関数 11 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.history, quotacanvas.i18n, quotacanvas.lastgood, quotacanvas.models, quotacanvas.providers, quotacanvas.render, quotacanvas.status。
直接呼び出し例: openrouter.parse_key, module.detect, openrouter.fetch, deepseek.parse_balance, NOW.isoformat, texts.append, openrouter.parse_credits, module.fetch, store.set, text.append, calls.clear, calls.append。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_openrouter_window`（test_balance_providers.py:33、assert 行 36,38,39,40、引数 period, reset, length）
- `test_openrouter_missing_limit_and_remaining`（test_balance_providers.py:43、assert 行 45,47,49,50,51,52、引数 なし）
- `test_detect_and_fetch`（test_balance_providers.py:60、assert 行 63,65,72,73,74,76,79、引数 monkeypatch, module, env, url, payload、置換あり）
- `test_credits_forbidden_keeps_key_result`（test_balance_providers.py:82、assert 行 91,92、引数 monkeypatch, caplog、置換あり）
- `test_deepseek_and_kimi_balance`（test_balance_providers.py:95、assert 行 96,97,98,99、引数 なし）
- `test_bad_responses`（test_balance_providers.py:110、assert 行 113、引数 fn, data）
- `test_balance_display_status_lastgood_and_routing`（test_balance_providers.py:116、assert 行 120,121,129,131,132,133,136,137,138、引数 tmp_path, monkeypatch、置換あり）
- `test_routing_explicit_workers_ignore_balance_providers`（test_balance_providers.py:141、assert 行 148,149、引数 なし）
- `test_set_key`（test_balance_providers.py:153、assert 行 159,160,161、引数 monkeypatch, capsys, pid、置換あり）
- `test_openrouter_balance_and_window_render`（test_balance_providers.py:164、assert 行 176,177、引数 tmp_path, monkeypatch、置換あり）
- `test_stale_insufficient_balance_is_visible`（test_balance_providers.py:180、assert 行 196,198,199、引数 tmp_path, monkeypatch、置換あり）
- `test_openrouter_nonrecurring_limit_is_balance`（test_balance_providers.py:203、assert 行 205,206、引数 period）
- `test_openrouter_monthly_actual_calendar_length`（test_balance_providers.py:210、assert 行 214,215、引数 year, month, days）
- `test_openrouter_credits_transport_failure_logs_once_and_keeps_usage`（test_balance_providers.py:218、assert 行 229,230,231、引数 monkeypatch, caplog、置換あり）
- `test_openrouter_key_balance_and_credits_are_both_kept`（test_balance_providers.py:234、assert 行 238、引数 monkeypatch、置換あり）
- `test_key_balance_label_in_status_and_render`（test_balance_providers.py:246、assert 行 258,259、引数 tmp_path, monkeypatch, data, label, amount、置換あり）
- `test_window_renders_advice_and_balance`（test_balance_providers.py:263、assert 行 278,279、引数 tmp_path, monkeypatch, size、置換あり）
- `test_lastgood_skips_only_broken_balances`（test_balance_providers.py:282、assert 行 289,290、引数 tmp_path）
- `test_example_config_registers_services`（test_balance_providers.py:293、assert 行 297、引数 なし）
- `test_window_advice_and_balance_fit_four_columns`（test_balance_providers.py:301、assert 行 322,323、引数 tmp_path, monkeypatch, size、置換あり）
- `test_missing_key_providers_do_not_render_errors`（test_balance_providers.py:327、assert 行 330、引数 tmp_path, pid）
- `test_openrouter_labels_follow_english_locale`（test_balance_providers.py:333、assert 行 336,337,338、引数 なし）

### tests/test_base.py

テスト関数 13 件、構文上の assert 31 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.keychain, quotacanvas.providers。
直接呼び出し例: _base.describe_error, urllib.error.URLError, _base._short_reason, _base.classify_error, _base._classify, dataclasses.replace, providers.fetch_all, ssl.SSLCertVerificationError, providers.ProviderUsage, socket.timeout, socket.gaierror, _base.CredentialError。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_describe_error_prefixes_kind`（test_base.py:55、assert 行 56,57、引数 exc, kind, text）
- `test_credential_error_is_unconfigured`（test_base.py:60、assert 行 62,63、引数 なし）
- `test_keychain_error_is_relogin`（test_base.py:66、assert 行 68、引数 なし）
- `test_short_reason_keeps_bare_text_for_compatibility`（test_base.py:71、assert 行 73,74,75,76、引数 なし）
- `test_classify_error_round_trips`（test_base.py:94、assert 行 95、引数 text, expected）
- `test_classify_error_unknown_is_none`（test_base.py:99、assert 行 100、引数 text）
- `test_classified_error_is_transported_in_provider_usage`（test_base.py:103、assert 行 113,114,115、引数 monkeypatch、置換あり）
- `test_fetch_all_sets_error_kind_for_each_failure`（test_base.py:118、assert 行 138,139、引数 monkeypatch、置換あり）
- `test_second_connection_reset_failure_is_transient`（test_base.py:142、assert 行 164,165,166,167、引数 monkeypatch、置換あり）
- `test_provider_usage_error_kind_is_additive_in_status`（test_base.py:170、assert 行 179,183,184、引数 tmp_path）
- `test_provider_usage_keeps_positional_arguments`（test_base.py:187、assert 行 194,195,196,197、引数 なし）
- `test_describe_error_never_leaks_headers_or_tokens`（test_base.py:200、assert 行 206,207、引数 なし）
- `test_network_error_text_does_not_leak_reason_detail`（test_base.py:210、assert 行 213,214、引数 なし）

### tests/test_base_retry.py

テスト関数 15 件、構文上の assert 37 件、置換呼び出しを直接含む関数 15 件。
入口・依存: quotacanvas.providers。
直接呼び出し例: _base.http_get_json, urllib.error.URLError, _base.http_post_json, socket.timeout, socket.gaierror, _base._ReadTimeout, future.strftime, _base._utc_now, _base.timedelta, seen.append。
定義 fixture: sleeps:41。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_transient_5xx_is_retried_once_then_succeeds`（test_base_retry.py:68、assert 行 70,71,72、引数 monkeypatch, sleeps, code、置換あり）
- `test_other_statuses_are_not_retried`（test_base_retry.py:76、assert 行 80,81、引数 monkeypatch, sleeps, code、置換あり）
- `test_second_transient_failure_propagates`（test_base_retry.py:84、assert 行 88,89,90、引数 monkeypatch, sleeps、置換あり）
- `test_connection_failures_are_retried_once`（test_base_retry.py:101、assert 行 103,104,105、引数 monkeypatch, sleeps, exc、置換あり）
- `test_non_connection_errors_are_not_retried`（test_base_retry.py:112、assert 行 116,117、引数 monkeypatch, sleeps, exc、置換あり）
- `test_post_is_retried_too`（test_base_retry.py:120、assert 行 122,123,124、引数 monkeypatch, sleeps、置換あり）
- `test_body_read_failure_is_not_retried`（test_base_retry.py:127、assert 行 137,138、引数 monkeypatch, sleeps、置換あり）
- `test_read_timeout_raised_by_open_is_not_retried`（test_base_retry.py:141、assert 行 147,148、引数 monkeypatch, sleeps、置換あり）
- `test_retry_after_seconds_is_respected`（test_base_retry.py:153、assert 行 155,156、引数 monkeypatch, sleeps、置換あり）
- `test_retry_after_is_clamped`（test_base_retry.py:164、assert 行 167、引数 monkeypatch, sleeps, raw, expected、置換あり）
- `test_retry_after_http_date_is_parsed`（test_base_retry.py:170、assert 行 175、引数 monkeypatch, sleeps、置換あり）
- `test_broken_retry_after_falls_back_to_default`（test_base_retry.py:179、assert 行 182、引数 monkeypatch, sleeps, raw、置換あり）
- `test_independent_job_retries_even_after_another_job_retried`（test_base_retry.py:187、assert 行 197,198,199,200,201、引数 monkeypatch, sleeps、置換あり）
- `test_post_with_different_bodies_are_retried_independently`（test_base_retry.py:204、assert 行 215,216,217,218、引数 monkeypatch, sleeps、置換あり）
- `test_plain_success_does_not_sleep`（test_base_retry.py:221、assert 行 223,224,225、引数 monkeypatch, sleeps、置換あり）

### tests/test_bundle_environment.py

テスト関数 3 件、構文上の assert 4 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas, turzx。
直接呼び出し例: cli._find_example_file, screen._backend, config.write_text, config.unlink, seen.append。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_example_config_override_takes_priority`（test_bundle_environment.py:9、assert 行 13,15、引数 monkeypatch, tmp_path、置換あり）
- `test_libusb_override_takes_priority`（test_bundle_environment.py:18、assert 行 26,27、引数 monkeypatch、置換あり）
- `test_libusb_override_failure_is_explicit`（test_bundle_environment.py:30、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）

### tests/test_calendar.py

テスト関数 47 件、構文上の assert 91 件、置換呼び出しを直接含む関数 2 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.i18n, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: i18n.t, img.load, err.tobytes, drawn.count, ImageDraw.Draw, Image.new, cards.append, cal.monthrange, resets.astimezone(ZoneInfo('Asia/Tokyo')).date, resets.astimezone, dt.astimezone, [r[1] for r in texts].count。
定義 fixture: _fixed_local_tz:27。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_weekday_columns_sunday_start`（test_calendar.py:41、assert 行 43、引数 なし）
- `test_weekday_columns_monday_start`（test_calendar.py:47、assert 行 48、引数 なし）
- `test_weekday_column_sunday_start`（test_calendar.py:52、assert 行 54,56、引数 なし）
- `test_weekday_column_monday_start`（test_calendar.py:59、assert 行 61,62、引数 なし）
- `test_weekday_column_matches_weekday_columns`（test_calendar.py:65、assert 行 71、引数 なし）
- `test_month_weeks_october_2026_sunday`（test_calendar.py:78、assert 行 81,82,84,86、引数 なし）
- `test_month_weeks_october_2026_monday`（test_calendar.py:89、assert 行 92,93,94、引数 なし）
- `test_month_weeks_february_2026_28_days`（test_calendar.py:97、assert 行 100,101,102、引数 なし）
- `test_month_weeks_feb_2021_28_days_monday`（test_calendar.py:105、assert 行 108,109、引数 なし）
- `test_month_weeks_31_day_month_spans_6_rows`（test_calendar.py:112、assert 行 116,117,120、引数 なし）
- `test_month_weeks_day_counts`（test_calendar.py:127、assert 行 131,132,133,139、引数 year, month, week_start）
- `test_calendar_marks_weekly_window_marks_every_matching_day`（test_calendar.py:151、assert 行 157、引数 なし）
- `test_calendar_marks_marks_the_day_of_reset_in_past`（test_calendar.py:161、assert 行 166、引数 なし）
- `test_calendar_marks_excludes_short_windows`（test_calendar.py:169、assert 行 173、引数 なし）
- `test_calendar_marks_excludes_daily_windows`（test_calendar.py:176、assert 行 180、引数 なし）
- `test_calendar_marks_excludes_unknown_reset`（test_calendar.py:183、assert 行 187、引数 なし）
- `test_calendar_marks_excludes_fetch_failed_cards`（test_calendar.py:190、assert 行 196、引数 なし）
- `test_calendar_marks_merges_same_service_windows`（test_calendar.py:199、assert 行 206,207,208、引数 なし）
- `test_calendar_marks_keeps_cards_order_and_names`（test_calendar.py:211、assert 行 216、引数 なし）
- `test_calendar_marks_local_dates_across_month_boundaries`（test_calendar.py:220、assert 行 225、引数 なし）
- `test_calendar_marks_local_timezone_conversion`（test_calendar.py:228、assert 行 234、引数 なし）
- `test_calendar_marks_dst_boundary_uses_real_intervals`（test_calendar.py:237、assert 行 249、引数 monkeypatch、置換あり）
- `test_calendar_marks_stay_inside_requested_month`（test_calendar.py:252、assert 行 259,260、引数 なし）
- `test_config_week_start_default`（test_calendar.py:273、assert 行 275、引数 tmp_path）
- `test_config_week_start_accepts_both_values`（test_calendar.py:278、assert 行 281、引数 tmp_path）
- `test_config_week_start_invalid_value_raises`（test_calendar.py:284、assert 行 289、引数 tmp_path）
- `test_config_week_start_roundtrips_through_dict`（test_calendar.py:292、assert 行 297,298、引数 tmp_path）
- `test_config_week_start_in_template`（test_calendar.py:301、assert 行 304、引数 なし）
- `test_config_accepts_calendar_panel_large`（test_calendar.py:310、assert 行 314,315、引数 tmp_path）
- `test_config_accepts_calendar_panel_small`（test_calendar.py:318、assert 行 322,323、引数 tmp_path）
- `test_config_calendar_panel_ignores_subs`（test_calendar.py:326、assert 行 337,338,340、引数 tmp_path）
- `test_render_calendar_large_and_small`（test_calendar.py:373、assert 行 382,385,386,389,390,396、引数 monkeypatch）
- `test_render_calendar_in_five_columns`（test_calendar.py:399、assert 行 417,434、引数 monkeypatch、置換あり）
- `test_render_calendar_with_monday_start`（test_calendar.py:437、assert 行 455,460,464,465,468,469,470、引数 monkeypatch）
- `test_render_rejects_invalid_week_start`（test_calendar.py:474、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_render_monday_start_changes_pixels`（test_calendar.py:481、assert 行 487、引数 なし）
- `test_render_calendar_only_with_no_windows_marked`（test_calendar.py:490、assert 行 500,502,503,509,513,514、引数 monkeypatch）
- `test_calendar_header_gap_large`（test_calendar.py:556、assert 行 566,567、引数 monkeypatch）
- `test_calendar_header_gap_small`（test_calendar.py:570、assert 行 580,581、引数 monkeypatch）
- `test_calendar_mark_dot_size_large`（test_calendar.py:596、assert 行 606、引数 なし）
- `test_calendar_mark_dot_size_small`（test_calendar.py:609、assert 行 624、引数 なし）
- `test_calendar_shows_all_services_on_same_day_large`（test_calendar.py:655、assert 行 670、引数 なし）
- `test_calendar_shows_all_services_on_same_day_small`（test_calendar.py:673、assert 行 685、引数 なし）
- `test_render_layout_calendar_subs_not_reserved`（test_calendar.py:688、assert 行 705、引数 tmp_path）
- `test_render_frame_empty_cards_with_calendar_layout`（test_calendar.py:709、assert 行 717,719,720,724、引数 なし）
- `test_calendar_four_services_same_day_large`（test_calendar.py:727、assert 行 744、引数 なし）
- `test_calendar_four_services_same_day_small`（test_calendar.py:747、assert 行 762、引数 なし）

### tests/test_claude_hardening.py

テスト関数 8 件、構文上の assert 36 件、置換呼び出しを直接含む関数 7 件。
入口・依存: quotacanvas.providers。
直接呼び出し例: claude._refresh_via_cli, stat.S_IMODE, os.stat, private_home.mkdir, target.mkdir, private_home.chmod, os.getuid, project_dirs.append, os.listdir, killed.append, private_home.parent.mkdir, private_home.symlink_to。
定義 fixture: private_home:18, fake_exec_stop:24。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_refresh_uses_private_empty_project_directory_and_cleans_up`（test_claude_hardening.py:37、assert 行 59,60,61,62,63,74,75,76,77,78,79、引数 monkeypatch, private_home, outcome、置換あり）
- `test_mkdtemp_failure_is_a_launch_failure`（test_claude_hardening.py:82、assert 行 97,98、引数 monkeypatch、置換あり）
- `test_symlink_cache_base_prevents_launch`（test_claude_hardening.py:101、assert 行 113,114、引数 monkeypatch, private_home、置換あり）
- `test_existing_cache_base_is_restricted_to_0700`（test_claude_hardening.py:118、assert 行 134,139,140、引数 monkeypatch, private_home, old_mode、置換あり）
- `test_chmod_failure_prevents_launch`（test_claude_hardening.py:143、assert 行 158,159,160、引数 monkeypatch, private_home, caplog、置換あり）
- `test_stale_refresh_directories_are_selected_before_launch`（test_claude_hardening.py:163、assert 行 200,201,202,203,204,205,206,211、引数 monkeypatch, private_home, tmp_path、置換あり）
- `test_foreign_owned_cache_base_prevents_launch`（test_claude_hardening.py:214、assert 行 232,233、引数 monkeypatch, private_home、置換あり）
- `test_weekly_scoped_name_removes_unicode_controls_from_id_and_label`（test_claude_hardening.py:236、assert 行 246,247,248,249,251、引数 なし）

### tests/test_claude_keychain_guard.py

テスト関数 18 件、構文上の assert 60 件、置換呼び出しを直接含む関数 9 件。
入口・依存: quotacanvas.i18n, quotacanvas.platform_support, quotacanvas.providers。
直接呼び出し例: claude.read_claude_credentials, security.blocked_kind, clock.advance, subprocess.TimeoutExpired, claude._refresh_via_cli, security.note_failure, claude._spawn_refresh_thread, types.SimpleNamespace, claude._keychain_off_limits, claude.detect, claude.fetch, clock.sleep_suspend。
定義 fixture: _reset_state:95, clock:108。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_disable_switch_never_calls_security`（test_claude_keychain_guard.py:118、assert 行 126,127,128、引数 monkeypatch, clock, value、置換あり）
- `test_disable_switch_makes_detect_undetected`（test_claude_keychain_guard.py:131、assert 行 137,138,139、引数 monkeypatch, clock、置換あり）
- `test_disable_switch_fails_fetch_without_network`（test_claude_keychain_guard.py:142、assert 行 152,153、引数 monkeypatch, clock、置換あり）
- `test_non_switch_values_still_read_the_keychain`（test_claude_keychain_guard.py:157、assert 行 163,164,165,167、引数 monkeypatch, clock, value、置換あり）
- `test_timeout_cools_down_for_six_hours_then_retries`（test_claude_keychain_guard.py:172、assert 行 178,179,180,182,188,192,193,194、引数 monkeypatch, clock）
- `test_cooldown_follows_wall_clock_across_sleep`（test_claude_keychain_guard.py:197、assert 行 209,210、引数 monkeypatch, clock）
- `test_cooldown_does_not_expire_by_monotonic`（test_claude_keychain_guard.py:213、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, clock）
- `test_security_unavailable_cools_down`（test_claude_keychain_guard.py:224、assert 行 229,230,231,232,236,237、引数 monkeypatch, clock）
- `test_denied_or_failed_read_cools_down`（test_claude_keychain_guard.py:241、assert 行 248,249,253,254、引数 monkeypatch, clock, returncode）
- `test_missing_item_is_not_cooled_down`（test_claude_keychain_guard.py:257、assert 行 264,266,267、引数 monkeypatch, clock）
- `test_success_after_cooldown_clears_state_and_reads_again`（test_claude_keychain_guard.py:270、assert 行 278,279,280,281、引数 monkeypatch, clock）
- `test_success_clears_cooldown_recorded_by_another_thread`（test_claude_keychain_guard.py:284、assert 行 294,295,296、引数 monkeypatch, clock）
- `test_cooldown_does_not_hide_malformed_payload_errors`（test_claude_keychain_guard.py:299、assert 行 306,307,309,310、引数 monkeypatch, clock）
- `test_refresh_is_skipped_while_keychain_is_off_limits`（test_claude_keychain_guard.py:316、assert 行 326,327,328、引数 monkeypatch, clock, switch、置換あり）
- `test_refresh_starts_again_after_cooldown_expires`（test_claude_keychain_guard.py:331、assert 行 335,336,342,343,344,346、引数 monkeypatch, clock、置換あり）
- `test_expiry_read_failure_prevents_cli_launch`（test_claude_keychain_guard.py:349、assert 行 359,360、引数 monkeypatch, clock、置換あり）
- `test_switch_turned_on_after_expiry_read_prevents_cli_launch`（test_claude_keychain_guard.py:363、assert 行 378、引数 monkeypatch, clock、置換あり）
- `test_cli_refresh_runs_when_keychain_is_readable`（test_claude_keychain_guard.py:381、assert 行 389,390、引数 monkeypatch, clock、置換あり）

### tests/test_claude_pty_screen.py

テスト関数 26 件、構文上の assert 59 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas.providers, quotacanvas.providers._pty_screen。
直接呼び出し例: session.confirm_enter, screen.lines, screen.feed, 'あ'.encode, os.write, select.select, '\x1b[2;3Hあ'.encode, session.settle, os.read, os.close, os.open。
定義 fixture: session:234。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_wide_characters_take_two_columns_and_wrap`（test_claude_pty_screen.py:30、assert 行 33,34,35、引数 なし）
- `test_wide_character_at_last_column_moves_to_next_line`（test_claude_pty_screen.py:38、assert 行 41、引数 なし）
- `test_wrap_is_pending_until_next_character`（test_claude_pty_screen.py:44、assert 行 47,49、引数 なし）
- `test_overwriting_half_of_wide_character_breaks_it`（test_claude_pty_screen.py:52、assert 行 56、引数 なし）
- `test_split_input_is_reassembled`（test_claude_pty_screen.py:59、assert 行 64、引数 なし）
- `test_uncertain_width_marks_rest_of_line_until_absolute_move`（test_claude_pty_screen.py:69、assert 行 73,74,75、引数 なし）
- `test_erase_after_uncertain_width_makes_line_uncertain`（test_claude_pty_screen.py:78、assert 行 81、引数 なし）
- `test_line_end_after_uncertain_width_doubts_whole_screen_until_cleared`（test_claude_pty_screen.py:84、assert 行 87,89、引数 なし）
- `test_composed_characters_make_width_uncertain`（test_claude_pty_screen.py:99、assert 行 102,103、引数 text）
- `test_plain_emoji_keeps_two_certain_columns`（test_claude_pty_screen.py:106、assert 行 109、引数 なし）
- `test_character_after_zwj_widens_possible_drift`（test_claude_pty_screen.py:112、assert 行 115、引数 なし）
- `test_emoji_modifier_reaching_line_end_doubts_whole_screen`（test_claude_pty_screen.py:118、assert 行 121、引数 なし）
- `test_pending_while_control_or_utf8_is_incomplete`（test_claude_pty_screen.py:133、assert 行 136,138、引数 head, rest）
- `test_synchronized_output_is_pending_until_closed`（test_claude_pty_screen.py:141、assert 行 145,146,148,150,152、引数 なし）
- `test_cursor_position_query_is_answered_from_screen`（test_claude_pty_screen.py:157、assert 行 159,160、引数 なし）
- `test_scroll_region_and_line_delete`（test_claude_pty_screen.py:163、assert 行 166,168、引数 なし）
- `test_alternate_screen_restores_main_screen_and_cursor`（test_claude_pty_screen.py:171、assert 行 174,176、引数 なし）
- `test_inert_controls_are_accepted`（test_claude_pty_screen.py:187、assert 行 190、引数 data）
- `test_unknown_controls_are_recorded`（test_claude_pty_screen.py:210、assert 行 213、引数 data）
- `test_unknown_reason_does_not_include_screen_text`（test_claude_pty_screen.py:216、assert 行 219,222,225,228、引数 なし）
- `test_confirm_enter_reads_pending_output_before_judging`（test_claude_pty_screen.py:260、assert 行 263,265,266,268,269、引数 session）
- `test_confirm_enter_refuses_after_late_output`（test_claude_pty_screen.py:279、assert 行 283,284、引数 session, later）
- `test_confirm_enter_holds_while_output_is_incomplete`（test_claude_pty_screen.py:291、assert 行 295,296,297,299,300,301、引数 session, partial, rest）
- `test_confirm_enter_holds_while_synchronized_output_is_open`（test_claude_pty_screen.py:304、assert 行 306,307,308,310,311、引数 session）
- `test_cursor_query_is_answered_through_pty`（test_claude_pty_screen.py:314、assert 行 316,317、引数 session）
- `test_closed_pty_refuses_enter`（test_claude_pty_screen.py:320、assert 行 325、引数 session）

### tests/test_claude_refresh.py

テスト関数 32 件、構文上の assert 130 件、置換呼び出しを直接含む関数 14 件。
入口・依存: quotacanvas, quotacanvas.providers。
直接呼び出し例: claude._refresh_via_cli, claude.set_token_refresh, claude.fetch, stopped.append, clock.advance, claude._spawn_refresh_thread, claude._kill_running_child, claude._refresh_worker, i18n.set_language, claude._read_keychain_payload, thread.join, stat.S_IMODE。
定義 fixture: clock:116, _reset_state:123, run_exec_mode:137, _fake_claude_path:144, requested_refresh:151, sync_refresh:159, fake_process:223。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_set_token_refresh_rejects_unknown`（test_claude_refresh.py:305、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_off_never_calls_cli_and_asks_manual_launch`（test_claude_refresh.py:312、assert 行 322,325,327,328,329、引数 monkeypatch, clock, sync_refresh）
- `test_off_fetches_even_when_expiry_is_near`（test_claude_refresh.py:332、assert 行 341,342,343,344、引数 monkeypatch, clock, sync_refresh）
- `test_off_401_message_english`（test_claude_refresh.py:347、assert 行 360、引数 monkeypatch, clock, sync_refresh）
- `test_fetch_near_expiry_starts_refresh_without_blocking`（test_claude_refresh.py:367、assert 行 379,380,381,382,383,384,386、引数 monkeypatch, clock, sync_refresh, requested_refresh）
- `test_fetch_401_starts_refresh_and_reports_auto_refresh`（test_claude_refresh.py:389、assert 行 402,403,404,405,406、引数 monkeypatch, clock, sync_refresh, requested_refresh）
- `test_refresh_success_requires_expiry_advance`（test_claude_refresh.py:409、assert 行 418,419,420,421,424,425、引数 monkeypatch, clock, requested_refresh）
- `test_refresh_unadvanced_retries_soon_up_to_limit`（test_claude_refresh.py:428、assert 行 435,436,442,443,449,450、引数 monkeypatch, clock）
- `test_external_relogin_resets_soon_retries`（test_claude_refresh.py:466、assert 行 474,479、引数 monkeypatch, clock、置換あり）
- `test_refresh_nonzero_exit_fails`（test_claude_refresh.py:482、assert 行 486,487,488、引数 monkeypatch, clock）
- `test_popen_failure_does_not_start_cooldown`（test_claude_refresh.py:491、assert 行 498,499,500,501、引数 monkeypatch, clock）
- `test_timeout_stops_process_group`（test_claude_refresh.py:504、assert 行 509,510,511,512,513、引数 monkeypatch, clock, fake_process）
- `test_normal_exit_also_stops_leftover_descendants`（test_claude_refresh.py:516、assert 行 522,523,524、引数 monkeypatch, clock, fake_process）
- `test_timeout_keeps_child_when_stop_group_cannot_confirm`（test_claude_refresh.py:527、assert 行 535,536,537,538、引数 monkeypatch, clock）
- `test_off_during_exec_wait_leaves_reaping_to_stop_group`（test_claude_refresh.py:541、assert 行 552,559,560,561,562、引数 monkeypatch, clock, fake_process、置換あり）
- `test_off_between_launch_and_tracking_stops_new_child_at_once`（test_claude_refresh.py:566、assert 行 581,586,588,589,590、引数 monkeypatch, clock, fake_process, killable、置換あり）
- `test_off_switch_is_serialized_with_tracking_and_stops_outside_lock`（test_claude_refresh.py:593、assert 行 612,615,616,617,618、引数 monkeypatch、置換あり）
- `test_next_refresh_skips_launch_while_previous_child_alive`（test_claude_refresh.py:621、assert 行 627,628,632,633,634,635、引数 monkeypatch, clock, caplog）
- `test_off_retries_stop_until_child_is_gone`（test_claude_refresh.py:638、assert 行 650,651,660,661、引数 monkeypatch, clock、置換あり）
- `test_launch_env_is_restricted_and_args_match`（test_claude_refresh.py:664、assert 行 678,683,686,691,692,694,695,696,697,699,700,701,702,703,704、引数 monkeypatch, clock, tmp_path、置換あり）
- `test_success_starts_cooldown`（test_claude_refresh.py:707、assert 行 713,714,715,716、引数 monkeypatch, clock）
- `test_claude_not_found_returns_false_without_cooldown`（test_claude_refresh.py:719、assert 行 729,730,731,732,733、引数 monkeypatch, clock, tmp_path、置換あり）
- `test_spawn_runs_at_most_one_thread`（test_claude_refresh.py:738、assert 行 751,752,753,757,758、引数 monkeypatch、置換あり）
- `test_spawn_does_nothing_when_off`（test_claude_refresh.py:762、assert 行 765、引数 monkeypatch、置換あり）
- `test_worker_skips_when_mode_turned_off`（test_claude_refresh.py:768、assert 行 774、引数 monkeypatch, clock）
- `test_unset_mode_waits_for_run`（test_claude_refresh.py:779、assert 行 790,791,792,793、引数 monkeypatch, clock, sync_refresh、置換あり）
- `test_atexit_register_is_executed_on_import`（test_claude_refresh.py:798、assert 行 805,807,808、引数 なし）
- `test_kill_running_child_via_atexit_handler`（test_claude_refresh.py:811、assert 行 825,826,828、引数 monkeypatch, clock、置換あり）
- `test_set_token_refresh_off_kills_running_child`（test_claude_refresh.py:831、assert 行 840,841、引数 monkeypatch, clock、置換あり）
- `test_set_token_refresh_off_confirms_finished_child_group`（test_claude_refresh.py:844、assert 行 853,854、引数 monkeypatch, clock、置換あり）
- `test_worker_does_not_request_refresh_when_mode_turned_off`（test_claude_refresh.py:857、assert 行 871,872、引数 monkeypatch, clock, requested_refresh、置換あり）
- `test_worker_skips_wait_when_gap_already_elapsed`（test_claude_refresh.py:877、assert 行 886,887,888、引数 monkeypatch, clock, requested_refresh）

### tests/test_claude_status_touch.py

テスト関数 31 件、構文上の assert 102 件、置換呼び出しを直接含む関数 18 件。
入口・依存: quotacanvas.providers。
直接呼び出し例: claude._refresh_via_cli, fake.launches, claude.set_token_refresh, fake.records, time.monotonic, fake.typed, time.sleep, stat.S_IMODE, os.listdir, os.stat, (status / '.claude').mkdir, (status / '.claude' / 'settings.json').write_text。
定義 fixture: isolated:94。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_status_is_sent_over_pty_without_model_call`（test_claude_status_touch.py:155、assert 行 159,162,163,164,165,166,168,169,170,171,172,173,174、引数 monkeypatch, tmp_path、置換あり）
- `test_status_directory_is_emptied_before_launch`（test_claude_status_touch.py:177、assert 行 188,189,190、引数 monkeypatch, tmp_path）
- `test_symlink_status_directory_prevents_launch`（test_claude_status_touch.py:193、assert 行 200,201,202、引数 monkeypatch, tmp_path）
- `test_unadvanced_expiry_is_failure_with_short_retry`（test_claude_status_touch.py:205、assert 行 209,210,211、引数 monkeypatch, tmp_path、置換あり）
- `test_clean_exit_after_status_counts_as_completed`（test_claude_status_touch.py:214、assert 行 216、引数 monkeypatch, tmp_path）
- `test_bad_exit_is_failure`（test_claude_status_touch.py:223、assert 行 225,226,227、引数 monkeypatch, tmp_path, body）
- `test_dialog_is_escaped_never_accepted_and_never_runs_exec`（test_claude_status_touch.py:236、assert 行 241,243,245,246,248、引数 monkeypatch, tmp_path, dialog）
- `test_dialog_after_typing_blocks_enter`（test_claude_status_touch.py:252、assert 行 261,262,263、引数 monkeypatch, tmp_path, advanced）
- `test_pty_unavailable_fails_without_exec`（test_claude_status_touch.py:266、assert 行 273,274,275、引数 monkeypatch, tmp_path、置換あり）
- `test_exec_mode_skips_status`（test_claude_status_touch.py:278、assert 行 281,283、引数 monkeypatch, tmp_path）
- `test_timeout_kills_process_group`（test_claude_status_touch.py:286、assert 行 297,300,304、引数 monkeypatch, tmp_path、置換あり）
- `test_output_limit_kills_session`（test_claude_status_touch.py:307、assert 行 311,312、引数 monkeypatch, tmp_path, caplog、置換あり）
- `test_hung_exit_is_killed_after_grace`（test_claude_status_touch.py:317、assert 行 321,323、引数 monkeypatch, tmp_path、置換あり）
- `test_off_during_session_kills_child_and_does_not_fall_back`（test_claude_status_touch.py:326、assert 行 339,340、引数 monkeypatch, tmp_path、置換あり）
- `test_late_dialog_receives_neither_status_nor_enter`（test_claude_status_touch.py:346、assert 行 358,360,361、引数 monkeypatch, tmp_path, dialog、置換あり）
- `test_control_only_output_does_not_count_as_screen`（test_claude_status_touch.py:364、assert 行 370,372,373、引数 monkeypatch, tmp_path、置換あり）
- `test_enter_requires_echo_in_input_line`（test_claude_status_touch.py:382、assert 行 394,396,397、引数 monkeypatch, tmp_path, reply, advanced、置換あり）
- `test_echo_drawn_with_cursor_moves_in_box_sends_enter`（test_claude_status_touch.py:400、assert 行 411,412,413、引数 monkeypatch, tmp_path）
- `test_dialog_after_enter_succeeds_when_expiry_advanced`（test_claude_status_touch.py:416、assert 行 423,424,425,426、引数 monkeypatch, tmp_path）
- `test_exit_enter_requires_echo`（test_claude_status_touch.py:429、assert 行 435,437、引数 monkeypatch, tmp_path、置換あり）
- `test_grandchild_is_killed_after_parent_exits`（test_claude_status_touch.py:446、assert 行 456,460、引数 monkeypatch, tmp_path, ending, ok）
- `test_unconfirmed_group_stays_tracked_as_zombie_and_blocks_next_launch`（test_claude_status_touch.py:463、assert 行 473,476,477,480,481,485、引数 monkeypatch, tmp_path、置換あり）
- `test_stop_failure_exception_in_session_still_stops_group`（test_claude_status_touch.py:488、assert 行 510,514、引数 monkeypatch, tmp_path、置換あり）
- `test_unknown_control_blocks_enter`（test_claude_status_touch.py:526、assert 行 538,539,540、引数 monkeypatch, tmp_path, reply、置換あり）
- `test_redrawn_or_uncertain_echo_blocks_enter`（test_claude_status_touch.py:553、assert 行 565,566,567、引数 monkeypatch, tmp_path, reply、置換あり）
- `test_partial_control_or_utf8_at_quiet_holds_enter`（test_claude_status_touch.py:571、assert 行 584,585,586、引数 monkeypatch, tmp_path, tail、置換あり）
- `test_dialog_found_only_on_rendered_screen_blocks_enter`（test_claude_status_touch.py:589、assert 行 601,602,603、引数 monkeypatch, tmp_path）
- `test_redraw_after_quiet_waits_again_before_enter`（test_claude_status_touch.py:606、assert 行 617,618,619、引数 monkeypatch, tmp_path）
- `test_unclosed_synchronized_output_never_gets_enter`（test_claude_status_touch.py:638、assert 行 644,645,646,647、引数 monkeypatch, tmp_path, body, typed、置換あり）
- `test_closed_synchronized_output_allows_enter`（test_claude_status_touch.py:651、assert 行 654,657,658、引数 monkeypatch, tmp_path）
- `test_off_between_launch_and_tracking_stops_status_child`（test_claude_status_touch.py:663、assert 行 677,684,686,687、引数 monkeypatch, tmp_path、置換あり）

### tests/test_claude_usage.py

テスト関数 9 件、構文上の assert 18 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas.i18n, quotacanvas.models, quotacanvas.providers。
直接呼び出し例: claude.parse_claude, NOW.isoformat, claude._extra_usage_balance, claude._cloud_credits_balance, claude.fetch, claude._parse_reset_credits。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_flat_weekly_windows_preserve_newer_scoped_limits`（test_claude_usage.py:14、assert 行 34,38、引数 なし）
- `test_oauth_apps_stands_in_for_weekly_only_when_seven_day_key_is_missing`（test_claude_usage.py:41、assert 行 45,49、引数 なし）
- `test_oauth_apps_is_not_used_when_seven_day_key_exists`（test_claude_usage.py:53、assert 行 58、引数 seven_day）
- `test_oauth_apps_never_becomes_its_own_window`（test_claude_usage.py:61、assert 行 66,68、引数 なし）
- `test_routines_alias_recovers_when_preferred_field_is_malformed`（test_claude_usage.py:73、assert 行 81、引数 alias）
- `test_fetch_maps_claude_balances_and_available_reset_credits`（test_claude_usage.py:90、assert 行 119,120,121,124、引数 monkeypatch、置換あり）
- `test_excessive_reset_inventory_is_ignored`（test_claude_usage.py:131、assert 行 132、引数 grants）
- `test_unavailable_or_malformed_cloud_credit_is_ignored`（test_claude_usage.py:140、assert 行 142、引数 updates）
- `test_cloud_credit_uses_dollars_and_extra_usage_requires_true_enabled`（test_claude_usage.py:145、assert 行 146,149,152,153、引数 なし）

### tests/test_cli.py

テスト関数 60 件、構文上の assert 164 件、置換呼び出しを直接含む関数 28 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.history, quotacanvas.keychain, quotacanvas.models, quotacanvas.providers, quotacanvas.render。
直接呼び出し例: cfg_path.write_text, cli.build_cards, Image.new, cli._output, cli.main, kwargs.get, target.exists, calls.append, history.record, rec.startswith, cli._write_app_files, target.read_bytes。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_detect_json_output`（test_cli.py:32、assert 行 36,48,50,51、引数 monkeypatch, capsys、置換あり）
- `test_detect_without_json_is_human_readable`（test_cli.py:56、assert 行 62,63,64、引数 monkeypatch, capsys、置換あり）
- `test_config_json_matches_toml_shape`（test_cli.py:69、assert 行 77,79,84,85,86、引数 monkeypatch, capsys, tmp_path）
- `test_config_json_error_is_json_with_nonzero_exit`（test_cli.py:90、assert 行 94,95、引数 monkeypatch, capsys, tmp_path）
- `test_config_set_json_saves_and_echoes`（test_cli.py:112、assert 行 117,119,120,123,124,125,126,128,130、引数 monkeypatch, capsys, tmp_path）
- `test_config_set_json_invalid_value`（test_cli.py:133、assert 行 138,139,140、引数 monkeypatch, capsys, tmp_path）
- `test_config_set_json_broken_json`（test_cli.py:143、assert 行 147,148、引数 monkeypatch, capsys, tmp_path）
- `test_config_set_json_not_an_object`（test_cli.py:151、assert 行 155,156、引数 monkeypatch, capsys, tmp_path）
- `test_once_passes_layout_and_colors_to_render`（test_cli.py:200、assert 行 217,222,228,229、引数 monkeypatch, tmp_path、置換あり）
- `test_once_without_layout_config_passes_none_and_empty_colors`（test_cli.py:232、assert 行 235,237,238、引数 monkeypatch, tmp_path、置換あり）
- `test_once_ignores_layout_when_render_lacks_panelspec`（test_cli.py:241、assert 行 248,249、引数 monkeypatch, tmp_path、置換あり）
- `test_output_reopens_and_resends_when_show_returns_false`（test_cli.py:272、assert 行 276,277,278、引数 monkeypatch、置換あり）
- `test_output_reopens_when_show_raises`（test_cli.py:281、assert 行 285,286、引数 monkeypatch、置換あり）
- `test_output_returns_none_when_reopen_fails`（test_cli.py:289、assert 行 292,293、引数 monkeypatch、置換あり）
- `test_output_keeps_screen_when_send_succeeds`（test_cli.py:296、assert 行 304,305、引数 monkeypatch、置換あり）
- `test_set_key_reads_stdin_and_stores`（test_cli.py:310、assert 行 318,319,320、引数 monkeypatch, capsys、置換あり）
- `test_set_key_json_output`（test_cli.py:323、assert 行 326,327、引数 monkeypatch, capsys、置換あり）
- `test_set_key_delete`（test_cli.py:330、assert 行 334,335,336、引数 monkeypatch, capsys、置換あり）
- `test_set_key_unknown_provider`（test_cli.py:339、assert 行 341,342、引数 monkeypatch, capsys）
- `test_set_key_rejects_services_without_key`（test_cli.py:345、assert 行 351,352、引数 monkeypatch, capsys、置換あり）
- `test_set_key_empty_input`（test_cli.py:355、assert 行 361,362、引数 monkeypatch, capsys、置換あり）
- `test_set_key_keychain_error_becomes_json_error`（test_cli.py:365、assert 行 373,374、引数 monkeypatch, capsys、置換あり）
- `test_render_layout_fills_omitted_subs_from_same_service`（test_cli.py:376、assert 行 396,397、引数 なし）
- `test_render_layout_passes_through_empty_small_slot`（test_cli.py:400、assert 行 413、引数 なし）
- `test_render_layout_auto_subs_shared_capped_and_small_empty`（test_cli.py:420、assert 行 444,447,448,449,450、引数 なし）
- `test_render_layout_explicit_subs_are_capped_at_three`（test_cli.py:453、assert 行 469、引数 なし）
- `test_config_set_json_accepts_sleep_with_mac`（test_cli.py:472、assert 行 478,479,481、引数 monkeypatch, capsys, tmp_path）
- `test_english_config_gives_english_cli_message`（test_cli.py:486、assert 行 499,500,501,502、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_build_cards_fills_previous_used`（test_cli.py:507、assert 行 520、引数 tmp_path）
- `test_build_cards_leaves_previous_used_none_without_periods`（test_cli.py:523、assert 行 532、引数 tmp_path）
- `test_once_passes_recommendation_text_to_render`（test_cli.py:557、assert 行 574,575,577,578,579、引数 monkeypatch, tmp_path）
- `test_once_no_render_call_when_no_usage`（test_cli.py:582、assert 行 586,587、引数 monkeypatch, tmp_path）
- `test_once_recommendation_none_when_all_unusable`（test_cli.py:590、assert 行 600,601、引数 monkeypatch, tmp_path）
- `test_once_burn_worker_makes_over_provider_recommendable`（test_cli.py:604、assert 行 622,624,625,626、引数 monkeypatch, tmp_path、置換あり）
- `test_burn_providers_uses_supplied_now_for_expiry`（test_cli.py:629、assert 行 640、引数 tmp_path）
- `test_write_app_files_uses_given_burn_snapshot`（test_cli.py:643、assert 行 663、引数 monkeypatch, tmp_path、置換あり）
- `test_write_app_files_loads_burn_when_not_supplied`（test_cli.py:666、assert 行 688,689、引数 monkeypatch, tmp_path、置換あり）
- `test_run_loop_shares_one_burn_snapshot`（test_cli.py:692、assert 行 745,746,747、引数 monkeypatch, tmp_path、置換あり）
- `test_set_json_invalid_serialization_preserves_existing`（test_cli.py:750、assert 行 757,758,759、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_fresh_status_without_recommendation_does_not_fetch`（test_cli.py:762、assert 行 770、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_set_json_roundtrips_quoted_values`（test_cli.py:773、assert 行 778,780,781、引数 monkeypatch, capsys, tmp_path）
- `test_muse_ingest_200_writes_file`（test_cli.py:803、assert 行 807,808,810、引数 monkeypatch, capsys, tmp_path）
- `test_muse_ingest_401_is_logged_out`（test_cli.py:813、assert 行 817,818,819、引数 monkeypatch, capsys, tmp_path）
- `test_muse_ingest_too_large`（test_cli.py:822、assert 行 827,828,829、引数 monkeypatch, capsys, tmp_path）
- `test_muse_ingest_clear`（test_cli.py:832、assert 行 836,837、引数 monkeypatch, capsys, tmp_path）
- `test_muse_ingest_requires_status_or_clear`（test_cli.py:840、assert 行 842,843、引数 monkeypatch, capsys, tmp_path）
- `test_muse_action_id_prints_cached_id`（test_cli.py:848、assert 行 854,855、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_muse_action_id_failure_is_error_json`（test_cli.py:858、assert 行 868,869、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_muse_action_id_chunks_stdin`（test_cli.py:872、assert 行 886,887,888、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_muse_ingest_clear_delete_error`（test_cli.py:891、assert 行 895,896、引数 monkeypatch, capsys, tmp_path）
- `test_config_text_lists_window_ids_per_provider`（test_cli.py:901、assert 行 923,924,925,926,927,928,929,930、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_config_init_fails_when_example_missing`（test_cli.py:935、assert 行 941,942,943、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_config_init_finds_example_in_cwd`（test_cli.py:946、assert 行 959,960、引数 monkeypatch, tmp_path、置換あり）
- `test_build_cards_short_window_follows_spare_30d`（test_cli.py:979、assert 行 987,988,989,990,994、引数 tmp_path）
- `test_build_cards_short_window_stays_over_when_30d_over`（test_cli.py:997、assert 行 1003,1004、引数 tmp_path）
- `test_build_cards_other_provider_weekly_over_unchanged`（test_cli.py:1007、assert 行 1015,1016、引数 tmp_path）
- `test_build_cards_spare_weekly_advice_uses_30d_numbers`（test_cli.py:1019、assert 行 1036,1037,1039,1042、引数 tmp_path）
- `test_build_cards_short_window_not_rebased_when_30d_exhausted`（test_cli.py:1045、assert 行 1055,1056,1057、引数 tmp_path）
- `test_build_cards_free_window_not_rebased`（test_cli.py:1060、assert 行 1068,1071、引数 tmp_path）
- `test_build_cards_short_window_below_floor_stays_over`（test_cli.py:1074、assert 行 1085,1086、引数 tmp_path）

### tests/test_codex_app_server.py

テスト関数 25 件、構文上の assert 78 件、置換呼び出しを直接含む関数 17 件。
入口・依存: quotacanvas.config, quotacanvas.gate, quotacanvas.pacing, quotacanvas.providers, quotacanvas.status。
直接呼び出し例: codex.fetch, children[0].poll, (NOW + timedelta(hours=5)).astimezone().strftime, codex._read_auth_state, (NOW + timedelta(hours=5)).astimezone, codex.set_token_refresh, caplog.set_level, (tmp_path / 'shutdown.txt').read_text().splitlines, (tmp_path / 'shutdown.txt').read_text, threading.Event, codex._refresh_via_cli, codex.detect。
定義 fixture: isolated:182。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_unauthorized_oauth_reads_usage_from_app_server`（test_codex_app_server.py:236、assert 行 241,242,248,249,252,253,254,255,257,260,261,262,263、引数 monkeypatch, tmp_path, code、置換あり）
- `test_missing_access_token_uses_account_plan_and_does_not_force_refresh`（test_codex_app_server.py:266、assert 行 269,270,271、引数 monkeypatch, tmp_path）
- `test_app_server_accepts_account_from_auth`（test_codex_app_server.py:285、assert 行 293、引数 monkeypatch, tmp_path, account_id, id_token, token, mode、置換あり）
- `test_app_server_does_not_use_limits_without_auth_file`（test_codex_app_server.py:296、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch）
- `test_app_server_rejects_unidentified_or_changed_jwt_account`（test_codex_app_server.py:308、assert 行 319、引数 monkeypatch, tmp_path, token, id_token, mode、置換あり）
- `test_oauth_retries_after_verified_auth_advancement`（test_codex_app_server.py:323、assert 行 335,337,342、引数 monkeypatch, tmp_path, mode、置換あり）
- `test_unidentified_account_can_retry_oauth_after_token_refresh`（test_codex_app_server.py:345、assert 行 355、引数 monkeypatch, tmp_path、置換あり）
- `test_failed_rpc_preserves_oauth_error_and_throttles_forced_refresh`（test_codex_app_server.py:358、assert 行 371,372,374,375、引数 monkeypatch, tmp_path, caplog、置換あり）
- `test_app_server_usage_is_rejected_when_account_cannot_be_verified`（test_codex_app_server.py:382、assert 行 394,395、引数 monkeypatch, tmp_path, mode、置換あり）
- `test_app_server_checks_account_from_auth_without_access_token`（test_codex_app_server.py:398、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path）
- `test_account_change_before_app_server_launch_blocks_probe`（test_codex_app_server.py:410、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path, account_id, id_token, token、置換あり）
- `test_app_server_allows_same_account_token_rotation_after_stdin_eof`（test_codex_app_server.py:426、assert 行 435,436,437,438,439、引数 monkeypatch, tmp_path, account_id、置換あり）
- `test_app_server_failure_reaps_the_child`（test_codex_app_server.py:446、assert 行 454,455,457,458,459,460、引数 monkeypatch, caplog, mode, returncode, detail、置換あり）
- `test_app_server_sends_kill_only_after_eof_and_term`（test_codex_app_server.py:463、assert 行 467,468,469,470,471、引数 monkeypatch, tmp_path、置換あり）
- `test_switching_off_reaps_active_app_server_and_keeps_original_error`（test_codex_app_server.py:474、assert 行 483,490,496,497,498、引数 monkeypatch、置換あり）
- `test_app_server_responds_to_server_request_and_continues`（test_codex_app_server.py:501、assert 行 504、引数 monkeypatch, tmp_path）
- `test_app_server_reads_individual_limits_in_bucket_snapshots`（test_codex_app_server.py:511、assert 行 515,517,519,520、引数 monkeypatch, tmp_path, mode, expected）
- `test_app_server_keeps_usage_for_windows_without_duration`（test_codex_app_server.py:524、assert 行 528,532,533,534,536,541,543、引数 monkeypatch, tmp_path, mode）
- `test_oauth_keeps_usage_for_windows_without_duration`（test_codex_app_server.py:547、assert 行 557,567,568,569、引数 monkeypatch, tmp_path, main_has_duration、置換あり）
- `test_busy_cli_blocks_app_server_and_exec`（test_codex_app_server.py:572、assert 行 577、引数 なし）
- `test_exec_mode_preserves_legacy_refresh`（test_codex_app_server.py:580、assert 行 590,591,592,609,610,611、引数 monkeypatch, tmp_path、置換あり）
- `test_disabled_refresh_never_launches`（test_codex_app_server.py:615、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path, mode、置換あり）
- `test_oauth_network_rate_limit_and_decode_errors_do_not_launch`（test_codex_app_server.py:633、assert 行 642、引数 monkeypatch, tmp_path, error、置換あり）
- `test_malformed_auth_does_not_launch`（test_codex_app_server.py:645、assert 行 なし（例外・補助関数も確認）、引数 tmp_path）
- `test_oauth_first_honors_codex_home_and_parses_extras`（test_codex_app_server.py:656、assert 行 666,667,686,687,688、引数 monkeypatch, tmp_path, base, expected、置換あり）

### tests/test_codex_credits.py

テスト関数 17 件、構文上の assert 51 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas.models, quotacanvas.pacing, quotacanvas.providers, quotacanvas.render。
直接呼び出し例: codex.fetch_reset_credits, codex.parse_reset_credits, urllib.error.HTTPError, (_ for _ in ()).throw, codex.fetch, NOW.isoformat, name.startswith, name.endswith, NOW.astimezone, seen.append, codex.CredentialError。
定義 fixture: fresh_cache:112, codex_auth:119。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_reset_credits_orders_by_expiry`（test_codex_credits.py:43、assert 行 51,52,53、引数 なし）
- `test_parse_reset_credits_tie_broken_by_granted_at`（test_codex_credits.py:56、assert 行 62、引数 なし）
- `test_parse_reset_credits_excludes_expired_and_status`（test_codex_credits.py:65、assert 行 73、引数 なし）
- `test_parse_reset_credits_missing_plan_flag_and_datetimes_are_kept`（test_codex_credits.py:76、assert 行 79,80、引数 なし）
- `test_parse_reset_credits_empty_and_junk`（test_codex_credits.py:83、assert 行 84,85,86、引数 なし）
- `test_fetch_reset_credits_url_headers_and_cache`（test_codex_credits.py:134、assert 行 138,139,141,142,143,144,145,149,150,154、引数 monkeypatch, fresh_cache, codex_auth）
- `test_fetch_reset_credits_failure_returns_previous`（test_codex_credits.py:157、assert 行 163,166,167、引数 monkeypatch, fresh_cache, codex_auth）
- `test_credits_failure_keeps_usage_intact`（test_codex_credits.py:170、assert 行 178,179,180,181、引数 monkeypatch, fresh_cache, codex_auth）
- `test_fetch_never_calls_anything_but_the_two_get_urls`（test_codex_credits.py:186、assert 行 193,194,195,198,199、引数 monkeypatch, fresh_cache, codex_auth）
- `test_reset_credits_module_declares_no_consume_url`（test_codex_credits.py:202、assert 行 206、引数 なし）
- `test_render_panels_with_credits_smoke`（test_codex_credits.py:211、assert 行 228、引数 なし）
- `test_credit_rows_details_only_two_nearest`（test_codex_credits.py:231、assert 行 238,239,240、引数 なし）
- `test_fetch_reset_credits_cache_hit_drops_expired`（test_codex_credits.py:245、assert 行 254,258,259、引数 monkeypatch, fresh_cache, codex_auth）
- `test_fetch_reset_credits_failure_drops_expired_from_previous`（test_codex_credits.py:262、assert 行 273,277,278、引数 monkeypatch, fresh_cache, codex_auth）
- `test_fetch_reset_credits_refetches_when_account_changes`（test_codex_credits.py:281、assert 行 295,299,300、引数 monkeypatch, fresh_cache、置換あり）
- `test_fetch_reset_credits_failure_after_account_switch_returns_empty`（test_codex_credits.py:303、assert 行 317,320、引数 monkeypatch, fresh_cache、置換あり）
- `test_fetch_reset_credits_without_credentials_returns_expired_filtered`（test_codex_credits.py:323、assert 行 339,343,344、引数 monkeypatch, fresh_cache、置換あり）

### tests/test_commandcode.py

テスト関数 35 件、構文上の assert 69 件、置換呼び出しを直接含む関数 19 件。
入口・依存: quotacanvas, quotacanvas.providers。
直接呼び出し例: commandcode.fetch, commandcode.parse_commandcode, urllib.error.URLError, commandcode.locate_commandcode_key, commandcode._plan_prefix, commandcode._reset_at, commandcode.detect, http.client.IncompleteRead, path.write_text, urllib.error.HTTPError。
定義 fixture: _clear_subscription_cache:327。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_windows_and_name`（test_commandcode.py:49、assert 行 51,53,56,57,58,59,62,63,64,65,68,69,70,71、引数 なし）
- `test_reset_at_seconds_and_millis`（test_commandcode.py:74、assert 行 75,76,78、引数 なし）
- `test_exceeded_forces_full`（test_commandcode.py:81、assert 行 87,88、引数 なし）
- `test_bad_windows_are_skipped_and_none_valid_raises`（test_commandcode.py:91、assert 行 99、引数 なし）
- `test_not_limited_account_has_no_cap_windows`（test_commandcode.py:102、assert 行 110、引数 なし）
- `test_monthly_needs_active_known_plan`（test_commandcode.py:119、assert 行 121、引数 sub）
- `test_monthly_pool_with_purchased_and_free_and_balance`（test_commandcode.py:124、assert 行 130,131、引数 なし）
- `test_monthly_remaining_above_plan_total_extends_pool`（test_commandcode.py:134、assert 行 138、引数 なし）
- `test_plan_prefix_matching_prefers_longest`（test_commandcode.py:141、assert 行 142,143,144,145,148、引数 なし）
- `test_negative_extra_credits_count_as_zero`（test_commandcode.py:151、assert 行 155,156、引数 なし）
- `test_missing_monthly_credits_gives_no_monthly_window`（test_commandcode.py:161、assert 行 165、引数 credits）
- `test_parse_rejects_non_object`（test_commandcode.py:169、assert 行 なし（例外・補助関数も確認）、引数 bad）
- `test_parse_rejects_non_object_credits`（test_commandcode.py:174、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_key_order_keychain_env_file`（test_commandcode.py:181、assert 行 183,187,192、引数 monkeypatch, tmp_path、置換あり）
- `test_bad_auth_file_means_no_key`（test_commandcode.py:196、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path, payload）
- `test_missing_and_corrupt_auth_file`（test_commandcode.py:202、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_does_not_touch_network`（test_commandcode.py:212、assert 行 217,220,221、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_individual`（test_commandcode.py:248、assert 行 253,254,255,256,257,260,261、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_passes_org_id`（test_commandcode.py:264、assert 行 269,270、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_survives_optional_failures`（test_commandcode.py:273、assert 行 278,279、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_survives_truncated_optional_body`（test_commandcode.py:282、assert 行 287、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_auth_failure_is_credential_error`（test_commandcode.py:292、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path, code, failing、置換あり）
- `test_fetch_server_error_on_credits_propagates`（test_commandcode.py:306、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_without_key_raises_credential_error`（test_commandcode.py:314、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_registered`（test_commandcode.py:319、assert 行 320,321、引数 なし）
- `test_transient_subscription_failure_keeps_monthly_window`（test_commandcode.py:366、assert 行 377,380,381,382,383、引数 monkeypatch, tmp_path、置換あり）
- `test_subscription_fallback_covers_common_transient_failures`（test_commandcode.py:392、assert 行 398、引数 monkeypatch, tmp_path, failure、置換あり）
- `test_expired_period_is_not_reused`（test_commandcode.py:401、assert 行 411,412、引数 monkeypatch, tmp_path、置換あり）
- `test_period_with_unreadable_end_is_not_reused`（test_commandcode.py:415、assert 行 424、引数 monkeypatch, tmp_path、置換あり）
- `test_auth_failure_drops_the_remembered_subscription`（test_commandcode.py:427、assert 行 440,441、引数 monkeypatch, tmp_path、置換あり）
- `test_subscription_failure_marked_unsuccessful_uses_fallback`（test_commandcode.py:444、assert 行 452、引数 monkeypatch, tmp_path、置換あり）
- `test_subscription_without_plan_clears_the_cache`（test_commandcode.py:455、assert 行 467、引数 monkeypatch, tmp_path、置換あり）
- `test_cached_subscription_is_not_shared_with_another_key`（test_commandcode.py:470、assert 行 479、引数 monkeypatch, tmp_path、置換あり）
- `test_cached_subscription_is_not_shared_with_another_org`（test_commandcode.py:482、assert 行 490、引数 monkeypatch, tmp_path、置換あり）
- `test_fallback_subscription_still_needs_monthly_credits`（test_commandcode.py:493、assert 行 502、引数 monkeypatch, tmp_path、置換あり）

### tests/test_config.py

テスト関数 113 件、構文上の assert 279 件、置換呼び出しを直接含む関数 8 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.history, quotacanvas.models, quotacanvas.pacing。
直接呼び出し例: tomllib.loads, cfg.is_stale, night.is_night, p.write_text, cfg.mark_checked, cli.build_cards, cli.main, target.read_text, cfg.providers.enabled, lock_events.append, providers.fetch_all, caplog.at_level。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_missing_file_gives_defaults`（test_config.py:43、assert 行 45,46,47,48,49,50,51,52,53、引数 tmp_path）
- `test_default_path_is_under_dot_config`（test_config.py:56、assert 行 59,60,61、引数 なし）
- `test_load_full_file`（test_config.py:64、assert 行 92,93,94,95,96,97,98,99、引数 tmp_path）
- `test_windows_order_preserved`（test_config.py:105、assert 行 110、引数 tmp_path）
- `test_build_cards_follows_windows_order`（test_config.py:118、assert 行 128、引数 tmp_path）
- `test_build_cards_default_order_unchanged`（test_config.py:131、assert 行 139、引数 tmp_path）
- `test_night_crosses_midnight`（test_config.py:149、assert 行 151,152,153,154,155,156、引数 なし）
- `test_night_within_same_day`（test_config.py:159、assert 行 161,162,163,164、引数 なし）
- `test_night_start_equals_end_is_never_night`（test_config.py:167、assert 行 169,170、引数 なし）
- `test_brightness_for_with_night`（test_config.py:173、assert 行 179,180,181,182、引数 tmp_path）
- `test_brightness_for_without_night`（test_config.py:185、assert 行 187、引数 tmp_path）
- `test_invalid_values_raise_config_error`（test_config.py:216、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, text）
- `test_error_message_is_friendly`（test_config.py:221、assert 行 225,226,227、引数 tmp_path）
- `test_syntax_error_mentions_file`（test_config.py:230、assert 行 233,234、引数 tmp_path）
- `test_unknown_keys_are_ignored_with_warning`（test_config.py:240、assert 行 257,258,259,260,261,265、引数 tmp_path, caplog）
- `test_is_stale_detects_change`（test_config.py:271、assert 行 274,276,278,279、引数 tmp_path）
- `test_is_stale_when_file_appears_or_disappears`（test_config.py:282、assert 行 285,287,292、引数 tmp_path）
- `test_mark_checked_silences_staleness`（test_config.py:295、assert 行 299,301、引数 tmp_path）
- `test_mark_checked_does_not_hide_file_replaced_after_failed_load`（test_config.py:304、assert 行 310,315、引数 tmp_path）
- `test_mark_checked_is_not_hidden_by_another_threads_success`（test_config.py:318、assert 行 341,344,348、引数 tmp_path）
- `test_mark_checked_accepts_failure_from_another_thread`（test_config.py:351、assert 行 369,370,372,374、引数 tmp_path）
- `test_load_config_permission_error_records_pre_open_state`（test_config.py:377、assert 行 394,395,397,400,404、引数 tmp_path, monkeypatch、置換あり）
- `test_load_config_file_created_during_open_is_stale`（test_config.py:407、assert 行 421,422、引数 tmp_path, monkeypatch、置換あり）
- `test_load_config_state_comes_from_the_opened_file`（test_config.py:448、assert 行 464,465、引数 tmp_path, monkeypatch、置換あり）
- `test_format_toml_roundtrip`（test_config.py:471、assert 行 498,499,500,501,502,503,504,505,506,507,508,509,510、引数 tmp_path）
- `test_format_toml_defaults_are_valid_toml`（test_config.py:513、assert 行 515,516,517,518,519,520,521,522,523,524,525、引数 tmp_path）
- `test_service_status_enabled_roundtrips`（test_config.py:528、assert 行 533,535,536,537,539、引数 tmp_path）
- `test_service_status_rejects_non_bool_enabled`（test_config.py:542、assert 行 なし（例外・補助関数も確認）、引数 tmp_path）
- `test_format_toml_layout_and_colors_roundtrip`（test_config.py:547、assert 行 562,566,568、引数 tmp_path）
- `test_format_toml_keeps_floor_percent_precision`（test_config.py:571、assert 行 576,578、引数 tmp_path）
- `test_format_toml_quotes_local_name_with_dot`（test_config.py:581、assert 行 590,593,594、引数 tmp_path）
- `test_stale_minutes_rejects_values_above_one_week`（test_config.py:597、assert 行 599、引数 tmp_path）
- `test_compute_pace_tolerance_arguments`（test_config.py:614、assert 行 615,616,617、引数 なし）
- `test_pacing_tolerances_and_legacy_compatibility`（test_config.py:620、assert 行 623,624,626,627、引数 なし）
- `test_invalid_pacing_tolerances`（test_config.py:634、assert 行 なし（例外・補助関数も確認）、引数 values）
- `test_defaults_for_app_keys`（test_config.py:642、assert 行 644,645,646、引数 tmp_path）
- `test_load_app_keys`（test_config.py:649、assert 行 658,659,660,661、引数 tmp_path）
- `test_invalid_app_keys_raise_config_error`（test_config.py:676、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, text）
- `test_layout_defaults`（test_config.py:684、assert 行 686,687、引数 tmp_path）
- `test_load_layout_panels`（test_config.py:690、assert 行 702、引数 tmp_path）
- `test_layout_limits_ok`（test_config.py:708、assert 行 726、引数 tmp_path）
- `test_layout_over_limit_raises`（test_config.py:739、assert 行 745,746、引数 tmp_path, sizes）
- `test_invalid_layout_raises_config_error`（test_config.py:765、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, text）
- `test_layout_small_empty_main_is_empty_slot`（test_config.py:770、assert 行 789、引数 tmp_path）
- `test_layout_large_empty_main_raises`（test_config.py:797、assert 行 802,803、引数 tmp_path）
- `test_format_toml_roundtrips_empty_small_slot`（test_config.py:806、assert 行 818,822、引数 tmp_path）
- `test_layout_unknown_key_inside_panel_is_ignored`（test_config.py:825、assert 行 829,830、引数 tmp_path, caplog）
- `test_provider_color_loads`（test_config.py:837、assert 行 839、引数 tmp_path, value）
- `test_invalid_provider_color_raises`（test_config.py:854、assert 行 857、引数 tmp_path, text）
- `test_config_to_dict_defaults`（test_config.py:863、assert 行 865,867,872,873,874,875,876、引数 tmp_path）
- `test_config_dict_roundtrip_layout_and_colors`（test_config.py:880、assert 行 894,898,899,900、引数 tmp_path）
- `test_config_from_dict_rejects_bad_layout_and_color`（test_config.py:903、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_config_from_dict_subs_null_means_auto`（test_config.py:912、assert 行 919,920、引数 なし）
- `test_config_dict_roundtrip`（test_config.py:923、assert 行 945,946、引数 tmp_path）
- `test_config_from_dict_rejects_non_object`（test_config.py:949、assert 行 なし（例外・補助関数も確認）、引数 tmp_path）
- `test_config_from_dict_error_mentions_source`（test_config.py:956、assert 行 959、引数 tmp_path）
- `test_save_config_writes_loadable_toml`（test_config.py:962、assert 行 965,967,968、引数 tmp_path）
- `test_save_config_atomic_replace`（test_config.py:971、assert 行 977、引数 tmp_path）
- `test_overlapping_saves_are_serialized_and_clean_up`（test_config.py:980、assert 行 1010,1018,1030,1038,1039,1040,1041、引数 tmp_path, monkeypatch、置換あり）
- `test_build_cards_provider_windows_filter`（test_config.py:1047、assert 行 1056、引数 tmp_path）
- `test_build_cards_windows_filters_combine_with_and`（test_config.py:1059、assert 行 1071、引数 tmp_path）
- `test_build_cards_empty_provider_windows_means_all`（test_config.py:1074、assert 行 1079、引数 tmp_path）
- `test_fetch_all_enabled_subset`（test_config.py:1104、assert 行 1107,1108、引数 monkeypatch、置換あり）
- `test_fetch_all_enabled_none_fetches_all`（test_config.py:1111、assert 行 1114,1115、引数 monkeypatch、置換あり）
- `test_fetch_all_enabled_empty_fetches_nothing`（test_config.py:1118、assert 行 1125、引数 monkeypatch、置換あり）
- `test_cli_config_init_creates_file_without_overwriting`（test_config.py:1131、assert 行 1134,1135,1136,1140,1141、引数 tmp_path）
- `test_cli_config_init_at_default_path`（test_config.py:1144、assert 行 1148,1149,1153,1154、引数 tmp_path, monkeypatch、置換あり）
- `test_cli_bad_config_exits_2_with_message`（test_config.py:1157、assert 行 1160,1162、引数 tmp_path, capsys）
- `test_explicit_empty_subs_stays_empty`（test_config.py:1165、assert 行 1171、引数 tmp_path）
- `test_percent_colors_defaults_to_true`（test_config.py:1177、assert 行 1178、引数 tmp_path）
- `test_percent_colors_false_roundtrips`（test_config.py:1181、assert 行 1183,1185,1186、引数 tmp_path）
- `test_percent_colors_invalid_raises`（test_config.py:1189、assert 行 1192、引数 tmp_path）
- `test_separator_roundtrips`（test_config.py:1198、assert 行 1200,1202,1203、引数 tmp_path）
- `test_separator_invalid_raises`（test_config.py:1207、assert 行 1210、引数 tmp_path, value）
- `test_sleep_with_mac_defaults_to_true`（test_config.py:1216、assert 行 1218、引数 tmp_path）
- `test_sleep_with_mac_false_roundtrips`（test_config.py:1221、assert 行 1224,1226,1227、引数 tmp_path）
- `test_sleep_with_mac_invalid_raises`（test_config.py:1230、assert 行 1233、引数 tmp_path）
- `test_sleep_with_mac_set_json_roundtrip`（test_config.py:1236、assert 行 1240,1241、引数 tmp_path）
- `test_token_refresh_default`（test_config.py:1246、assert 行 1248,1249,1250、引数 tmp_path）
- `test_token_refresh_parse_and_roundtrip`（test_config.py:1253、assert 行 1260,1263,1265,1266,1267,1269,1272,1273,1274,1275,1276、引数 tmp_path）
- `test_token_refresh_off_roundtrip_per_provider`（test_config.py:1280、assert 行 1286,1290,1292,1294,1295、引数 tmp_path, provider）
- `test_token_refresh_exec_roundtrip_only_for_model_cli_providers`（test_config.py:1299、assert 行 1305,1307,1308、引数 tmp_path, provider）
- `test_token_refresh_exec_is_rejected_where_it_has_no_meaning`（test_config.py:1312、assert 行 1319、引数 tmp_path, provider）
- `test_token_refresh_rejects_unknown_value`（test_config.py:1323、assert 行 1330、引数 tmp_path, provider）
- `test_token_refresh_on_other_providers_is_unknown_key`（test_config.py:1333、assert 行 1336,1337、引数 なし）
- `test_language_defaults_to_auto`（test_config.py:1343、assert 行 1345、引数 tmp_path）
- `test_language_accepts_ja_and_en`（test_config.py:1348、assert 行 1351、引数 tmp_path）
- `test_language_roundtrips_through_toml_and_dict`（test_config.py:1354、assert 行 1358,1359,1360、引数 tmp_path）
- `test_language_invalid_raises`（test_config.py:1367、assert 行 1370、引数 value）
- `test_language_missing_key_in_toml_means_auto`（test_config.py:1373、assert 行 1376、引数 tmp_path）
- `test_routing_workers_names_ok`（test_config.py:1382、assert 行 1385、引数 tmp_path）
- `test_routing_workers_bad_name_raises`（test_config.py:1390、assert 行 1393、引数 name）
- `test_routing_workers_empty_name_raises`（test_config.py:1396、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_use_credits_defaults_empty`（test_config.py:1405、assert 行 1407,1408、引数 tmp_path）
- `test_use_credits_loads_and_dedupes`（test_config.py:1411、assert 行 1413、引数 tmp_path）
- `test_use_credits_roundtrip_through_json_and_toml`（test_config.py:1416、assert 行 1418,1419,1421,1423,1424、引数 tmp_path）
- `test_use_credits_invalid_raises`（test_config.py:1428、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_config_json_carries_worker_order`（test_config.py:1435、assert 行 1441,1442、引数 なし）
- `test_set_json_accepts_worker_array`（test_config.py:1445、assert 行 1451,1452、引数 なし）
- `test_set_json_empty_worker_array_means_default`（test_config.py:1455、assert 行 1458,1459、引数 なし）
- `test_worker_order_reorders_dict_form`（test_config.py:1462、assert 行 1468、引数 なし）
- `test_worker_order_bad_type_raises`（test_config.py:1471、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_worker_order_checked_with_array_form`（test_config.py:1477、assert 行 1487、引数 なし）
- `test_worker_dict_strip_duplicate_raises`（test_config.py:1490、assert 行 1494、引数 なし）
- `test_worker_array_bad_entry_raises`（test_config.py:1497、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_worker_array_duplicate_name_raises`（test_config.py:1507、assert 行 1513、引数 なし）
- `test_worker_array_saves_and_keeps_order`（test_config.py:1516、assert 行 1524、引数 tmp_path）
- `test_quoted_worker_and_panel_main_roundtrip`（test_config.py:1527、assert 行 1533,1534、引数 tmp_path）
- `test_routing_floats_reject_nonfinite`（test_config.py:1539、assert 行 なし（例外・補助関数も確認）、引数 key, value）
- `test_wall_times_reject_offsets_and_nonstandard_forms`（test_config.py:1546、assert 行 なし（例外・補助関数も確認）、引数 section, value）
- `test_wall_time_seconds_survive_json_and_toml`（test_config.py:1553、assert 行 1558,1559,1560、引数 tmp_path）
- `test_notifications_defaults_and_roundtrip`（test_config.py:1566、assert 行 1568,1572,1574,1575、引数 tmp_path）
- `test_notifications_custom_values_roundtrip_and_invalid_values`（test_config.py:1578、assert 行 1586,1587,1588,1589,1591,1592,1593,1594、引数 tmp_path）

### tests/test_config_apply.py

テスト関数 7 件、構文上の assert 16 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.config。
直接呼び出し例: copy.deepcopy, path.read_bytes, (sync / ('go-' + pid)).touch, time.monotonic, edited['routing'].pop, sync.mkdir, subprocess.Popen, proc.stdin.write, proc.stdin.close, children.append, process.wait, process.stderr.read。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_merge_add_remove_null_lists_and_unchanged_concurrent`（test_config_apply.py:14、assert 行 18,19、引数 なし）
- `test_apply_preserves_known_concurrent_settings_and_worker_order`（test_config_apply.py:22、assert 行 33,34,35,36、引数 tmp_path）
- `test_invalid_apply_does_not_overwrite`（test_config_apply.py:39、assert 行 48、引数 tmp_path）
- `test_parallel_cli_edits_are_merged`（test_config_apply.py:51、assert 行 136,157,159、引数 tmp_path）
- `test_apply_cli_invalid_input_preserves_config`（test_config_apply.py:162、assert 行 169,170,171、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_apply_cli_deletes_optional_value_and_preserves_null`（test_config_apply.py:174、assert 行 184,185、引数 tmp_path）
- `test_new_object_keys_follow_edited_order`（test_config_apply.py:188、assert 行 190、引数 なし）

### tests/test_desktop_frame.py

テスト関数 12 件、構文上の assert 32 件、置換呼び出しを直接含む関数 6 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: Image.new, desktop_frame.update, ImageChops.difference, request.write_text, destination.write_bytes, calls.append, destination.exists, cli._render_frame, desktop_frame.requested_width, tmp_path.glob, cli._write_app_files, path.write_text。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_scaled_render_matches_logical_layout`（test_desktop_frame.py:28、assert 行 34,35,37,41、引数 error）
- `test_request_width`（test_desktop_frame.py:52、assert 行 55、引数 tmp_path, payload, expected）
- `test_missing_and_broken_request`（test_desktop_frame.py:58、assert 行 60,62、引数 tmp_path）
- `test_request_expiry_and_removal`（test_desktop_frame.py:66、assert 行 79,80、引数 tmp_path, monkeypatch, age, active、置換あり）
- `test_request_from_the_future_is_rejected`（test_desktop_frame.py:84、assert 行 98,99、引数 tmp_path, monkeypatch, age, active、置換あり）
- `test_bitmap_font_without_variant_is_returned_unchanged`（test_desktop_frame.py:102、assert 行 104,105、引数 なし）
- `test_error_frame_passes_scale_to_renderer`（test_desktop_frame.py:108、assert 行 116、引数 monkeypatch、置換あり）
- `test_write_replace_and_remove`（test_desktop_frame.py:119、assert 行 131,133,135,137,140,141,145,146、引数 tmp_path）
- `test_failed_write_keeps_previous_frame_and_removes_temporary_file`（test_desktop_frame.py:149、assert 行 164,166,167,170、引数 tmp_path）
- `test_app_write_rerenders_with_same_arguments`（test_desktop_frame.py:173、assert 行 188、引数 tmp_path, monkeypatch、置換あり）
- `test_render_failure_does_not_stop_app_write`（test_desktop_frame.py:194、assert 行 207,208,209,212、引数 tmp_path, monkeypatch, caplog、置換あり）
- `test_desktop_render_uses_burn_snapshot`（test_desktop_frame.py:215、assert 行 228、引数 monkeypatch、置換あり）

### tests/test_detect_cache.py

テスト関数 16 件、構文上の assert 58 件、置換呼び出しを直接含む関数 13 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.providers._base。
直接呼び出し例: path.read_text, detect_cache.write_cache, detect_cache._iso_us, cli._update_detect_cache, path.write_text, e.items, invalid.append, detect_cache.read_cache, e.get, calls.append, detect_cache._parse_iso, seen.append。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_detect_writes_cache_every_run`（test_detect_cache.py:40、assert 行 46,47,51,52,53,54、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_detect_cached_returns_cache_without_fetch`（test_detect_cache.py:57、assert 行 69,70、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_detect_cached_without_cache_falls_back_and_writes`（test_detect_cache.py:73、assert 行 84,85,87,90、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_detect_cached_broken_cache_falls_back`（test_detect_cache.py:93、assert 行 99,100、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_read_cache_rejects_structurally_invalid`（test_detect_cache.py:103、assert 行 127,131、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_cached_invalid_structure_falls_back`（test_detect_cache.py:134、assert 行 141,142、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_update_detect_cache_uses_usages_without_fetching`（test_detect_cache.py:161、assert 行 175,178,179,180,182,186,189,190、引数 monkeypatch, tmp_path、置換あり）
- `test_update_detect_cache_reports_usage_error`（test_detect_cache.py:193、assert 行 200,201,202、引数 monkeypatch, tmp_path、置換あり）
- `test_update_detect_cache_marks_stale_usage_as_error`（test_detect_cache.py:205、assert 行 215,216,217、引数 monkeypatch, tmp_path、置換あり）
- `test_write_cache_compares_per_provider`（test_detect_cache.py:222、assert 行 227,229,232,233,235,238、引数 tmp_path）
- `test_write_cache_compares_fetched_from_subsecond`（test_detect_cache.py:241、assert 行 246,247,250,251,253、引数 tmp_path）
- `test_write_cache_merges_previous_inside_lock`（test_detect_cache.py:257、assert 行 268,271,273,277,279、引数 tmp_path）
- `test_update_detect_cache_does_not_rollback_fresher_detect`（test_detect_cache.py:283、assert 行 292,294、引数 monkeypatch, tmp_path、置換あり）
- `test_resident_round_keeps_unfetched_provider_entry`（test_detect_cache.py:297、assert 行 317,318,319,320、引数 monkeypatch, tmp_path、置換あり）
- `test_late_manual_detect_keeps_unfetched_provider_results`（test_detect_cache.py:323、assert 行 343,344,345、引数 monkeypatch, tmp_path、置換あり）
- `test_update_detect_cache_failure_does_not_raise`（test_detect_cache.py:348、assert 行 357、引数 monkeypatch, tmp_path, caplog、置換あり）

### tests/test_devin.py

テスト関数 46 件、構文上の assert 120 件、置換呼び出しを直接含む関数 15 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.gate, quotacanvas.history, quotacanvas.models, quotacanvas.providers, quotacanvas.recommend, quotacanvas.status。
直接呼び出し例: devin.parse_devin, devin.locate_devin_key, devin.free_limit_window, FREE_RESET.timestamp, devin.fetch, devin.with_free_limit, result.worker, FREE_NOW.isoformat, devin.detect, captured.update, windows.append, ''.join。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_devin_windows`（test_devin.py:67、assert 行 69,71,74,75,76,77,78,79,82,83,84,85,86,88,89,90,91、引数 なし）
- `test_parse_devin_used_percent_is_100_minus_remaining`（test_devin.py:94、assert 行 98,99、引数 なし）
- `test_parse_devin_accepts_numeric_string_percent`（test_devin.py:102、assert 行 107、引数 なし）
- `test_parse_devin_rejects_non_numeric_percent`（test_devin.py:111、assert 行 なし（例外・補助関数も確認）、引数 bad）
- `test_parse_devin_omitted_zero_with_reset_is_100_percent`（test_devin.py:116、assert 行 120,121,122、引数 なし）
- `test_parse_devin_window_without_reset_is_kept`（test_devin.py:125、assert 行 128,129,130、引数 なし）
- `test_parse_devin_null_remaining_is_treated_as_omitted`（test_devin.py:133、assert 行 138,139,140、引数 なし）
- `test_parse_devin_invalid_reset_is_treated_as_missing`（test_devin.py:144、assert 行 148,149,150、引数 reset）
- `test_parse_devin_invalid_reset_without_percent_is_no_quota`（test_devin.py:153、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_parse_devin_skips_windows_without_percent_or_reset`（test_devin.py:159、assert 行 162、引数 なし）
- `test_parse_devin_hide_daily_quota`（test_devin.py:165、assert 行 170、引数 なし）
- `test_parse_devin_hide_weekly_quota`（test_devin.py:173、assert 行 178、引数 なし）
- `test_parse_devin_hide_both_is_error`（test_devin.py:181、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_parse_devin_name`（test_devin.py:198、assert 行 201、引数 plan_info, expected）
- `test_parse_devin_percent_is_clamped`（test_devin.py:210、assert 行 213、引数 remaining, expected_used）
- `test_parse_devin_invalid_percent_is_error`（test_devin.py:217、assert 行 なし（例外・補助関数も確認）、引数 remaining）
- `test_parse_devin_non_dict_response_is_error`（test_devin.py:233、assert 行 なし（例外・補助関数も確認）、引数 data）
- `test_parse_devin_no_quota_is_error`（test_devin.py:243、assert 行 なし（例外・補助関数も確認）、引数 plan_status）
- `test_parse_devin_overage_balance`（test_devin.py:254、assert 行 258,259,260,261、引数 micros, expected）
- `test_parse_devin_omitted_overage_has_no_balance`（test_devin.py:264、assert 行 267、引数 なし）
- `test_parse_devin_invalid_overage_drops_only_balance`（test_devin.py:271、assert 行 275,276、引数 micros）
- `test_parse_devin_balance_only_response`（test_devin.py:279、assert 行 285,286,287,288、引数 なし）
- `test_parse_devin_no_windows_and_no_balance_is_error`（test_devin.py:295、assert 行 なし（例外・補助関数も確認）、引数 plan_status）
- `test_keychain_takes_priority`（test_devin.py:305、assert 行 314,315,316、引数 monkeypatch, tmp_path、置換あり）
- `test_cli_credentials_are_used_when_keychain_is_empty`（test_devin.py:319、assert 行 328,329,330、引数 monkeypatch, tmp_path、置換あり）
- `test_cli_server_url`（test_devin.py:346、assert 行 353、引数 monkeypatch, tmp_path, server_line, expected_server、置換あり）
- `test_desktop_state_db_is_used_as_last_resort`（test_devin.py:356、assert 行 363,364,365、引数 monkeypatch, tmp_path、置換あり）
- `test_desktop_state_db_blob_value`（test_devin.py:368、assert 行 377,378、引数 monkeypatch, tmp_path、置換あり）
- `test_desktop_state_db_without_api_key_falls_through`（test_devin.py:381、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_cli_credentials_without_usable_key_fall_through`（test_devin.py:397、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path, payload、置換あり）
- `test_missing_or_broken_credentials_are_error`（test_devin.py:408、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_uses_keychain_without_network`（test_devin.py:433、assert 行 441,442,443,444、引数 monkeypatch、置換あり）
- `test_detect_reports_missing_key_without_network`（test_devin.py:447、assert 行 459,460,461、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_posts_status_request`（test_devin.py:466、assert 行 477,480,481,482,484,485,486,487,488,489,491,492,493,494,495,496、引数 monkeypatch、置換あり）
- `test_fetch_uses_cli_server_url`（test_devin.py:499、assert 行 512,515、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_propagates_http_errors`（test_devin.py:518、assert 行 527、引数 monkeypatch、置換あり）
- `test_provider_metadata`（test_devin.py:532、assert 行 533,534,535,536,537、引数 なし）
- `test_free_limit_window_while_limited`（test_devin.py:557、assert 行 560,561,562,563、引数 monkeypatch, tmp_path）
- `test_free_limit_window_broken_file_is_zero`（test_devin.py:567、assert 行 570,571,572,573、引数 monkeypatch, tmp_path, text）
- `test_free_limit_window_reset_exactly_now_is_zero`（test_devin.py:576、assert 行 580,582、引数 monkeypatch, tmp_path）
- `test_free_limit_window_missing_file_or_past_is_zero`（test_devin.py:585、assert 行 588,591、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_always_adds_free_window`（test_devin.py:594、assert 行 600,604,605、引数 monkeypatch, tmp_path、置換あり）
- `test_free_window_is_routing_only`（test_devin.py:608、assert 行 619,622,624、引数 monkeypatch, tmp_path）
- `test_swe2_is_stop_while_free_limited`（test_devin.py:627、assert 行 645,647,657,661、引数 monkeypatch, tmp_path）
- `test_free_window_survives_api_failure_and_skips_recommend`（test_devin.py:664、assert 行 683,690,691,695,700、引数 monkeypatch, tmp_path）
- `test_with_free_limit_leaves_error_card_alone`（test_devin.py:703、assert 行 708,710、引数 monkeypatch, tmp_path）

### tests/test_doctor.py

テスト関数 12 件、構文上の assert 90 件、置換呼び出しを直接含む関数 7 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.history, quotacanvas.i18n, quotacanvas.keychain, quotacanvas.models。
直接呼び出し例: status.write_status, handle.write, status.build_status, local_state.open, cli.main, providers.Detection, capsys.readouterr, NOW.isoformat, poller.fetch, report_path.read_text, path.read_bytes, tmp_path.iterdir。
定義 fixture: local_state:30。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_doctor_old_status_and_missing_credentials`（test_doctor.py:58、assert 行 79,81,82,83,84,85,86,87,88,89,90,91,92,93,94,95,96,97,98、引数 local_state, tmp_path, capsys）
- `test_fixed_failures_classify_in_status_and_doctor`（test_doctor.py:118、assert 行 131,134,135,140,141、引数 local_state, capsys, pid, key, kind）
- `test_doctor_local_keys_are_optional`（test_doctor.py:149、assert 行 161,162,163,164,165,168、引数 local_state, capsys, monkeypatch, key, key_env, expected, auth、置換あり）
- `test_doctor_reports_unavailable_local_keychain`（test_doctor.py:171、assert 行 183,184、引数 local_state, capsys, monkeypatch、置換あり）
- `test_doctor_shows_fixed_local_metrics_errors`（test_doctor.py:188、assert 行 197,198、引数 local_state, capsys, monkeypatch, reason、置換あり）
- `test_doctor_classifies_muse_ingest_failures`（test_doctor.py:207、assert 行 217,218,222,223,230,231,232、引数 local_state, tmp_path, capsys, monkeypatch, code, kind, detail、置換あり）
- `test_doctor_checks_codex_app_server_in_configured_mode`（test_doctor.py:241、assert 行 261,262,263,265,266,268,269、引数 local_state, tmp_path, capsys, monkeypatch, mode, cli_found, expected_source、置換あり）
- `test_doctor_preserves_429_metadata_through_poller_redraws`（test_doctor.py:272、assert 行 294,295,296,297,298,299,300,301,306,307,308、引数 local_state, tmp_path, capsys）
- `test_doctor_redacts_saved_errors_sources_and_local_names`（test_doctor.py:311、assert 行 333,341,342,343,344,345,346,347,348,349,350,352,353,355,356,358,359,360,361,362、引数 local_state, tmp_path, capsys, monkeypatch、置換あり）
- `test_doctor_missing_status_reports_saved_last_good_only`（test_doctor.py:365、assert 行 368,369,370,371、引数 local_state, tmp_path, capsys）
- `test_doctor_reports_backoff_without_status`（test_doctor.py:374、assert 行 379,380,381,382、引数 local_state, tmp_path, capsys）
- `test_doctor_invalid_config_has_safe_json_error`（test_doctor.py:385、assert 行 388,390,391、引数 local_state, capsys, monkeypatch、置換あり）

### tests/test_gate.py

テスト関数 217 件、構文上の assert 533 件、置換呼び出しを直接含む関数 11 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.gate, quotacanvas.models, quotacanvas.pacing, quotacanvas.providers, quotacanvas.status。
直接呼び出し例: result.worker, gate.check_message, first.to_dict, gate.fmt_reset, gate.load_status, gate.off_providers, gate.burn_providers, path.write_text, gate.store_burn, i18n.set_language, gate.parse_until, gate.no_agent_workers。
定義 fixture: _restore_language:36。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_pace_status_to_verdict`（test_gate.py:89、assert 行 96、引数 なし）
- `test_reason_matches_pace_status`（test_gate.py:99、assert 行 101,103,106、引数 なし）
- `test_below_floor_stops_when_reset_is_far_away`（test_gate.py:112、assert 行 115、引数 なし）
- `test_floor_depends_on_time_until_reset`（test_gate.py:126、assert 行 130、引数 hours, pace, expected）
- `test_daily_window_used_100_is_stop`（test_gate.py:133、assert 行 138、引数 なし）
- `test_floor_applies_when_reset_missing_or_invalid`（test_gate.py:142、assert 行 146、引数 reset）
- `test_zero_floor_hours_always_applies_floor`（test_gate.py:150、assert 行 154、引数 hours）
- `test_custom_floor_hours_changes_boundary`（test_gate.py:157、assert 行 160,161、引数 なし）
- `test_short_window_below_floor_still_uses_hysteresis`（test_gate.py:164、assert 行 169,173,177,180、引数 なし）
- `test_short_window_floor_uses_margin`（test_gate.py:193、assert 行 197、引数 minutes, length, margin, expected）
- `test_floor_missing_length_uses_floor_hours`（test_gate.py:200、assert 行 202,203、引数 なし）
- `test_floor_selects_margin_by_window_length`（test_gate.py:207、assert 行 210、引数 length, expected）
- `test_short_window_floor_applies_if_reset_unknown`（test_gate.py:214、assert 行 219、引数 reset）
- `test_floor_boundary_is_not_below`（test_gate.py:222、assert 行 225,227、引数 なし）
- `test_exhausted_reason_is_exhausted`（test_gate.py:230、assert 行 232、引数 なし）
- `test_worst_window_wins`（test_gate.py:238、assert 行 245,246,247、引数 なし）
- `test_worst_window_tiebreaks_on_remaining`（test_gate.py:250、assert 行 257、引数 なし）
- `test_stop_outranks_reserve_in_worst_pick`（test_gate.py:260、assert 行 266、引数 なし）
- `test_opencode_weekly_over_does_not_reserve_when_30d_is_spare`（test_gate.py:282、assert 行 292,293,294,296,298,299、引数 なし）
- `test_opencode_burst_on_weekly_alone_does_not_reserve`（test_gate.py:302、assert 行 313,314、引数 なし）
- `test_opencode_exhausted_short_window_stops`（test_gate.py:317、assert 行 326,327,329、引数 なし）
- `test_opencode_short_below_floor_overrides_30d`（test_gate.py:332、assert 行 340,341,342、引数 なし）
- `test_opencode_without_30d_keeps_worst_of`（test_gate.py:345、assert 行 354,355、引数 なし）
- `test_opencode_30d_only_keeps_worst_of`（test_gate.py:358、assert 行 367,368、引数 なし）
- `test_opencode_base_does_not_hide_other_provider_stop`（test_gate.py:371、assert 行 384,385、引数 なし）
- `test_opencode_base_does_not_hide_named_free_window_stop`（test_gate.py:388、assert 行 400,401,403、引数 なし）
- `test_opencode_extra_account_uses_its_own_30d_base`（test_gate.py:406、assert 行 417,418,419、引数 なし）
- `test_opencode_base_applies_to_monitor_only_worker_display`（test_gate.py:422、assert 行 432,433,434,435、引数 なし）
- `test_opencode_base_applies_to_default_worker`（test_gate.py:438、assert 行 447,448、引数 なし）
- `test_opencode_base_does_not_hide_other_provider_reserve`（test_gate.py:451、assert 行 464,465、引数 なし）
- `test_opencode_accounts_are_not_combined_for_base_exception`（test_gate.py:468、assert 行 478,479、引数 なし）
- `test_opencode_base_slack_missing_is_not_filled_from_short_window`（test_gate.py:482、assert 行 493,494,495、引数 なし）
- `test_any_provider_with_30d_window_uses_it_as_base_quota`（test_gate.py:512、assert 行 522,523、引数 なし）
- `test_monthly_base_map_rule`（test_gate.py:526、assert 行 534,536、引数 なし）
- `test_commandcode_weekly_over_does_not_reserve_when_30d_is_spare`（test_gate.py:541、assert 行 551,552,553,554,556,557、引数 なし）
- `test_commandcode_exhausted_short_window_stops`（test_gate.py:560、assert 行 569,570,571、引数 なし）
- `test_commandcode_short_below_floor_overrides_30d`（test_gate.py:574、assert 行 582,583,584、引数 なし）
- `test_commandcode_without_30d_keeps_worst_of`（test_gate.py:587、assert 行 596,597、引数 なし）
- `test_commandcode_extra_account_uses_its_own_30d_base`（test_gate.py:600、assert 行 612,613,614、引数 なし）
- `test_commandcode_accounts_are_not_combined_for_base_exception`（test_gate.py:617、assert 行 628,629、引数 なし）
- `test_commandcode_base_does_not_hide_other_provider_stop`（test_gate.py:632、assert 行 644,645、引数 なし）
- `test_commandcode_base_does_not_hide_other_provider_reserve`（test_gate.py:648、assert 行 661,662、引数 なし）
- `test_commandcode_base_applies_to_default_worker`（test_gate.py:665、assert 行 674,675、引数 なし）
- `test_base_quota_applies_independently_to_mixed_opencode_commandcode_worker`（test_gate.py:678、assert 行 690,691、引数 なし）
- `test_base_quota_ignores_malformed_window_key`（test_gate.py:694、assert 行 706,707、引数 なし）
- `test_breakdown_windows_never_judged`（test_gate.py:713、assert 行 721,724、引数 なし）
- `test_breakdown_still_triggers_worker_stale`（test_gate.py:727、assert 行 735、引数 なし）
- `test_wildcard_prefix`（test_gate.py:741、assert 行 747,749、引数 なし）
- `test_cards_used_when_windows_missing`（test_gate.py:753、assert 行 758、引数 なし）
- `test_stale_error_marks_unknown`（test_gate.py:764、assert 行 768、引数 なし）
- `test_old_fetched_at_marks_unknown`（test_gate.py:771、assert 行 775,778、引数 なし）
- `test_fetched_at_exactly_stale_minutes_is_still_fresh`（test_gate.py:781、assert 行 788、引数 なし）
- `test_broken_fetched_at_marks_unknown`（test_gate.py:791、assert 行 795、引数 なし）
- `test_future_fetched_at_beyond_tolerance_is_stale`（test_gate.py:798、assert 行 804、引数 なし）
- `test_future_fetched_at_within_tolerance_is_fresh`（test_gate.py:807、assert 行 812、引数 なし）
- `test_huge_stale_minutes_does_not_overflow`（test_gate.py:815、assert 行 820、引数 なし）
- `test_missing_fetched_at_is_trusted_when_file_fresh`（test_gate.py:823、assert 行 826、引数 なし）
- `test_missing_windows_give_unknown_missing`（test_gate.py:829、assert 行 832,833、引数 なし）
- `test_error_provider_gives_unknown_error`（test_gate.py:836、assert 行 840、引数 なし）
- `test_error_provider_propagates_to_windows_of_same_provider`（test_gate.py:843、assert 行 849、引数 なし）
- `test_stale_wins_over_error`（test_gate.py:852、assert 行 856、引数 なし）
- `test_unknown_status_json_is_fail_open`（test_gate.py:859、assert 行 862,865、引数 なし）
- `test_default_workers_are_present_providers_with_independent_windows`（test_gate.py:871、assert 行 881,883,884,885、引数 なし）
- `test_default_workers_exclude_routing_only_windows`（test_gate.py:888、assert 行 898,899,902,903,904,905、引数 なし）
- `test_claude_routines_window_is_display_only`（test_gate.py:908、assert 行 916,919,920,924,925、引数 なし）
- `test_claude_model_weekly_windows_still_route`（test_gate.py:931、assert 行 938,941,942、引数 model_status, remaining, verdict）
- `test_vanished_window_ignores_unnamed_display_only_sibling`（test_gate.py:945、assert 行 951、引数 なし）
- `test_default_workers_tolerate_unhashable_window_id`（test_gate.py:954、assert 行 959,961、引数 なし）
- `test_default_worker_order_follows_known_providers`（test_gate.py:964、assert 行 968,976、引数 なし）
- `test_burn_promotes_go_and_reserve_to_boost`（test_gate.py:982、assert 行 989,990,991、引数 なし）
- `test_burn_keeps_boost_and_does_not_lift_stop_or_unknown`（test_gate.py:994、assert 行 1002,1003,1004,1005,1006、引数 なし）
- `test_expired_burn_is_ignored`（test_gate.py:1009、assert 行 1013,1014、引数 なし）
- `test_reset_credits_counted_for_display_only`（test_gate.py:1020、assert 行 1030,1032、引数 なし）
- `test_use_credits_makes_exhausted_codex_go`（test_gate.py:1038、assert 行 1042、引数 なし）
- `test_use_credits_empty_keeps_exhausted_stop`（test_gate.py:1045、assert 行 1048、引数 なし）
- `test_use_credits_zero_balance_keeps_stop`（test_gate.py:1051、assert 行 1055、引数 なし）
- `test_use_credits_ignores_labeled_limit_balance`（test_gate.py:1058、assert 行 1065、引数 なし）
- `test_use_credits_ignores_stale_balance`（test_gate.py:1068、assert 行 1073、引数 なし）
- `test_use_credits_does_not_lift_below_floor_with_quota_left`（test_gate.py:1076、assert 行 1081、引数 なし）
- `test_use_credits_line_shows_paid_credits`（test_gate.py:1084、assert 行 1088、引数 なし）
- `test_use_credits_with_burn_becomes_boost`（test_gate.py:1091、assert 行 1096、引数 なし）
- `test_use_credits_requires_all_providers_in_worker`（test_gate.py:1099、assert 行 1105、引数 なし）
- `test_credit_providers_returns_providers_with_credit_balance`（test_gate.py:1121、assert 行 1123、引数 なし）
- `test_credit_providers_requires_provider_in_use_credits`（test_gate.py:1126、assert 行 1127、引数 なし）
- `test_credit_providers_rejects_unusable_balances`（test_gate.py:1137、assert 行 1138、引数 balance）
- `test_credit_providers_tolerates_broken_input`（test_gate.py:1141、assert 行 1142,1143,1144、引数 なし）
- `test_line_matches_quota_gate_format`（test_gate.py:1150、assert 行 1169、引数 なし）
- `test_line_shows_credits_burn_and_no_reset_time`（test_gate.py:1179、assert 行 1196、引数 なし）
- `test_line_unknown_and_stale_markers`（test_gate.py:1203、assert 行 1211、引数 なし）
- `test_line_rounds_remaining_like_quota_gate`（test_gate.py:1214、assert 行 1220,1221,1222,1223、引数 なし）
- `test_norm_remaining_drops_non_finite_values`（test_gate.py:1226、assert 行 1227,1228,1229,1230,1231,1232,1233、引数 なし）
- `test_line_without_remaining_shows_question_mark`（test_gate.py:1236、assert 行 1242、引数 なし）
- `test_line_english_wording`（test_gate.py:1245、assert 行 1258、引数 なし）
- `test_line_shows_smallest_slack_across_windows`（test_gate.py:1270、assert 行 1281,1283,1284、引数 なし）
- `test_line_skips_slack_for_incomplete_windows`（test_gate.py:1287、assert 行 1299,1300,1305、引数 なし）
- `test_slack_clamps_reset_time`（test_gate.py:1309、assert 行 1312、引数 resets_hours, expected）
- `test_line_keeps_quota_gate_prefix_with_slack`（test_gate.py:1315、assert 行 1321,1322、引数 なし）
- `test_slack_window_labels_and_english_wording`（test_gate.py:1325、assert 行 1330,1332,1333,1334,1339、引数 なし）
- `test_line_slack_separates_window_from_number`（test_gate.py:1342、assert 行 1355,1357、引数 なし）
- `test_slack_window_label_distinguishes_short_windows`（test_gate.py:1360、assert 行 1368,1373、引数 なし）
- `test_slack_skips_routing_only_windows`（test_gate.py:1376、assert 行 1381,1382,1387、引数 なし）
- `test_stale_lines_match_quota_gate`（test_gate.py:1393、assert 行 1396,1400,1402,1405,1410、引数 tmp_path）
- `test_check_messages`（test_gate.py:1416、assert 行 1421,1425,1429,1431,1432、引数 なし）
- `test_check_message_without_remaining_uses_status`（test_gate.py:1435、assert 行 1439,1440、引数 なし）
- `test_load_status_states`（test_gate.py:1446、assert 行 1449,1451,1453,1457,1461,1464,1466、引数 tmp_path）
- `test_load_status_future_updated_at_is_stale`（test_gate.py:1469、assert 行 1474,1479,1480、引数 tmp_path）
- `test_load_status_huge_stale_minutes_does_not_overflow`（test_gate.py:1483、assert 行 1490、引数 tmp_path）
- `test_burn_store_clear_and_purge`（test_gate.py:1493、assert 行 1498,1500,1502,1504,1506,1510、引数 tmp_path）
- `test_parse_until`（test_gate.py:1513、assert 行 1516,1518,1520,1521,1524,1525,1526,1527,1528、引数 なし）
- `test_routing_config_defaults`（test_gate.py:1534、assert 行 1536,1537,1538,1539,1540,1541、引数 tmp_path）
- `test_routing_config_load_and_roundtrip`（test_gate.py:1544、assert 行 1552,1553,1554,1555,1556,1557,1560,1561,1562,1564,1565、引数 tmp_path）
- `test_floor_hours_zero_roundtrip`（test_gate.py:1574、assert 行 1576,1577、引数 なし）
- `test_routing_config_invalid_raises`（test_gate.py:1619、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, text）
- `test_routing_config_unknown_subkey_ignored`（test_gate.py:1626、assert 行 1633,1634、引数 tmp_path, caplog）
- `test_build_status_writes_windows_unfiltered_and_always`（test_gate.py:1662、assert 行 1669,1671,1672,1673,1674,1675,1676,1677,1679,1681、引数 tmp_path）
- `test_build_status_writes_routing_when_enabled`（test_gate.py:1684、assert 行 1691,1693,1694,1695,1696、引数 tmp_path）
- `test_build_status_model_lines_show_gemini_unknown_without_windows`（test_gate.py:1699、assert 行 1711,1713、引数 tmp_path）
- `test_build_status_windows_honors_all_windows_over_cards`（test_gate.py:1716、assert 行 1724,1725、引数 tmp_path）
- `test_routing_result_dict_shape`（test_gate.py:1728、assert 行 1733,1734,1735,1736、引数 なし）
- `test_format_line_empty_workers_returns_empty_string`（test_gate.py:1741、assert 行 1743、引数 なし）
- `test_short_over_boundaries`（test_gate.py:1756、assert 行 1758,1761、引数 gap, expected）
- `test_short_margin`（test_gate.py:1768、assert 行 1770、引数 length, gap, margin, expected）
- `test_short_over_missing_data_is_reserve`（test_gate.py:1774、assert 行 1782、引数 broken）
- `test_long_window_preserves_rules`（test_gate.py:1785、assert 行 1787,1789,1791,1793、引数 なし）
- `test_short_over_hysteresis_and_idempotence`（test_gate.py:1796、assert 行 1798,1802,1803,1805,1807,1809,1812、引数 なし）
- `test_mixed_windows`（test_gate.py:1817、assert 行 1822、引数 weekly, short, expected）
- `test_holds_track_each_window_even_when_not_representative_or_burned`（test_gate.py:1825、assert 行 1829,1830,1834,1835、引数 なし）
- `test_engine_writes_and_reuses_previous_routing`（test_gate.py:1838、assert 行 1856,1860,1861,1865,1866、引数 tmp_path, monkeypatch、置換あり）
- `test_hysteresis_survives_unjudged_windows`（test_gate.py:1870、assert 行 1885,1886,1887,1889,1890、引数 interruption）
- `test_unjudged_expired_holds_are_discarded`（test_gate.py:1893、assert 行 1901、引数 なし）
- `test_expired_hold_does_not_affect_judgment_or_idempotence`（test_gate.py:1904、assert 行 1913,1914,1915、引数 なし）
- `test_judged_window_clears_hold_after_interruption`（test_gate.py:1918、assert 行 1924,1925,1927、引数 なし）
- `test_hold_is_replaced_for_judged_window_while_another_remains_unjudged`（test_gate.py:1930、assert 行 1938,1939,1940、引数 なし）
- `test_reserve_without_reset_has_no_dangling_separator`（test_gate.py:1943、assert 行 1945,1946、引数 なし）
- `test_english_credit_singular_and_plural`（test_gate.py:1949、assert 行 1952,1954、引数 なし）
- `test_monitor_only_overrides_verdict_and_keeps_display_data`（test_gate.py:1958、assert 行 1966,1968,1969,1970,1971,1972,1973、引数 case）
- `test_off_store_clear`（test_gate.py:1976、assert 行 1980,1982、引数 tmp_path）
- `test_engine_reads_monitor_only_and_records_it`（test_gate.py:1985、assert 行 1999,2000、引数 tmp_path, monkeypatch、置換あり）
- `test_off_does_not_include_balance_only_workers`（test_gate.py:2004、assert 行 2009、引数 name）
- `test_burn_concurrent_updates_preserve_each_worker`（test_gate.py:2012、assert 行 2034、引数 tmp_path, monkeypatch、置換あり）
- `test_partial_window_match_judges_remaining_windows`（test_gate.py:2041、assert 行 2049、引数 patterns）
- `test_partial_window_match_with_fetch_error_stays_unknown`（test_gate.py:2052、assert 行 2056、引数 なし）
- `test_spare_hysteresis_and_reset`（test_gate.py:2059、assert 行 2063,2064,2067,2070,2074,2076,2079、引数 なし）
- `test_long_over_near_reset`（test_gate.py:2083、assert 行 2089,2090、引数 minutes, verdict）
- `test_long_over_margin_config`（test_gate.py:2093、assert 行 2095,2096、引数 なし）
- `test_status_roundtrip_preserves_spare_hysteresis`（test_gate.py:2102、assert 行 2112,2115,2116、引数 tmp_path）
- `test_spare_hold_survives_unjudged_data_and_floor_precedes_long_margin`（test_gate.py:2119、assert 行 2126,2127,2131,2134、引数 なし）
- `test_long_over_rounding`（test_gate.py:2139、assert 行 2147,2149,2150、引数 minutes, verdict, reason）
- `test_fable_follows_overall_weekly_rounding`（test_gate.py:2153、assert 行 2164、引数 なし）
- `test_over_rounding_when_only_rounded_up_use_exceeds_pace_line`（test_gate.py:2167、assert 行 2178,2184,2185、引数 なし）
- `test_burst_reserves_long_window_even_when_status_is_spare`（test_gate.py:2191、assert 行 2198,2199,2201,2202、引数 なし）
- `test_burst_outside_reset_or_unparseable_keeps_pace_verdict`（test_gate.py:2206、assert 行 2215、引数 burst）
- `test_short_window_ignores_burst`（test_gate.py:2218、assert 行 2224、引数 なし）
- `test_burst_precedes_over_near_reset`（test_gate.py:2227、assert 行 2234,2235、引数 なし）
- `test_burst_near_reset_is_not_burst`（test_gate.py:2240、assert 行 2247、引数 pace, expected）
- `test_burst_ignores_fresh_window`（test_gate.py:2250、assert 行 2256、引数 なし）
- `test_burst_ignores_window_without_length`（test_gate.py:2259、assert 行 2263、引数 なし）
- `test_burst_in_the_past_is_ignored`（test_gate.py:2266、assert 行 2272、引数 なし）
- `test_burst_hold_lasts_thirty_minutes_then_expires`（test_gate.py:2275、assert 行 2281,2282,2283,2287,2288,2291,2292、引数 なし）
- `test_burst_hold_is_dropped_when_reset_changes`（test_gate.py:2295、assert 行 2301,2305,2306、引数 なし）
- `test_burn_promotes_burst_to_boost`（test_gate.py:2309、assert 行 2316,2317、引数 なし）
- `test_review_line_sorted_by_verdict_and_model_lines_unchanged`（test_gate.py:2320、assert 行 2337,2340、引数 なし）
- `test_reset_passed_window_is_treated_as_reset`（test_gate.py:2347、assert 行 2352、引数 pace, remaining）
- `test_reset_exactly_now_is_treated_as_reset`（test_gate.py:2355、assert 行 2358、引数 なし）
- `test_reset_passed_window_reports_reset_values`（test_gate.py:2361、assert 行 2366,2367,2368、引数 なし）
- `test_reset_passed_window_without_length_has_unknown_next_reset`（test_gate.py:2371、assert 行 2374、引数 なし）
- `test_spare_above_pace_line_is_go_not_boost`（test_gate.py:2380、assert 行 2387,2388,2390、引数 なし）
- `test_spare_below_pace_line_stays_boost`（test_gate.py:2393、assert 行 2397、引数 なし）
- `test_spare_without_pace_line_is_unchanged`（test_gate.py:2400、assert 行 2403、引数 なし）
- `test_short_on_track_above_pace_line_is_go`（test_gate.py:2406、assert 行 2411、引数 なし）
- `test_window_item_carries_ideal_used`（test_gate.py:2414、assert 行 2423、引数 なし）
- `test_off_providers_only_when_every_user_is_off`（test_gate.py:2426、assert 行 2429,2430,2431、引数 なし）
- `test_off_providers_keeps_provider_with_a_live_worker`（test_gate.py:2434、assert 行 2437,2438、引数 なし）
- `test_off_providers_ignores_non_routing_providers`（test_gate.py:2441、assert 行 2445,2446,2449、引数 なし）
- `test_auto_monitor_providers_match_non_recommendable_registry`（test_gate.py:2452、assert 行 2457、引数 なし）
- `test_off_providers_always_includes_muse_even_with_custom_workers`（test_gate.py:2460、assert 行 2463,2465,2466、引数 なし）
- `test_auto_monitor_workers_only_muse_only_workers`（test_gate.py:2469、assert 行 2472,2474,2475,2477,2478,2479,2480,2481、引数 なし）
- `test_effective_off_adds_auto_workers_and_keeps_stored_ones`（test_gate.py:2484、assert 行 2486,2488,2490、引数 なし）
- `test_evaluate_muse_is_disabled_without_user_setting`（test_gate.py:2493、assert 行 2497、引数 なし）
- `test_no_agent_providers_is_empty`（test_gate.py:2503、assert 行 2505、引数 なし）
- `test_no_agent_workers_only_target_provider_workers`（test_gate.py:2508、assert 行 2514,2516,2517,2519,2520,2521,2522,2523,2525、引数 monkeypatch、置換あり）
- `test_no_agent_mechanism_forces_stop_with_display_data_kept`（test_gate.py:2528、assert 行 2534,2535,2536,2537、引数 monkeypatch、置換あり）
- `test_no_agent_mechanism_stops_even_when_unjudgeable`（test_gate.py:2541、assert 行 2548、引数 monkeypatch, case、置換あり）
- `test_no_agent_worker_off_keeps_disabled_display`（test_gate.py:2551、assert 行 2557,2558、引数 monkeypatch、置換あり）
- `test_evaluate_stale_status_skips_default_no_agent_unless_model_names_it`（test_gate.py:2561、assert 行 2565,2568、引数 monkeypatch、置換あり）
- `test_gemini_uses_normal_quota_verdicts`（test_gate.py:2577、assert 行 2580、引数 pace, remaining, expected）
- `test_gemini_unjudgeable_is_fail_open`（test_gate.py:2586、assert 行 2593、引数 case, expected_reason）
- `test_gemini_worker_off_keeps_disabled_display`（test_gate.py:2596、assert 行 2602,2603、引数 なし）
- `test_gemini_burn_promotes_go_to_boost`（test_gate.py:2606、assert 行 2611,2612,2614、引数 なし）
- `test_line_treats_gemini_normally_in_both_languages`（test_gate.py:2617、assert 行 2622,2623、引数 なし）
- `test_model_lines_use_gemini_normal_verdict`（test_gate.py:2626、assert 行 2637,2639、引数 なし）
- `test_evaluate_default_gemini_absent_without_windows_or_status`（test_gate.py:2642、assert 行 2646,2652,2656、引数 なし）
- `test_evaluate_explicit_workers_do_not_add_default_gemini`（test_gate.py:2659、assert 行 2664,2667,2668、引数 なし）
- `test_explicit_gemini_config_content_uses_data_sources_normally`（test_gate.py:2671、assert 行 2677,2679,2682、引数 なし）
- `test_check_message_no_agent_reason_both_languages`（test_gate.py:2685、assert 行 2687,2689、引数 なし）
- `test_vanished_window_of_live_provider_is_ignored`（test_gate.py:2693、assert 行 2700,2701、引数 なし）
- `test_missing_window_of_other_provider_still_missing`（test_gate.py:2704、assert 行 2708、引数 なし）
- `test_vanished_window_with_unlisted_sibling_stays_missing`（test_gate.py:2711、assert 行 2716、引数 なし）
- `test_mixed_file_and_api_patterns_check_api_staleness`（test_gate.py:2719、assert 行 2726、引数 なし）
- `test_named_routing_only_window_missing_stays_missing`（test_gate.py:2729、assert 行 2733、引数 なし）
- `test_legacy_cards_status_does_not_tolerate_vanished_window`（test_gate.py:2736、assert 行 2741、引数 なし）
- `test_reset_credit_expiry_display`（test_gate.py:2749、assert 行 2756,2757,2758、引数 days, lang, label）
- `test_reset_credit_earliest_valid_and_unknown_expiry`（test_gate.py:2761、assert 行 2771,2772,2773,2776、引数 なし）
- `test_burn_providers_defaults_and_explicit_workers`（test_gate.py:2779、assert 行 2780,2781,2786,2787,2788、引数 なし）
- `test_burn_providers_filters_mapping_expiry`（test_gate.py:2791、assert 行 2796,2797,2798、引数 なし）
- `test_burn_providers_accounts_and_globs`（test_gate.py:2802、assert 行 2805、引数 なし）
- `test_reset_credit_expiry_just_after_seven_days`（test_gate.py:2808、assert 行 2814,2815、引数 なし）
- `test_reset_credit_earliest_mixed_timezones`（test_gate.py:2818、assert 行 2822、引数 なし）
- `test_representative_window_is_serialized`（test_gate.py:2825、assert 行 2829,2830,2831,2832、引数 なし）
- `test_representative_non_string_window_id_is_not_serialized`（test_gate.py:2836、assert 行 2848,2849、引数 monkeypatch, disabled、置換あり）
- `test_burn_until_reset_storage_and_display`（test_gate.py:2852、assert 行 2857,2859,2860,2862,2863、引数 tmp_path）
- `test_burn_reset_shift_requires_fresh_measured_window`（test_gate.py:2870、assert 行 2880,2883、引数 minutes, stale, estimated, expected）
- `test_explicit_deadline_survives_later_weekly_reset`（test_gate.py:2886、assert 行 2891,2892,2893、引数 なし）
- `test_burn_tracks_original_window_even_when_representative_changes`（test_gate.py:2896、assert 行 2902,2906,2907,2908,2910,2911、引数 なし）
- `test_reconcile_preserves_concurrent_changes`（test_gate.py:2914、assert 行 2921,2923,2925、引数 tmp_path, monkeypatch、置換あり）
- `test_burn_value_converts_utc_to_local`（test_gate.py:2928、assert 行 2930,2933、引数 monkeypatch、置換あり）
- `test_store_burn_rejects_invalid_targets`（test_gate.py:2937、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, value）

### tests/test_gemini.py

テスト関数 61 件、構文上の assert 206 件、置換呼び出しを直接含む関数 18 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.providers, quotacanvas.render。
直接呼び出し例: gemini._agy_usage, gemini.fetch, gemini.parse_usage, (real_agy / 'usage_ran').exists, shlex.quote, kwargs['env']['PATH'].split, subprocess.TimeoutExpired, gemini._parse_version, time.monotonic, gemini.set_token_refresh, os.stat, _record(real_agy, 'path').strip().split。
定義 fixture: fake_agy:198, real_keychain:205, real_agy:416, _reset_plan_cache:1125, _reset_child:1132。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_usage_env_is_a_whitelist`（test_gemini.py:253、assert 行 260,261,262、引数 monkeypatch、置換あり）
- `test_agy_usage_success`（test_gemini.py:265、assert 行 267,269,271,272,273,274,277,279,280,281,282,283,286,287,290,292、引数 fake_agy）
- `test_agy_usage_browser_stubs_exist_while_running`（test_gemini.py:295、assert 行 317,320,321,323、引数 monkeypatch, fake_agy）
- `test_agy_usage_refuses_old_version`（test_gemini.py:327、assert 行 332,333,334、引数 monkeypatch, fake_agy, version）
- `test_agy_usage_refuses_unknown_version`（test_gemini.py:339、assert 行 344,345、引数 monkeypatch, fake_agy, version）
- `test_agy_usage_accepts_minimum_version`（test_gemini.py:348、assert 行 350,351、引数 monkeypatch, fake_agy）
- `test_agy_version_timeout_is_reported`（test_gemini.py:354、assert 行 360,361,362,363,364、引数 monkeypatch, fake_agy）
- `test_parse_version_accepts_plain_triple`（test_gemini.py:367、assert 行 368,369,370、引数 なし）
- `test_parse_version_rejects_noise`（test_gemini.py:373、assert 行 377、引数 なし）
- `test_real_fake_agy_kills_leftover_grandchild_before_removing_stubs`（test_gemini.py:484、assert 行 497,500,504,505、引数 real_agy）
- `test_real_fake_agy_infinite_usage_stdout_fails_without_buffering`（test_gemini.py:536、assert 行 544,545,546、引数 real_agy）
- `test_real_fake_agy_infinite_version_stdout_does_not_run_usage`（test_gemini.py:549、assert 行 557,558,559、引数 real_agy）
- `test_real_fake_agy_fullwidth_version_does_not_run_usage`（test_gemini.py:562、assert 行 567,568、引数 real_agy）
- `test_real_fake_agy_unconfirmed_stop_keeps_stubs_and_fails`（test_gemini.py:571、assert 行 591,593,595,596,597,598,601,602,603,604、引数 real_agy, monkeypatch、置換あり）
- `test_real_fake_agy_end_to_end`（test_gemini.py:607、assert 行 611,613,615,619,620,622,623,625、引数 real_agy）
- `test_real_fake_agy_browser_stub_prevents_open`（test_gemini.py:628、assert 行 631、引数 real_agy）
- `test_real_fake_agy_old_version_does_not_run_usage`（test_gemini.py:634、assert 行 642,643、引数 real_agy）
- `test_real_fake_agy_version_timeout_does_not_run_usage`（test_gemini.py:646、assert 行 663,664,665、引数 real_agy, monkeypatch、置換あり）
- `test_agy_usage_missing`（test_gemini.py:668、assert 行 672、引数 なし）
- `test_agy_usage_error_status`（test_gemini.py:676、assert 行 681,682,683、引数 monkeypatch, fake_agy, caplog, status）
- `test_agy_usage_invalid_output`（test_gemini.py:686、assert 行 691,692、引数 monkeypatch, fake_agy）
- `test_agy_usage_timeout_kills_process_group`（test_gemini.py:695、assert 行 701,703,704、引数 monkeypatch、置換あり）
- `test_agy_usage_timeout_waits_after_kill`（test_gemini.py:707、assert 行 712,713、引数 monkeypatch、置換あり）
- `test_agy_usage_timeout_keeps_child_when_kill_cannot_be_confirmed`（test_gemini.py:716、assert 行 733,734、引数 monkeypatch、置換あり）
- `test_agy_usage_success_keeps_stubs_when_stop_unconfirmed`（test_gemini.py:737、assert 行 758,759,761、引数 monkeypatch、置換あり）
- `test_read_error_with_unconfirmed_stop_keeps_stubs`（test_gemini.py:766、assert 行 790,791,792,796,797,798、引数 monkeypatch, failure、置換あり）
- `test_read_error_with_confirmed_stop_raises_original_and_removes_stubs`（test_gemini.py:803、assert 行 820,821、引数 monkeypatch、置換あり）
- `test_agy_usage_skips_launch_while_previous_child_alive`（test_gemini.py:824、assert 行 843,844,845,846,847、引数 monkeypatch, caplog、置換あり）
- `test_agy_usage_retries_kill_before_next_launch`（test_gemini.py:850、assert 行 869,870,871、引数 monkeypatch、置換あり）
- `test_agy_usage_oserror`（test_gemini.py:874、assert 行 878,879、引数 monkeypatch, fake_agy）
- `test_parse_usage_four_windows`（test_gemini.py:884、assert 行 888,892,893,894,895,896,897,898,899,902,903,904,905,906,907,908,909,911、引数 なし）
- `test_parse_usage_model_windows_carbon_hydrogen`（test_gemini.py:921、assert 行 931,935,936,937,938,939,940,941、引数 なし）
- `test_parse_usage_without_carbon`（test_gemini.py:944、assert 行 951、引数 なし）
- `test_parse_usage_future_model_and_reserved_names`（test_gemini.py:956、assert 行 965,966、引数 なし）
- `test_parse_usage_model_windows_keep_response_order_and_skip_bad`（test_gemini.py:969、assert 行 979、引数 なし）
- `test_parse_usage_identifies_by_bucket_id`（test_gemini.py:982、assert 行 988、引数 なし）
- `test_parse_usage_ignores_unknown_and_broken_buckets`（test_gemini.py:992、assert 行 1005、引数 なし）
- `test_parse_usage_broken_payload_is_empty`（test_gemini.py:1008、assert 行 1011、引数 なし）
- `test_parse_usage_used_percent_is_clamped`（test_gemini.py:1014、assert 行 1022、引数 なし）
- `test_parse_usage_labels_english`（test_gemini.py:1025、assert 行 1031、引数 なし）
- `test_fetch_success`（test_gemini.py:1039、assert 行 1045,1046,1047,1048,1049,1052,1054,1056,1057,1058、引数 real_keychain, fake_agy, monkeypatch）
- `test_plan_name_prefers_paid_tier`（test_gemini.py:1061、assert 行 1070、引数 real_keychain, fake_agy, monkeypatch）
- `test_fetch_plan_unavailable_still_returns_windows`（test_gemini.py:1073、assert 行 1076,1077,1078、引数 fake_agy）
- `test_fetch_plan_http_error_falls_back`（test_gemini.py:1081、assert 行 1085,1086、引数 real_keychain, fake_agy, monkeypatch）
- `test_fetch_plan_expired_token_falls_back`（test_gemini.py:1089、assert 行 1093,1094、引数 real_keychain, fake_agy, monkeypatch）
- `test_fetch_no_buckets_is_an_error`（test_gemini.py:1097、assert 行 1100,1101、引数 monkeypatch, fake_agy）
- `test_fetch_agy_failure_propagates_reason`（test_gemini.py:1104、assert 行 1107、引数 なし）
- `test_plan_name_is_cached_for_6h`（test_gemini.py:1138、assert 行 1144,1145,1146,1149,1150、引数 real_keychain, fake_agy, monkeypatch）
- `test_plan_name_failure_is_not_cached`（test_gemini.py:1153、assert 行 1159,1160,1161、引数 real_keychain, fake_agy, monkeypatch）
- `test_detect_success`（test_gemini.py:1166、assert 行 1168,1169,1170、引数 fake_agy）
- `test_detect_missing_agy`（test_gemini.py:1173、assert 行 1175,1176、引数 なし）
- `test_detect_all_reports_gemini`（test_gemini.py:1179、assert 行 1192,1193,1194,1195,1201、引数 real_keychain, fake_agy, monkeypatch、置換あり）
- `test_atexit_register_is_executed_on_import`（test_gemini.py:1235、assert 行 1242,1244,1245、引数 なし）
- `test_kill_running_child_kills_alive_agy`（test_gemini.py:1248、assert 行 1262,1263,1265、引数 monkeypatch、置換あり）
- `test_kill_running_child_keeps_unconfirmed_agy`（test_gemini.py:1268、assert 行 1276、引数 monkeypatch、置換あり）
- `test_confirmed_stop_removes_kept_stub_dirs`（test_gemini.py:1279、assert 行 1287,1288,1291,1292,1293、引数 monkeypatch, tmp_path、置換あり）
- `test_set_token_refresh_off_kills_running_child`（test_gemini.py:1296、assert 行 1305,1306、引数 monkeypatch、置換あり）
- `test_set_token_refresh_off_confirms_finished_child_group`（test_gemini.py:1309、assert 行 1320,1321、引数 monkeypatch、置換あり）
- `test_set_token_refresh_other_modes_do_not_kill`（test_gemini.py:1324、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_config_gemini_defaults`（test_gemini.py:1335、assert 行 1339,1340,1342,1343,1344、引数 tmp_path）
- `test_config_example_and_brand_color`（test_gemini.py:1347、assert 行 1350,1353、引数 なし）

### tests/test_glm.py

テスト関数 30 件、構文上の assert 61 件、置換呼び出しを直接含む関数 11 件。
入口・依存: quotacanvas.providers。
直接呼び出し例: glm.parse_glm, glm.fetch, glm.parse_glm_mcp, glm.parse_glm_credit_balance。
定義 fixture: fresh_reset_cache:28。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_tokens_limits_keep_existing_keys_and_labels`（test_glm.py:47、assert 行 54,55,56,57、引数 なし）
- `test_week_unit_is_recognized`（test_glm.py:60、assert 行 63、引数 なし）
- `test_credit_limit_is_a_coding_plan_window`（test_glm.py:68、assert 行 78,80,81,82、引数 なし）
- `test_credit_limit_without_percentage_uses_counts`（test_glm.py:85、assert 行 88、引数 なし）
- `test_credit_limit_counts_clamp_to_0_100`（test_glm.py:91、assert 行 97、引数 なし）
- `test_present_percentage_used_when_counts_missing`（test_glm.py:100、assert 行 103、引数 なし）
- `test_unreadable_percentage_is_dropped_not_zero`（test_glm.py:106、assert 行 117,118、引数 なし）
- `test_future_unknown_limit_types_are_skipped`（test_glm.py:121、assert 行 128、引数 なし）
- `test_same_length_limits_keep_higher_usage`（test_glm.py:131、assert 行 138,139、引数 なし）
- `test_time_limit_parses_as_mcp_window`（test_glm.py:144、assert 行 146,147,148,149,150、引数 なし）
- `test_time_limit_without_number_marker_uses_unit`（test_glm.py:153、assert 行 155、引数 なし）
- `test_time_limit_missing`（test_glm.py:158、assert 行 159,160、引数 なし）
- `test_time_limit_is_not_in_parse_glm_windows`（test_glm.py:163、assert 行 170、引数 なし）
- `test_fetch_attaches_mcp_as_breakdown_of_longest_window`（test_glm.py:173、assert 行 182,183,184,185、引数 monkeypatch、置換あり）
- `test_fetch_mcp_alone_is_an_independent_window`（test_glm.py:188、assert 行 192,193、引数 monkeypatch、置換あり）
- `test_fetch_mcp_stays_beside_a_shorter_plan_window`（test_glm.py:196、assert 行 203,204、引数 monkeypatch、置換あり）
- `test_fetch_credit_only_is_success`（test_glm.py:209、assert 行 214,215、引数 monkeypatch、置換あり）
- `test_fetch_nothing_readable_is_error`（test_glm.py:218、assert 行 221,222、引数 monkeypatch、置換あり）
- `test_fetch_balance_only_is_success`（test_glm.py:225、assert 行 232,233,234、引数 monkeypatch、置換あり）
- `test_fetch_empty_limits_without_balance_or_credits_is_error`（test_glm.py:237、assert 行 241,242,243、引数 monkeypatch、置換あり）
- `test_fetch_empty_limits_with_reset_credits_is_success`（test_glm.py:246、assert 行 252,253,254、引数 monkeypatch、置換あり）
- `test_fetch_success_keeps_reset_credits`（test_glm.py:257、assert 行 262,263、引数 monkeypatch、置換あり）
- `test_credit_balance_from_credit_limit`（test_glm.py:268、assert 行 274,275,276、引数 なし）
- `test_credit_balance_missing_or_incomplete`（test_glm.py:279、assert 行 280,281,284、引数 なし）
- `test_fetch_attaches_balance`（test_glm.py:288、assert 行 292、引数 monkeypatch、置換あり）
- `test_fetch_without_credit_limit_has_no_balance`（test_glm.py:295、assert 行 297、引数 monkeypatch、置換あり）
- `test_junk_responses_do_not_raise`（test_glm.py:309、assert 行 311,312、引数 data）
- `test_non_finite_percentage_is_a_broken_response`（test_glm.py:316、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_non_numeric_percentage_string_is_dropped`（test_glm.py:323、assert 行 325、引数 なし）
- `test_parse_glm_ignores_explicit_type_only`（test_glm.py:328、assert 行 332、引数 なし）

### tests/test_glm_credits.py

テスト関数 7 件、構文上の assert 20 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas.providers。
直接呼び出し例: glm.fetch, glm.parse_glm_reset_credits, calls.count, glm.fetch_reset_credits, calls.append, inspect.getsource。
定義 fixture: fresh_cache:25。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_orders_by_expiry_and_reads_utc8`（test_glm_credits.py:29、assert 行 32,34、引数 なし）
- `test_parse_excludes_unavailable_and_expired`（test_glm_credits.py:37、assert 行 43,44,45、引数 なし）
- `test_parse_junk`（test_glm_credits.py:48、assert 行 49,50,51、引数 なし）
- `test_fetch_attaches_credits_and_caches`（test_glm_credits.py:54、assert 行 61,62,68,70,72、引数 monkeypatch、置換あり）
- `test_fetch_failure_keeps_usage_and_previous`（test_glm_credits.py:75、assert 行 87,90,92、引数 monkeypatch、置換あり）
- `test_error_body_is_failure`（test_glm_credits.py:95、assert 行 98,101,102、引数 monkeypatch、置換あり）
- `test_module_never_calls_use_endpoint`（test_glm_credits.py:105、assert 行 107、引数 なし）

### tests/test_grok.py

テスト関数 18 件、構文上の assert 32 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.providers, quotacanvas.providers.grok。
直接呼び出し例: cfg.pop, i18n.set_language, SAMPLE['config'].items, payload['config'].pop, grok_mod.fetch。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_grok_weekly`（test_grok.py:22、assert 行 24,26,27,28,29,31,33,36,37、引数 なし）
- `test_parse_grok_missing_period`（test_grok.py:40、assert 行 41,42、引数 なし）
- `test_parse_grok_zero_usage_omitted`（test_grok.py:45、assert 行 51、引数 なし）
- `test_parse_grok_product_usage_variants`（test_grok.py:54、assert 行 64,65,76、引数 なし）
- `test_parse_grok_product_usage_zero_or_negative_dropped`（test_grok.py:79、assert 行 90、引数 なし）
- `test_parse_grok_product_name_without_grok_prefix`（test_grok.py:93、assert 行 103,105、引数 なし）
- `test_parse_grok_negative_usage_dropped`（test_grok.py:108、assert 行 118,119、引数 なし）
- `test_parse_grok_breakdown_truncated_to_main_used`（test_grok.py:122、assert 行 134、引数 なし）
- `test_parse_grok_duplicate_normalized_key_keeps_first`（test_grok.py:141、assert 行 152、引数 なし）
- `test_parse_grok_weekly_label_english`（test_grok.py:156、assert 行 163,164、引数 なし）
- `test_parse_grok_non_finite_usage_is_invalid`（test_grok.py:171、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_parse_grok_non_finite_product_usage_is_invalid`（test_grok.py:179、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_parse_grok_missing_percent_with_positive_breakdown_is_unknown`（test_grok.py:188、assert 行 193、引数 なし）
- `test_parse_grok_missing_percent_with_zero_breakdown_stays_zero`（test_grok.py:196、assert 行 203、引数 なし）
- `test_parse_grok_missing_product_percent_is_not_zero`（test_grok.py:206、assert 行 212、引数 なし）
- `test_parse_grok_broken_product_percent_is_not_zero`（test_grok.py:216、assert 行 224、引数 なし）
- `test_parse_grok_missing_percent_never_yields_unknown_window_values`（test_grok.py:228、assert 行 234,237、引数 なし）
- `test_fetch_grok_missing_percent_with_breakdown_is_an_error`（test_grok.py:240、assert 行 249,250、引数 monkeypatch、置換あり）

### tests/test_grok_codex_refresh.py

テスト関数 31 件、構文上の assert 107 件、置換呼び出しを直接含む関数 16 件。
入口・依存: quotacanvas, quotacanvas.providers。
直接呼び出し例: mod._refresh_via_cli, cli[mod].configure, mod.set_token_refresh, mod.fetch, killed.append, i18n.set_language, cli[grok].configure, mod._spawn_refresh_thread, clock.advance, grok._refresh_via_cli, mod._kill_running_child, mod._refresh_worker。
定義 fixture: mod:97, clock:130, _reset_state:138, run_cli_mode:148, _fake_cli_path:158, cli:257, no_http:284, requested_refresh:293, sync_refresh:301。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_set_token_refresh_rejects_unknown`（test_grok_codex_refresh.py:321、assert 行 なし（例外・補助関数も確認）、引数 mod）
- `test_off_never_calls_cli`（test_grok_codex_refresh.py:328、assert 行 336,342,343,344、引数 monkeypatch, mod, clock, sync_refresh, cli、置換あり）
- `test_unset_mode_waits_for_run`（test_grok_codex_refresh.py:347、assert 行 354,360,361,362、引数 monkeypatch, mod, clock, sync_refresh, cli、置換あり）
- `test_off_message_english`（test_grok_codex_refresh.py:365、assert 行 376,379、引数 monkeypatch, clock, sync_refresh, cli）
- `test_refreshing_message_english`（test_grok_codex_refresh.py:382、assert 行 395、引数 monkeypatch, mod, clock, sync_refresh, cli）
- `test_fetch_error_starts_refresh_and_reports_auto_refresh`（test_grok_codex_refresh.py:404、assert 行 420,422,423,424,425,427,434,435、引数 monkeypatch, mod, clock, sync_refresh, requested_refresh, cli）
- `test_grok_http_401_starts_refresh`（test_grok_codex_refresh.py:438、assert 行 450,451,452、引数 monkeypatch, mod, clock, sync_refresh, requested_refresh, cli）
- `test_codex_403_is_treated_like_401`（test_grok_codex_refresh.py:455、assert 行 464,465、引数 monkeypatch, mod, clock, sync_refresh, cli）
- `test_missing_credentials_never_spawns_cli`（test_grok_codex_refresh.py:468、assert 行 481,482,483、引数 monkeypatch, mod, clock, sync_refresh, cli、置換あり）
- `test_refresh_success_requires_advance`（test_grok_codex_refresh.py:488、assert 行 494,495,496、引数 monkeypatch, mod, clock, requested_refresh, cli）
- `test_grok_unadvanced_retries_soon_up_to_limit`（test_grok_codex_refresh.py:499、assert 行 506,507,511,512,517,518、引数 monkeypatch, clock, cli）
- `test_codex_unadvanced_keeps_full_cooldown`（test_grok_codex_refresh.py:521、assert 行 526,527,528、引数 monkeypatch, clock, cli）
- `test_grok_child_env_keeps_grok_home`（test_grok_codex_refresh.py:531、assert 行 533,535、引数 monkeypatch、置換あり）
- `test_refresh_nonzero_exit_fails`（test_grok_codex_refresh.py:538、assert 行 542,543,544、引数 monkeypatch, mod, clock, cli）
- `test_popen_failure_does_not_start_cooldown`（test_grok_codex_refresh.py:547、assert 行 552,553,554,555、引数 monkeypatch, mod, clock, cli）
- `test_timeout_kills_process_group`（test_grok_codex_refresh.py:558、assert 行 567,568,569,570,571、引数 monkeypatch, mod, clock, cli、置換あり）
- `test_timeout_keeps_child_when_kill_group_cannot_confirm`（test_grok_codex_refresh.py:574、assert 行 584,585,586、引数 monkeypatch, mod, clock, cli、置換あり）
- `test_next_refresh_skips_launch_while_previous_child_alive`（test_grok_codex_refresh.py:589、assert 行 597,598,602,603,604,605、引数 monkeypatch, mod, clock, cli, caplog、置換あり）
- `test_off_retries_kill_until_child_is_gone`（test_grok_codex_refresh.py:608、assert 行 620,621,630,631、引数 monkeypatch, mod, clock、置換あり）
- `test_launch_env_is_restricted_and_args_match`（test_grok_codex_refresh.py:634、assert 行 646,650,652,656,657,659,660,661,662,663,664,665、引数 monkeypatch, mod, clock, cli、置換あり）
- `test_success_starts_cooldown`（test_grok_codex_refresh.py:668、assert 行 672,673,674,675、引数 monkeypatch, mod, clock, cli）
- `test_cli_not_found_returns_false_without_cooldown`（test_grok_codex_refresh.py:678、assert 行 684,685,686,687,688、引数 monkeypatch, mod, clock, cli, tmp_path、置換あり）
- `test_spawn_runs_at_most_one_thread`（test_grok_codex_refresh.py:693、assert 行 706,707,708,712,713、引数 monkeypatch, mod、置換あり）
- `test_spawn_does_nothing_when_off`（test_grok_codex_refresh.py:717、assert 行 720、引数 monkeypatch, mod、置換あり）
- `test_worker_skips_when_mode_turned_off`（test_grok_codex_refresh.py:723、assert 行 727、引数 monkeypatch, mod, clock, cli）
- `test_atexit_register_is_executed_on_import`（test_grok_codex_refresh.py:736、assert 行 739,743,745,746、引数 name, mod2）
- `test_kill_running_child_via_atexit_handler`（test_grok_codex_refresh.py:749、assert 行 762,764、引数 monkeypatch, mod, clock、置換あり）
- `test_set_token_refresh_off_kills_running_child`（test_grok_codex_refresh.py:767、assert 行 775、引数 monkeypatch, mod, clock、置換あり）
- `test_set_token_refresh_off_ignores_finished_child`（test_grok_codex_refresh.py:778、assert 行 784、引数 monkeypatch, mod, clock、置換あり）
- `test_worker_does_not_request_refresh_when_mode_turned_off`（test_grok_codex_refresh.py:787、assert 行 798,799、引数 monkeypatch, mod, clock, requested_refresh, cli、置換あり）
- `test_worker_skips_wait_when_gap_already_elapsed`（test_grok_codex_refresh.py:804、assert 行 813,814,815、引数 monkeypatch, mod, clock, requested_refresh, cli）

### tests/test_history.py

テスト関数 20 件、構文上の assert 55 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas.history, quotacanvas.models。
直接呼び出し例: history.record, history.samples, path.write_text, history.periods.previous_used, (tmp_path / 'periods.jsonl').exists, path.open, T0.isoformat, History(path).record, path.exists, (tmp_path / 'history.jsonl').write_text, '\n'.join, fh.write。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_record_appends_first_sample`（test_history.py:26、assert 行 29,31,32,33,34,35、引数 tmp_path）
- `test_record_skips_when_nothing_changed_within_gap`（test_history.py:38、assert 行 43,44、引数 tmp_path）
- `test_record_appends_on_used_change`（test_history.py:47、assert 行 51,52、引数 tmp_path）
- `test_record_appends_on_resets_change`（test_history.py:55、assert 行 61、引数 tmp_path）
- `test_record_appends_after_gap_even_if_identical`（test_history.py:64、assert 行 69,70、引数 tmp_path）
- `test_samples_sorted_by_time`（test_history.py:73、assert 行 79、引数 tmp_path）
- `test_samples_isolated_per_window`（test_history.py:82、assert 行 86,87,88、引数 tmp_path）
- `test_creates_missing_directories`（test_history.py:91、assert 行 94、引数 tmp_path）
- `test_broken_lines_are_ignored`（test_history.py:97、assert 行 113,116、引数 tmp_path）
- `test_prune_drops_samples_older_than_retention`（test_history.py:126、assert 行 141、引数 tmp_path）
- `test_default_retention_keeps_samples_from_nine_days_ago`（test_history.py:144、assert 行 154、引数 tmp_path）
- `test_prune_rewrites_at_most_once_per_hour`（test_history.py:157、assert 行 165,171,175、引数 tmp_path）
- `test_decode_and_encode_roundtrip`（test_history.py:178、assert 行 181,182,183,184,185,186,187、引数 なし）
- `test_encode_sample_and_decode_line_roundtrip`（test_history.py:190、assert 行 197,198,199,200,201,204,207,210、引数 なし）
- `test_default_path_points_to_application_support`（test_history.py:213、assert 行 219、引数 なし）
- `test_record_keeps_no_period_while_resets_stay_same`（test_history.py:224、assert 行 232,233,234,236、引数 tmp_path）
- `test_record_period_next_to_history_not_in_home`（test_history.py:239、assert 行 243,244,245,246、引数 tmp_path）
- `test_record_does_not_close_period_when_previous_resets_unknown`（test_history.py:249、assert 行 254,255、引数 tmp_path）
- `test_record_does_not_close_period_when_new_resets_unknown`（test_history.py:258、assert 行 263,264、引数 tmp_path）
- `test_invalid_utf8_history_is_ignored`（test_history.py:267、assert 行 273,274、引数 tmp_path）

### tests/test_history_cache.py

テスト関数 17 件、構文上の assert 48 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.history, quotacanvas.models, quotacanvas.recommend。
直接呼び出し例: history.all_samples, history.record, history.samples, history.periods.previous_used, path.read_text, path.mkdir, history.latest_by_window, path.open, handle.write, tmp.write_text, os.replace, path.read_text(encoding='utf-8').strip。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_all_samples_reads_file_once_for_repeated_calls`（test_history_cache.py:75、assert 行 81,82,83、引数 tmp_path, monkeypatch）
- `test_samples_per_window_reuse_one_parse`（test_history_cache.py:86、assert 行 94,95,96,97,98、引数 tmp_path, monkeypatch）
- `test_external_write_is_picked_up_after_cache`（test_history_cache.py:101、assert 行 105,109,110、引数 tmp_path, monkeypatch）
- `test_atomic_replace_with_same_size_is_picked_up`（test_history_cache.py:113、assert 行 119,121,125,126、引数 tmp_path, monkeypatch）
- `test_record_invalidates_cache_and_appends`（test_history_cache.py:129、assert 行 135,137,139、引数 tmp_path, monkeypatch）
- `test_retention_change_invalidates_cache_and_prunes_immediately`（test_history_cache.py:142、assert 行 150,153、引数 tmp_path, monkeypatch）
- `test_retention_change_does_not_reuse_old_parse`（test_history_cache.py:156、assert 行 160,162,163、引数 tmp_path）
- `test_invalid_retention_after_cache_falls_back_to_default`（test_history_cache.py:166、assert 行 171、引数 tmp_path）
- `test_previous_used_per_window_reads_periods_once`（test_history_cache.py:177、assert 行 184,185,186,187、引数 tmp_path, monkeypatch）
- `test_periods_cache_sees_new_record`（test_history_cache.py:190、assert 行 194,197、引数 tmp_path, monkeypatch）
- `test_run_loop_parses_each_file_once`（test_history_cache.py:203、assert 行 234,235,236,237,238、引数 tmp_path, monkeypatch）
- `test_cache_does_not_change_samples_ordering`（test_history_cache.py:241、assert 行 249,251、引数 tmp_path）
- `test_all_samples_returns_copy`（test_history_cache.py:254、assert 行 259、引数 tmp_path）
- `test_unreadable_history_keeps_last_good_and_reports_error`（test_history_cache.py:262、assert 行 267,268,271,272、引数 tmp_path, monkeypatch）
- `test_history_read_error_is_cleared_after_recovery`（test_history_cache.py:275、assert 行 279,280,283,284、引数 tmp_path）
- `test_invalid_retention_falls_back`（test_history_cache.py:288、assert 行 290、引数 tmp_path, bad）
- `test_sample_dataclass_equality_used_by_cache_tests`（test_history_cache.py:293、assert 行 295、引数 なし）

### tests/test_history_export.py

テスト関数 50 件、構文上の assert 129 件、置換呼び出しを直接含む関数 2 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.history, quotacanvas.models。
直接呼び出し例: history.record, cli.main, history_export.export_payload, path.read_bytes, history_export.summarize, capsys.readouterr, history.all_samples, history_export.payload_to_csv, io.StringIO, csv.DictReader, path.write_text, target.exists。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_export_payload_reads_samples_and_periods`（test_history_export.py:48、assert 行 58,59,60,61,62,63,64、引数 tmp_path）
- `test_export_payload_missing_files_is_empty`（test_history_export.py:67、assert 行 70,71、引数 tmp_path）
- `test_csv_has_header_and_kind_column`（test_history_export.py:74、assert 行 80,81,82,83,84、引数 tmp_path）
- `test_csv_includes_closed_periods_as_period_rows`（test_history_export.py:87、assert 行 96,97,98,99、引数 tmp_path）
- `test_json_payload_is_utf8_and_parses`（test_history_export.py:102、assert 行 107、引数 tmp_path）
- `test_export_never_writes_history`（test_history_export.py:110、assert 行 116,117、引数 tmp_path）
- `test_summarize_reports_latest_change_and_pace`（test_history_export.py:123、assert 行 131,133,134,135,136,137,138,139,140,141,142,143、引数 tmp_path）
- `test_summarize_marks_range_crossing_a_reset`（test_history_export.py:146、assert 行 154,156、引数 tmp_path）
- `test_summarize_hides_change_with_single_sample_in_range`（test_history_export.py:159、assert 行 165,166、引数 tmp_path）
- `test_summarize_marks_passed_reset`（test_history_export.py:169、assert 行 172,173、引数 tmp_path）
- `test_summarize_reports_previous_period_used`（test_history_export.py:176、assert 行 183,184、引数 tmp_path）
- `test_summarize_empty_history`（test_history_export.py:187、assert 行 188、引数 tmp_path）
- `test_format_summary_text_and_empty`（test_history_export.py:191、assert 行 196,197,199、引数 tmp_path）
- `test_retention_default_is_longer_than_old_eight_days`（test_history_export.py:205、assert 行 207,208、引数 tmp_path）
- `test_record_keeps_samples_older_than_eight_days`（test_history_export.py:211、assert 行 219、引数 tmp_path）
- `test_record_prunes_beyond_configured_retention`（test_history_export.py:222、assert 行 229、引数 tmp_path）
- `test_retention_does_not_touch_existing_file_without_record`（test_history_export.py:232、assert 行 237,238、引数 tmp_path）
- `test_invalid_retention_falls_back_to_default`（test_history_export.py:241、assert 行 244、引数 tmp_path）
- `test_config_history_defaults`（test_history_export.py:250、assert 行 252,253、引数 tmp_path）
- `test_config_history_retention_roundtrips`（test_history_export.py:257、assert 行 261,263,264,266、引数 tmp_path）
- `test_config_history_invalid_retention_raises`（test_history_export.py:269、assert 行 278、引数 tmp_path）
- `test_config_unknown_history_key_is_ignored`（test_history_export.py:281、assert 行 286,287、引数 tmp_path, caplog）
- `test_cli_export_json_to_stdout`（test_history_export.py:303、assert 行 308,310,311、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_csv_format_flag`（test_history_export.py:314、assert 行 319,320、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_output_file_infers_csv`（test_history_export.py:323、assert 行 329,330,331,333、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_bad_format`（test_history_export.py:336、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_uses_config_retention`（test_history_export.py:343、assert 行 349,350、引数 tmp_path, monkeypatch, capsys）
- `test_cli_export_never_fetches`（test_history_export.py:353、assert 行 364、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_cli_summary_text`（test_history_export.py:367、assert 行 376,377,378、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_json`（test_history_export.py:381、assert 行 390,392,393,394、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_output_file`（test_history_export.py:397、assert 行 404,405,406,407、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_bad_days`（test_history_export.py:410、assert 行 414、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_never_fetches`（test_history_export.py:417、assert 行 429、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_cli_summary_english_has_no_japanese`（test_history_export.py:432、assert 行 442,443,444、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_empty_history`（test_history_export.py:447、assert 行 451,452、引数 monkeypatch, capsys, tmp_path）
- `test_csv_escapes_commas_quotes_and_newlines`（test_history_export.py:458、assert 行 465,466,467,469,470、引数 tmp_path）
- `test_csv_roundtrip_by_dictreader_with_embedded_newline`（test_history_export.py:473、assert 行 479,480,481、引数 tmp_path）
- `test_cli_export_write_failure_exits_1`（test_history_export.py:484、assert 行 491,493,494、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_write_failure_exits_1`（test_history_export.py:497、assert 行 504,505、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_refuses_to_overwrite_history_file`（test_history_export.py:508、assert 行 513,514,515、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_refuses_to_overwrite_periods_file`（test_history_export.py:518、assert 行 525,526、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_refuses_to_overwrite_history_file`（test_history_export.py:529、assert 行 534,535、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_unreadable_history_exits_1`（test_history_export.py:538、assert 行 544,545、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_unreadable_history_exits_1`（test_history_export.py:548、assert 行 553,554、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_unreadable_periods_exits_1`（test_history_export.py:557、assert 行 562,563、引数 monkeypatch, capsys, tmp_path）
- `test_cli_export_missing_history_still_succeeds`（test_history_export.py:566、assert 行 571,572、引数 monkeypatch, capsys, tmp_path）
- `test_cli_summary_accepts_days_at_bounds`（test_history_export.py:579、assert 行 585,586、引数 monkeypatch, capsys, tmp_path, days）
- `test_cli_summary_rejects_out_of_range_days`（test_history_export.py:590、assert 行 594,595、引数 monkeypatch, capsys, tmp_path, days）
- `test_apply_history_settings_prunes_with_new_days`（test_history_export.py:601、assert 行 610,612,614、引数 tmp_path）
- `test_apply_history_settings_extends_retention_without_losing_rows`（test_history_export.py:617、assert 行 620,624,626、引数 tmp_path）

### tests/test_hooks.py

テスト関数 41 件、構文上の assert 169 件、置換呼び出しを直接含む関数 29 件。
入口・依存: quotacanvas, quotacanvas.atomic, quotacanvas.config, quotacanvas.hooks, quotacanvas.models, quotacanvas.platform_support.config_lock, quotacanvas.status。
直接呼び出し例: runner.handle_status, runner.dispatcher.wait_idle, runner.close, dispatcher.enqueue, dispatcher.wait_idle, path.write_text, ledger.prepare, dispatcher.close, path.read_text, time.monotonic, config.write_text, release_first.set。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_hooks_config_defaults_parse_and_roundtrip`（test_hooks.py:68、assert 行 70,71,72,80,81,82,85,87,89,92、引数 tmp_path）
- `test_hooks_config_rejects_unsafe_or_incomplete_values`（test_hooks.py:104、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, text）
- `test_first_snapshot_is_baseline_and_not_sent`（test_hooks.py:111、assert 行 118,119,121,122、引数 tmp_path、置換あり）
- `test_hook_stdin_is_minimal_json_and_parent_secret_is_not_inherited`（test_hooks.py:127、assert 行 137,144,147,148,149、引数 tmp_path, monkeypatch、置換あり）
- `test_failed_hook_is_not_resent_even_after_restart`（test_hooks.py:152、assert 行 158,161,169,172、引数 tmp_path、置換あり）
- `test_ledger_deduplicates_atomically_and_expires_entries`（test_hooks.py:175、assert 行 179,180,181,182,185,186,187,191、引数 tmp_path）
- `test_reenabled_hook_primes_baseline_before_sending`（test_hooks.py:194、assert 行 207,208,212,213、引数 tmp_path、置換あり）
- `test_dispatch_uses_direct_exec_small_env_and_discards_output`（test_hooks.py:218、assert 行 245,246,251,252,253,254,255,256,257,258、引数 monkeypatch, tmp_path、置換あり）
- `test_oversized_stdin_is_rejected_before_process_start`（test_hooks.py:261、assert 行 267,268,271,272、引数 monkeypatch, tmp_path、置換あり）
- `test_dispatcher_queue_limit_drops_overflow`（test_hooks.py:275、assert 行 279,280,281、引数 monkeypatch、置換あり）
- `test_dispatcher_timeout_stops_hook_process_group`（test_hooks.py:286、assert 行 291,293,294,298,299、引数 tmp_path, caplog、置換あり）
- `test_write_app_files_calls_hook_only_after_successful_status_write`（test_hooks.py:302、assert 行 317,318,319,327、引数 tmp_path, monkeypatch、置換あり）
- `test_run_loop_connects_hook_runner`（test_hooks.py:349、assert 行 380,381,382、引数 monkeypatch, tmp_path, paused、置換あり）
- `test_once_does_not_create_hook_runner`（test_hooks.py:385、assert 行 399,401、引数 monkeypatch, tmp_path、置換あり）
- `test_routing_check_and_notifications_plan_do_not_create_hook_runner`（test_hooks.py:403、assert 行 419,421、引数 monkeypatch, tmp_path, capsys、置換あり）
- `test_disabled_hooks_create_no_ledger_thread_lock_or_process`（test_hooks.py:435、assert 行 437,448,449,450,451、引数 tmp_path, monkeypatch、置換あり）
- `test_handle_status_does_not_wait_for_ledger_lock`（test_hooks.py:454、assert 行 470,471,472、引数 tmp_path、置換あり）
- `test_credit_event_key_is_digest_in_stdin_and_ledger`（test_hooks.py:477、assert 行 484,488,493,494,495,497,498、引数 tmp_path、置換あり）
- `test_oversized_event_is_recorded_without_process_start`（test_hooks.py:501、assert 行 511,514,518,522、引数 tmp_path, monkeypatch、置換あり）
- `test_events_filter_sends_only_selected_kinds`（test_hooks.py:525、assert 行 533,536,539,544、引数 tmp_path、置換あり）
- `test_hooks_default_events_exclude_desktop_only_notifications`（test_hooks.py:547、assert 行 557,559,563、引数 tmp_path、置換あり）
- `test_config_change_discards_unstarted_previous_generation`（test_hooks.py:567、assert 行 593,601,604,607,616,621,622、引数 tmp_path, monkeypatch, change、置換あり）
- `test_legacy_plaintext_ledger_keys_are_migrated_to_digest`（test_hooks.py:625、assert 行 635,638,639,640,641、引数 tmp_path）
- `test_unreadable_or_unknown_ledger_is_preserved_and_not_overwritten`（test_hooks.py:648、assert 行 659,660、引数 tmp_path, text）
- `test_non_regular_ledger_path_is_not_opened_or_replaced`（test_hooks.py:663、assert 行 672,673、引数 tmp_path）
- `test_execution_lock_contention_drops_event_without_waiting`（test_hooks.py:676、assert 行 687,688,691,692、引数 monkeypatch, tmp_path、置換あり）
- `test_execution_lock_contention_in_separate_process_drops_hook`（test_hooks.py:695、assert 行 720,728、引数 tmp_path）
- `test_close_stops_running_hook`（test_hooks.py:731、assert 行 735,736,740,741、引数 tmp_path、置換あり）
- `test_config_reload_invalidate_discards_unstarted_generation_immediately`（test_hooks.py:746、assert 行 771,779,782,785,789,791,796、引数 monkeypatch, tmp_path、置換あり）
- `test_close_after_lock_before_start_never_starts_process`（test_hooks.py:799、assert 行 810,817,818,821,824,830、引数 monkeypatch, tmp_path、置換あり）
- `test_queue_full_credit_event_is_not_reevaluated_in_same_run`（test_hooks.py:833、assert 行 861,870,873,874,875,876,879,881,882,886,887、引数 monkeypatch, tmp_path、置換あり）
- `test_non_regular_status_path_is_not_read_in_run_write`（test_hooks.py:893、assert 行 921,922,923、引数 tmp_path, monkeypatch、置換あり）
- `test_deeply_nested_existing_status_does_not_stop_run_write`（test_hooks.py:926、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, monkeypatch、置換あり）
- `test_unknown_ledger_version_is_preserved_and_not_overwritten`（test_hooks.py:945、assert 行 955,956、引数 tmp_path）
- `test_ledger_version_must_be_exactly_integer_one`（test_hooks.py:960、assert 行 970,972,973、引数 tmp_path, version）
- `test_ledger_missing_version_is_preserved`（test_hooks.py:976、assert 行 985,986、引数 tmp_path）
- `test_corrupt_ledger_error_uses_fixed_reason_without_content`（test_hooks.py:989、assert 行 999,1000、引数 tmp_path）
- `test_process_start_is_ordered_inside_dispatcher_state_lock`（test_hooks.py:1003、assert 行 1029,1036,1037,1043、引数 monkeypatch, tmp_path、置換あり）
- `test_failed_baseline_observation_is_not_new_after_later_prime`（test_hooks.py:1046、assert 行 1085,1086,1089,1090,1094,1095、引数 monkeypatch, tmp_path、置換あり）
- `test_atomic_write_private_mode_is_used_at_creation`（test_hooks.py:1100、assert 行 1113,1114、引数 tmp_path, monkeypatch、置換あり）
- `test_sigterm_handler_raises_system_exit_for_run_cleanup`（test_hooks.py:1117、assert 行 1120、引数 なし）

### tests/test_i18n_render.py

テスト関数 7 件、構文上の assert 29 件、置換呼び出しを直接含む関数 4 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: i18n.t, i18n.set_language, i18n.catalog, cat_ja.items, (i18n.LOCALES_DIR / 'ja').glob, (i18n.LOCALES_DIR / 'en').glob, drawn.append, _fmt_dt_short(datetime(2026, month, 1)).split。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_locales_ja_en_have_same_files_keys_and_fields`（test_i18n_render.py:44、assert 行 47,48,51,54,55、引数 なし）
- `test_en_render_draws_no_japanese`（test_i18n_render.py:86、assert 行 100,102,104,105,106、引数 monkeypatch、置換あり）
- `test_en_advice_texts_have_no_japanese`（test_i18n_render.py:132、assert 行 135,137、引数 なし）
- `test_dates_follow_display_language`（test_i18n_render.py:140、assert 行 144,145,146,147,148,149,154,155、引数 monkeypatch、置換あり）
- `test_en_status_and_advice_wording`（test_i18n_render.py:158、assert 行 160,161,162,163,164,165、引数 monkeypatch、置換あり）
- `test_ja_tight_badge_differs_from_burn_mode`（test_i18n_render.py:170、assert 行 173,174、引数 monkeypatch、置換あり）
- `test_ja_advice_texts_are_japanese_not_keys`（test_i18n_render.py:176、assert 行 180、引数 なし）

### tests/test_keychain.py

テスト関数 13 件、構文上の assert 12 件、置換呼び出しを直接含む関数 6 件。
入口・依存: quotacanvas, quotacanvas.keychain。
直接呼び出し例: keychain.write, keychain.read, keychain.delete, calls[0]['input'].endswith。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_write_uses_security_i_single_stdin_line`（test_keychain.py:34、assert 行 41,43,44,46、引数 monkeypatch、置換あり）
- `test_write_quotes_value_with_spaces_and_symbols`（test_keychain.py:49、assert 行 55、引数 monkeypatch、置換あり）
- `test_write_readback_mismatch_raises`（test_keychain.py:58、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_write_failure_returncode_raises`（test_keychain.py:67、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_write_rejects_bad_values`（test_keychain.py:86、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, value、置換あり）
- `test_read_found`（test_keychain.py:97、assert 行 99、引数 monkeypatch）
- `test_read_missing_returns_none`（test_keychain.py:102、assert 行 104、引数 monkeypatch）
- `test_read_empty_value_returns_none`（test_keychain.py:107、assert 行 109、引数 monkeypatch）
- `test_read_other_error_raises`（test_keychain.py:112、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch）
- `test_delete_found`（test_keychain.py:120、assert 行 122,123、引数 monkeypatch）
- `test_delete_missing_is_success`（test_keychain.py:127、assert 行 129、引数 monkeypatch）
- `test_delete_error_raises`（test_keychain.py:132、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch）
- `test_custom_service_is_passed`（test_keychain.py:138、assert 行 142、引数 monkeypatch、置換あり）

### tests/test_keychain_guard.py

テスト関数 19 件、構文上の assert 71 件、置換呼び出しを直接含む関数 9 件。
入口・依存: quotacanvas, quotacanvas.i18n, quotacanvas.platform_support, quotacanvas.providers。
直接呼び出し例: security.blocked_kind, keychain.read, security.run, security.item_from_args, glm.locate_glm_key, keychain.write, keychain.delete, security.note_failure, security.note_success, gemini._read_entry, claude.read_claude_credentials, clock.advance。
定義 fixture: _reset_state:76, clock:82。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_run_refuses_to_launch_while_disabled`（test_keychain_guard.py:91、assert 行 98,99、引数 monkeypatch, clock, value、置換あり）
- `test_run_launches_when_switch_is_off`（test_keychain_guard.py:103、assert 行 109,110、引数 monkeypatch, clock, value、置換あり）
- `test_item_from_args_reads_service_and_account`（test_keychain_guard.py:115、assert 行 117,119,122、引数 なし）
- `test_run_cools_down_only_the_item_it_touched`（test_keychain_guard.py:125、assert 行 132,133,134、引数 monkeypatch, clock）
- `test_launch_failure_cools_down_every_item`（test_keychain_guard.py:137、assert 行 144,149,150、引数 monkeypatch, clock）
- `test_keychain_operations_do_not_launch_security_while_disabled`（test_keychain_guard.py:155、assert 行 164,171,172、引数 monkeypatch, clock、置換あり）
- `test_keychain_read_timeout_cools_down`（test_keychain_guard.py:175、assert 行 181,182,183,184,187,188,192,193、引数 monkeypatch, clock）
- `test_keychain_read_failure_cools_down`（test_keychain_guard.py:197、assert 行 202,203,206,207,210,211,212、引数 monkeypatch, clock, returncode）
- `test_keychain_missing_item_is_not_cooled_down`（test_keychain_guard.py:215、assert 行 218,219,221,222、引数 monkeypatch, clock）
- `test_keychain_write_failure_cools_down`（test_keychain_guard.py:225、assert 行 234,235,237,238,240,241,242、引数 monkeypatch, clock）
- `test_note_success_clears_timeout_cooldown`（test_keychain_guard.py:248、assert 行 250,253,254、引数 monkeypatch, clock）
- `test_item_success_does_not_clear_another_items_cooldown`（test_keychain_guard.py:257、assert 行 262、引数 monkeypatch, clock）
- `test_cooldown_state_never_holds_secret_output`（test_keychain_guard.py:265、assert 行 271,273、引数 monkeypatch, clock）
- `test_gemini_antigravity_entry_does_not_launch_security_while_disabled`（test_keychain_guard.py:278、assert 行 288,289、引数 monkeypatch, clock、置換あり）
- `test_claude_failure_does_not_block_gemini_read`（test_keychain_guard.py:292、assert 行 299,303,304、引数 monkeypatch, clock、置換あり）
- `test_claude_failure_does_not_block_other_provider_env_key`（test_keychain_guard.py:309、assert 行 316,319,320,321,322,324、引数 monkeypatch, clock、置換あり）
- `test_same_provider_failure_uses_env_fallback`（test_keychain_guard.py:327、assert 行 334,337,338,339,342,343、引数 monkeypatch, clock、置換あり）
- `test_disable_switch_falls_back_to_env_key`（test_keychain_guard.py:346、assert 行 354,355,356、引数 monkeypatch, clock、置換あり）
- `test_disable_switch_falls_back_to_cli_auth_file`（test_keychain_guard.py:359、assert 行 371,372,373、引数 monkeypatch, clock, tmp_path、置換あり）

### tests/test_language_switch.py

テスト関数 5 件、構文上の assert 15 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas, quotacanvas.history, quotacanvas.i18n, quotacanvas.models, quotacanvas.render。
直接呼び出し例: i18n.set_language, cli.build_cards, cli._early_language, cfg.write_text, i18n.current_language, bad.write_text, unk.write_text, Image.new, render_mod._fit_text, calls.append, i18n.t, kw.get。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_no_credentials_fetched_in_ja_is_skipped_in_en`（test_language_switch.py:33、assert 行 38,40,42,44、引数 tmp_path）
- `test_detect_uses_config_language`（test_language_switch.py:50、assert 行 58,59,60、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_config_error_uses_config_language`（test_language_switch.py:63、assert 行 67,68、引数 monkeypatch, capsys, tmp_path）
- `test_early_language_falls_back_to_auto`（test_language_switch.py:71、assert 行 73,76,79、引数 monkeypatch, tmp_path、置換あり）
- `test_exhausted_mark_draws_on_narrow_fill`（test_language_switch.py:91、assert 行 118,119,123、引数 monkeypatch、置換あり）

### tests/test_lastgood_part_of.py

テスト関数 3 件、構文上の assert 6 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas.lastgood, quotacanvas.models。
直接呼び出し例: (NOW + timedelta(days=5)).isoformat, (tmp_path / LAST_GOOD).write_text, NOW.isoformat, LastGood(tmp_path / LAST_GOOD).set, (tmp_path / LAST_GOOD).read_text。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_part_of_roundtrip`（test_lastgood_part_of.py:29、assert 行 33,36、引数 tmp_path）
- `test_part_of_missing_key_reads_as_none`（test_lastgood_part_of.py:40、assert 行 57,58,59、引数 tmp_path）
- `test_non_dict_window_entry_skips_only_that_window`（test_lastgood_part_of.py:62、assert 行 81、引数 tmp_path）

### tests/test_layout_columns.py

テスト関数 14 件、構文上の assert 35 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: NOW.astimezone, expected_large.items, cards.extend, provider.title, sp.main.split, boxes.clear。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_group_columns_pairs_consecutive_smalls_anywhere`（test_layout_columns.py:28、assert 行 34、引数 なし）
- `test_group_columns_single_small_starts_new_column`（test_layout_columns.py:38、assert 行 43、引数 なし）
- `test_group_columns_odd_smalls_leave_last_bottom_empty`（test_layout_columns.py:47、assert 行 50、引数 なし）
- `test_auto_layout_up_to_four_services_all_large`（test_layout_columns.py:67、assert 行 69、引数 なし）
- `test_auto_layout_n5_to_n8_fill_four_columns`（test_layout_columns.py:72、assert 行 77,79,81、引数 なし）
- `test_auto_layout_keeps_at_most_eight_services`（test_layout_columns.py:84、assert 行 86,87、引数 なし）
- `test_auto_layout_small_drops_subs_large_keeps_subs`（test_layout_columns.py:90、assert 行 103,104,105、引数 なし）
- `test_render_left_stacked_columns_returns_canvas`（test_layout_columns.py:111、assert 行 120,137,139、引数 monkeypatch）
- `test_render_empty_top_slot_keeps_bottom_position`（test_layout_columns.py:155、assert 行 161,162,164,165、引数 monkeypatch）
- `test_render_unresolvable_small_keeps_slot_position`（test_layout_columns.py:168、assert 行 176,177,178,185,187,188,189、引数 monkeypatch）
- `test_render_unresolvable_large_column_disappears`（test_layout_columns.py:192、assert 行 198,199,201、引数 monkeypatch）
- `test_render_fully_empty_small_column_disappears`（test_layout_columns.py:204、assert 行 211,212、引数 monkeypatch）
- `test_render_five_columns_is_allowed`（test_layout_columns.py:215、assert 行 221,222、引数 monkeypatch）
- `test_render_more_than_five_columns_is_capped`（test_layout_columns.py:225、assert 行 231,232、引数 monkeypatch）

### tests/test_layout_five_columns.py

テスト関数 2 件、構文上の assert 10 件、置換呼び出しを直接含む関数 2 件。
入口・依存: quotacanvas, quotacanvas.i18n, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: txt.startswith。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_local_card_texts_fit_and_do_not_overlap_in_five_columns`（test_layout_five_columns.py:65、assert 行 74,82,84,85,86、引数 monkeypatch、置換あり）
- `test_large_panel_label_fits_in_five_columns`（test_layout_five_columns.py:89、assert 行 97,103,106,107,110、引数 monkeypatch、置換あり）

### tests/test_local.py

テスト関数 103 件、構文上の assert 253 件、置換呼び出しを直接含む関数 21 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.gate, quotacanvas.history, quotacanvas.i18n, quotacanvas.models, quotacanvas.providers, quotacanvas.providers.local, quotacanvas.render, quotacanvas.status。
直接呼び出し例: p.write_text, result.worker, urllib.error.URLError, gate.judge_local, urllib.error.HTTPError, io.BytesIO, keychain.KeychainError, providers.local._http_get_text, poller.fetch, calls.append, (tmp_path / 'burn.json').exists, got.shown_name。
定義 fixture: _no_real_local_keychain:70, _no_real_sleep:83, _restore_language:89。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_metrics_sums_labeled_series`（test_local.py:139、assert 行 141,142,143、引数 なし）
- `test_parse_metrics_ignores_comments_and_blank_lines`（test_local.py:146、assert 行 148、引数 なし）
- `test_parse_metrics_accepts_timestamp_suffix`（test_local.py:151、assert 行 152、引数 なし）
- `test_parse_metrics_skips_unattributable_lines`（test_local.py:159、assert 行 161、引数 line）
- `test_parse_metrics_reports_broken_metric_names`（test_local.py:169、assert 行 172,173、引数 line）
- `test_parse_metrics_label_value_may_contain_braces_and_quotes`（test_local.py:176、assert 行 179、引数 なし）
- `test_parse_metrics_label_value_may_contain_spaces`（test_local.py:182、assert 行 184、引数 なし）
- `test_parse_metrics_ignores_openmetrics_exemplar_suffix`（test_local.py:187、assert 行 194,195、引数 なし）
- `test_parse_metrics_skips_nonfinite_of_other_metrics`（test_local.py:198、assert 行 206,208、引数 なし）
- `test_engine_metric_defaults`（test_local.py:214、assert 行 215,216,218,220,222、引数 なし）
- `test_metric_names_override_beats_engine_default`（test_local.py:226、assert 行 228、引数 なし）
- `test_metric_names_custom_requires_both`（test_local.py:231、assert 行 234、引数 なし）
- `test_metrics_url_joins_base_and_path`（test_local.py:238、assert 行 239,240、引数 なし）
- `test_config_local_accepts_explicit_port`（test_local.py:245、assert 行 250、引数 tmp_path）
- `test_fetch_one_success_builds_slots`（test_local.py:256、assert 行 259,260,261,262,263、引数 monkeypatch）
- `test_fetch_one_label_is_used_as_display_name`（test_local.py:266、assert 行 269,270、引数 monkeypatch）
- `test_fetch_one_sends_key_from_keychain_in_both_headers`（test_local.py:273、assert 行 293,294,295,296,297、引数 monkeypatch、置換あり）
- `test_fetch_one_env_var_key_when_keychain_empty`（test_local.py:303、assert 行 310、引数 monkeypatch、置換あり）
- `test_fetch_one_sends_no_key_headers_without_key`（test_local.py:313、assert 行 319,320、引数 monkeypatch、置換あり）
- `test_fetch_one_http_error_is_short_reason`（test_local.py:323、assert 行 327,328、引数 monkeypatch）
- `test_fetch_one_unauthenticated_401_is_unconfigured`（test_local.py:331、assert 行 338,339、引数 monkeypatch、置換あり）
- `test_fetch_one_keychain_unavailable_401_is_transient`（test_local.py:342、assert 行 353,354、引数 monkeypatch、置換あり）
- `test_fetch_one_network_error_is_short_reason`（test_local.py:357、assert 行 360、引数 monkeypatch）
- `test_fetch_one_invalid_body`（test_local.py:363、assert 行 367、引数 monkeypatch）
- `test_fetch_one_undecodable_body`（test_local.py:370、assert 行 373、引数 monkeypatch）
- `test_fetch_one_missing_metric`（test_local.py:376、assert 行 379、引数 monkeypatch）
- `test_fetch_one_nonfinite_target_metric_is_error`（test_local.py:382、assert 行 387、引数 monkeypatch）
- `test_fetch_one_sums_valid_lines_around_garbage`（test_local.py:390、assert 行 399、引数 monkeypatch）
- `test_fetch_one_broken_target_series_is_error`（test_local.py:408、assert 行 411,412、引数 monkeypatch, body）
- `test_fetch_one_waiting_zero_fetches_once`（test_local.py:415、assert 行 418,419,420、引数 monkeypatch）
- `test_fetch_one_refetch_stops_when_waiting_becomes_zero`（test_local.py:423、assert 行 428,429,430,431、引数 monkeypatch、置換あり）
- `test_fetch_one_picks_min_waiting_within_sample_limit`（test_local.py:434、assert 行 441,442,443,444、引数 monkeypatch、置換あり）
- `test_fetch_one_refetch_error_keeps_first_sample`（test_local.py:447、assert 行 453,454,455,456、引数 monkeypatch、置換あり）
- `test_fetch_one_keeps_smaller_waiting_not_last_sample`（test_local.py:459、assert 行 464,465,466、引数 monkeypatch）
- `test_fetch_one_refetch_metrics_error_stops_with_earlier_sample`（test_local.py:469、assert 行 473,474,475、引数 monkeypatch）
- `test_fetch_one_third_sample_failure_keeps_second_sample`（test_local.py:478、assert 行 482,483,484、引数 monkeypatch）
- `test_fetch_one_refetch_timeout_is_capped`（test_local.py:488、assert 行 492,493,494、引数 monkeypatch, configured, retry_timeout）
- `test_fetch_all_skips_disabled`（test_local.py:497、assert 行 502、引数 monkeypatch）
- `test_fetch_one_keychain_error_falls_back_to_env`（test_local.py:505、assert 行 515,516、引数 monkeypatch、置換あり）
- `test_fetch_one_keychain_error_without_env_sends_no_key`（test_local.py:519、assert 行 528,529,530、引数 monkeypatch、置換あり）
- `test_http_get_text_uses_guarded_opener_with_read_limit`（test_local.py:552、assert 行 568,569,571,572,573、引数 monkeypatch、置換あり）
- `test_http_get_text_read_limit_is_one_mib`（test_local.py:576、assert 行 580,589、引数 monkeypatch、置換あり）
- `test_http_get_text_oversized_body_fails`（test_local.py:592、assert 行 610、引数 monkeypatch、置換あり）
- `test_metrics_cross_origin_redirect_is_rejected_at_handler`（test_local.py:613、assert 行 624,625、引数 なし）
- `test_window_entry_success_shape`（test_local.py:631、assert 行 635,636,637,638,639,640,641,642、引数 なし）
- `test_window_entry_error_shape`（test_local.py:645、assert 行 648,649,650、引数 なし）
- `test_build_status_includes_local_windows`（test_local.py:653、assert 行 661,662,663、引数 tmp_path）
- `test_judge_local_patterns`（test_local.py:701、assert 行 702、引数 running, waiting, expected）
- `test_judge_local_unreachable_patterns`（test_local.py:705、assert 行 706,707,709,710、引数 なし）
- `test_evaluate_local_worker`（test_local.py:716、assert 行 719,720,721,722,723、引数 running, waiting, verdict）
- `test_evaluate_local_error_entry_stops`（test_local.py:726、assert 行 730,731、引数 なし）
- `test_evaluate_local_stale_is_unknown`（test_local.py:734、assert 行 738、引数 なし）
- `test_evaluate_local_wildcard_matches_windows`（test_local.py:747、assert 行 750、引数 なし）
- `test_evaluate_local_wildcard_stale_is_unknown`（test_local.py:753、assert 行 758,759、引数 なし）
- `test_evaluate_local_wildcard_error_stops`（test_local.py:762、assert 行 766、引数 なし）
- `test_evaluate_local_burn_does_not_upgrade`（test_local.py:769、assert 行 776,777、引数 なし）
- `test_evaluate_local_worker_off_keeps_fields`（test_local.py:780、assert 行 784,785、引数 なし）
- `test_local_never_becomes_default_worker`（test_local.py:788、assert 行 792、引数 なし）
- `test_worker_result_dict_has_no_local_for_cloud_workers`（test_local.py:801、assert 行 813、引数 なし）
- `test_format_worker_segments_local`（test_local.py:816、assert 行 818,820,822、引数 なし）
- `test_check_message_local_reasons`（test_local.py:825、assert 行 837、引数 なし）
- `test_local_check_free_and_full_exit0`（test_local.py:896、assert 行 901,902,903、引数 tmp_path, monkeypatch, running, waiting, rc, verdict）
- `test_local_check_queued_exit3`（test_local.py:907、assert 行 911,912,913、引数 tmp_path, monkeypatch）
- `test_local_check_unreachable_exit3`（test_local.py:916、assert 行 920,921、引数 tmp_path, monkeypatch）
- `test_local_check_unknown_name_exit2`（test_local.py:924、assert 行 931,932、引数 tmp_path, monkeypatch、置換あり）
- `test_local_check_disabled_name_exit2`（test_local.py:935、assert 行 942,943、引数 tmp_path, monkeypatch、置換あり）
- `test_local_check_force_bypasses`（test_local.py:946、assert 行 951、引数 tmp_path, monkeypatch）
- `test_local_check_uses_engine_metric_defaults`（test_local.py:954、assert 行 959,960、引数 tmp_path, monkeypatch）
- `test_set_key_local_stores_under_local_account`（test_local.py:966、assert 行 977,978,979,980、引数 monkeypatch, tmp_path、置換あり）
- `test_set_key_local_delete`（test_local.py:983、assert 行 991,992,993、引数 monkeypatch, tmp_path、置換あり）
- `test_set_key_local_rejects_bad_name`（test_local.py:996、assert 行 1005,1006、引数 monkeypatch, tmp_path、置換あり）
- `test_routing_burn_on_local_only_worker_is_rejected`（test_local.py:1012、assert 行 1017,1018,1019、引数 tmp_path, monkeypatch、置換あり）
- `test_routing_mode_burn_on_local_only_worker_is_rejected`（test_local.py:1022、assert 行 1027,1028,1029、引数 tmp_path, monkeypatch、置換あり）
- `test_routing_mode_off_and_list_note_for_local_only_worker`（test_local.py:1032、assert 行 1038,1041,1042、引数 tmp_path, monkeypatch、置換あり）
- `test_config_parses_local_providers`（test_local.py:1068、assert 行 1073,1074,1075,1076,1077,1078,1079,1080,1081,1082,1083,1084,1085,1086、引数 tmp_path）
- `test_config_local_defaults`（test_local.py:1089、assert 行 1094,1096,1097,1098,1099、引数 tmp_path）
- `test_config_local_rejects_bad_tables`（test_local.py:1123、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, table）
- `test_config_local_rejects_bad_names`（test_local.py:1132、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, name）
- `test_config_local_unknown_key_warns_and_ignores`（test_local.py:1140、assert 行 1146,1147、引数 tmp_path, caplog）
- `test_format_toml_roundtrip_local`（test_local.py:1150、assert 行 1155,1156,1160,1161、引数 tmp_path）
- `test_format_toml_omits_empty_label`（test_local.py:1164、assert 行 1171,1172、引数 tmp_path）
- `test_config_to_dict_includes_local`（test_local.py:1175、assert 行 1180,1181,1182,1183,1184,1185,1188,1193,1194、引数 tmp_path）
- `test_apply_config_changes_preserves_local_entries`（test_local.py:1197、assert 行 1207,1210、引数 tmp_path）
- `test_apply_config_changes_keeps_local_added_after_load`（test_local.py:1213、assert 行 1224,1227,1228,1229,1230,1231、引数 tmp_path）
- `test_local_color_reaches_render_and_status`（test_local.py:1234、assert 行 1243,1244,1245、引数 tmp_path）
- `test_config_to_dict_without_local_has_no_local_key`（test_local.py:1248、assert 行 1251、引数 tmp_path）
- `test_poller_appends_local_fetches`（test_local.py:1263、assert 行 1270,1271,1273、引数 tmp_path, monkeypatch）
- `test_poller_local_failure_is_not_smoothed`（test_local.py:1276、assert 行 1283,1287,1288,1289、引数 tmp_path, monkeypatch）
- `test_render_local_card_small_smoke`（test_local.py:1295、assert 行 1303、引数 なし）
- `test_render_local_error_card_smoke`（test_local.py:1306、assert 行 1309、引数 なし）
- `test_render_local_states_dont_crash`（test_local.py:1312、assert 行 1315,1316,1317,1321、引数 なし）
- `test_layout_small_panel_draws_local_card`（test_local.py:1333、assert 行 1340、引数 なし）
- `test_local_meter_cells`（test_local.py:1423、assert 行 1435,1437,1438,1440、引数 running, capacity, lit_frac, seps）
- `test_local_meter_counts_waiting_as_used`（test_local.py:1443、assert 行 1451、引数 なし）
- `test_local_meter_skips_dividers_when_cells_are_thin`（test_local.py:1454、assert 行 1462,1463,1469,1470、引数 なし）
- `test_local_meter_small_card`（test_local.py:1473、assert 行 1480,1481、引数 なし）
- `test_layout_small_panel_unknown_local_id_stays_empty`（test_local.py:1484、assert 行 1491,1492,1493、引数 なし）
- `test_layout_large_panel_draws_local_card`（test_local.py:1496、assert 行 1502,1505、引数 なし）
- `test_auto_layout_draws_local_card`（test_local.py:1508、assert 行 1513、引数 なし）
- `test_render_layout_pipeline_local_main`（test_local.py:1516、assert 行 1540,1545、引数 tmp_path）
- `test_build_cards_makes_one_local_card`（test_local.py:1548、assert 行 1554,1555、引数 tmp_path）
- `test_local_card_shows_free_slots`（test_local.py:1564、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, running, capacity, want）
- `test_local_card_free_slots_subtract_waiting`（test_local.py:1573、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, running, waiting, want）

### tests/test_muse.py

テスト関数 57 件、構文上の assert 115 件、置換呼び出しを直接含む関数 32 件。
入口・依存: quotacanvas, quotacanvas.providers。
直接呼び出し例: muse.parse_muse, muse.action_id, muse._resolve_action_id, path.write_text, muse._cached_action, path.read_text, muse._get_text, muse.ingest_usage, muse.fetch, NOW.timestamp, cache.write_text, cache.read_text。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_muse_windows`（test_muse.py:89、assert 行 91,92,95,96,97,98,99,100,103,105,106,107,108、引数 なし）
- `test_parse_muse_picks_the_success_line`（test_muse.py:111、assert 行 119,120、引数 なし）
- `test_parse_muse_hex_line_ids`（test_muse.py:123、assert 行 130,131、引数 なし）
- `test_parse_muse_unlimited_is_zero_percent`（test_muse.py:134、assert 行 139、引数 なし）
- `test_parse_muse_null_percent_hides_weekly`（test_muse.py:142、assert 行 147,148,149、引数 なし）
- `test_parse_muse_missing_usage_keeps_topup_only`（test_muse.py:152、assert 行 156,157、引数 なし）
- `test_parse_muse_no_windows_is_error`（test_muse.py:160、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_parse_muse_invalid_percent_is_error`（test_muse.py:168、assert 行 なし（例外・補助関数も確認）、引数 percent）
- `test_parse_muse_percent_is_clamped`（test_muse.py:178、assert 行 183、引数 percent, expected）
- `test_parse_muse_invalid_reset_is_missing`（test_muse.py:187、assert 行 192,193、引数 reset）
- `test_parse_muse_topup_left_percent`（test_muse.py:202、assert 行 205,206、引数 total, balance, expected）
- `test_parse_muse_invalid_topup_is_skipped`（test_muse.py:213、assert 行 216,217、引数 total, balance）
- `test_parse_muse_topup_alone_is_enough`（test_muse.py:220、assert 行 224,225、引数 なし）
- `test_parse_muse_name`（test_muse.py:238、assert 行 241、引数 tier, expected）
- `test_parse_muse_without_success_line_is_error`（test_muse.py:255、assert 行 なし（例外・補助関数も確認）、引数 text）
- `test_parse_muse_non_string_is_error`（test_muse.py:262、assert 行 なし（例外・補助関数も確認）、引数 data）
- `test_resolve_action_id_first_level`（test_muse.py:271、assert 行 278,280、引数 monkeypatch）
- `test_resolve_action_id_second_level`（test_muse.py:283、assert 行 292,295,299、引数 monkeypatch）
- `test_resolve_action_id_dedupes_chunks`（test_muse.py:305、assert 行 317,319,321、引数 monkeypatch）
- `test_resolve_action_id_not_found`（test_muse.py:327、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch）
- `test_resolve_action_id_js_errors_are_skipped`（test_muse.py:338、assert 行 346、引数 monkeypatch）
- `test_resolve_action_id_page_other_error`（test_muse.py:349、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch）
- `test_action_id_cache_round_trip`（test_muse.py:357、assert 行 360,364,366,367、引数 tmp_path, monkeypatch、置換あり）
- `test_action_id_cache_ignores_broken_files`（test_muse.py:370、assert 行 374,376,378,380、引数 tmp_path, monkeypatch、置換あり）
- `test_resolve_failure_is_cached_and_throttled`（test_muse.py:385、assert 行 395,401,403,410、引数 monkeypatch, tmp_path、置換あり）
- `test_resolve_aborts_after_time_budget`（test_muse.py:413、assert 行 425、引数 monkeypatch、置換あり）
- `test_resolve_uses_short_js_timeout`（test_muse.py:428、assert 行 433,435、引数 monkeypatch）
- `test_resolve_js_429_propagates`（test_muse.py:439、assert 行 449,452,453、引数 monkeypatch）
- `test_get_text_aborts_over_limit`（test_muse.py:478、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_get_text_aborts_on_deadline`（test_muse.py:486、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_read_bounded_uses_read1`（test_muse.py:503、assert 行 507、引数 monkeypatch、置換あり）
- `test_read_bounded_checks_deadline_each_chunk`（test_muse.py:522、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_read_bounded_sets_socket_timeout`（test_muse.py:532、assert 行 542,545、引数 monkeypatch、置換あり）
- `test_resolve_deadline_counts_from_page_fetch`（test_muse.py:548、assert 行 567、引数 monkeypatch、置換あり）
- `test_provider_metadata`（test_muse.py:574、assert 行 575,576,577,578,579、引数 なし）
- `test_ingest_200_writes_parsed_result`（test_muse.py:591、assert 行 596,598,599,600,601,603、引数 monkeypatch, tmp_path、置換あり）
- `test_ingest_200_marks_action_verified`（test_muse.py:606、assert 行 613、引数 monkeypatch, tmp_path、置換あり）
- `test_ingest_auth_error_is_logged_out`（test_muse.py:617、assert 行 620,621、引数 monkeypatch, tmp_path, code、置換あり）
- `test_ingest_broken_body_is_error`（test_muse.py:624、assert 行 627,629,630、引数 monkeypatch, tmp_path、置換あり）
- `test_ingest_other_status_is_error`（test_muse.py:633、assert 行 636,638,639、引数 monkeypatch, tmp_path、置換あり）
- `test_clear_usage_file`（test_muse.py:642、assert 行 646、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_reads_usage_file`（test_muse.py:652、assert 行 656,657,658,659,660,661,663,664、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_missing_file_is_login_required`（test_muse.py:667、assert 行 671、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_logged_out`（test_muse.py:674、assert 行 681、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_stale_file_is_app_stale`（test_muse.py:684、assert 行 691、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_error_result_is_ingest_error`（test_muse.py:694、assert 行 701,702,703、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_reports_usage_file_without_network`（test_muse.py:708、assert 行 717,718,719、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_reports_missing_usage_file`（test_muse.py:722、assert 行 725,726,727、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_uses_cache`（test_muse.py:732、assert 行 742、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_refresh_reresolves`（test_muse.py:745、assert 行 755,758,759、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_failure_raises`（test_muse.py:762、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_resolves_from_given_chunks`（test_muse.py:772、assert 行 781,782、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_chunks_filters_bad_paths`（test_muse.py:788、assert 行 796,797、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_chunks_ignores_backoff`（test_muse.py:801、assert 行 810、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_chunks_failure_is_not_recorded`（test_muse.py:813、assert 行 821、引数 monkeypatch, tmp_path、置換あり）
- `test_action_id_chunks_empty_is_error`（test_muse.py:824、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_clear_usage_file_propagates_delete_errors`（test_muse.py:831、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）

### tests/test_muse_action_scan.py

テスト関数 15 件、構文上の assert 30 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas.providers。
直接呼び出し例: muse._resolve_action_id, muse._fetch_js_batch, time.monotonic, muse._page_chunk_paths, urllib.error.HTTPError, urllib.error.URLError。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_page_chunk_paths_prioritizes_preload_then_script`（test_muse_action_scan.py:55、assert 行 66,72、引数 なし）
- `test_page_chunk_paths_without_preload_has_no_priority`（test_muse_action_scan.py:75、assert 行 78,79、引数 なし）
- `test_preload_hit_does_not_fetch_inline_only_chunks`（test_muse_action_scan.py:84、assert 行 93,94,95、引数 monkeypatch）
- `test_hit_in_first_batch_stops_the_scan`（test_muse_action_scan.py:98、assert 行 103,105,106、引数 monkeypatch）
- `test_hit_in_later_batch_is_found`（test_muse_action_scan.py:109、assert 行 114,116,117、引数 monkeypatch）
- `test_scan_respects_max_fetches`（test_muse_action_scan.py:120、assert 行 127、引数 monkeypatch、置換あり）
- `test_page_without_priority_falls_back_to_inline_order`（test_muse_action_scan.py:130、assert 行 139,141,142、引数 monkeypatch）
- `test_deferred_chain_is_followed_across_batches`（test_muse_action_scan.py:145、assert 行 152,153、引数 monkeypatch）
- `test_parallel_fetch_keeps_chunk_order_and_skips_errors`（test_muse_action_scan.py:159、assert 行 172、引数 monkeypatch）
- `test_parallel_chunk_fetch_sends_no_cookie`（test_muse_action_scan.py:176、assert 行 181,182,183,184、引数 monkeypatch）
- `test_hit_survives_later_429_in_the_same_batch`（test_muse_action_scan.py:194、assert 行 203,205、引数 monkeypatch）
- `test_earlier_429_is_not_masked_by_later_hit_in_the_same_batch`（test_muse_action_scan.py:209、assert 行 221、引数 monkeypatch）
- `test_hit_survives_unexpected_error_in_the_same_batch`（test_muse_action_scan.py:224、assert 行 232、引数 monkeypatch）
- `test_unexpected_error_without_hit_is_raised`（test_muse_action_scan.py:235、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch）
- `test_empty_batch_fetches_nothing`（test_muse_action_scan.py:243、assert 行 245,246、引数 monkeypatch）

### tests/test_notifications.py

テスト関数 30 件、構文上の assert 102 件、置換呼び出しを直接含む関数 5 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.i18n, quotacanvas.models, quotacanvas.notifications。
直接呼び出し例: NOW.isoformat, status.build_status, io.StringIO, cli.main, capsys.readouterr, NOW.timestamp, later_start_at.isoformat, config.write_text, candidates[0]['key'].startswith, started_at.isoformat, later_due_at.isoformat, observed_at.isoformat。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_first_snapshot_only_credit_and_key_matches_swift`（test_notifications.py:17、assert 行 20,21,22、引数 なし）
- `test_transition_keys_tolerance_bucket_and_deduplication`（test_notifications.py:25、assert 行 30,34,36、引数 なし）
- `test_same_status_new_period_and_fallback_id`（test_notifications.py:39、assert 行 42,43,48、引数 なし）
- `test_credit_window`（test_notifications.py:54、assert 行 55、引数 expires, count）
- `test_notifications_cli`（test_notifications.py:58、assert 行 63,64、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_notifications_cli_rejects_bad_input`（test_notifications.py:82、assert 行 86,90、引数 monkeypatch, capsys, tmp_path, payload、置換あり）
- `test_legacy_swift_planner_fixture`（test_notifications.py:93、assert 行 99,100、引数 なし）
- `test_malformed_credits_field_matches_swift_optional_decode`（test_notifications.py:105、assert 行 107、引数 なし）
- `test_submillisecond_credit_boundary`（test_notifications.py:110、assert 行 113,114、引数 なし）
- `test_estimated_reset_replaced_by_api_time_is_not_notified_again`（test_notifications.py:117、assert 行 124,125、引数 なし）
- `test_estimated_reset_already_passed_still_notifies_next_period`（test_notifications.py:128、assert 行 133、引数 なし）
- `test_relogin_start_continue_recovery_and_refailure`（test_notifications.py:147、assert 行 151,152,153,154,156,160,161,164,166、引数 なし）
- `test_relogin_initial_snapshot_and_transient_is_silent`（test_notifications.py:169、assert 行 171,174,175,177,179,180、引数 なし）
- `test_auto_refresh_failure_becomes_relogin_after_fifteen_minutes`（test_notifications.py:188、assert 行 189,201,206,208,209,210,215,216,227、引数 field, error）
- `test_auto_refresh_failure_without_failed_at_does_not_escalate`（test_notifications.py:230、assert 行 235、引数 なし）
- `test_legacy_doctor_classification_does_not_notify_for_missing_credentials`（test_notifications.py:238、assert 行 240、引数 なし）
- `test_additional_account_relogin_is_excluded`（test_notifications.py:244、assert 行 247、引数 source）
- `test_relogin_can_read_card_side_classification_without_error_text`（test_notifications.py:250、assert 行 256,257,258、引数 なし）
- `test_leftover_candidate_threshold_window_and_key`（test_notifications.py:271、assert 行 273,275,276,277,279,280,281,282,283、引数 なし）
- `test_leftover_reset_change_is_another_period_and_short_windows_are_excluded`（test_notifications.py:286、assert 行 289,290,291、引数 なし）
- `test_leftover_short_window_of_monthly_provider_is_not_notified`（test_notifications.py:294、assert 行 304、引数 なし）
- `test_leftover_skips_stale_hidden_and_huge_values`（test_notifications.py:307、assert 行 308,311,312,313,314、引数 なし）
- `test_additional_account_leftover_is_excluded`（test_notifications.py:318、assert 行 322、引数 source）
- `test_leftover_notice_window_and_settings`（test_notifications.py:325、assert 行 326,327,328,330,331,332、引数 なし）
- `test_notification_settings_disable_each_kind_without_changing_defaults`（test_notifications.py:335、assert 行 340,342,344、引数 なし）
- `test_notifications_cli_uses_config_toggles`（test_notifications.py:347、assert 行 354,355、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_relogin_uses_real_build_status_provider_fetches`（test_notifications.py:358、assert 行 365,367,368,370,371,372,375,381、引数 tmp_path）
- `test_auto_refresh_escalation_uses_real_build_status_provider_fetches`（test_notifications.py:384、assert 行 397,398,403,404、引数 tmp_path）
- `test_unconfigured_providers_do_not_notify_on_first_build_status`（test_notifications.py:407、assert 行 412,413,414,417,418、引数 tmp_path, monkeypatch、置換あり）
- `test_notifications_cli_invalid_config_falls_back_to_defaults`（test_notifications.py:421、assert 行 428,430,431、引数 monkeypatch, capsys, tmp_path、置換あり）

### tests/test_opencode.py

テスト関数 31 件、構文上の assert 86 件、置換呼び出しを直接含む関数 12 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.gate, quotacanvas.history, quotacanvas.models, quotacanvas.providers, quotacanvas.recommend, quotacanvas.status。
直接呼び出し例: opencode.parse_opencode, opencode.free_limit_window, opencode.locate_opencode_key, opencode.with_free_limit, opencode.fetch, result.worker, NOW.isoformat, opencode.detect, windows.append, broken.write_text, captured.update, urllib.error.HTTPError。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_opencode_windows`（test_opencode.py:41、assert 行 43,45,48,49,50,51,52,53,56,57,58,59,60,63,64,65,66,67、引数 なし）
- `test_parse_opencode_null_resets_at`（test_opencode.py:70、assert 行 73,74、引数 なし）
- `test_parse_opencode_non_ok_status_is_100_percent`（test_opencode.py:78、assert 行 81、引数 status）
- `test_parse_opencode_missing_status_keeps_percent`（test_opencode.py:84、assert 行 87、引数 なし）
- `test_parse_opencode_null_status_keeps_percent`（test_opencode.py:90、assert 行 93、引数 なし）
- `test_parse_opencode_status_ok_keeps_percent`（test_opencode.py:96、assert 行 99、引数 なし）
- `test_parse_opencode_percent_is_clamped`（test_opencode.py:108、assert 行 111、引数 percent, expected）
- `test_parse_opencode_non_dict_response_is_error`（test_opencode.py:122、assert 行 なし（例外・補助関数も確認）、引数 data）
- `test_parse_opencode_skips_missing_meters`（test_opencode.py:127、assert 行 130,131,135、引数 なし）
- `test_parse_opencode_no_meters_is_error`（test_opencode.py:144、assert 行 なし（例外・補助関数も確認）、引数 data）
- `test_parse_opencode_invalid_percent_is_error`（test_opencode.py:150、assert 行 なし（例外・補助関数も確認）、引数 percent）
- `test_keychain_takes_priority`（test_opencode.py:158、assert 行 164,165、引数 monkeypatch, tmp_path、置換あり）
- `test_env_is_used_when_keychain_is_empty`（test_opencode.py:168、assert 行 174,175、引数 monkeypatch, tmp_path、置換あり）
- `test_blank_env_falls_back_to_auth_file`（test_opencode.py:178、assert 行 184,185、引数 monkeypatch, tmp_path、置換あり）
- `test_auth_file_without_usable_key_is_error`（test_opencode.py:196、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path, payload、置換あり）
- `test_missing_or_broken_auth_file_is_error`（test_opencode.py:204、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_uses_keychain_without_network`（test_opencode.py:221、assert 行 229,230,231,232、引数 monkeypatch、置換あり）
- `test_detect_reports_missing_key_without_network`（test_opencode.py:235、assert 行 245,246,247、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_requests_usage_with_bearer_token`（test_opencode.py:252、assert 行 263,264,265,266,267,268,269,271、引数 monkeypatch、置換あり）
- `test_fetch_propagates_http_errors`（test_opencode.py:274、assert 行 283、引数 monkeypatch、置換あり）
- `test_free_limit_window_while_limited`（test_opencode.py:300、assert 行 303,304,305,306、引数 monkeypatch, tmp_path）
- `test_free_limit_window_broken_file_is_zero`（test_opencode.py:310、assert 行 313,314,315,316、引数 monkeypatch, tmp_path, text）
- `test_free_limit_window_reset_exactly_now_is_zero`（test_opencode.py:319、assert 行 323,325、引数 monkeypatch, tmp_path）
- `test_free_limit_window_missing_file_or_past_is_zero`（test_opencode.py:328、assert 行 331,334、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_always_adds_free_window`（test_opencode.py:337、assert 行 343,347,348、引数 monkeypatch, tmp_path、置換あり）
- `test_free_window_is_routing_only`（test_opencode.py:351、assert 行 362,365,367、引数 monkeypatch, tmp_path）
- `test_ocfree_is_stop_while_free_limited`（test_opencode.py:370、assert 行 387,390,391,400、引数 monkeypatch, tmp_path）
- `test_free_window_survives_api_failure_and_skips_recommend`（test_opencode.py:403、assert 行 422,429,430,436,442,448、引数 monkeypatch, tmp_path、置換あり）
- `test_with_free_limit_leaves_error_card_alone`（test_opencode.py:451、assert 行 456,458、引数 monkeypatch, tmp_path）
- `test_config_accepts_opencode_free_window`（test_opencode.py:461、assert 行 465、引数 なし）
- `test_provider_metadata`（test_opencode.py:470、assert 行 471,472,473,474,475、引数 なし）

### tests/test_opendesign.py

テスト関数 48 件、構文上の assert 100 件、置換呼び出しを直接含む関数 28 件。
入口・依存: quotacanvas, quotacanvas.providers。
直接呼び出し例: opendesign.fetch, opendesign.locate_opendesign_credentials, opendesign.parse_opendesign, urllib.error.HTTPError, home.mkdir, (home / 'config.json').write_text, opendesign.detect, url.endswith, urllib.error.URLError, socket.timeout, providers.fetch_all, calls[0]['url'].startswith。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_opendesign_windows`（test_opendesign.py:59、assert 行 61,62,65,66,67,68,69,70,73,74,75,76,77,79,80,81、引数 なし）
- `test_parse_opendesign_percent_from_credits`（test_opendesign.py:84、assert 行 90,91、引数 なし）
- `test_parse_opendesign_percent_is_clamped`（test_opendesign.py:100、assert 行 106、引数 remaining, limit, expected）
- `test_parse_opendesign_unknown_kind_is_ignored`（test_opendesign.py:109、assert 行 117、引数 なし）
- `test_parse_opendesign_no_windows_is_error`（test_opendesign.py:131、assert 行 なし（例外・補助関数も確認）、引数 data）
- `test_parse_opendesign_invalid_credits_window_is_skipped`（test_opendesign.py:145、assert 行 152、引数 entry）
- `test_parse_opendesign_all_windows_invalid_is_error`（test_opendesign.py:159、assert 行 なし（例外・補助関数も確認）、引数 entry）
- `test_parse_opendesign_duplicate_kind_keeps_first`（test_opendesign.py:164、assert 行 174,175、引数 なし）
- `test_parse_opendesign_invalid_duplicate_does_not_block_valid`（test_opendesign.py:178、assert 行 186,187、引数 なし）
- `test_parse_opendesign_non_dict_entry_is_skipped`（test_opendesign.py:190、assert 行 197、引数 なし）
- `test_parse_opendesign_null_resets_at`（test_opendesign.py:200、assert 行 206、引数 なし）
- `test_parse_opendesign_plan_tier_names_the_plan`（test_opendesign.py:218、assert 行 224、引数 tier, name）
- `test_parse_opendesign_invalid_balance_is_dropped`（test_opendesign.py:227、assert 行 233,234、引数 なし）
- `test_env_control_key_takes_priority`（test_opendesign.py:239、assert 行 244,245,246、引数 monkeypatch, tmp_path、置換あり）
- `test_env_api_url_is_used_when_https`（test_opendesign.py:249、assert 行 254、引数 monkeypatch、置換あり）
- `test_non_https_api_url_is_credential_error`（test_opendesign.py:265、assert 行 272、引数 monkeypatch, tmp_path, bad_url、置換あり）
- `test_non_string_api_url_is_credential_error`（test_opendesign.py:280、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path）
- `test_missing_api_url_falls_back_to_default`（test_opendesign.py:286、assert 行 290,294、引数 monkeypatch, tmp_path）
- `test_env_api_url_without_control_key_is_ignored`（test_opendesign.py:297、assert 行 305,306,310,311、引数 monkeypatch, tmp_path、置換あり）
- `test_config_file_prod_profile_is_default`（test_opendesign.py:314、assert 行 318,319,320、引数 monkeypatch, tmp_path）
- `test_amr_profile_selects_profile`（test_opendesign.py:323、assert 行 331、引数 monkeypatch, tmp_path、置換あり）
- `test_sole_profile_is_used_when_no_prod`（test_opendesign.py:334、assert 行 338、引数 monkeypatch, tmp_path）
- `test_multiple_profiles_without_prod_is_error`（test_opendesign.py:341、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path）
- `test_config_without_usable_key_is_error`（test_opendesign.py:360、assert 行 364、引数 monkeypatch, tmp_path, payload）
- `test_missing_or_broken_config_file_is_error`（test_opendesign.py:367、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, tmp_path、置換あり）
- `test_amr_home_tilde_is_expanded`（test_opendesign.py:379、assert 行 388、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_uses_config_file_without_network`（test_opendesign.py:393、assert 行 401,402,403、引数 monkeypatch, tmp_path、置換あり）
- `test_detect_reports_missing_login_without_network`（test_opendesign.py:406、assert 行 412,413,414、引数 monkeypatch、置換あり）
- `test_fetch_requests_workspace_then_snapshot`（test_opendesign.py:436、assert 行 442,444,448,449,450,451,452,453,454,456,457,458,459、引数 monkeypatch、置換あり）
- `test_fetch_url_quotes_workspace_id`（test_opendesign.py:462、assert 行 467、引数 monkeypatch、置換あり）
- `test_fetch_auth_error_is_credential_error`（test_opendesign.py:473、assert 行 482、引数 monkeypatch, code、置換あり）
- `test_fetch_propagates_other_http_errors`（test_opendesign.py:485、assert 行 494、引数 monkeypatch、置換あり）
- `test_fetch_auth_error_on_snapshot_is_credential_error`（test_opendesign.py:497、assert 行 510、引数 monkeypatch、置換あり）
- `test_fetch_invalid_workspace_is_error`（test_opendesign.py:520、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, current、置換あり）
- `test_fetch_uses_profile_api_url`（test_opendesign.py:527、assert 行 533、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_keeps_api_url_port_and_path`（test_opendesign.py:537、assert 行 544,546、引数 monkeypatch, tmp_path、置換あり）
- `test_fetch_non_dict_snapshot_is_error`（test_opendesign.py:551、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_fetch_non_json_snapshot_is_error`（test_opendesign.py:558、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_fetch_retries_5xx_then_succeeds`（test_opendesign.py:631、assert 行 643,644,646,647、引数 monkeypatch, code、置換あり）
- `test_fetch_retries_503_on_snapshot_too`（test_opendesign.py:650、assert 行 662,663、引数 monkeypatch、置換あり）
- `test_fetch_second_503_is_failure_without_extra_retry`（test_opendesign.py:666、assert 行 677,678,679、引数 monkeypatch、置換あり）
- `test_fetch_does_not_retry_401`（test_opendesign.py:682、assert 行 693,694、引数 monkeypatch、置換あり）
- `test_fetch_does_not_retry_other_4xx`（test_opendesign.py:698、assert 行 708,709、引数 monkeypatch, code、置換あり）
- `test_fetch_retries_timeout_then_succeeds`（test_opendesign.py:717、assert 行 729,730、引数 monkeypatch, exc、置換あり）
- `test_fetch_does_not_retry_other_url_errors`（test_opendesign.py:733、assert 行 744,745、引数 monkeypatch、置換あり）
- `test_fetch_all_classifies_auth_failure_as_relogin`（test_opendesign.py:749、assert 行 760,761,762、引数 monkeypatch, code、置換あり）
- `test_fetch_all_classifies_second_502_failure_as_transient`（test_opendesign.py:765、assert 行 775,776、引数 monkeypatch、置換あり）
- `test_provider_metadata`（test_opendesign.py:781、assert 行 782,783,784,785、引数 なし）

### tests/test_pacing.py

テスト関数 39 件、構文上の assert 129 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas.models, quotacanvas.pacing。
直接呼び出し例: (pace.exhausts_at - (START + 5 * timedelta(days=1))).total_seconds。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_over_user_example`（test_pacing.py:29、assert 行 32,33,34,35,36,37,38,39,40、引数 なし）
- `test_spare`（test_pacing.py:43、assert 行 45,46,47、引数 なし）
- `test_on_track`（test_pacing.py:50、assert 行 52,53,54、引数 なし）
- `test_tight`（test_pacing.py:57、assert 行 59,60,61、引数 なし）
- `test_exhausted`（test_pacing.py:64、assert 行 66,67、引数 なし）
- `test_unknown_when_resets_missing`（test_pacing.py:70、assert 行 73,74,75,76,77,78,79、引数 なし）
- `test_fresh_right_after_reset`（test_pacing.py:82、assert 行 85,86,87,88,89,90,91,92,93、引数 なし）
- `test_fresh_uses_same_thresholds_as_old_unknown`（test_pacing.py:96、assert 行 99,102、引数 なし）
- `test_unknown_when_resets_missing_and_barely_used`（test_pacing.py:105、assert 行 109、引数 なし）
- `test_fresh_pace_carries_burst_fields`（test_pacing.py:112、assert 行 119,120,121,123,124、引数 なし）
- `test_fresh_burst_needs_baseline_ratio`（test_pacing.py:128、assert 行 133,134,135、引数 なし）
- `test_recent_rate_ignores_other_period`（test_pacing.py:141、assert 行 146,147、引数 なし）
- `test_recent_rate_skipped_when_span_too_short`（test_pacing.py:150、assert 行 154、引数 なし）
- `test_recent_rate_short_lookback_for_5h_window`（test_pacing.py:157、assert 行 173,185、引数 なし）
- `test_burst_rate_when_recent_speed_is_high`（test_pacing.py:195、assert 行 198,200,201,203、引数 なし）
- `test_burst_needs_both_conditions`（test_pacing.py:206、assert 行 209,210,213,217,218、引数 なし）
- `test_burst_exhausts_at_only_before_reset`（test_pacing.py:221、assert 行 225,226,227、引数 なし）
- `test_burst_ignores_other_period_and_sparse_history`（test_pacing.py:230、assert 行 234,238、引数 なし）
- `test_daily_used_values`（test_pacing.py:243、assert 行 251,252,253,254、引数 なし）
- `test_daily_used_empty_for_5h_window`（test_pacing.py:257、assert 行 261、引数 なし）
- `test_daily_used_unknown_before_history`（test_pacing.py:264、assert 行 270,271、引数 なし）
- `test_daily_used_day1_from_zero`（test_pacing.py:274、assert 行 280,281、引数 なし）
- `test_daily_used_clamps_negative`（test_pacing.py:284、assert 行 290,291、引数 なし）
- `test_weekly_high_usage_with_waking_hours_left_is_spare`（test_pacing.py:294、assert 行 302,303,304,305、引数 なし）
- `test_weekly_20_percent_projected_90_is_spare`（test_pacing.py:308、assert 行 311,312,313、引数 なし）
- `test_leftover_boundaries`（test_pacing.py:319、assert 行 323,324、引数 leftover, expected）
- `test_missing_rate_uses_used_as_projection`（test_pacing.py:327、assert 行 330,331,332,333,334、引数 なし）
- `test_cautious_exhausts_when_one_more_percent_runs_out`（test_pacing.py:340、assert 行 343,344,345,346、引数 なし）
- `test_no_cautious_exhausts_with_room`（test_pacing.py:349、assert 行 351,352、引数 なし）
- `test_no_cautious_exhausts_for_fractional_or_over`（test_pacing.py:355、assert 行 356,357、引数 なし）
- `test_no_cautious_exhausts_for_short_window`（test_pacing.py:360、assert 行 366,367、引数 なし）
- `test_weekly_above_pace_line_with_recent_rest_is_over`（test_pacing.py:373、assert 行 380,382,383,384,385、引数 なし）
- `test_weekly_below_pace_line_with_fast_recent_is_not_over`（test_pacing.py:388、assert 行 395,396,397,398、引数 なし）
- `test_monthly_below_pace_line_is_not_over`（test_pacing.py:401、assert 行 414,415,416、引数 なし）
- `test_monthly_recent_rate_uses_seventh_of_length_lookback`（test_pacing.py:419、assert 行 433、引数 なし）
- `test_pace_line_float_error_stays_below_line`（test_pacing.py:436、assert 行 444,445,446,447、引数 なし）
- `test_cautious_exhausts_when_only_rounded_up_use_exceeds_margin`（test_pacing.py:450、assert 行 457,458,459,460、引数 なし）
- `test_fresh_bypassed_when_over_pace_line_margin`（test_pacing.py:463、assert 行 471,472,474,478、引数 なし）
- `test_pace_line_correction_not_applied_below_seven_days`（test_pacing.py:482、assert 行 492,493,494、引数 なし）

### tests/test_pacing_sleep.py

テスト関数 46 件、構文上の assert 130 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.history, quotacanvas.i18n, quotacanvas.models, quotacanvas.pacing, quotacanvas.recommend, quotacanvas.render。
直接呼び出し例: p.write_text, (pace.exhausts_at - expected).total_seconds, tomllib.loads, render_mod._fmt_span, cli.build_cards, render_mod._elapsed_line, end.astimezone, (pace.cautious_exhausts_at - expected).total_seconds, caplog.at_level, r.getMessage, reached.astimezone, _advance_active(start, 34 / 24, sleep, zone).astimezone。
定義 fixture: utc_local_tz:39。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_example_case_spare_when_rate_fits_waking_hours`（test_pacing_sleep.py:66、assert 行 70,71,72,73,74,75、引数 なし）
- `test_sleep_changes_projection_from_wall_clock`（test_pacing_sleep.py:80、assert 行 84,86,87、引数 なし）
- `test_wall_on_track_turns_tight`（test_pacing_sleep.py:93、assert 行 100,101,103,104、引数 なし）
- `test_over_exhausts_before_midnight`（test_pacing_sleep.py:110、assert 行 113,114,116,118,119、引数 なし）
- `test_exhausts_at_skips_sleep_band`（test_pacing_sleep.py:125、assert 行 132,133,135、引数 なし）
- `test_cautious_exhausts_at_skips_sleep_band`（test_pacing_sleep.py:138、assert 行 147,148,149,151,153、引数 なし）
- `test_reset_during_sleep_projects_used`（test_pacing_sleep.py:159、assert 行 164,165,166,167,168、引数 なし）
- `test_sleep_none_keeps_wall_clock_values`（test_pacing_sleep.py:174、assert 行 177,178,179,180,181,182、引数 なし）
- `test_fresh_threshold_compares_active_times`（test_pacing_sleep.py:185、assert 行 193,194,196、引数 なし）
- `test_crossing_midnight_sleep_band`（test_pacing_sleep.py:199、assert 行 207,208,209,210,212、引数 なし）
- `test_load_sleep_crossing_midnight_and_skip`（test_pacing_sleep.py:218、assert 行 225,227,228、引数 tmp_path）
- `test_sleep_defaults_to_off`（test_pacing_sleep.py:231、assert 行 233,234,235,236、引数 tmp_path）
- `test_load_sleep_same_day_band`（test_pacing_sleep.py:239、assert 行 242、引数 tmp_path）
- `test_sleep_start_equals_end_raises`（test_pacing_sleep.py:245、assert 行 250、引数 tmp_path）
- `test_sleep_unknown_key_is_ignored_with_warning`（test_pacing_sleep.py:255、assert 行 261,262、引数 tmp_path, caplog）
- `test_sleep_invalid_values_raise`（test_pacing_sleep.py:276、assert 行 なし（例外・補助関数も確認）、引数 tmp_path, text）
- `test_sleep_roundtrips_through_toml_and_dict`（test_pacing_sleep.py:283、assert 行 292,295,297、引数 tmp_path）
- `test_format_toml_without_sleep_keeps_commented_example`（test_pacing_sleep.py:300、assert 行 302,303,305、引数 tmp_path）
- `test_burst_rate_needs_at_least_one_active_hour`（test_pacing_sleep.py:311、assert 行 318,319,321、引数 なし）
- `test_recent_rate_skipped_when_active_span_is_short`（test_pacing_sleep.py:324、assert 行 331,333、引数 なし）
- `test_recent_rate_lookback_clamped_by_wall_elapsed`（test_pacing_sleep.py:336、assert 行 354、引数 なし）
- `test_daily_used_with_sleep_keeps_wall_clock_day_chunks`（test_pacing_sleep.py:360、assert 行 377,378、引数 なし）
- `test_sleep_requires_both_start_and_end`（test_pacing_sleep.py:393、assert 行 398、引数 tmp_path, text）
- `test_sleep_requires_both_keys_via_set_json`（test_pacing_sleep.py:402、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_render_elapsed_line_uses_wall_clock`（test_pacing_sleep.py:414、assert 行 419,421,429、引数 なし）
- `test_build_cards_applies_sleep_except_skipped_provider`（test_pacing_sleep.py:439、assert 行 453,454、引数 tmp_path, utc_local_tz）
- `test_recommend_applies_sleep`（test_pacing_sleep.py:457、assert 行 465,468,471、引数 tmp_path, utc_local_tz）
- `test_bedtime_at_is_next_sleep_start_before_reset`（test_pacing_sleep.py:477、assert 行 481,484,485、引数 なし）
- `test_bedtime_at_none_without_flag_or_sleep`（test_pacing_sleep.py:488、assert 行 491,492、引数 なし）
- `test_bedtime_at_none_when_currently_sleeping`（test_pacing_sleep.py:495、assert 行 500、引数 なし）
- `test_bedtime_at_none_when_reset_is_after_waking`（test_pacing_sleep.py:503、assert 行 509,514、引数 なし）
- `test_bedtime_at_none_when_reset_comes_first`（test_pacing_sleep.py:517、assert 行 522、引数 なし）
- `test_advice_text_bedtime_display`（test_pacing_sleep.py:536、assert 行 539,541,543、引数 なし）
- `test_advice_text_reset_display_without_bedtime`（test_pacing_sleep.py:546、assert 行 549,550、引数 なし）
- `test_advice_text_exhausted_keeps_reset_wording`（test_pacing_sleep.py:553、assert 行 557,558,560,561、引数 なし）
- `test_daily_allowance_display_uses_calendar_days_with_sleep`（test_pacing_sleep.py:578、assert 行 586,588,589,590,591、引数 なし）
- `test_daily_allowance_display_without_sleep_keeps_sustainable`（test_pacing_sleep.py:594、assert 行 599,600,601,602,603、引数 なし）
- `test_sleep_advice_invalid_raises`（test_pacing_sleep.py:619、assert 行 625、引数 tmp_path, line）
- `test_sleep_advice_invalid_via_set_json`（test_pacing_sleep.py:628、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_sleep_advice_bedtime_loads_and_roundtrips`（test_pacing_sleep.py:634、assert 行 639,641,643,645、引数 tmp_path）
- `test_sleep_advice_default_is_reset`（test_pacing_sleep.py:648、assert 行 652,653,654、引数 tmp_path）
- `test_build_cards_carries_bedtime_at`（test_pacing_sleep.py:660、assert 行 674,675,680、引数 tmp_path, utc_local_tz）
- `test_sleep_across_dst_fall_back_measures_real_time`（test_pacing_sleep.py:683、assert 行 690,692、引数 なし）
- `test_system_timezone_uses_dst_rules`（test_pacing_sleep.py:695、assert 行 700、引数 monkeypatch、置換あり）
- `test_sleep_across_dst_spring_forward`（test_pacing_sleep.py:703、assert 行 710,711、引数 なし）
- `test_compute_pace_across_dst_fall_back_end_to_end`（test_pacing_sleep.py:714、assert 行 728,730,731,732,737,738,740、引数 なし）

### tests/test_part_windows.py

テスト関数 6 件、構文上の assert 16 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.history, quotacanvas.models, quotacanvas.status。
直接呼び出し例: history.samples, ids.index, poller.fetch, paces.append。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_poller_records_only_parent_windows`（test_part_windows.py:42、assert 行 49,50,51,58,59、引数 tmp_path, monkeypatch、置換あり）
- `test_build_cards_orders_parts_right_after_parent`（test_part_windows.py:64、assert 行 66、引数 なし）
- `test_build_cards_parts_follow_parent_filters`（test_part_windows.py:70、assert 行 74,80,84,86,92、引数 なし）
- `test_build_cards_part_never_before_its_parent`（test_part_windows.py:95、assert 行 100,101、引数 なし）
- `test_status_cards_exclude_part_windows`（test_part_windows.py:106、assert 行 116,120、引数 なし）
- `test_render_layout_auto_subs_include_parts`（test_part_windows.py:125、assert 行 131、引数 なし）

### tests/test_periods.py

テスト関数 21 件、構文上の assert 47 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas.history, quotacanvas.models, quotacanvas.periods。
直接呼び出し例: periods.record_closed, history.record, periods.previous_used, periods.periods, history.periods.previous_used, history.periods.periods, path.write_text, Periods(path).record_closed, path.parent.is_dir, path.exists, Periods(path).previous_used, path.parent.glob。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_record_closed_and_previous_used`（test_periods.py:28、assert 行 32,34,35,36,37、引数 tmp_path）
- `test_previous_used_returns_latest`（test_periods.py:40、assert 行 44、引数 tmp_path）
- `test_previous_used_unknown_window_is_none`（test_periods.py:47、assert 行 49、引数 tmp_path）
- `test_previous_used_isolated_per_window`（test_periods.py:52、assert 行 56,57,58、引数 tmp_path）
- `test_duplicate_resets_at_not_recorded_twice`（test_periods.py:61、assert 行 67,68、引数 tmp_path）
- `test_reset_tolerance_is_inclusive_60_seconds`（test_periods.py:71、assert 行 77,81、引数 tmp_path）
- `test_keeps_latest_20_per_window`（test_periods.py:84、assert 行 91,92,95,96、引数 tmp_path）
- `test_none_resets_at_roundtrip`（test_periods.py:99、assert 行 103,104、引数 tmp_path）
- `test_none_resets_at_not_recorded_twice`（test_periods.py:107、assert 行 111,112、引数 tmp_path）
- `test_broken_lines_are_ignored`（test_periods.py:115、assert 行 125,129、引数 tmp_path）
- `test_encode_decode_roundtrip`（test_periods.py:132、assert 行 137,138、引数 なし）
- `test_creates_missing_directories`（test_periods.py:141、assert 行 144,145,146,149、引数 tmp_path）
- `test_history_closes_period_when_resets_change`（test_periods.py:154、assert 行 160,161,163,164、引数 tmp_path）
- `test_history_keeps_no_period_while_reset_unchanged`（test_periods.py:167、assert 行 174、引数 tmp_path）
- `test_history_closes_only_the_previous_period_once`（test_periods.py:177、assert 行 184、引数 tmp_path）
- `test_periods_file_lives_next_to_history`（test_periods.py:187、assert 行 189、引数 tmp_path）
- `test_history_default_periods_path_follows_history_default`（test_periods.py:192、assert 行 194,195、引数 なし）
- `test_history_periods_path_can_be_overridden`（test_periods.py:198、assert 行 200,204,205、引数 tmp_path）
- `test_history_never_touches_default_periods_when_path_given`（test_periods.py:208、assert 行 222、引数 tmp_path, monkeypatch、置換あり）
- `test_periods_file_is_jsonl`（test_periods.py:225、assert 行 231,233、引数 tmp_path）
- `test_invalid_utf8_periods_are_ignored`（test_periods.py:241、assert 行 247,248、引数 tmp_path）

### tests/test_pick.py

テスト関数 11 件、構文上の assert 31 件、置換呼び出しを直接含む関数 10 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.status。
直接呼び出し例: out.strip, (_ for _ in ()).throw, path.read_text, cli._status_recommendation, out.strip().startswith, (tmp_path / 'missing.json').exists, (tmp_path / 'history.jsonl').exists, (tmp_path / 'periods.jsonl').exists, (tmp_path / 'last-good.json').exists, pid.title, path.write_text。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_pick_uses_fresh_status_json`（test_pick.py:61、assert 行 67,68、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_json_prints_recommendation_as_is`（test_pick.py:71、assert 行 77,78、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_refetches_when_status_is_missing`（test_pick.py:90、assert 行 95,96,98,99、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_refetch_writes_no_history_or_periods`（test_pick.py:102、assert 行 109,110,111,112,113、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_refetches_when_status_is_stale`（test_pick.py:116、assert 行 123,124,125,126、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_accepts_status_just_under_20_minutes`（test_pick.py:129、assert 行 137,138、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_status_recommendation_at_exactly_20_minutes_is_stale`（test_pick.py:141、assert 行 147,151,152、引数 tmp_path）
- `test_pick_json_none_when_nothing_usable`（test_pick.py:157、assert 行 164,165、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_fresh_status_lacks_recommendation_without_refetch`（test_pick.py:168、assert 行 174,175、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_none_message_when_computation_finds_nothing`（test_pick.py:178、assert 行 186,187、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_pick_broken_status_json_is_refetched`（test_pick.py:190、assert 行 197,198,199、引数 monkeypatch, capsys, tmp_path、置換あり）

### tests/test_platform_support.py

テスト関数 26 件、構文上の assert 86 件、置換呼び出しを直接含む関数 19 件。
入口・依存: quotacanvas, quotacanvas.platform_support, quotacanvas.providers, turzx。
直接呼び出し例: process.stop_group, caplog.at_level, process.wait_exit, process.exit_code, process.browser_block_dir, process.kill_group, process.start, claude.read_claude_credentials, process.read_bounded, paths.data_dir, process.limited_env, process.find_cli。
定義 fixture: no_waitid:15。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_paths_keep_existing_defaults`（test_platform_support.py:22、assert 行 24,25、引数 monkeypatch, tmp_path、置換あり）
- `test_discovery_order_and_limited_env`（test_platform_support.py:28、assert 行 36,37,38,43,44,45,46、引数 monkeypatch, tmp_path、置換あり）
- `test_browser_block_dir_adds_private_failing_stubs`（test_platform_support.py:49、assert 行 57,58,61,62,63,68、引数 monkeypatch, tmp_path、置換あり）
- `test_browser_block_dir_stub_really_fails`（test_platform_support.py:71、assert 行 79、引数 tmp_path）
- `test_kill_group_ignores_finished_child_and_logs_other_failures`（test_platform_support.py:82、assert 行 99,100,101,108,109,110、引数 monkeypatch, caplog、置換あり）
- `test_kill_group_wait_is_bounded`（test_platform_support.py:113、assert 行 123,124、引数 monkeypatch, caplog、置換あり）
- `test_kill_group_reports_unconfirmed_wait_error`（test_platform_support.py:127、assert 行 137,138、引数 monkeypatch, caplog、置換あり）
- `test_stop_group_kills_descendants_and_confirms`（test_platform_support.py:141、assert 行 152、引数 monkeypatch、置換あり）
- `test_wait_exit_returns_exit_code_without_waitid`（test_platform_support.py:207、assert 行 210,212,213,214,215,217,218、引数 なし）
- `test_exit_code_keeps_zombie_while_descendant_lives`（test_platform_support.py:221、assert 行 230,231,233、引数 monkeypatch、置換あり）
- `test_wait_exit_never_signals_running_leader`（test_platform_support.py:238、assert 行 245,246,248,249、引数 monkeypatch、置換あり）
- `test_group_members_ignores_foreign_process_on_leader_pid`（test_platform_support.py:252、assert 行 263,264,268,269,270、引数 monkeypatch、置換あり）
- `test_stop_group_kills_grandchild_left_by_exited_leader`（test_platform_support.py:273、assert 行 276,277,279、引数 なし）
- `test_stop_group_never_signals_group_of_reaped_leader`（test_platform_support.py:283、assert 行 289,291,292、引数 monkeypatch、置換あり）
- `test_stop_group_keeps_zombie_when_ps_is_unavailable`（test_platform_support.py:295、assert 行 300,301,303,304,306、引数 monkeypatch, caplog、置換あり）
- `test_stop_group_times_out_when_leader_keeps_running`（test_platform_support.py:309、assert 行 314,315,316,318、引数 monkeypatch, caplog、置換あり）
- `test_stop_group_reports_killpg_error`（test_platform_support.py:321、assert 行 332,333,335、引数 monkeypatch, caplog、置換あり）
- `test_read_bounded_stops_at_limit`（test_platform_support.py:338、assert 行 348,349,350、引数 なし）
- `test_read_bounded_reads_to_eof`（test_platform_support.py:355、assert 行 366、引数 なし）
- `test_read_bounded_reports_timeout`（test_platform_support.py:369、assert 行 380、引数 なし）
- `test_browser_block_dir_can_be_preserved`（test_platform_support.py:383、assert 行 390、引数 monkeypatch, tmp_path、置換あり）
- `test_security_boundary_preserves_provider_errors`（test_platform_support.py:395、assert 行 401,404,405、引数 monkeypatch, mocked_keychain_transport、置換あり）
- `test_security_unavailable_and_timeout_remain_distinct`（test_platform_support.py:408、assert 行 416、引数 monkeypatch, mocked_keychain_transport、置換あり）
- `test_language_and_font_candidates_keep_current_behavior`（test_platform_support.py:431、assert 行 433,437,438、引数 monkeypatch、置換あり）
- `test_default_state_paths_share_the_existing_directory`（test_platform_support.py:445、assert 行 449,450,451,452,453,454,455、引数 なし）
- `test_turzx_pattern_uses_existing_font_without_usb`（test_platform_support.py:458、assert 行 467,468、引数 monkeypatch、置換あり）

### tests/test_poller.py

テスト関数 42 件、構文上の assert 140 件、置換呼び出しを直接含む関数 8 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.history, quotacanvas.i18n, quotacanvas.lastgood, quotacanvas.models, quotacanvas.notifications。
直接呼び出し例: poller.fetch, fake.times_called, fetches.next_at, fetches.mark_result, restarted.fetch, fake.calls.clear, fetches.due, fetches.done_pairs, fetches.tried_pairs, NOW.isoformat, (tmp_path / LAST_GOOD).read_text, LastGood(tmp_path / LAST_GOOD).set。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_success_saved_and_used_after_restart`（test_poller.py:74、assert 行 90,91,93,94,98,99,105,106,110,111,112、引数 tmp_path, monkeypatch）
- `test_old_last_good_is_still_used_during_failures`（test_poller.py:117、assert 行 127,130,131,132,133,134,135,137,139,140,143,144、引数 tmp_path, monkeypatch, enabled）
- `test_missing_last_good_file_returns_empty`（test_poller.py:147、assert 行 148、引数 tmp_path）
- `test_broken_last_good_file_still_boots`（test_poller.py:151、assert 行 156,158,160、引数 tmp_path, monkeypatch）
- `test_last_good_roundtrip_windows_and_credits`（test_poller.py:163、assert 行 174,178、引数 tmp_path）
- `test_fetch_records_only_main_windows`（test_poller.py:183、assert 行 194,195,197、引数 tmp_path, monkeypatch、置換あり）
- `test_failure_since_is_stable_in_run_and_after_restart`（test_poller.py:201、assert 行 214,215,216,224,228,231、引数 tmp_path, monkeypatch）
- `test_auto_refresh_waits_for_continuous_refresh_failure_across_restart`（test_poller.py:234、assert 行 247,248,251,255、引数 tmp_path, monkeypatch）
- `test_failure_since_survives_restart_during_429_backoff`（test_poller.py:258、assert 行 276,277,286,287,288,289、引数 tmp_path, monkeypatch、置換あり）
- `test_429_backoff_skips_fetch_then_retries`（test_poller.py:294、assert 行 303,304,305,309,310,311,312,316、引数 tmp_path, monkeypatch）
- `test_retry_after_is_respected`（test_poller.py:319、assert 行 325,328,330、引数 tmp_path, monkeypatch）
- `test_retry_after_is_clamped_to_2min_min`（test_poller.py:333、assert 行 340,342、引数 tmp_path, monkeypatch）
- `test_retry_after_is_capped_at_1h`（test_poller.py:345、assert 行 352,354、引数 tmp_path, monkeypatch）
- `test_backoff_doubles_and_caps_without_retry_after`（test_poller.py:357、assert 行 369、引数 tmp_path, monkeypatch）
- `test_success_clears_backoff`（test_poller.py:372、assert 行 388,389,391,393,395、引数 tmp_path, monkeypatch）
- `test_non_429_failure_resets_backoff_count`（test_poller.py:398、assert 行 417、引数 tmp_path, monkeypatch）
- `test_429_warns_once_not_every_poll`（test_poller.py:420、assert 行 430,431、引数 tmp_path, monkeypatch, caplog）
- `test_backoff_substitute_keeps_last_success_fetch_time`（test_poller.py:434、assert 行 448,449、引数 tmp_path, monkeypatch）
- `test_429_backoff_survives_poller_restart`（test_poller.py:465、assert 行 481,482,486,487,489、引数 tmp_path, monkeypatch、置換あり）
- `test_backoff_clear_is_persisted`（test_poller.py:492、assert 行 512,514、引数 tmp_path, monkeypatch、置換あり）
- `test_broken_or_expired_backoff_file_is_ignored`（test_poller.py:517、assert 行 526,532,534、引数 tmp_path, monkeypatch、置換あり）
- `test_read_only_poller_does_not_write_backoff_file`（test_poller.py:537、assert 行 544,545、引数 tmp_path, monkeypatch）
- `test_fetch_local_without_local_returns_empty`（test_poller.py:550、assert 行 556,557、引数 tmp_path, monkeypatch、置換あり）
- `test_fetch_local_delegates_to_providers_local`（test_poller.py:560、assert 行 573,574,575、引数 tmp_path, monkeypatch、置換あり）
- `test_fetch_includes_local_after_registry`（test_poller.py:578、assert 行 586、引数 tmp_path, monkeypatch、置換あり）
- `test_last_good_invalid_utf8_is_treated_as_corrupt`（test_poller.py:589、assert 行 593,594,596、引数 tmp_path, caplog）
- `test_window_past_reset_is_rolled_over`（test_poller.py:601、assert 行 610,611,613、引数 tmp_path, monkeypatch）
- `test_last_good_past_reset_is_rolled_over`（test_poller.py:616、assert 行 627,628,630、引数 tmp_path, monkeypatch）
- `test_future_reset_window_is_unchanged`（test_poller.py:633、assert 行 660,663,664,665,666,668,669,670,672,673,674、引数 tmp_path, monkeypatch）
- `test_zero_length_window_past_reset_is_reset_with_unknown_next`（test_poller.py:677、assert 行 680,681、引数 なし）
- `test_reset_fetch_delay_is_30_seconds`（test_poller.py:693、assert 行 694、引数 なし）
- `test_reset_fetches_schedules_earliest_boundary_plus_delay`（test_poller.py:697、assert 行 702,703,704、引数 なし）
- `test_reset_fetches_ignores_windows_without_reset_time`（test_poller.py:707、assert 行 709、引数 なし）
- `test_reset_fetches_earliest_boundary_wins_within_one_service`（test_poller.py:712、assert 行 716、引数 なし）
- `test_reset_fetches_same_boundary_is_fetched_once`（test_poller.py:719、assert 行 725,727,728、引数 なし）
- `test_reset_fetches_past_boundary_fires_once_not_every_loop`（test_poller.py:731、assert 行 736,737,739,740、引数 なし）
- `test_reset_fetches_marks_only_boundaries_already_passed`（test_poller.py:743、assert 行 750、引数 なし）
- `test_reset_fetches_boundary_moved_forward_is_scheduled_again`（test_poller.py:753、assert 行 760、引数 なし）
- `test_reset_fetches_forgets_oldest_boundaries`（test_poller.py:763、assert 行 770,771、引数 なし）
- `test_reset_fetches_same_boundary_completes_per_provider`（test_poller.py:775、assert 行 784,785,787、引数 なし）
- `test_reset_fetches_429_skip_keeps_boundary_until_success`（test_poller.py:790、assert 行 798,799,802,803、引数 なし）
- `test_reset_fetches_stale_error_last_good_is_not_complete`（test_poller.py:806、assert 行 814,815、引数 なし）

### tests/test_providers.py

テスト関数 38 件、構文上の assert 170 件、置換呼び出しを直接含む関数 24 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.providers。
直接呼び出し例: providers.fetch_all, providers._window_identity, i18n.set_language, time.sleep, providers.detect_all, providers.glm.locate_glm_key, urllib.error.HTTPError, providers.glm.detect, providers.codex._read_auth_state, socket.timeout, threading.Lock, pid.title。
定義 fixture: no_credentials:255。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_claude_windows`（test_providers.py:66、assert 行 68,70,73,74,75,76,77,78,81,82,83,84,87,88,89,90、引数 なし）
- `test_parse_claude_null_windows_are_skipped`（test_providers.py:93、assert 行 95,96、引数 なし）
- `test_claude_keychain_tier_adds_multiplier`（test_providers.py:99、assert 行 114,117,120,123,124、引数 monkeypatch、置換あり）
- `test_parse_claude_resets_at_missing_is_none`（test_providers.py:128、assert 行 130、引数 なし）
- `test_parse_codex_windows`（test_providers.py:152、assert 行 154,156,159,160,161,162,165,166,167,168、引数 なし）
- `test_parse_codex_null_secondary_window`（test_providers.py:171、assert 行 181,182、引数 なし）
- `test_parse_codex_other_window_lengths_use_seconds`（test_providers.py:185、assert 行 195,196,197、引数 なし）
- `test_parse_glm_windows`（test_providers.py:222、assert 行 224,226,229,230,231,232,233,236,237,238,241,242,243、引数 なし）
- `test_parse_glm_empty_data`（test_providers.py:246、assert 行 248,249、引数 なし）
- `test_fetch_all_success_order_and_headers`（test_providers.py:282、assert 行 291,292,293,294,295,298,299,300,301,302,303,305、引数 monkeypatch, no_credentials、置換あり）
- `test_fetch_all_isolates_provider_errors`（test_providers.py:308、assert 行 318,319,320,321,322、引数 monkeypatch, no_credentials、置換あり）
- `test_fetch_all_missing_credentials`（test_providers.py:325、assert 行 337,338,339、引数 monkeypatch, no_credentials、置換あり）
- `test_fetch_all_never_leaks_tokens`（test_providers.py:342、assert 行 353,355,357、引数 monkeypatch, no_credentials、置換あり）
- `test_fetch_all_timeout_reason`（test_providers.py:360、assert 行 371、引数 monkeypatch, no_credentials、置換あり）
- `test_fetch_all_keeps_registry_order_when_completion_order_is_reversed`（test_providers.py:398、assert 行 410,412、引数 monkeypatch、置換あり）
- `test_fetch_all_fetches_in_parallel`（test_providers.py:415、assert 行 430,431、引数 monkeypatch、置換あり）
- `test_fetch_all_concurrency_never_exceeds_worker_cap`（test_providers.py:434、assert 行 451,452、引数 monkeypatch、置換あり）
- `test_fetch_all_interrupt_cancels_pending_fetches`（test_providers.py:455、assert 行 473,481、引数 monkeypatch、置換あり）
- `test_fetch_all_parallel_matches_sequential`（test_providers.py:489、assert 行 510,512,515,516,517,519,520,522,523、引数 monkeypatch、置換あり）
- `test_fetch_all_parallel_isolates_failures`（test_providers.py:526、assert 行 548,549,550,551,552,555,556,558,559、引数 monkeypatch、置換あり）
- `test_fetch_all_enabled_still_filters_and_keeps_order`（test_providers.py:562、assert 行 568,569,572,573、引数 monkeypatch、置換あり）
- `test_window_identity_variants`（test_providers.py:576、assert 行 577,578,579,580、引数 なし）
- `test_registry_shape`（test_providers.py:585、assert 行 586,588,589,590,591,592,593,594、引数 なし）
- `test_detect_all_reports_plan_and_windows`（test_providers.py:611、assert 行 624,625,626,627,628,631,632,635,636,637、引数 monkeypatch）
- `test_detect_all_skips_part_of_windows`（test_providers.py:640、assert 行 655,656、引数 monkeypatch）
- `test_detect_all_never_raises`（test_providers.py:659、assert 行 668,669、引数 monkeypatch、置換あり）
- `test_detect_all_fetch_error_is_reported`（test_providers.py:672、assert 行 682,683,684、引数 monkeypatch、置換あり）
- `test_fetch_all_picks_up_registry_additions`（test_providers.py:687、assert 行 698,699、引数 monkeypatch、置換あり）
- `test_glm_key_order_keychain_first`（test_providers.py:704、assert 行 707,708、引数 monkeypatch、置換あり）
- `test_glm_key_order_env`（test_providers.py:711、assert 行 715、引数 monkeypatch、置換あり）
- `test_glm_detect_sources`（test_providers.py:728、assert 行 731,736、引数 monkeypatch、置換あり）
- `test_grok_read_entry_extracts_key_and_expires_at`（test_providers.py:741、assert 行 755,756、引数 tmp_path, monkeypatch、置換あり）
- `test_codex_read_auth_state_reads_token_and_last_refresh`（test_providers.py:759、assert 行 774,782,786、引数 tmp_path, monkeypatch、置換あり）
- `test_claude_keychain_expires_at_epoch_millis_to_datetime`（test_providers.py:789、assert 行 807,808,810,811、引数 monkeypatch、置換あり）
- `test_window_labels_english`（test_providers.py:816、assert 行 822,823,824,825,829,830,831,834、引数 なし）
- `test_credential_errors_english`（test_providers.py:839、assert 行 850,854,858,863,864,867,868、引数 monkeypatch, tmp_path、置換あり）
- `test_claude_token_expired_error_english`（test_providers.py:873、assert 行 888、引数 monkeypatch、置換あり）
- `test_detect_all_fallback_error_english`（test_providers.py:893、assert 行 909、引数 monkeypatch）

### tests/test_recommend.py

テスト関数 39 件、構文上の assert 98 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.history, quotacanvas.models, quotacanvas.recommend。
直接呼び出し例: i18n.set_language, rec.payload, (NOW + timedelta(hours=5)).astimezone().isoformat, (NOW + timedelta(hours=5)).astimezone。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_picks_service_that_wastes_the_most`（test_recommend.py:37、assert 行 46,47,48,49,50,51,52,53,54、引数 tmp_path）
- `test_longer_window_outranks_short_one`（test_recommend.py:57、assert 行 66,67,69、引数 tmp_path）
- `test_all_gone_when_nothing_usable`（test_recommend.py:72、assert 行 75、引数 tmp_path）
- `test_unusable_when_any_window_is_over`（test_recommend.py:78、assert 行 85、引数 tmp_path）
- `test_unusable_when_remaining_below_5_percent`（test_recommend.py:88、assert 行 91、引数 tmp_path）
- `test_error_service_is_skipped`（test_recommend.py:94、assert 行 96,103、引数 tmp_path）
- `test_past_reset_window_makes_service_not_usable`（test_recommend.py:106、assert 行 114,115,117,118、引数 tmp_path）
- `test_all_windows_past_reset_recommends_nothing`（test_recommend.py:121、assert 行 124、引数 tmp_path）
- `test_stale_error_service_is_not_usable`（test_recommend.py:127、assert 行 135,136,138,139、引数 tmp_path）
- `test_stale_error_service_alone_recommends_nothing`（test_recommend.py:142、assert 行 146、引数 tmp_path）
- `test_stale_error_takes_precedence_over_past_reset`（test_recommend.py:149、assert 行 157,158,160,161、引数 tmp_path）
- `test_service_without_independent_windows_is_skipped`（test_recommend.py:164、assert 行 170、引数 tmp_path）
- `test_part_of_window_does_not_break_usability`（test_recommend.py:173、assert 行 180,181、引数 tmp_path）
- `test_short_window_below_20_percent_halves_score`（test_recommend.py:186、assert 行 196,198,199、引数 tmp_path）
- `test_short_window_with_room_does_not_halve`（test_recommend.py:202、assert 行 209、引数 tmp_path）
- `test_soon_reset_credit_boosts_score_and_reason`（test_recommend.py:212、assert 行 220,221,222、引数 tmp_path）
- `test_credit_beyond_7d_does_not_boost`（test_recommend.py:226、assert 行 232,233、引数 tmp_path）
- `test_soon_credit_picks_earliest_valid_expiry`（test_recommend.py:236、assert 行 248,249、引数 tmp_path）
- `test_credit_expiring_exactly_7d_still_boosts`（test_recommend.py:252、assert 行 259,260、引数 tmp_path）
- `test_expired_and_unexpiring_credits_do_not_boost`（test_recommend.py:263、assert 行 272,273、引数 tmp_path）
- `test_credit_expiring_soon_outranks_normal_weekly`（test_recommend.py:276、assert 行 284,285,287,288、引数 tmp_path）
- `test_burn_boosts_score_and_adds_reason`（test_recommend.py:291、assert 行 294,295,296、引数 tmp_path）
- `test_burn_wording_english`（test_recommend.py:299、assert 行 304、引数 tmp_path）
- `test_burn_over_window_stays_usable`（test_recommend.py:309、assert 行 312,314,315,316,317,318、引数 tmp_path）
- `test_burn_does_not_make_exhausted_or_low_window_usable`（test_recommend.py:321、assert 行 326,327、引数 tmp_path）
- `test_representative_window_on_tied_resets_is_first`（test_recommend.py:330、assert 行 337,338,339、引数 tmp_path）
- `test_unusable_service_is_never_recommended_even_with_high_score`（test_recommend.py:342、assert 行 348,349,350、引数 tmp_path）
- `test_no_usages_gives_none`（test_recommend.py:355、assert 行 356、引数 tmp_path）
- `test_window_without_resets_at_uses_length_as_span`（test_recommend.py:359、assert 行 363,364,365、引数 tmp_path）
- `test_payload_shape`（test_recommend.py:368、assert 行 372,373,374,375,376,377、引数 tmp_path）
- `test_english_wording`（test_recommend.py:380、assert 行 384、引数 tmp_path）
- `test_short_window_past_reset_keeps_service_usable`（test_recommend.py:388、assert 行 396,397,398、引数 tmp_path）
- `test_non_coding_service_is_never_recommended`（test_recommend.py:401、assert 行 407,408,409、引数 tmp_path）
- `test_only_non_coding_service_recommends_nothing`（test_recommend.py:412、assert 行 414、引数 tmp_path）
- `test_provider_missing_from_registry_stays_a_candidate`（test_recommend.py:417、assert 行 421,422、引数 tmp_path）
- `test_exclude_skips_monitor_only_provider`（test_recommend.py:425、assert 行 432,433,434、引数 tmp_path）
- `test_exclude_everything_recommends_nothing`（test_recommend.py:437、assert 行 439、引数 tmp_path）
- `test_claude_routines_window_is_not_recommend_material`（test_recommend.py:444、assert 行 453,454、引数 tmp_path）
- `test_claude_opus_weekly_window_stays_recommend_material`（test_recommend.py:457、assert 行 463、引数 tmp_path）

### tests/test_redirect_and_backoff.py

テスト関数 7 件、構文上の assert 17 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.history, quotacanvas.models, quotacanvas.providers。
直接呼び出し例: urllib.request.Request, _base._SameOriginRedirectHandler().redirect_request, redirected.get_header, _base._SameOriginRedirectHandler, urllib.error.HTTPError, providers._retry_after_seconds, poller._start_backoff, _base._short_reason, calls.append, _base.http_get_json, gemini.http_post_json, request.get_header。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_same_origin_redirect_keeps_headers`（test_redirect_and_backoff.py:25、assert 行 33,34,35、引数 target）
- `test_cross_origin_redirect_returns_original_http_error`（test_redirect_and_backoff.py:43、assert 行 52,53,54、引数 target）
- `test_get_and_post_share_the_guarded_opener`（test_redirect_and_backoff.py:57、assert 行 83,85,87,90,93,96、引数 monkeypatch、置換あり）
- `test_nonfinite_retry_after_is_ignored`（test_redirect_and_backoff.py:100、assert 行 103、引数 raw）
- `test_large_finite_retry_after_is_parsed`（test_redirect_and_backoff.py:106、assert 行 109、引数 なし）
- `test_direct_nonfinite_or_huge_retry_after_is_safe`（test_redirect_and_backoff.py:117、assert 行 122、引数 tmp_path, retry_after, expected）
- `test_backoff_count_100_stays_capped`（test_redirect_and_backoff.py:125、assert 行 131,132、引数 tmp_path）

### tests/test_refresh.py

テスト関数 46 件、構文上の assert 127 件、置換呼び出しを直接含む関数 27 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.models。
直接呼び出し例: cfg_path.write_text, refresh.consume_refresh_request, refresh.wait_for_wakeup, cli.main, watched.extend, Image.new, fetches.done_pairs, p.touch, state.update, cli.time.monotonic, refresh._failed_stat.clear, warnings[0].getMessage。
定義 fixture: _request_path:34。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_wait_breaks_on_refresh_request`（test_refresh.py:72、assert 行 76,77,78、引数 monkeypatch, tmp_path、置換あり）
- `test_wait_tick_is_one_second`（test_refresh.py:81、assert 行 84,85、引数 monkeypatch、置換あり）
- `test_wait_breaks_on_config_change`（test_refresh.py:88、assert 行 97、引数 monkeypatch, tmp_path、置換あり）
- `test_wait_runs_full_duration_when_nothing_happens`（test_refresh.py:100、assert 行 103,104、引数 monkeypatch、置換あり）
- `test_consume_missing_request_is_false`（test_refresh.py:107、assert 行 108、引数 tmp_path）
- `test_consume_unlink_failure_warns_but_consumes`（test_refresh.py:111、assert 行 119,120,123,124,126,127、引数 monkeypatch, tmp_path、置換あり）
- `test_consume_stat_failure_warns_once_per_error`（test_refresh.py:130、assert 行 148,149,151,153,156,160,161、引数 monkeypatch, tmp_path, caplog、置換あり）
- `test_request_refresh_creates_file_and_parents`（test_refresh.py:164、assert 行 166,167、引数 tmp_path）
- `test_refresh_command_creates_request_file`（test_refresh.py:172、assert 行 174,175,176、引数 capsys, tmp_path）
- `test_refresh_command_without_json_is_human_readable`（test_refresh.py:179、assert 行 180,182,183,184、引数 capsys, tmp_path）
- `test_run_defers_refetch_to_30s_after_last_fetch`（test_refresh.py:246、assert 行 253,254,255、引数 monkeypatch, tmp_path）
- `test_run_refetches_when_request_is_30s_after_last_fetch`（test_refresh.py:258、assert 行 263,266、引数 monkeypatch, tmp_path）
- `test_run_breaks_wait_at_deferred_fetch_before_redraw`（test_refresh.py:271、assert 行 280,281、引数 monkeypatch, tmp_path）
- `test_run_deferred_refetch_does_not_add_extra_fetches`（test_refresh.py:284、assert 行 292、引数 monkeypatch, tmp_path）
- `test_run_extra_request_while_deferred_still_fetches_once`（test_refresh.py:295、assert 行 303、引数 monkeypatch, tmp_path）
- `test_run_config_change_alone_does_not_refetch`（test_refresh.py:306、assert 行 315、引数 monkeypatch, tmp_path）
- `test_run_stays_quiet_while_paused_but_loop_keeps_going`（test_refresh.py:318、assert 行 343,344,345,346、引数 monkeypatch, tmp_path、置換あり）
- `test_run_refreshes_only_local_every_10s`（test_refresh.py:351、assert 行 358,359、引数 monkeypatch, tmp_path、置換あり）
- `test_run_does_not_double_fetch_local_with_full_fetch`（test_refresh.py:362、assert 行 368,369、引数 monkeypatch, tmp_path、置換あり）
- `test_run_redraws_immediately_when_local_slots_change`（test_refresh.py:372、assert 行 379,380、引数 monkeypatch, tmp_path、置換あり）
- `test_run_does_not_redraw_when_local_slots_unchanged`（test_refresh.py:383、assert 行 391,392、引数 monkeypatch, tmp_path、置換あり）
- `test_run_dims_on_display_sleep_and_restores_on_wake`（test_refresh.py:438、assert 行 459,463,465,467,469、引数 monkeypatch, tmp_path、置換あり）
- `test_run_does_not_fetch_while_display_asleep`（test_refresh.py:472、assert 行 488、引数 monkeypatch, tmp_path、置換あり）
- `test_run_does_not_fetch_deferred_request_while_display_asleep`（test_refresh.py:491、assert 行 524,527、引数 monkeypatch, tmp_path、置換あり）
- `test_run_refetches_sleep_arrived_request_right_after_wake`（test_refresh.py:530、assert 行 551,552、引数 monkeypatch, tmp_path、置換あり）
- `test_run_sleeps_and_wakes_via_system_sleep_callbacks`（test_refresh.py:555、assert 行 573,576,577、引数 monkeypatch, tmp_path、置換あり）
- `test_run_ignores_sleep_when_sleep_with_mac_disabled`（test_refresh.py:580、assert 行 596,597,598、引数 monkeypatch, tmp_path、置換あり）
- `test_wait_breaks_when_display_sleep_state_changes`（test_refresh.py:601、assert 行 605,607、引数 monkeypatch、置換あり）
- `test_wait_runs_full_duration_when_display_state_unchanged`（test_refresh.py:610、assert 行 613,614、引数 monkeypatch、置換あり）
- `test_wait_breaks_right_after_system_wake_and_next_loop_restores`（test_refresh.py:617、assert 行 654,655,656,658,660、引数 monkeypatch, tmp_path、置換あり）
- `test_dim_retry_when_brightness_zero_fails`（test_refresh.py:679、assert 行 707,708,711,713,714、引数 monkeypatch, tmp_path、置換あり）
- `test_draw_branch_rechecks_sleep_inside_lock`（test_refresh.py:717、assert 行 766,768,769、引数 monkeypatch, tmp_path、置換あり）
- `test_on_system_sleep_does_nothing_while_paused`（test_refresh.py:772、assert 行 789,790、引数 monkeypatch, tmp_path、置換あり）
- `test_run_reopens_screen_after_send_failure_and_sets_brightness`（test_refresh.py:803、assert 行 823,826、引数 monkeypatch, tmp_path、置換あり）
- `test_fetched_at_stays_while_display_asleep`（test_refresh.py:830、assert 行 857,858,859、引数 monkeypatch, tmp_path、置換あり）
- `test_run_filters_cached_usage_on_config_reload_and_restores_on_enable`（test_refresh.py:862、assert 行 885,886,888,889,890,891,893,894,895、引数 monkeypatch, tmp_path、置換あり）
- `test_run_fetches_30s_after_earliest_reset_boundary`（test_refresh.py:983、assert 行 989,990、引数 monkeypatch, tmp_path）
- `test_run_boundary_fetch_is_not_repeated`（test_refresh.py:993、assert 行 998、引数 monkeypatch, tmp_path）
- `test_run_request_between_boundary_and_delay_skips_extra_fetch`（test_refresh.py:1001、assert 行 1009、引数 monkeypatch, tmp_path）
- `test_run_does_not_boundary_fetch_while_sleeping`（test_refresh.py:1012、assert 行 1024、引数 monkeypatch, tmp_path、置換あり）
- `test_run_boundary_fetch_respects_429_backoff`（test_refresh.py:1027、assert 行 1033,1034,1035,1036、引数 monkeypatch, tmp_path）
- `test_run_boundary_429_leaves_only_failed_provider_unfinished`（test_refresh.py:1039、assert 行 1052,1053,1054,1055、引数 monkeypatch, tmp_path）
- `test_run_429_skip_keeps_boundary_then_completes_on_success`（test_refresh.py:1058、assert 行 1079,1080,1081,1082,1083、引数 monkeypatch, tmp_path）
- `test_run_boundary_failure_does_not_fetch_every_redraw`（test_refresh.py:1086、assert 行 1095、引数 monkeypatch, tmp_path）
- `test_run_boundary_multiple_providers_same_boundary_are_independent`（test_refresh.py:1098、assert 行 1104,1105,1106、引数 monkeypatch, tmp_path）
- `test_run_boundary_success_right_after_boundary_skips_30s_refetch`（test_refresh.py:1109、assert 行 1117,1118,1119、引数 monkeypatch, tmp_path）

### tests/test_render_blocked.py

テスト関数 44 件、構文上の assert 102 件、置換呼び出しを直接含む関数 2 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: NOW.astimezone, colors.append, i18n.set_language, cards.append, i18n.current_language, font.getlength。
定義 fixture: text_calls:222, shapes:545。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_blocked_by_finds_exhausted_longer_window`（test_render_blocked.py:56、assert 行 59、引数 なし）
- `test_blocked_by_requires_same_provider`（test_render_blocked.py:62、assert 行 65、引数 なし）
- `test_blocked_by_requires_exhausted`（test_render_blocked.py:68、assert 行 73、引数 なし）
- `test_blocked_by_requires_future_reset`（test_render_blocked.py:76、assert 行 80、引数 なし）
- `test_blocked_by_requires_part_of_none`（test_render_blocked.py:83、assert 行 86、引数 なし）
- `test_blocked_by_requires_longer_window`（test_render_blocked.py:89、assert 行 94,98、引数 なし）
- `test_blocked_by_main_exhausted_returns_none`（test_render_blocked.py:101、assert 行 104、引数 なし）
- `test_blocked_by_main_window_length_boundary`（test_render_blocked.py:107、assert 行 114,119、引数 なし）
- `test_blocked_by_picks_latest_reset`（test_render_blocked.py:122、assert 行 131,132、引数 なし）
- `test_blocked_by_no_candidates`（test_render_blocked.py:135、assert 行 137、引数 なし）
- `test_blocked_line_uses_blocker_window_reset`（test_render_blocked.py:140、assert 行 146,148,149,150、引数 なし）
- `test_blocked_by_ignores_model_scoped_weekly`（test_render_blocked.py:153、assert 行 159,162、引数 なし）
- `test_pool_from_key`（test_render_blocked.py:171、assert 行 172、引数 key, pool）
- `test_blocked_by_ignores_other_pools_gemini`（test_render_blocked.py:175、assert 行 183,187,188、引数 なし）
- `test_blocked_by_same_3p_pool_gemini`（test_render_blocked.py:191、assert 行 197、引数 なし）
- `test_blocked_by_generated_period_key`（test_render_blocked.py:200、assert 行 205、引数 なし）
- `test_blocked_by_main_used_full_without_reset_is_self_exhausted`（test_render_blocked.py:208、assert 行 214,216、引数 なし）
- `test_large_panel_blocked_shows_usable_zero`（test_render_blocked.py:276、assert 行 281,282,284,287、引数 gauge, expected, text_calls）
- `test_large_panel_unblocked_keeps_own_value`（test_render_blocked.py:292、assert 行 297,298、引数 gauge, expected, text_calls）
- `test_large_panel_blocked_monitor_only_keeps_monitor_color`（test_render_blocked.py:301、assert 行 307,308、引数 text_calls）
- `test_small_panel_blocked_shows_usable_zero`（test_render_blocked.py:315、assert 行 319,320,322,324、引数 gauge, expected, text_calls）
- `test_small_panel_unblocked_keeps_own_value`（test_render_blocked.py:329、assert 行 333,334、引数 gauge, expected, text_calls）
- `test_small_panel_blocked_monitor_only_keeps_monitor_color`（test_render_blocked.py:337、assert 行 342,343、引数 text_calls）
- `test_small_panel_without_second_bar_is_blocked`（test_render_blocked.py:346、assert 行 352,353,355,356,357、引数 text_calls）
- `test_small_panel_daily_main_blocked_by_weekly`（test_render_blocked.py:372、assert 行 378,379,381,382,384、引数 text_calls）
- `test_large_panel_blocked_without_subs`（test_render_blocked.py:387、assert 行 393,394,396,397、引数 text_calls）
- `test_blocked_exhausted_main_window_keeps_normal_display`（test_render_blocked.py:400、assert 行 406,407,408,409、引数 text_calls）
- `test_blocked_long_main_window_is_not_blocked`（test_render_blocked.py:412、assert 行 425,426、引数 text_calls）
- `test_model_scoped_weekly_does_not_block`（test_render_blocked.py:450、assert 行 455,456、引数 size, extra, text_calls）
- `test_blocked_monitor_only_shows_exhausted_badge`（test_render_blocked.py:463、assert 行 470,471,473,474、引数 size, extra, text_calls）
- `test_blocked_panel_badge_and_advice`（test_render_blocked.py:481、assert 行 487,488、引数 size, extra, text_calls）
- `test_exhausted_credit_in_use_shows_credits_badge`（test_render_blocked.py:495、assert 行 502,503,504,506、引数 size, text_calls, shapes）
- `test_exhausted_without_credit_in_use_keeps_limit_hit`（test_render_blocked.py:510、assert 行 514,515、引数 size, text_calls）
- `test_exhausted_sub_row_follows_credit_in_use`（test_render_blocked.py:519、assert 行 526,527,528、引数 credit, short, text_calls）
- `test_monitor_only_wins_over_credit_in_use`（test_render_blocked.py:532、assert 行 538,539、引数 size, text_calls）
- `test_blocked_gauge_used_fills_full_muted`（test_render_blocked.py:585、assert 行 591,592、引数 size, extra, shapes）
- `test_blocked_gauge_remaining_is_empty_muted`（test_render_blocked.py:599、assert 行 605,606、引数 size, extra, shapes）
- `test_blocked_gauge_with_unknown_used`（test_render_blocked.py:623、assert 行 632,634,636,637、引数 gauge, expected, shapes, text_calls）
- `test_burn_badge_and_numbers`（test_render_blocked.py:642、assert 行 647,648,649、引数 size, state, text_calls, shapes）
- `test_burn_yields_to_higher_priority`（test_render_blocked.py:654、assert 行 670、引数 size, mode, text_calls）
- `test_burn_percent_color_can_be_disabled`（test_render_blocked.py:674、assert 行 679、引数 size, text_calls）
- `test_blocked_sub_window_never_shows_burn`（test_render_blocked.py:687、assert 行 705,706,708、引数 size, extra, credits, text_calls, monkeypatch、置換あり）
- `test_large_blocked_sub_credits_does_not_overlap_number`（test_render_blocked.py:711、assert 行 727,731,732、引数 text_calls）
- `test_burn_over_main_gauge_prediction_uses_burn_color`（test_render_blocked.py:736、assert 行 751、引数 size, monkeypatch、置換あり）

### tests/test_render_error_panel.py

テスト関数 8 件、構文上の assert 16 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: NOW.astimezone。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_large_window_id_error_stays_as_error_panel`（test_render_error_panel.py:52、assert 行 55,57,58、引数 なし）
- `test_small_window_id_error_stays_as_error_panel`（test_render_error_panel.py:61、assert 行 65,67、引数 なし）
- `test_unknown_service_window_id_disappears`（test_render_error_panel.py:70、assert 行 75、引数 なし）
- `test_window_id_missing_on_healthy_service_falls_back`（test_render_error_panel.py:78、assert 行 84、引数 なし）
- `test_window_id_missing_without_spare_window_is_none`（test_render_error_panel.py:87、assert 行 91、引数 なし）
- `test_provider_id_error_panel_shape_unchanged`（test_render_error_panel.py:94、assert 行 99,100、引数 なし）
- `test_render_large_error_panel_drawn`（test_render_error_panel.py:105、assert 行 110,111,113、引数 monkeypatch）
- `test_render_small_error_panel_drawn`（test_render_error_panel.py:116、assert 行 121,122,123、引数 monkeypatch）

### tests/test_render_fresh_prev.py

テスト関数 26 件、構文上の assert 62 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: text_calls.clear, i18n.set_language, t.endswith, Image.new。
定義 fixture: text_calls:27。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_fresh_color_and_badge_key`（test_render_fresh_prev.py:74、assert 行 75,76、引数 なし）
- `test_advice_fresh_wording`（test_render_fresh_prev.py:79、assert 行 84,85,86、引数 なし）
- `test_render_fresh_card_draws_badge_and_advice`（test_render_fresh_prev.py:89、assert 行 96,97、引数 text_calls）
- `test_render_fresh_small_panel_smoke`（test_render_fresh_prev.py:100、assert 行 105,108,109、引数 text_calls）
- `test_advice_burst_replaces_advice_when_not_over`（test_render_fresh_prev.py:114、assert 行 119,120、引数 なし）
- `test_advice_burst_time_only_when_same_day`（test_render_fresh_prev.py:124、assert 行 130,131、引数 なし）
- `test_advice_burst_ignored_when_over`（test_render_fresh_prev.py:134、assert 行 142,143、引数 なし）
- `test_advice_color_is_yellow_with_burst`（test_render_fresh_prev.py:150、assert 行 153,155、引数 status）
- `test_advice_color_without_burst_or_when_over`（test_render_fresh_prev.py:159、assert 行 160,161,167、引数 なし）
- `test_render_burst_advice_is_yellow_but_badge_green`（test_render_fresh_prev.py:170、assert 行 177,178、引数 text_calls）
- `test_render_small_panel_burst_advice_is_yellow`（test_render_fresh_prev.py:181、assert 行 187、引数 text_calls）
- `test_sub_note_rules`（test_render_fresh_prev.py:190、assert 行 195,197,206,207,214,219,227、引数 なし）
- `test_render_main_card_mentions_early_exhausting_sub`（test_render_fresh_prev.py:231、assert 行 239、引数 text_calls）
- `test_prev_line_wording_follows_gauge`（test_render_fresh_prev.py:244、assert 行 246,247,248、引数 なし）
- `test_render_large_card_shows_prev_line`（test_render_fresh_prev.py:251、assert 行 254、引数 text_calls）
- `test_render_large_card_used_gauge_shows_prev_used`（test_render_fresh_prev.py:257、assert 行 261、引数 text_calls）
- `test_large_card_prev_sits_by_big_number_not_elapsed`（test_render_fresh_prev.py:264、assert 行 270,271,279,280、引数 text_calls）
- `test_exhaust_line_shows_datetime_and_span_not_day_index`（test_render_fresh_prev.py:283、assert 行 289,290、引数 text_calls）
- `test_exhaust_time_not_repeated_when_advice_shows_burst`（test_render_fresh_prev.py:293、assert 行 299,300,301、引数 text_calls）
- `test_render_small_panel_shows_prev_line`（test_render_fresh_prev.py:304、assert 行 307、引数 text_calls）
- `test_small_panel_omits_prev_line_when_crowded`（test_render_fresh_prev.py:310、assert 行 317、引数 text_calls）
- `test_separator_replaces_middle_dots`（test_render_fresh_prev.py:322、assert 行 328,329,330,333、引数 text_calls）
- `test_default_separator_follows_language`（test_render_fresh_prev.py:336、assert 行 339,342、引数 なし）
- `test_recommendation_drawn_between_title_and_clock`（test_render_fresh_prev.py:349、assert 行 354,356,357、引数 text_calls）
- `test_no_recommendation_keeps_header_unchanged`（test_render_fresh_prev.py:360、assert 行 365,367、引数 text_calls）
- `test_fresh_with_burst_says_when_it_runs_out`（test_render_fresh_prev.py:370、assert 行 377,378,379、引数 なし）

### tests/test_render_parts.py

テスト関数 18 件、構文上の assert 56 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: R._num_color, calls.append, kw.get, texts.count, fills.clear, fills.append, ref.exists, _render_noparts(gauge).tobytes, Image.open(ref).tobytes, Image.open, rrect_calls.clear, others.append。
定義 fixture: text_calls:162, _fixed_font:316, rrect_calls:370。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_mcp_part_is_not_a_parent_bar_segment`（test_render_parts.py:76、assert 行 83,84,86,87,88、引数 なし）
- `test_glm_mcp_row_renders_label_and_usage`（test_render_parts.py:92、assert 行 96,97、引数 text_calls）
- `test_auto_layout_puts_parts_in_subs`（test_render_parts.py:100、assert 行 103,104、引数 なし）
- `test_resolve_panel_collects_parts_in_order`（test_render_parts.py:107、assert 行 112,114,125、引数 なし）
- `test_render_grok_with_parts_smoke`（test_render_parts.py:131、assert 行 149,152,154,155,156,158、引数 gauge, monkeypatch、置換あり）
- `test_part_sub_rows_render_as_breakdown`（test_render_parts.py:175、assert 行 180,181,183,184、引数 gauge, text_calls）
- `test_part_colors_are_painted`（test_render_parts.py:187、assert 行 202,206,207、引数 monkeypatch、置換あり）
- `test_paint_parts_used_mode_positions_and_corners`（test_render_parts.py:226、assert 行 233,235,236、引数 なし）
- `test_paint_parts_remaining_mode_no_notch_at_fill_boundary`（test_render_parts.py:239、assert 行 246,248,249、引数 なし）
- `test_paint_parts_rounds_left_only_at_bar_start`（test_render_parts.py:252、assert 行 257,258、引数 なし）
- `test_cards_without_parts_render_unchanged_pixels`（test_render_parts.py:328、assert 行 331,332、引数 gauge, _fixed_font）
- `test_main_rank_never_prefers_part_windows`（test_render_parts.py:337、assert 行 346、引数 なし）
- `test_parts_limited_to_explicit_subs`（test_render_parts.py:349、assert 行 355,357,361,363、引数 なし）
- `test_first_part_segment_corner_rounding`（test_render_parts.py:386、assert 行 391,397、引数 rrect_calls）
- `test_narrow_part_segment_radius_clamped_to_width`（test_render_parts.py:400、assert 行 413,418,420、引数 monkeypatch, rrect_calls）
- `test_paint_parts_zero_width_segment_draws_plain_rect`（test_render_parts.py:423、assert 行 441,446、引数 monkeypatch、置換あり）
- `test_percent_number_colors_follow_status_and_toggle`（test_render_parts.py:451、assert 行 456,457,458,459,460,461,463、引数 なし）
- `test_render_without_percent_colors_differs_only_when_colored`（test_render_parts.py:466、assert 行 472,488、引数 なし）

### tests/test_render_small_panel.py

テスト関数 5 件、構文上の assert 12 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas.models, quotacanvas.pacing, quotacanvas.render。
直接呼び出し例: x.startswith, NOW.astimezone, Image.new, reset_rows[0][2].startswith, text.startswith, marked.convert('RGB').getdata, plain.tobytes, marked.tobytes, marked.convert。
定義 fixture: text_calls:25。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_small_panel_reset_rows_clear_of_gauge_ticks_and_advice`（test_render_small_panel.py:83、assert 行 93,94,96,97、引数 text_calls）
- `test_small_panel_without_credits_keeps_countdown_clear`（test_render_small_panel.py:101、assert 行 109,110、引数 text_calls）
- `test_small_panel_short_box_drops_credit_row`（test_render_small_panel.py:115、assert 行 126、引数 text_calls）
- `test_small_panel_too_short_box_draws_no_reset_row`（test_render_small_panel.py:132、assert 行 144,147、引数 text_calls）
- `test_monitor_only_card_uses_monitor_badge_and_color`（test_render_small_panel.py:150、assert 行 162,163,165、引数 なし）

### tests/test_review_cli.py

テスト関数 17 件、構文上の assert 23 件、置換呼び出しを直接含む関数 9 件。
入口・依存: quotacanvas, quotacanvas.config, turzx。
直接呼び出し例: tcli.main, cli._apply_brightness, tscreen.Screen, capsys.readouterr, cli._status_recommendation, usb.core.USBError, screen.brightness, screen.calls.append, _dt.now, object.__new__, err.strip, capsys.readouterr().err.strip。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_screen_init_normalizes_usb_error_during_enumeration`（test_review_cli.py:37、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_screen_init_normalizes_value_error`（test_review_cli.py:50、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_screen_init_still_ignores_configured_usb_error`（test_review_cli.py:69、assert 行 77、引数 monkeypatch）
- `test_screen_init_not_found_still_runtime_error`（test_review_cli.py:80、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch、置換あり）
- `test_screen_brightness_returns_send_result`（test_review_cli.py:88、assert 行 93,96、引数 monkeypatch、置換あり）
- `test_turzx_show_missing_file_is_concise_error_exit1`（test_review_cli.py:101、assert 行 108,110、引数 monkeypatch, capsys, tmp_path、置換あり）
- `test_turzx_brightness_failure_exits_1`（test_review_cli.py:113、assert 行 117,118、引数 monkeypatch, capsys、置換あり）
- `test_turzx_brightness_success_exits_0`（test_review_cli.py:121、assert 行 124、引数 monkeypatch、置換あり）
- `test_turzx_screen_open_failure_is_concise_error_exit1`（test_review_cli.py:127、assert 行 134,136、引数 monkeypatch, capsys、置換あり）
- `test_apply_brightness_retries_when_screen_does_not_ack`（test_review_cli.py:141、assert 行 152,153,154、引数 caplog）
- `test_apply_brightness_marks_applied_on_success`（test_review_cli.py:157、assert 行 162,164,165、引数 caplog）
- `test_sleep_screen_false_when_brightness_zero_not_acked`（test_review_cli.py:168、assert 行 171、引数 caplog）
- `test_status_recommendation_far_future_updated_at_is_stale`（test_review_cli.py:184、assert 行 188、引数 tmp_path）
- `test_status_recommendation_small_future_skew_is_fresh`（test_review_cli.py:191、assert 行 194、引数 tmp_path）
- `test_status_recommendation_past_20min_is_still_stale`（test_review_cli.py:197、assert 行 199、引数 tmp_path）
- `test_write_app_files_continues_on_non_oserror`（test_review_cli.py:204、assert 行 218、引数 tmp_path, monkeypatch, caplog、置換あり）
- `test_restored_backoff_is_capped_at_backoff_max`（test_review_cli.py:221、assert 行 238,239、引数 tmp_path）

### tests/test_review_persistence.py

テスト関数 31 件、構文上の assert 75 件、置換呼び出しを直接含む関数 9 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.history, quotacanvas.lastgood, quotacanvas.models, quotacanvas.periods, quotacanvas.status。
直接呼び出し例: history.record, path.write_text, history.periods.previous_used, T0.isoformat, caplog.at_level, (tmp_path / 'periods-pending.json').exists, history.samples, (tmp_path / 'periods-pending.json').write_text, history._remember_pending, periods_mod.ClosedPeriod, store.record_closed, path.mkdir。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_last_good_skips_non_finite_windows`（test_review_persistence.py:46、assert 行 55,56、引数 tmp_path, caplog）
- `test_last_good_skips_out_of_range_length_without_crashing`（test_review_persistence.py:60、assert 行 68、引数 tmp_path, length）
- `test_last_good_skips_huge_int_window_without_dropping_provider`（test_review_persistence.py:71、assert 行 82,84、引数 tmp_path, caplog）
- `test_last_good_huge_int_retry_after_becomes_none`（test_review_persistence.py:87、assert 行 93,94、引数 tmp_path）
- `test_last_good_lenient_to_integer_digit_limit`（test_review_persistence.py:97、assert 行 104,105、引数 tmp_path, caplog）
- `test_poller_initializes_with_broken_last_good`（test_review_persistence.py:108、assert 行 118、引数 tmp_path）
- `test_last_good_non_finite_retry_after_becomes_none`（test_review_persistence.py:121、assert 行 126、引数 tmp_path）
- `test_history_decode_rejects_non_finite_used`（test_review_persistence.py:132、assert 行 135、引数 token）
- `test_history_decode_rejects_huge_int_used`（test_review_persistence.py:138、assert 行 142、引数 なし）
- `test_history_record_survives_huge_int_line`（test_review_persistence.py:145、assert 行 151,152、引数 tmp_path）
- `test_history_record_survives_unwritable_file`（test_review_persistence.py:155、assert 行 160、引数 tmp_path）
- `test_history_prune_failure_keeps_samples_and_retries`（test_review_persistence.py:163、assert 行 169,171,172、引数 tmp_path, monkeypatch、置換あり）
- `test_periods_decode_rejects_non_finite_used`（test_review_persistence.py:182、assert 行 185、引数 なし）
- `test_periods_decode_rejects_huge_int_used`（test_review_persistence.py:188、assert 行 191、引数 なし）
- `test_periods_write_failure_still_samples_and_retries_next_record`（test_review_persistence.py:198、assert 行 208,209,210,211,217,218、引数 tmp_path, monkeypatch、置換あり）
- `test_pending_period_survives_failure_for_many_rounds`（test_review_persistence.py:221、assert 行 233,234,238,239,240、引数 tmp_path, monkeypatch、置換あり）
- `test_pending_periods_cover_next_period_during_outage`（test_review_persistence.py:243、assert 行 256,258,262,264、引数 tmp_path, monkeypatch、置換あり）
- `test_pending_period_dedupes_same_window_and_reset`（test_review_persistence.py:267、assert 行 272、引数 tmp_path）
- `test_pending_periods_are_bounded`（test_review_persistence.py:275、assert 行 282,283、引数 tmp_path）
- `test_pending_period_survives_process_restart`（test_review_persistence.py:288、assert 行 300,301,305,309,311,312,313、引数 tmp_path, monkeypatch、置換あり）
- `test_pending_file_unwritable_keeps_memory_retry`（test_review_persistence.py:316、assert 行 328,329,334,335、引数 tmp_path, monkeypatch、置換あり）
- `test_pending_file_is_rewritten_once_it_becomes_writable`（test_review_persistence.py:338、assert 行 351,355,357、引数 tmp_path, monkeypatch、置換あり）
- `test_corrupted_pending_file_is_ignored_with_warning`（test_review_persistence.py:360、assert 行 365,366,368,370、引数 tmp_path, caplog）
- `test_pending_file_with_wrong_shape_is_ignored`（test_review_persistence.py:373、assert 行 378,379、引数 tmp_path, caplog）
- `test_unreadable_pending_file_is_ignored`（test_review_persistence.py:382、assert 行 395,396、引数 tmp_path, monkeypatch, caplog、置換あり）
- `test_pending_file_skips_broken_entries_keeps_valid_ones`（test_review_persistence.py:399、assert 行 409,412,413,414、引数 tmp_path）
- `test_pending_file_load_respects_bound`（test_review_persistence.py:417、assert 行 427,428、引数 tmp_path）
- `test_periods_read_failure_does_not_replace_existing_file`（test_review_persistence.py:432、assert 行 447,449,451、引数 tmp_path, monkeypatch、置換あり）
- `test_build_status_drops_non_finite_windows`（test_review_persistence.py:468、assert 行 474,475、引数 tmp_path）
- `test_build_status_omits_non_finite_previous_used`（test_review_persistence.py:480、assert 行 486、引数 tmp_path）
- `test_write_status_rejects_nan_and_keeps_old_file`（test_review_persistence.py:489、assert 行 495,496、引数 tmp_path）

### tests/test_review_providers.py

テスト関数 27 件、構文上の assert 31 件、置換呼び出しを直接含む関数 9 件。
入口・依存: quotacanvas, quotacanvas.providers。
直接呼び出し例: _base.http_get_json, time.monotonic, providers._short_reason, codex.parse_codex, grok.fetch, openrouter.fetch, claude.parse_claude, gemini.parse_usage, _base._read_bounded, wrapped.read, glm.parse_glm, openrouter.parse_key。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_parse_claude_rejects_non_finite_utilization`（test_review_providers.py:28、assert 行 なし（例外・補助関数も確認）、引数 field, value）
- `test_parse_claude_rejects_non_finite_scoped_percent`（test_review_providers.py:35、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_parse_codex_rejects_non_finite_used_percent`（test_review_providers.py:44、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_parse_glm_rejects_non_finite_percentage`（test_review_providers.py:52、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_parse_gemini_rejects_non_finite_before_clamping`（test_review_providers.py:60、assert 行 なし（例外・補助関数も確認）、引数 value）
- `test_parse_gemini_still_clamps_finite_values`（test_review_providers.py:68、assert 行 73、引数 なし）
- `test_grok_fetch_without_identified_window_is_an_error`（test_review_providers.py:90、assert 行 93,94、引数 monkeypatch, config）
- `test_grok_fetch_omitted_zero_percent_is_valid`（test_review_providers.py:97、assert 行 104,105、引数 monkeypatch）
- `test_grok_fetch_zero_percent_window_is_valid`（test_review_providers.py:108、assert 行 115,116、引数 monkeypatch）
- `test_openrouter_missing_limit_remaining_and_usage_is_empty_not_keyerror`（test_review_providers.py:121、assert 行 124、引数 なし）
- `test_openrouter_key_without_usage_still_fetches_credits`（test_review_providers.py:127、assert 行 137,138、引数 monkeypatch、置換あり）
- `test_openrouter_without_any_displayable_data_is_an_error`（test_review_providers.py:142、assert 行 156、引数 monkeypatch, credits_ok、置換あり）
- `test_http_json_rejects_oversized_body`（test_review_providers.py:251、assert 行 なし（例外・補助関数も確認）、引数 monkeypatch, method、置換あり）
- `test_read_bounded_times_out_on_endless_trickle`（test_review_providers.py:261、assert 行 269、引数 monkeypatch、置換あり）
- `test_http_get_json_reads_body_normally`（test_review_providers.py:272、assert 行 275、引数 monkeypatch、置換あり）
- `test_http_get_json_rejects_body_shorter_than_content_length`（test_review_providers.py:278、assert 行 283,284、引数 なし）
- `test_read_bounded_applies_budget_inside_one_chunked_read`（test_review_providers.py:287、assert 行 296、引数 なし）
- `test_error_reason_for_bounded_read_failures_is_short`（test_review_providers.py:299、assert 行 300,301、引数 なし）
- `test_fetch_all_turns_bounded_read_failure_into_error`（test_review_providers.py:304、assert 行 312、引数 monkeypatch、置換あり）
- `test_http_json_follows_same_origin_redirect_with_small_body`（test_review_providers.py:364、assert 行 368,370,372、引数 なし）
- `test_http_json_rejects_huge_redirect_body`（test_review_providers.py:375、assert 行 382、引数 monkeypatch、置換あり）
- `test_http_json_times_out_on_slowly_trickling_redirect_body`（test_review_providers.py:385、assert 行 393,394、引数 monkeypatch、置換あり）
- `test_http_json_redirect_discard_budget_is_shared_across_hops`（test_review_providers.py:397、assert 行 409、引数 monkeypatch、置換あり）
- `test_http_json_rejects_cross_origin_redirect_end_to_end`（test_review_providers.py:412、assert 行 421,422,423、引数 なし）
- `test_bounded_discard_fp_passes_amt_reads_through`（test_review_providers.py:426、assert 行 430,431、引数 なし）
- `test_parse_codex_rejects_window_without_used_percent`（test_review_providers.py:434、assert 行 なし（例外・補助関数も確認）、引数 なし）
- `test_parse_codex_rejects_window_without_length`（test_review_providers.py:442、assert 行 なし（例外・補助関数も確認）、引数 なし）

### tests/test_review_render.py

テスト関数 10 件、構文上の assert 22 件、置換呼び出しを直接含む関数 0 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.render。
直接呼び出し例: text.endswith, drawn.append, k.get, render._elapsed_line, s.textlength, s._font, text_calls.clear, text.startswith。
定義 fixture: text_calls:26。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_round_and_fmt_num_Treat_nonfinite_as_unknown`（test_review_render.py:60、assert 行 62,63,64,65,66、引数 なし）
- `test_render_nonfinite_percent_shows_unknown_not_zero`（test_review_render.py:71、assert 行 86,87,88、引数 text_calls, bad, gauge）
- `test_second_bar_nonfinite_percent_shows_unknown`（test_review_render.py:91、assert 行 97,98、引数 text_calls）
- `test_gauge_data_is_not_drawn_as_zero_for_nonfinite`（test_review_render.py:101、assert 行 113,115,116、引数 なし）
- `test_fit_text_returns_empty_when_even_ellipsis_does_not_fit`（test_review_render.py:121、assert 行 127、引数 なし）
- `test_error_card_ellipsizes_long_name_and_reason`（test_review_render.py:135、assert 行 141,143、引数 text_calls）
- `test_local_card_ellipsizes_long_name`（test_review_render.py:146、assert 行 153、引数 text_calls）
- `test_non_narrow_card_skips_indicators_when_width_is_tight`（test_review_render.py:156、assert 行 168,169、引数 text_calls）
- `test_balance_card_summarizes_rows_that_do_not_fit`（test_review_render.py:185、assert 行 191,194、引数 text_calls, stale）
- `test_elapsed_line_without_reset_tolerates_non_finite_fraction`（test_review_render.py:197、assert 行 208、引数 なし）

### tests/test_review_scripts_misc.py

テスト関数 8 件、構文上の assert 73 件、置換呼び出しを直接含む関数 6 件。
入口・依存: quotacanvas。
直接呼び出し例: env.stop.set, threading.Event, caplog.at_level, macpower._mark_stopped, ctypes.POINTER, threads[0].join, stop2.set, threads.append, threads[0].is_alive, init_gate.set, init_gate.wait, env.cf.running.is_set。
定義 fixture: env:96。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_start_watch_registers_source_and_cleans_up`（test_review_scripts_misc.py:120、assert 行 121,122,123,124,127,128,131,132,133,134,135,136,137、引数 env）
- `test_null_run_loop_source_reports_failure_and_unregisters`（test_review_scripts_misc.py:140、assert 行 143,144,145,146,147,148,149,150,153,155、引数 env, caplog）
- `test_thread_start_failure_unregisters_port`（test_review_scripts_misc.py:158、assert 行 164,165,166,167,168,169,170,171,172,173、引数 env, monkeypatch, caplog、置換あり）
- `test_stale_watch_generation_cannot_clear_new_watch`（test_review_scripts_misc.py:176、assert 行 180,182、引数 monkeypatch、置換あり）
- `test_restart_while_old_thread_alive_keeps_new_watch`（test_review_scripts_misc.py:185、assert 行 195,205,209,210,211,214、引数 env, monkeypatch、置換あり）
- `test_timeout_cancels_pending_watch_and_restart_is_clean`（test_review_scripts_misc.py:217、assert 行 237,238,239,242,243,244,245,246,247,248,249,252,253,255,256、引数 env, monkeypatch, caplog、置換あり）
- `test_watch_commit_wins_race_with_timeout`（test_review_scripts_misc.py:259、assert 行 298,299,302,304,305,306,307,308,309,312,313,314,315、引数 env, monkeypatch、置換あり）
- `test_libs_declare_sdk_pointer_contract`（test_review_scripts_misc.py:318、assert 行 330,332,334,335、引数 monkeypatch、置換あり）

### tests/test_routing_cli.py

テスト関数 82 件、構文上の assert 219 件、置換呼び出しを直接含む関数 13 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.models, quotacanvas.status。
直接呼び出し例: burn_path.read_text, gate.load_off, gate.load_burn, err.splitlines, out.startswith, burn_path.exists, gate.store_burn, gate.store_off, path.read_text, burn_path.parent.mkdir, burn_path.write_text, (now + timedelta(hours=1)).isoformat。
定義 fixture: _no_fetch:24, _restore_language:34, burn_path:44。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_line_disabled_is_silent_and_exit0`（test_routing_cli.py:142、assert 行 147、引数 tmp_path）
- `test_line_enabled_prints_line_and_exit0`（test_routing_cli.py:150、assert 行 154,155、引数 tmp_path）
- `test_line_json_outputs_result`（test_routing_cli.py:159、assert 行 163,165,166、引数 tmp_path）
- `test_line_missing_status_prints_stale_line_exit0`（test_routing_cli.py:169、assert 行 173,174,175、引数 tmp_path, monkeypatch、置換あり）
- `test_line_exception_failopen_exit0_stderr_one_line`（test_routing_cli.py:178、assert 行 187,188、引数 tmp_path, monkeypatch、置換あり）
- `test_check_stop_exit3_with_one_stderr_line`（test_routing_cli.py:194、assert 行 198,199、引数 tmp_path）
- `test_check_stop_json_exit3`（test_routing_cli.py:202、assert 行 206,207、引数 tmp_path）
- `test_check_ignores_additive_provider_fetch_diagnostics`（test_routing_cli.py:210、assert 行 219,226、引数 tmp_path）
- `test_check_reserve_exit0_with_note`（test_routing_cli.py:229、assert 行 233,234、引数 tmp_path）
- `test_check_unknown_missing_exit0_with_message`（test_routing_cli.py:237、assert 行 242,243、引数 tmp_path）
- `test_check_go_and_boost_are_silent`（test_routing_cli.py:246、assert 行 251,253、引数 tmp_path）
- `test_check_disabled_is_silent_exit0`（test_routing_cli.py:256、assert 行 260、引数 tmp_path）
- `test_check_force_env_exit0_silent`（test_routing_cli.py:263、assert 行 268、引数 tmp_path, monkeypatch）
- `test_check_stale_status_reports_unknown_exit0`（test_routing_cli.py:271、assert 行 277,278、引数 tmp_path）
- `test_check_stop_keeps_exit3_when_display_fails`（test_routing_cli.py:281、assert 行 295,296、引数 tmp_path, monkeypatch、置換あり）
- `test_check_stop_json_keeps_exit3_when_display_fails`（test_routing_cli.py:299、assert 行 306,307、引数 tmp_path, monkeypatch、置換あり）
- `test_check_verdict0_stays_0_when_display_fails`（test_routing_cli.py:310、assert 行 320,321、引数 tmp_path, monkeypatch、置換あり）
- `test_status_env_var_is_honored`（test_routing_cli.py:327、assert 行 332、引数 tmp_path, monkeypatch、置換あり）
- `test_fallback_used_when_primary_missing`（test_routing_cli.py:335、assert 行 341、引数 tmp_path）
- `test_fallback_env_used_when_primary_missing`（test_routing_cli.py:344、assert 行 349、引数 tmp_path）
- `test_fallback_used_when_primary_too_old`（test_routing_cli.py:352、assert 行 359、引数 tmp_path）
- `test_fallback_ignored_while_primary_fresh`（test_routing_cli.py:362、assert 行 369、引数 tmp_path）
- `test_both_stale_reports_stale`（test_routing_cli.py:372、assert 行 379、引数 tmp_path）
- `test_both_bad_line_keeps_primary_old_not_fallback_broken`（test_routing_cli.py:382、assert 行 393,394,395,396,399、引数 tmp_path）
- `test_burn_list_empty`（test_routing_cli.py:405、assert 行 407、引数 tmp_path, burn_path）
- `test_burn_on_default_until_2359_then_off`（test_routing_cli.py:410、assert 行 412,414,416,418,420、引数 tmp_path, burn_path）
- `test_burn_on_with_until`（test_routing_cli.py:423、assert 行 425,427、引数 tmp_path, burn_path）
- `test_burn_bad_until_exit2`（test_routing_cli.py:430、assert 行 432,433、引数 tmp_path, burn_path）
- `test_burn_unknown_name_exit2`（test_routing_cli.py:436、assert 行 438、引数 tmp_path, burn_path）
- `test_burn_expired_entries_purged_on_write`（test_routing_cli.py:441、assert 行 449,450,453,455、引数 tmp_path, burn_path）
- `test_burn_json_list_empty`（test_routing_cli.py:461、assert 行 463,464、引数 tmp_path）
- `test_burn_json_on_off_and_list_share_shape`（test_routing_cli.py:467、assert 行 470,472,473,474,477,480,481,482、引数 tmp_path, burn_path）
- `test_burn_json_list_sorted_by_name`（test_routing_cli.py:485、assert 行 489,490、引数 tmp_path, burn_path）
- `test_burn_json_unknown_name_exit2_error_json`（test_routing_cli.py:493、assert 行 495,496,497、引数 tmp_path, burn_path）
- `test_burn_off_allows_name_absent_from_workers`（test_routing_cli.py:500、assert 行 509,510、引数 tmp_path, burn_path）
- `test_burn_off_json_allows_burned_unknown_name`（test_routing_cli.py:513、assert 行 524,525,526、引数 tmp_path, burn_path）
- `test_burn_off_unknown_name_without_entry_exit2`（test_routing_cli.py:529、assert 行 533、引数 tmp_path, burn_path）
- `test_burn_on_still_rejects_unknown_name`（test_routing_cli.py:536、assert 行 540、引数 tmp_path, burn_path）
- `test_burn_without_json_output_unchanged`（test_routing_cli.py:543、assert 行 546,548、引数 tmp_path）
- `test_routing_without_subcommand_prints_usage_exit2`（test_routing_cli.py:554、assert 行 559、引数 tmp_path）
- `test_routing_burn_promotes_stop_in_check_not_forced`（test_routing_cli.py:562、assert 行 568,570,573、引数 tmp_path）
- `test_check_known_name_without_windows_is_unknown_exit0`（test_routing_cli.py:579、assert 行 586,587、引数 tmp_path）
- `test_check_unknown_name_exit2_even_when_status_stale`（test_routing_cli.py:590、assert 行 598、引数 tmp_path）
- `test_check_json_missing_status_outputs_unknown_json`（test_routing_cli.py:601、assert 行 604,606、引数 tmp_path）
- `test_check_json_old_status_reason_stale`（test_routing_cli.py:610、assert 行 614,616、引数 tmp_path）
- `test_check_broken_status_reason_broken`（test_routing_cli.py:619、assert 行 623,624,626、引数 tmp_path）
- `test_line_empty_workers_prints_nothing`（test_routing_cli.py:629、assert 行 637、引数 tmp_path）
- `test_line_empty_status_prints_nothing`（test_routing_cli.py:640、assert 行 645,647、引数 tmp_path）
- `test_check_fallback_used_when_primary_stale`（test_routing_cli.py:650、assert 行 658、引数 tmp_path）
- `test_check_fallback_env_stop_exit3`（test_routing_cli.py:661、assert 行 668、引数 tmp_path）
- `test_burn_works_when_routing_disabled`（test_routing_cli.py:671、assert 行 675,677,678,680,681、引数 tmp_path, burn_path）
- `test_cli_reuses_persisted_holds_without_advancing_state`（test_routing_cli.py:684、assert 行 697,698,700,701,702、引数 tmp_path）
- `test_check_unexpected_exception_is_fail_open`（test_routing_cli.py:705、assert 行 710,711、引数 tmp_path, monkeypatch、置換あり）
- `test_burn_rejects_past_iso_and_default_rolls_to_tomorrow`（test_routing_cli.py:714、assert 行 718,720,721、引数 tmp_path, burn_path, monkeypatch、置換あり）
- `test_routing_mode_list_settings_and_legacy_burn_exclusivity`（test_routing_cli.py:724、assert 行 727,731,733,738,739,741,744,746,748,750,751,752,753、引数 tmp_path, burn_path）
- `test_mode_text_lists_standard_and_burn_with_until`（test_routing_cli.py:756、assert 行 762,767、引数 tmp_path, burn_path）
- `test_muse_is_monitor_only_automatically_even_with_stale_status`（test_routing_cli.py:770、assert 行 775、引数 tmp_path）
- `test_mode_list_marks_stored_muse_auto_even_without_configured_worker`（test_routing_cli.py:778、assert 行 786,788、引数 tmp_path）
- `test_gemini_check_follows_quota_verdicts`（test_routing_cli.py:791、assert 行 796,799,801,805,808、引数 tmp_path）
- `test_gemini_only_configured_workers_use_normal_verdicts`（test_routing_cli.py:811、assert 行 822,825,830,834、引数 tmp_path）
- `test_gemini_check_is_unknown_with_stale_status`（test_routing_cli.py:837、assert 行 843、引数 tmp_path）
- `test_gemini_worker_and_model_are_unknown_when_status_stale`（test_routing_cli.py:853、assert 行 863,866,868,869,872、引数 tmp_path）
- `test_gemini_default_worker_not_shown_in_stale_line`（test_routing_cli.py:875、assert 行 880,882、引数 tmp_path）
- `test_gemini_check_unknown_when_status_missing_or_broken`（test_routing_cli.py:885、assert 行 895,898,901,904,905,906、引数 tmp_path）
- `test_gemini_check_unknown_with_fresh_status_without_gemini_windows`（test_routing_cli.py:909、assert 行 916,918、引数 tmp_path）
- `test_gemini_model_unknown_with_fresh_status_without_gemini_windows`（test_routing_cli.py:921、assert 行 930,932,933,936、引数 tmp_path）
- `test_gemini_name_with_explicit_claude_windows_uses_configured_data_sources`（test_routing_cli.py:939、assert 行 948,954,962、引数 tmp_path）
- `test_gemini_mode_changes_still_accepted`（test_routing_cli.py:965、assert 行 968,970,973,975、引数 tmp_path）
- `test_monitor_only_check_and_line_with_missing_or_stale_status`（test_routing_cli.py:978、assert 行 982,984,988,990、引数 tmp_path）
- `test_routing_mode_retired_name_can_be_listed_and_cleared`（test_routing_cli.py:993、assert 行 996,998、引数 tmp_path）
- `test_monitor_only_unconfigured_worker_uses_provider_data`（test_routing_cli.py:1001、assert 行 1009、引数 tmp_path）
- `test_burn_transition_keeps_off_when_clear_fails`（test_routing_cli.py:1014、assert 行 1020,1021,1022、引数 tmp_path, monkeypatch, command、置換あり）
- `test_off_transition_keeps_off_when_burn_clear_fails`（test_routing_cli.py:1025、assert 行 1031,1032,1033、引数 tmp_path, monkeypatch、置換あり）
- `test_balance_only_provider_off_is_excluded`（test_routing_cli.py:1037、assert 行 1041,1043,1047,1049,1052,1054、引数 tmp_path, name）
- `test_mode_excludes_balance_alias_but_includes_mixed_worker`（test_routing_cli.py:1057、assert 行 1060,1067,1070,1072,1073,1075,1078,1080、引数 tmp_path）
- `test_routing_state_write_error_is_reported`（test_routing_cli.py:1086、assert 行 1094,1096,1097,1098、引数 tmp_path, monkeypatch, command, action, language, as_json、置換あり）
- `test_routing_state_transitions_are_serialized`（test_routing_cli.py:1102、assert 行 1112,1130,1132,1138,1139,1140、引数 tmp_path, monkeypatch, second_command、置換あり）
- `test_gemini_direct_check_is_unknown_when_status_missing_or_broken`（test_routing_cli.py:1143、assert 行 1148,1152、引数 tmp_path）
- `test_gemini_model_unknown_with_explicit_workers_lacking_gemini`（test_routing_cli.py:1155、assert 行 1164,1166、引数 tmp_path）
- `test_disabled_gemini_model_stays_disabled_and_hidden`（test_routing_cli.py:1169、assert 行 1178,1182、引数 tmp_path）
- `test_burn_defaults_to_observed_reset_for_both_commands`（test_routing_cli.py:1185、assert 行 1194,1195、引数 tmp_path, burn_path, monkeypatch、置換あり）
- `test_mode_unknown_reset_json`（test_routing_cli.py:1198、assert 行 1200,1202,1204、引数 tmp_path, burn_path）

### tests/test_routing_hook.py

テスト関数 20 件、構文上の assert 44 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas。
直接呼び出し例: ctx.startswith, out.count, ctx.index, re.fullmatch, cfg.write_text, calls.append, status.write_text。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_hook_disabled_is_silent_and_exit0`（test_routing_hook.py:52、assert 行 57、引数 tmp_path）
- `test_hook_no_workers_is_silent`（test_routing_hook.py:60、assert 行 65、引数 tmp_path）
- `test_hook_exception_is_silent_exit0`（test_routing_hook.py:68、assert 行 77、引数 tmp_path, monkeypatch、置換あり）
- `test_hook_never_fetches_even_without_status`（test_routing_hook.py:80、assert 行 86,87、引数 tmp_path, monkeypatch、置換あり）
- `test_hook_prints_one_json_line_session_start`（test_routing_hook.py:93、assert 行 97,98,100,102,104,105,106、引数 tmp_path）
- `test_hook_event_option_sets_hook_event_name`（test_routing_hook.py:109、assert 行 113,114、引数 tmp_path）
- `test_hook_env_status_path_is_honored`（test_routing_hook.py:117、assert 行 122,123、引数 tmp_path, monkeypatch、置換あり）
- `test_hook_fallback_used_when_primary_missing`（test_routing_hook.py:127、assert 行 132,133、引数 tmp_path）
- `test_hook_missing_status_puts_stale_line`（test_routing_hook.py:140、assert 行 142,144,147、引数 tmp_path）
- `test_hook_old_status_puts_stale_line`（test_routing_hook.py:150、assert 行 154,156,159、引数 tmp_path）
- `test_hook_broken_status_puts_stale_line`（test_routing_hook.py:163、assert 行 167,169,171、引数 tmp_path）
- `test_hook_rules_follow_language`（test_routing_hook.py:178、assert 行 183,187,189、引数 tmp_path）
- `test_hook_rules_keep_guardrails`（test_routing_hook.py:192、assert 行 202,209、引数 tmp_path）
- `test_hook_drops_unsafe_provider_names_from_status`（test_routing_hook.py:216、assert 行 223,224,226,227,228、引数 tmp_path, bad）
- `test_hook_drops_only_unsafe_names_in_line`（test_routing_hook.py:231、assert 行 237,238、引数 tmp_path）
- `test_hook_broken_config_is_silent_exit0`（test_routing_hook.py:244、assert 行 248、引数 tmp_path）
- `test_hook_invalid_config_is_silent_exit0`（test_routing_hook.py:251、assert 行 255、引数 tmp_path）
- `test_script_missing_binary_silent_exit0`（test_routing_hook.py:277、assert 行 279、引数 tmp_path）
- `test_script_noisy_failing_bin_is_swallowed`（test_routing_hook.py:282、assert 行 286、引数 tmp_path）
- `test_script_fake_json_passes_through`（test_routing_hook.py:289、assert 行 294、引数 tmp_path）

### tests/test_routing_models.py

テスト関数 21 件、構文上の assert 61 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.models, quotacanvas.pacing。
直接呼び出し例: config.load_config, config.config_from_dict, config.RoutingModel, gate.WorkerResult, gate.model_verdict, status.build_status, gate.RoutingResult, gate.format_model_lines, config.config_to_dict, path.write_text, config.format_toml, toml.split。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_load_roundtrip_and_json_order`（test_routing_models.py:18、assert 行 31,32,33,38,39、引数 tmp_path）
- `test_invalid_models_raise_config_error`（test_routing_models.py:60、assert 行 なし（例外・補助関数も確認）、引数 models）
- `test_enabled_defaults_true_and_roundtrips`（test_routing_models.py:65、assert 行 77,78,81,82,85,88,90,93,94、引数 tmp_path）
- `test_text_limit_boundaries`（test_routing_models.py:97、assert 行 100、引数 なし）
- `test_model_verdict`（test_routing_models.py:107、assert 行 110,112、引数 verdicts, expected）
- `test_model_verdict_stale_worker_is_unknown_but_stop_wins`（test_routing_models.py:115、assert 行 123,126、引数 なし）
- `test_line_hook_check_and_stale`（test_routing_models.py:129、assert 行 149,150,151,152,154,156,158,160,162、引数 tmp_path）
- `test_disabled_model_is_hidden_from_ledger_and_review`（test_routing_models.py:165、assert 行 179,180,181,183,184,187,199、引数 tmp_path）
- `test_disabled_model_check_exits_3_without_judging`（test_routing_models.py:202、assert 行 215,216,217,220、引数 tmp_path）
- `test_disabled_model_check_json_prints_stop_verdict`（test_routing_models.py:223、assert 行 233,235、引数 tmp_path）
- `test_disabled_model_named_like_worker_or_provider_still_judges`（test_routing_models.py:238、assert 行 248、引数 tmp_path）
- `test_all_models_disabled_gives_empty_model_lines`（test_routing_models.py:251、assert 行 254,257、引数 なし）
- `test_zero_review_and_worker_name_priority`（test_routing_models.py:260、assert 行 269,271、引数 tmp_path）
- `test_status_model_lines_and_disabled`（test_routing_models.py:274、assert 行 285,286,289,291,295、引数 tmp_path）
- `test_status_matches_cli_model_lines`（test_routing_models.py:298、assert 行 317、引数 tmp_path）
- `test_stale_status_preserves_monitor_only_stop`（test_routing_models.py:320、assert 行 330,332,333、引数 tmp_path）
- `test_english_ledger`（test_routing_models.py:336、assert 行 344、引数 tmp_path）
- `test_reject_names_with_trailing_newline`（test_routing_models.py:347、assert 行 348、引数 なし）
- `test_model_ledger_is_silent_when_no_windows`（test_routing_models.py:360、assert 行 370、引数 tmp_path, command）
- `test_stale_ledger_is_silent_without_first_line`（test_routing_models.py:374、assert 行 381、引数 tmp_path, monkeypatch, command、置換あり）
- `test_model_with_impl_and_review_roles_is_a_review_candidate`（test_routing_models.py:384、assert 行 397,398、引数 tmp_path）

### tests/test_second_bar.py

テスト関数 24 件、構文上の assert 57 件、置換呼び出しを直接含む関数 3 件。
入口・依存: quotacanvas.cli, quotacanvas.config, quotacanvas.models, quotacanvas.pacing, quotacanvas.render, quotacanvas.status。
直接呼び出し例: calls.append, seen.append。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_auto_shows_for_listed_providers_only`（test_second_bar.py:41、assert 行 42,45,46、引数 なし）
- `test_explicit_true_false_and_large`（test_second_bar.py:49、assert 行 51,53,54、引数 なし）
- `test_main_short_window_gets_weekly_as_second`（test_second_bar.py:57、assert 行 63,66、引数 なし）
- `test_explicit_second_window_choice`（test_second_bar.py:69、assert 行 75,80,83,90,94、引数 なし）
- `test_prefers_5h_and_skips_breakdown_windows`（test_second_bar.py:97、assert 行 104,108、引数 なし）
- `test_second_picks_exact_five_hours_not_15h`（test_second_bar.py:111、assert 行 115,121、引数 なし）
- `test_render_dual_draws_reset_line_above_remaining_word`（test_second_bar.py:124、assert 行 139,140,141,142、引数 monkeypatch、置換あり）
- `test_render_single_when_off`（test_second_bar.py:145、assert 行 156、引数 monkeypatch、置換あり）
- `test_badge_follows_worse_weekly_when_main_is_5h`（test_second_bar.py:181、assert 行 185,186,190,191、引数 monkeypatch）
- `test_badge_keeps_main_when_second_is_not_worse`（test_second_bar.py:194、assert 行 197,198,202,203、引数 monkeypatch）
- `test_badge_keeps_5h_main_when_5h_is_worse`（test_second_bar.py:206、assert 行 210,211,215、引数 monkeypatch）
- `test_gauge_state_color_stays_main_window_when_badge_defers`（test_second_bar.py:218、assert 行 234、引数 monkeypatch、置換あり）
- `test_badge_keeps_weekly_main_even_if_5h_is_worse`（test_second_bar.py:237、assert 行 240,244、引数 monkeypatch）
- `test_config_second_bar_parse_and_roundtrip`（test_second_bar.py:253、assert 行 271,272,275,276,277,280,281、引数 tmp_path）
- `test_config_second_bar_rejects_non_bool`（test_second_bar.py:284、assert 行 なし（例外・補助関数も確認）、引数 tmp_path）
- `test_status_spec_dict_second_bar_only_when_explicit`（test_second_bar.py:295、assert 行 296,297,298、引数 なし）
- `test_status_layout_reports_resolved_main_window`（test_second_bar.py:301、assert 行 308,309、引数 なし）
- `test_missing_main_window_falls_back_to_same_service`（test_second_bar.py:321、assert 行 326,327、引数 なし）
- `test_fallback_skips_windows_named_by_other_panels`（test_second_bar.py:330、assert 行 337、引数 なし）
- `test_fallback_none_when_service_absent`（test_second_bar.py:340、assert 行 341、引数 なし）
- `test_status_layout_reports_fallback_main_window`（test_second_bar.py:344、assert 行 347、引数 なし）
- `test_two_missing_mains_do_not_share_fallback`（test_second_bar.py:350、assert 行 360、引数 なし）
- `test_auto_subs_skip_fallback_main`（test_second_bar.py:363、assert 行 373,375、引数 tmp_path）
- `test_same_missing_main_twice_substitutes_first_only`（test_second_bar.py:378、assert 行 383、引数 なし）

### tests/test_service_status.py

テスト関数 48 件、構文上の assert 115 件、置換呼び出しを直接含む関数 33 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.i18n, quotacanvas.models, quotacanvas.render, quotacanvas.status。
直接呼び出し例: service_status.fetch_source, monitor._run, service_status.ServiceStatusMonitor, monitor.entries, service_status._Result, monitor.poll, clock.advance, NOW.astimezone().isoformat, NOW.astimezone, socket.timeout, threading.Event, calls.append。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_statuspage_indicator_maps_to_state`（test_service_status.py:85、assert 行 93,94,95,96,97,98、引数 monkeypatch, indicator, state、置換あり）
- `test_statuspage_summary_is_fixed_and_not_external_html`（test_service_status.py:101、assert 行 110,111,112、引数 monkeypatch、置換あり）
- `test_statuspage_unknown_indicator_is_unknown_not_failure`（test_service_status.py:115、assert 行 120,121、引数 monkeypatch、置換あり）
- `test_statuspage_html_page_is_malformed`（test_service_status.py:124、assert 行 130,131、引数 monkeypatch、置換あり）
- `test_statuspage_malformed_shapes_fail`（test_service_status.py:139、assert 行 142,143、引数 monkeypatch, body、置換あり）
- `test_statuspage_timeout_and_429_are_short_errors`（test_service_status.py:146、assert 行 148,153、引数 monkeypatch、置換あり）
- `test_codex_uses_incident_io_feed_first`（test_service_status.py:177、assert 行 183,184,185,186、引数 monkeypatch、置換あり）
- `test_codex_incident_io_outage`（test_service_status.py:189、assert 行 193、引数 monkeypatch、置換あり）
- `test_codex_falls_back_to_statuspage`（test_service_status.py:196、assert 行 203,204,205,206、引数 monkeypatch、置換あり）
- `test_codex_falls_back_when_native_feed_has_no_items`（test_service_status.py:210、assert 行 216,217、引数 monkeypatch、置換あり）
- `test_codex_both_sources_fail`（test_service_status.py:220、assert 行 227,228、引数 monkeypatch、置換あり）
- `test_codex_ignores_components_unrelated_to_codex`（test_service_status.py:265、assert 行 272,273,274,275、引数 monkeypatch、置換あり）
- `test_codex_chatgpt_only_incident_is_not_codex`（test_service_status.py:278、assert 行 283、引数 monkeypatch、置換あり）
- `test_codex_group_outage_is_outage`（test_service_status.py:287、assert 行 292、引数 monkeypatch、置換あり）
- `test_codex_api_group_degraded_counts`（test_service_status.py:295、assert 行 301、引数 monkeypatch、置換あり）
- `test_codex_named_component_in_other_group_counts`（test_service_status.py:305、assert 行 312、引数 monkeypatch、置換あり）
- `test_codex_unknown_structure_falls_back_to_page_indicator`（test_service_status.py:316、assert 行 325,326,327,328、引数 monkeypatch、置換あり）
- `test_workspace_no_incidents_is_operational`（test_service_status.py:348、assert 行 351,352,353、引数 monkeypatch、置換あり）
- `test_workspace_status_maps_to_state`（test_service_status.py:362、assert 行 366、引数 monkeypatch, status, state、置換あり）
- `test_workspace_severity_fallback`（test_service_status.py:369、assert 行 374、引数 monkeypatch、置換あり）
- `test_workspace_ignores_other_products_and_ended_incidents`（test_service_status.py:377、assert 行 384、引数 monkeypatch、置換あり）
- `test_workspace_picks_worst_active_incident`（test_service_status.py:388、assert 行 396、引数 monkeypatch、置換あり）
- `test_workspace_uses_affected_products_when_current_list_missing`（test_service_status.py:399、assert 行 404、引数 monkeypatch、置換あり）
- `test_workspace_malformed_json_fails`（test_service_status.py:408、assert 行 413,414、引数 monkeypatch、置換あり）
- `test_monitor_failure_keeps_previous_value_as_stale`（test_service_status.py:424、assert 行 432,433,436,437,438,439、引数 なし）
- `test_monitor_without_previous_value_is_unknown`（test_service_status.py:442、assert 行 447,448,449,450,451,452、引数 なし）
- `test_monitor_success_clears_stale`（test_service_status.py:455、assert 行 464,467,468、引数 なし）
- `test_monitor_fetch_exception_does_not_escape`（test_service_status.py:471、assert 行 477、引数 なし）
- `test_monitor_stale_value_expires_to_unknown`（test_service_status.py:493、assert 行 506,507,510,511,512、引数 monkeypatch、置換あり）
- `test_monitor_retries_soon_after_failure`（test_service_status.py:515、assert 行 522,525、引数 monkeypatch、置換あり）
- `test_monitor_retries_when_a_provider_is_missing`（test_service_status.py:528、assert 行 535、引数 monkeypatch、置換あり）
- `test_monitor_poll_waits_for_retry_after_failure`（test_service_status.py:572、assert 行 582,585,586、引数 monkeypatch、置換あり）
- `test_monitor_poll_thread_start_failure_does_not_raise`（test_service_status.py:589、assert 行 595,596、引数 monkeypatch、置換あり）
- `test_monitor_poll_fetches_immediately_then_waits_for_interval`（test_service_status.py:599、assert 行 614,616,619,620,622、引数 なし）
- `test_build_status_adds_service_status`（test_service_status.py:627、assert 行 637、引数 なし）
- `test_build_status_omits_service_status_when_empty`（test_service_status.py:645、assert 行 646,647、引数 なし）
- `test_build_status_unknown_service_status_keeps_quota_errors_separate`（test_service_status.py:651、assert 行 660,661,666、引数 なし）
- `test_render_draws_mark_only_for_degraded_or_outage`（test_service_status.py:694、assert 行 700、引数 monkeypatch）
- `test_render_unknown_and_operational_draw_no_mark`（test_service_status.py:703、assert 行 708、引数 monkeypatch）
- `test_render_outage_mark_uses_short_label`（test_service_status.py:711、assert 行 716、引数 monkeypatch）
- `test_render_without_service_status_draws_no_mark`（test_service_status.py:719、assert 行 722、引数 monkeypatch）
- `test_render_stale_value_dims_the_mark`（test_service_status.py:725、assert 行 732,734,735,736、引数 monkeypatch）
- `test_render_draws_mark_in_small_panel_with_eight_services`（test_service_status.py:749、assert 行 766,767,768、引数 monkeypatch、置換あり）
- `test_render_small_panel_keeps_gap_between_mark_and_window_label`（test_service_status.py:771、assert 行 793,802、引数 monkeypatch、置換あり）
- `test_render_marks_quota_error_card`（test_service_status.py:805、assert 行 813、引数 monkeypatch）
- `test_render_marks_quota_error_card_in_small_panel`（test_service_status.py:816、assert 行 823、引数 monkeypatch）
- `test_run_loop_passes_service_status_to_status_and_render`（test_service_status.py:829、assert 行 873,874,875,876、引数 monkeypatch, tmp_path、置換あり）
- `test_run_loop_omits_service_status_when_disabled`（test_service_status.py:879、assert 行 914,915,916,917、引数 monkeypatch, tmp_path、置換あり）

### tests/test_stale_display.py

テスト関数 13 件、構文上の assert 40 件、置換呼び出しを直接含む関数 1 件。
入口・依存: quotacanvas, quotacanvas.cli, quotacanvas.config, quotacanvas.history, quotacanvas.lastgood, quotacanvas.models, quotacanvas.pacing, quotacanvas.render, quotacanvas.status。
直接呼び出し例: poller.fetch, LastGood(tmp_path / LAST_GOOD).set, render_mod._stale_text, fake.calls.clear, (tmp_path / LAST_GOOD).read_text, _poller(tmp_path).fetch, fake.times_called, texts.append, texts.count, OLD.astimezone, c.get。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_failure_uses_old_last_good_with_stale_error`（test_stale_display.py:68、assert 行 77,78,79,80,82,84、引数 tmp_path, monkeypatch）
- `test_failure_keeps_error_kind_on_last_good`（test_stale_display.py:87、assert 行 99,100,101、引数 tmp_path, monkeypatch）
- `test_429_backoff_uses_old_last_good_with_stale_error`（test_stale_display.py:104、assert 行 112,116,117,118,119,120、引数 tmp_path, monkeypatch）
- `test_without_last_good_the_error_is_shown`（test_stale_display.py:123、assert 行 129,130,133,134、引数 tmp_path, monkeypatch）
- `test_success_clears_stale_error`（test_stale_display.py:137、assert 行 150,153,154,155,156、引数 tmp_path, monkeypatch）
- `test_render_large_card_with_stale_error`（test_stale_display.py:185、assert 行 191,192、引数 monkeypatch）
- `test_render_small_panel_with_stale_error`（test_stale_display.py:195、assert 行 200,201、引数 monkeypatch）
- `test_render_large_and_small_together_with_stale_error`（test_stale_display.py:204、assert 行 210,211、引数 monkeypatch）
- `test_stale_warning_text_is_actually_drawn`（test_stale_display.py:214、assert 行 231,233、引数 monkeypatch、置換あり）
- `test_render_healthy_card_has_no_stale_mark`（test_stale_display.py:236、assert 行 242、引数 monkeypatch）
- `test_stale_text_format`（test_stale_display.py:245、assert 行 248,249、引数 なし）
- `test_build_status_reports_stale_error`（test_stale_display.py:252、assert 行 257,261、引数 tmp_path）
- `test_build_cards_keeps_stale_usage_normal`（test_stale_display.py:264、assert 行 269,270,271、引数 tmp_path）

### tests/test_status.py

テスト関数 42 件、構文上の assert 109 件、置換呼び出しを直接含む関数 5 件。
入口・依存: quotacanvas, quotacanvas.config, quotacanvas.history, quotacanvas.lastgood, quotacanvas.models, quotacanvas.pacing, quotacanvas.periods, quotacanvas.recommend, quotacanvas.render, quotacanvas.status。
直接呼び出し例: path.read_text, NOW.astimezone().isoformat, NOW.astimezone, path.stat, tmp_path.iterdir, path.write_text, directory.iterdir, fetched.astimezone().isoformat, fetched.astimezone, temp_paths.append, barrier.wait, pool.map。
定義 fixture: このファイル内で定義なし（共通 fixture は適用）。
確認範囲・限界: 以下の関数の assert と例外検証を確認する構成。共通 fixture や置換された外部境界の実動作はここから保証できない。個別の未検証条件は関数名と入力を併せて確認する必要がある。

- `test_build_status_card_shape`（test_status.py:37、assert 行 45,46,47,48,50,51,52,53,54,55,56,57,58,59,60,61、引数 tmp_path）
- `test_build_status_labels_match_pace`（test_status.py:73、assert 行 83,84,85、引数 tmp_path, status）
- `test_build_status_skips_part_of_windows`（test_status.py:88、assert 行 100,102、引数 tmp_path）
- `test_build_status_errors_list`（test_status.py:105、assert 行 109,110、引数 tmp_path）
- `test_build_status_defaults`（test_status.py:113、assert 行 115,116,117、引数 tmp_path）
- `test_write_status_is_atomic_and_overwritable`（test_status.py:120、assert 行 123,128,129,131,132、引数 tmp_path）
- `test_write_status_keeps_utf8_and_offset_strings`（test_status.py:135、assert 行 141,142、引数 tmp_path）
- `test_write_frame_png`（test_status.py:145、assert 行 149,151、引数 tmp_path）
- `test_build_status_layout_from_render_specs`（test_status.py:157、assert 行 166、引数 tmp_path）
- `test_build_status_layout_reports_empty_slots_in_order`（test_status.py:172、assert 行 181、引数 tmp_path）
- `test_build_status_layout_auto_uses_render_auto_layout`（test_status.py:188、assert 行 198,200、引数 tmp_path）
- `test_build_status_layout_omitted_without_render_support`（test_status.py:203、assert 行 208、引数 tmp_path, monkeypatch、置換あり）
- `test_build_status_colors_defaults_and_overrides`（test_status.py:211、assert 行 218、引数 tmp_path）
- `test_build_status_colors_omitted_without_render_support`（test_status.py:221、assert 行 226、引数 tmp_path, monkeypatch、置換あり）
- `test_build_status_reset_credits`（test_status.py:232、assert 行 240,241,242,243、引数 tmp_path）
- `test_build_status_reset_credits_omitted_when_none`（test_status.py:246、assert 行 251、引数 tmp_path）
- `test_card_reports_over_fields_and_previous_used`（test_status.py:257、assert 行 265,266,267,268、引数 tmp_path）
- `test_card_reports_burst_exhausts_at`（test_status.py:271、assert 行 277、引数 tmp_path）
- `test_card_omits_optional_fields_when_none`（test_status.py:281、assert 行 287,288,289,290、引数 tmp_path）
- `test_card_reports_fresh_status`（test_status.py:293、assert 行 301,302、引数 tmp_path）
- `test_build_status_recommendation_payload`（test_status.py:308、assert 行 320,321,322、引数 tmp_path）
- `test_build_status_recommendation_accepts_ready_dict`（test_status.py:325、assert 行 330、引数 tmp_path）
- `test_build_status_recommendation_omitted_when_none`（test_status.py:333、assert 行 336、引数 tmp_path）
- `test_card_reports_fetched_at_separately_from_updated_at`（test_status.py:338、assert 行 344,345、引数 tmp_path）
- `test_card_omits_fetched_at_when_unknown`（test_status.py:348、assert 行 352、引数 tmp_path）
- `test_stale_card_reports_last_successful_fetch_time`（test_status.py:355、assert 行 361,362、引数 tmp_path）
- `test_concurrent_atomic_writes_have_unique_temporary_files`（test_status.py:365、assert 行 394,395,396、引数 tmp_path, monkeypatch, kind、置換あり）
- `test_atomic_write_fsync_and_failed_replace_cleanup`（test_status.py:399、assert 行 412,419,420、引数 tmp_path, monkeypatch、置換あり）
- `test_atomic_write_preserves_existing_permissions`（test_status.py:424、assert 行 431、引数 tmp_path, mode）
- `test_new_atomic_file_uses_process_umask`（test_status.py:435、assert 行 448、引数 tmp_path, mask, expected）
- `test_concurrent_jsonl_rewrites_use_unique_temporary_files`（test_status.py:452、assert 行 484,486,487、引数 tmp_path, monkeypatch, kind、置換あり）
- `test_build_status_marks_monitor_only_card`（test_status.py:490、assert 行 503,504,505,506、引数 tmp_path）
- `test_build_status_marks_muse_monitor_only_automatically`（test_status.py:509、assert 行 520,521、引数 tmp_path）
- `test_card_marks_credit_in_use_for_exhausted_with_balance`（test_status.py:531、assert 行 539,540,541,542、引数 tmp_path）
- `test_card_monitor_only_wins_over_credit_in_use`（test_status.py:545、assert 行 551,552、引数 tmp_path）
- `test_card_ignores_credit_in_use_when_not_exhausted`（test_status.py:555、assert 行 560,561、引数 tmp_path）
- `test_advice_text_on_credits_replaces_exhausted_sentence`（test_status.py:564、assert 行 568,569,572、引数 なし）
- `test_build_status_marks_credit_in_use_card`（test_status.py:576、assert 行 582,583,584、引数 tmp_path）
- `test_build_status_keeps_limit_hit_without_credit_in_use`（test_status.py:594、assert 行 600,601,602、引数 tmp_path, text, balance, stale）
- `test_build_status_ignores_off_when_routing_disabled`（test_status.py:605、assert 行 611、引数 tmp_path）
- `test_burn_card_and_priority`（test_status.py:614、assert 行 621,622,623,624、引数 tmp_path）
- `test_disabled_routing_ignores_burn`（test_status.py:627、assert 行 633,634、引数 tmp_path）

### tests/reference_noparts_remaining.png / tests/reference_noparts_used.png

`tests/test_render_parts.py:327-332` がそれぞれ残量・使用量表示の固定入力との画素一致に利用する。過去画像からの差異を検知できるが、画像自体の正しさ、実機、実フォント、他レイアウトは保証しない。
