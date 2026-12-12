# 取得・認証処理の監査メモ

対象: 5b611ee。コードの読解とダミー値による検証。実サービスや実際の認証情報は使用しない。

## 共通処理の確認

- `providers/__init__.py`: 通常取得は最大3件を並列実行し、個別の例外を短いエラーに変換する。`detect_all` は検出済みサービスを順番に取得する。
- `providers/_base.py`: 同一 origin のリダイレクトに限り、応答の読み取りサイズと時間を制限する。502/503/504 および一部接続エラーは1回再試行し、429は上位へ渡す。
- `platform_support/security.py`: 停止スイッチと項目別の6時間の失敗冷却を持ち、実行結果や値をログへ記録しない。
- `keychain.py`: 書き込み時は秘密をコマンド引数に載せず標準入力へ渡し、その後に読み戻す。無効化・冷却中の読み出しには代替経路がある。
- `detect_cache.py`: ファイルを原子的に置き換え、取得開始時刻をサービス単位で比較する。POSIX ではロックを使う。

## 再現した指摘

### 高: 空の応答で Claude / Codex の前回正常値を消す

- 箇所: `src/quotacanvas/providers/claude.py:1072` の `_get_usage`、`src/quotacanvas/providers/codex.py:852` の `_fetch_oauth`。呼び出し元は `src/quotacanvas/cli.py:551` の取得ループ。
- 条件: 利用量 API が HTTP 200 と空の JSON オブジェクトを返し、Codex のリセット権も空である場合。
- 期待: 識別できる窓・残高・リセット権が一切ない異常な応答を取得失敗として扱い、前回の正常値を保持する。Grok と GLM は同様の空応答を失敗扱いにしている。
- 実際: 両関数は `error=None`、窓0、残高0の `ProviderUsage` を返す。`cli.py:566-570` は成功と判断して前回正常値を置き換え、画面や振り分けの材料から利用枠が消える。
- 根因: 解析結果の有無を検査する処理が欠けている。
- 修正案: 各 fetch の最後で窓・残高・リセット権がすべて空のときだけ失敗とする。残高だけなど有効な部分結果は維持する。判断は各サービスの fetch に置く。
- 回帰案: モック API で `{}` の後に前回正常値が stale 表示として残ることを取得ループ経由で確認し、残高だけの有効応答も正常扱いする。
- 確度: 高。Python 3.12、ダミーキーとモック API で両関数の戻り値を確認した。既存の取得ループは `error` の有無だけで保存先を選ぶ。

### 中: ローカル取得の応答読み込みに総時間上限がない

- 箇所: `src/quotacanvas/providers/local.py:167` の `_http_get_text`、呼び出し元 `fetch_one`。
- 条件: `/metrics` の応答本文が、通信タイムアウトより短い間隔で少量ずつ送られ続ける場合。
- 期待: 設定された制限時間、または明示した総読み取り期限でエラーとして終了する。
- 実際: `response.read(MAX_METRICS_BYTES + 1)` は全本文の完了を待ち、受信ごとにソケットの無通信タイムアウトが延びる。ローカルの socketpair とダミー本文10バイトで、タイムアウト0.08秒の設定に対して0.27秒後に成功した。接続は外部に出していない。
- 根因: 共通の `providers/_base.py:376` にある残り時間を使った分割読み込みを使っていない。
- 影響: 不調なサーバーが少量ずつ送り続けると取得ループや起動前の空き枠確認が長時間停滞しうる。
- 修正案: `local.py` に1 MiBの上限を保持しつつ、共通の期限付き分割読み取りを使えるよう最小限の引数を整える。時刻の基準と総時間の意味を明示する。
- 回帰案: socketpair でゆっくり送信し、無通信時間が各タイムアウト未満でも総期限で失敗すること、1 MiB超を従来どおり拒否することを確認する。
- 確度: 高。既存 `tests/test_local.py:552` と `:576` は opener とサイズ上限を確認するが、少量ずつの受信による総時間超過は確認していない。

### 中: Muse の解決期限は chunked 応答の途中で超過する

- 箇所: `src/quotacanvas/providers/muse.py:194` の `_read_bounded`、`_get_text`、`_fetch_js_batch`、`_resolve_action_id`。
- 条件: HTTP の chunked 形式で、チャンクサイズ行などが少しずつ届く場合。
- 期待: action ID の解決期限で通信を打ち切る。
- 実際: `read1()` の内部では複数回の受信が起きるが、残り時間を設定するのは呼び出し前の1回だけ。socketpair のダミー応答で期限0.08秒に対して約0.33秒後に TimeoutError となった。
- 根因: 同じ問題に対処している `providers/_base.py:345` の受信ごとの期限管理が使われていない。`_fetch_js_batch` は実行中の取得が終わるまで待つ。
- 影響: 解決の上限60秒を超えることがあり、極端に遅い相手では停止が長引く。
- 修正案: action ID の共通期限を渡せる形で共通の期限付き読み込みを利用し、HTML・JSとも同じ上限を適用する。
- 回帰案: socketpair で chunk サイズ行を少しずつ送り、期限付近で終了することを確認する。複数 JS の並列停止とサイズ上限も維持する。
- 確度: 高。実サービスを使わず HTTPResponse と socketpair で再現した。

### 低: Gemini のプラン名キャッシュがアカウント切替を検出しない

