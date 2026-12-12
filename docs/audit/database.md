# データ管理・永続化台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

永続化の中心は JSON・JSONL・TOML。データベースの代わりに、履歴、終了期間、保留、直近成功、待機期限ごとに競合と欠損を調べた。外部 SQLite の扱いは [構成案](architecture-plan.md) に記す。

<a id="d01"></a>
## D01　並行保存で履歴・完了期間・保留が失われる

重要度 高 ／ P0 ／ 再現 ／ 規模 L 　[`history.py:181`](../../src/quotacanvas/history.py#L181) History.record / [`periods.py:135`](../../src/quotacanvas/periods.py#L135) record_closed

run と once が同じ保存先を使える。整理中の追記が消え、別プロセスの期間保存は双方成功でも2件中1件だけ残った。起動時の保留一覧も後勝ち。

- 改善案　固定名の共有ロックで再読込から重複判定・追記・整理・保留反映まで直列化する。置換するファイル本体はロックしない。
- 回帰確認と注意点　二プロセスで別窓は両方、同じ窓は1件を再読込。整理中の追記と保留再試行も交差させ、入れ子のロックや待機中の通信を避ける。
- 根拠　[verify-storage](raw/verify-storage.md)、[verify-routing](raw/verify-routing.md)、[engine](raw/engine.md)　関連　[D03](database.md#d03)、[D04](database.md#d04)、[P01](performance.md#p01)

<a id="d02"></a>
## D02　別の取得成功や429の待機期限が消える

重要度 高 ／ P1 ／ 再現 ／ 規模 M 　[`lastgood.py:258`](../../src/quotacanvas/lastgood.py#L258) LastGood.set / [`cli.py:446`](../../src/quotacanvas/cli.py#L446) Poller

同時に開いた二つの辞書から別の取得先を順に保存すると後者だけが残る。起動済みの他方は新しい待機も見ず再取得し得る。

- 改善案　保存先ごとに最新状態をロック下で読み、観測時刻と対象別にマージ。取得直前にも待機を参照する。
- 回帰確認と注意点　別サービスと同一サービスの逆順更新、古い成功による新規待機の解除防止、再起動と記録無効の pick を確認。
- 根拠　[verify-storage](raw/verify-storage.md)、[engine](raw/engine.md)　関連　[D01](database.md#d01)、[B21](bugs.md#b21)、[S04](security.md#s04)

<a id="d03"></a>
## D03　中断した履歴末尾が次の正常行を巻き込む

重要度 中 ／ P1 ／ 再現 ／ 規模 S 　[`history.py:401`](../../src/quotacanvas/history.py#L401) _append

改行のない破損行へ追記成功後、読み直すと正常1件が0件。末尾区切りを確認していない。

- 改善案　D01の排他内で非空の末尾に区切りがなければ補い、次の記録を独立させる。
- 回帰確認と注意点　正常JSONの改行欠け・途中行・空ファイル・改行ありを比較。正常な旧行を切り捨てない。
- 根拠　[verify-storage](raw/verify-storage.md)　関連　[D01](database.md#d01)

<a id="d04"></a>
## D04　期間と保留の二重保存失敗が復旧不能になる

重要度 高 ／ P1 ／ 再現 ／ 規模 M 　[`history.py:200`](../../src/quotacanvas/history.py#L200),293,363 / [`periods.py:137`](../../src/quotacanvas/periods.py#L137)

両保存を失敗させるとサンプルは2件進み、再起動後に期間も保留も0件。保留だけ成功する対照では後で回復。説明は履歴が進まないとしている。

- 改善案　未記録分の復元方法と失敗表示を決め、両方の永続化に失敗した場合は再構築材料を維持する。
- 回帰確認と注意点　片側・両側失敗と再起動で重複なしに復元。復旧待ちで新しいサンプルまで止めない。
- 根拠　[verify-storage](raw/verify-storage.md)、[R10（58行）](raw/routing.md)　関連　[D01](database.md#d01)、[M02](documentation.md#m02)

<a id="d05"></a>
## D05　直近集計に未来の使用量が混ざる

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`history_export.py:129`](../../src/quotacanvas/history_export.py#L129) summarize

2時間前20%と1時間先70%から現在70%、差分50ポイント。開始側だけを比較している。

- 改善案　集計の基準日時を上限にも使い、将来の履歴を現在値と増加量から外す。
- 回帰確認と注意点　過去・同時・未来のみと期間を比較。生データの export からは行を削らない。
- 根拠　[verify-storage](raw/verify-storage.md)、[verify-poll](raw/verify-poll.md)　関連　[B15](bugs.md#b15)

<a id="d06"></a>
## D06　読取不能が空の成功になり整理も延期される

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`filecache.py:26`](../../src/quotacanvas/filecache.py#L26) file_state / [`history.py:417`](../../src/quotacanvas/history.py#L417) _prune_old

未作成を記憶した後の権限エラーが同じ状態になりエラーなしの空を返す。読取失敗でも整理時刻が進む。

- 改善案　不在と読取失敗を分け、正常時だけ完了とキャッシュを更新する。
- 回帰確認と注意点　不在→権限拒否→復旧を履歴と期間で比較。再試行を短時間で連打しない。
- 根拠　[verify-storage](raw/verify-storage.md)　関連　[D01](database.md#d01)、[B22](bugs.md#b22)

<a id="d07"></a>
## D07　モード変更の部分失敗で他の設定を落とす

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`gate.py:404`](../../src/quotacanvas/gate.py#L404),486 load_burn / [`cli.py:1787`](../../src/quotacanvas/cli.py#L1787)

読取失敗を空として新規分だけで置換。優先設定を保存後に監視解除が失敗すると両状態が残る。書き手間のロックだけでは復元しない。

- 改善案　変更時だけ読取不能を明示エラーにし、二状態を一世代として保存するか回復できる順序を定義する。
- 回帰確認と注意点　旧2ファイル読込、2回目だけ失敗、同時読取、再開後の整合性を確認。旧版で混在させない。
- 根拠　[verify-storage](raw/verify-storage.md)、[verify-routing](raw/verify-routing.md)　関連　[B17](bugs.md#b17)、[AR01](architecture.md#ar01)

<a id="d08"></a>
## D08　保存した枠の不正な型を有効な値として読む

重要度 低 ／ P2 ／ 再現 ／ 規模 S 　[`periods.py:90`](../../src/quotacanvas/periods.py#L90) decode_entry / [`history.py:97`](../../src/quotacanvas/history.py#L97) decode_line / [`lastgood.py:96`](../../src/quotacanvas/lastgood.py#L96) _decode_window

3経路で識別子のnullと使用量の真偽値を文字列Noneと1.0に変換し、壊れた日時を欠損と同一視する。直前成功値では年初の下限をUTC変換で越えた1枠が正常な隣の枠も読取対象外にする。

- 改善案　変換前に型と日時を検証し、問題のある枠に影響を限定する。欠損を許す旧形式を区別する。
- 回帰確認と注意点　正常と不正の2枠、数値0と真偽値、時差で年の上下限を越える例、旧形式を3入口で検査。データの削除や一括移行を伴わせない。
- 根拠　[verify-storage](raw/verify-storage.md)、[verify-routing](raw/verify-routing.md)、[maintainability](raw/maintainability.md)　関連　[D06](database.md#d06)、[RF05](refactoring.md#rf05)

<a id="d09"></a>
## D09　異なる版で保存すると未知設定と注記が消える

重要度 中 ／ P2 ／ 要検証・仕様確認 ／ 規模 M 　[`config.py:1701`](../../src/quotacanvas/config.py#L1701) apply_config_changes

既知の明るさだけを更新した合成試験で未知項目とコメントが消えた。型付き全体出力による現契約内の制約。

- 改善案　保持を保証する範囲を決める。まず未知項目がある場合の警告と復元手段を設計する。
- 回帰確認と注意点　旧版→新版の往復と二編集を比較し、既存のロックと差分適用を保つ。配列は現状後勝ち。
- 根拠　[APP-01（7行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[AR03](architecture.md#ar03)、[M02](documentation.md#m02)
