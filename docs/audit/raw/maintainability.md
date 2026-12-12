# 未使用候補、重複、互換の追加照合

別担当が追跡対象の本体、設定、連携、Swiftで定義と利用元を照合し、統合担当が保存形式とGeminiの処理を隔離して再確認した。`TODO` と `FIXME` に該当する保留コメントは対象範囲で見つからなかった。明示ラベルのない暫定処理や外部からの直接利用まで否定できない。

## 動作と構造の照合

- [D08](../database.md#d08)・[RF05](../refactoring.md#rf05)　`history.py:53`、`periods.py:47`、`lastgood.py:33` で各 `_as_utc`、`_to_iso`、`_parse_iso` の構文木を位置情報抜きで比較した。各関数は3ファイルで一致。`2025-01-15T00:00:00Z`、小文字の末尾、時差なし、同じ瞬間の +01:00 がいずれも同じUTC日時になり、入力欠損と解釈不能な文字列はどちらも欠損になる。既存の時差なし形式をUTCとして読むことを維持したい。
- 3形式の識別子にJSONの `null`、使用率に `true`、リセットに不正な日時を与えた。`history.decode_line` と `periods.decode_line` には正常な記録時刻、`lastgood._decode_window` には正常な長さとラベルも渡した。すべて識別子が文字列 `None`、使用率が `1.0`、リセットが欠落した有効オブジェクトになった。`lastgood._decode_balance` は真偽値を金額として受け付けない対照がある。
- `lastgood._decode_usage` に正常窓と追加窓を1件ずつ渡した。後者の期限が通常の日時なら2件、解釈不能な文字列でも2件、`0001-01-01T00:00:00+01:00` の場合は `date value out of range` の警告とともに取得元全体が `None` になった。`datetime.fromisoformat` の後でUTCに変換する際の例外が取得元単位の処理に達する。これは合成した端の値であり、実サービスでの発生は未確認。既存データの読取と異常箇所の限定を先に確かめ、共通化は別に行う。
- [M06](../documentation.md#m06)　`config.example.toml:238` と `config.py:1441` の「現在使われない」という趣旨の説明を、`cli.py:2313,2332` と `providers/gemini.py:119` で照合。`_kill_running_child` だけを代役にして `set_token_refresh` を呼ぶと `cli` で0回、`off` で1回呼ばれた。トークンの更新担当が外部CLIであることと、既存の取得処理を停止しようとすることの両方を記載できる。実際の子の起動・停止や認証処理は行っていない。
- 上記はプロジェクトの仮想環境、一時ホームと外向き接続を拒否する監査フックを使用。合成入力のみで実行し終了値0。既存試験の成功数には加算していない。

## 削除しないものと整理候補

- [RF06](../refactoring.md#rf06)　非公開型の `ChildRun.markTimedOut` は定義しか見つからなかった。実際は `EngineClient.swift:282` 以降のタイマーが同一ロック内で回収状態の確認、フラグ設定とシグナル送信を行う。旧メソッドをそのままそこで呼ぶとロックの再取得が問題になる。
- `providers/devin.py:177` の `read_devin_api_key`、`providers/local.py:125,155` の `locate_local_key` と `locate_local_key_with_source` はリポジトリ内の呼出しやパッケージの再公開が見つからなかった。実処理は `locate_devin_key` と `locate_local_key_with_status` を使う。外部から直接 import できるため、互換性が不明なまま削除しない。
- `hooks.py:445,465` の `enqueue` と `wait_idle` にはテストからの参照があり、本番の投入は `enqueue_batch` に記録処理を伴う。`tests/test_hooks.py:245` 付近の個別試験で守る上限・待機・終了を残し、通常入口の配線は [T02](../tests.md#t02) で補う。`NotificationCoordinator.swift:84` の `waitUntilIdle` は回帰試験に待機点を提供し、結果は別途検査される。待機を任意秒数の固定待ちに戻すメリットはない。
- `integrations/opencode/t3-go-model-policy.js:23` と `integrations/orca/orca-agent-gate:218,750` の平日UTC時間帯は一致する。前者は要求時の許可、後者は起動時のモデル選択なので、境界の入力例を共有し、処理は各ホストに残す。