- 箇所: `src/quotacanvas/providers/gemini.py:452` の `_plan_name`、呼び出し元 `fetch`。
- 条件: プラン名を取得した後、6時間の有効期間内に Antigravity のログイン先を切り替える場合。
- 期待: 新しいアカウントのプランを表示するか、不確かな間はプラン名を表示しない。
- 実際: キャッシュを先に返して認証情報を読み直さないため、旧アカウントのプランが表示される。ダミーの A、B を順に返すモックで2回目も A、認証読み出しと通信は各1回だった。
- 根因: キャッシュに認証情報の識別子がなく、ログイン変更時の無効化もない。
- 影響: 表示名が最大6時間誤る。利用枠そのものは別の CLI 取得経路なので、この検証から利用枠の誤表示までは断定できない。
- 修正案: アカウントの変更を検知できる安全な識別子とキャッシュを紐付け、変更時だけ再取得する。秘密自体は保存・記録しない。
- 回帰案: A の成功後に B の認証へ切り替えるモックで B のプランへ更新されること、同一アカウントではキャッシュが維持されることを確認する。
- 確度: 高。ダミー値でキャッシュの動作を再現済み。実際の CLI の切替操作は未実施。

## ファイル別の確認範囲

- `providers/_codex_rpc.py`: RPC は非ブロッキング入力、要求ごとの期限と出力サイズの制限、応答 ID 検査を持つ。`tests/test_codex_app_server.py` と照合。
- `providers/_pty_screen.py`: Claude の対話更新に使う画面状態を解析し、不明な制御列や未完了状態を持つ。`tests/test_claude_pty_screen.py` が対象。端末制御列の全組合せは未検証。
- `providers/claude.py`: Keychain は項目単位の冷却を使用し、401/403 は設定に応じて CLI 更新を開始する。空応答の扱いに上記指摘。`tests/test_claude_keychain_guard.py`、`test_claude_refresh.py`、`test_claude_usage.py` と照合。
- `providers/codex.py`: OAuth の取得先を許可したホストに限定し、app-server の代替取得ではアカウント整合性を検査する。app-server の空応答は失敗扱いだが OAuth は上記指摘。`tests/test_codex_app_server.py`、`test_codex_credits.py` と照合。
- `providers/commandcode.py`: 必須の残高と任意の組織・購読を分け、購読の前回値はキー・組織・請求期間で制限する。401/403 では購読キャッシュを消す。`tests/test_commandcode.py`、`test_api_accounts.py` と照合。
- `providers/deepseek.py`: Keychain または環境変数のキーで残高を取得し、通貨と数値を検査する。`tests/test_balance_providers.py` と照合。
- `providers/devin.py`: CLI の接続先は HTTPS と許可ドメインに限定、デスクトップ DB は読み取り専用で開く。応答に有効な窓も残高もなければ失敗。`tests/test_devin.py` と照合。
- `providers/gemini.py`: CLI の出力サイズ・実行時間を制限し、終了を確認できないプロセスは追跡する。プラン名キャッシュは上記指摘。`tests/test_gemini.py` と照合。
- `providers/glm.py`: Authorization は Bearer を付けない形式。追加アカウント別にリセット権を分け、空応答を失敗扱いにする。`tests/test_glm.py`、`test_api_accounts.py` と照合。
- `providers/grok.py`: 認証期限と 401/403 に応じて CLI 更新し、窓のない応答は失敗扱い。`tests/test_grok.py`、`test_grok_codex_refresh.py` と照合。
- `providers/kimi.py`: API の code/status と残高を検証。`tests/test_balance_providers.py` と照合。
- `providers/local.py`: 同一 origin のリダイレクトと本文1 MiBの上限を使用。読み込み期限に上記指摘。`tests/test_local.py` と照合。
- `providers/muse.py`: アプリから渡された応答を解析して保存し、Cookie や応答本文は保存しない。action ID の同一 origin 制限と期限の実効性を確認し、期限に上記指摘。`tests/test_muse.py`、`test_muse_action_scan.py` と照合。
- `providers/opencode.py`: 使用率と状態を検査し、窓が無い場合は失敗。無料枠の補助窓は既定アカウントのみ付ける。`tests/test_opencode.py` と照合。
- `providers/opendesign.py`: HTTPS 接続先の形式を検証し、workspace ID を URL エンコードして残高を取得。`tests/test_opendesign.py` と照合。
- `providers/openrouter.py`: キー利用量を優先し、補助の credits が失敗しても残るデータがあれば表示する。すべて空なら失敗。`tests/test_balance_providers.py` と照合。
- `accounts.py`: 対応サービスと追加アカウント名の形式を限定する。`tests/test_api_accounts.py` と照合。
- `providers/__init__.py`、`providers/_base.py`、`keychain.py`、`detect_cache.py`、`platform_support/security.py`: 上記の共通処理と関連する `tests/test_providers.py`、`test_base_retry.py`、`test_keychain_guard.py`、`test_detect_cache.py`、`test_redirect_and_backoff.py` を照合。

## 検証上の制約

- 最初の `python3` は `tomllib` がなく import に失敗したため、Python 3.12 でダミー値の検証をやり直した。
- 既存テストは内容を読んで照合した。実ユーザー領域や実サービスに触れる可能性を排除するため、テストスイート全体の実行はしていない。
- すべての分岐・全行を動的に網羅したわけではない。実 API の仕様や現在のサーバー応答は未検証。
