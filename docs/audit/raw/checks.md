# 基準版の再現記録

2026-12-12、main の `5b611ee` を使用。既存の仮想環境の Python 3.14.7、pytest 9.2.0、Node.js 26.15.0、Swift 6.4.2。利用者の設定を引き継がない一時ホームと一時出力先を用意した。外部の API、ログイン操作、実 USB やサービスの登録を試していない。以下のコマンドは検証の中心部分。ログ、絶対パス、環境変数の値、テスト結果XMLは掲載しない。

## Python

- `.venv/bin/python -B -m pytest --collect-only -q -p no:cacheprovider` は 3,303 件。初回の全体検査は OS による隔離で `/bin/ps` が `PermissionError: [Errno 1] Operation not permitted` になった。仮想端末での子の終了確認にも使うため、この試行は 420 秒で時間切れ、終了 124。ここでの失敗を製品の集計に入れない。
- 次の分割実行では環境を空から構成し、使い捨てのホームを指定。一時領域から読み込む Python の監査フックで外向きのソケット接続、実キーチェーン操作やアプリ起動などを拒否した。これは子孫を含む全操作の OS レベルの隔離を保証しない。既存のテストも代替CLIや一時ディレクトリを使う。`scripts/tests integrations` は 102 件とサブテスト 233 件が成功、終了 0。`tests` は 3,191 成功、8 失敗、2 スキップ、終了 1。このうち7件は試験用の端末内 HTTP 通信まで遮断したため `PermissionError: offline test` になった。
- 外部宛てを拒否したままループバック通信を許可し、`.venv/bin/python -B -m pytest -p no:cacheprovider -q -rs --tb=short --durations=12` で再実行。**3,300 成功、1 失敗、2 スキップ、警告 1、264.91 秒、終了 1**。別集計のサブテスト 233 件は全成功。件数の分母には再実行もサブテストも重ねない。
- 失敗は `tests/test_hooks.py::test_run_loop_connects_hook_runner[False]`。同ファイル356行の代役は `burn_mode` を受けない。実関数は `src/quotacanvas/cli.py:786`、呼出は同2479–2482行。表示を止めた側はこの呼出がなく通る。エラーは `TypeError: test_run_loop_connects_hook_runner.<locals>.<lambda>() got an unexpected keyword argument 'burn_mode'`。呼出前後の履歴では `0e2cb81` に表示引数の追加がある。過去版の実行結果は未確認。対象2ケースと `tests/test_review_providers.py` を合わせた再試行でも 59 成功、同じ 1 失敗、終了 1。フック本体の配達が失敗したという証拠にはならない。
- スキップは `tests/test_grok_codex_refresh.py:442,457`。Grok 専用と Codex 専用の各ケースで他方の組合せを意図的に外している。警告は `tests/test_render_small_panel.py:164` の `Image.Image.getdata`。長い試験は Orca のコマンド失敗 15.91 秒、オプション解釈 15.07 秒、子のタイムアウト 13.38 秒。実サービスの性能値ではない。

## その他の検証

- `node --test integrations/opencode/*.test.js integrations/pi/*.test.ts` は Swift ビルドなどと同時の初回で 59/60、終了 1。`integrations/pi/ds-gate-lease.test.ts:122,134` で `Error: condition timed out`。3回目の更新を待つ1秒の条件で停止した。テストの予約期限は0.15秒。同じ4ファイルを `--test-concurrency=1` 付きで 60/60、元の並列条件でも 60/60、いずれも終了 0。負荷が原因との断定や製品への帰属は保留。
- `bash app/scripts/test.sh` は終了 0。日英とも292キーで一致、UIの接続10件とSwift回帰391件が成功。Swiftコンパイル時に `LayoutSettingsView.swift:147` と `FramePreviewView.swift:10` で Combine の直接 import に関する警告、`RegressionTests.swift:2264` で変更しない変数の警告を確認。警告だけを機能不良に数えていない。
- `swift build --package-path app --scratch-path "$BUILD_TMP" --disable-sandbox -c release -j 4` は終了 0。外側の一時環境でリポジトリへの書込みと外向きIP接続を制限して実行。アプリの起動点を含むコンパイルとリンクを確認。署名済みアプリの組立、同梱 Python、DMG、実機起動は未検証。
- `.venv/bin/python -B -m pip check` は終了 0、`No broken requirements found.`。追跡対象の Python 139件（拡張子なしの Orca も含む）を構文解析し、シェル11件を `bash -n`、TOML 16件、JSON 6件、plist 1件を標準パーサで確認。すべて成功。シェルの実行環境別の挙動まで保証しない。
