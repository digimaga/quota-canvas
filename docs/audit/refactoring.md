# リファクタリング台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="rf01"></a>
## RF01　常駐の期限計算が取得・描画と混在する

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`cli.py:2039`](../../src/quotacanvas/cli.py#L2039) main / [`cli.py:2516`](../../src/quotacanvas/cli.py#L2516)

498行の入口が引数、初期化、取得、休止、描画、終了を兼ねる。期限の設定と待機候補が離れてB05を見逃しやすい。

- 改善案　先に期限計算を時刻と状態だけの関数へ出し、呼出順は入口で維持する。
- 回帰確認と注意点　偽時計で全起床理由と終了時の後始末を照合。動作修正と移動の差分を別にする。
- 根拠　[structure](raw/structure.md)、[verify-poll](raw/verify-poll.md)　関連　[B05](bugs.md#b05)、[B06](bugs.md#b06)、[T02](tests.md#t02)

<a id="rf02"></a>
## RF02　手動と自動で同じ副枠の優先規則を複製している

重要度 中 ／ P1 ／ 静的確認 ／ 規模 S 　[`render.py:1111`](../../src/quotacanvas/render.py#L1111) / [`cli.py:860`](../../src/quotacanvas/cli.py#L860)

両方が同じ順序で切り捨て、B07が両経路に波及。候補全体は配置ごとに異なる。

- 改善案　除外済み候補から優先選択する処理だけを共有し、配置ごとの予約と明示指定を残す。
- 回帰確認と注意点　同じ候補で両入口の順序が一致することと手動固有の指定が残ることを検査。
- 根拠　[verify-delivery](raw/verify-delivery.md)　関連　[B07](bugs.md#b07)、[AR02](architecture.md#ar02)

<a id="rf03"></a>
## RF03　登録・解除の手順が二つの導入スクリプトに分散する

重要度 低 ／ P2 ／ 静的確認 ／ 規模 S 　[`scripts/install-agent.sh:65`](../../scripts/install-agent.sh#L65) / [`scripts/install-auto-update.sh:49`](../../scripts/install-auto-update.sh#L49)

停止の扱いと復旧手順が重複し、O01が両方で発生。起動条件と実行引数は異なる。

- 改善案　共通の登録状態確認と復元だけを抽出し、XML生成と実行頻度は個別に保つ。
- 回帰確認と注意点　同じ障害表で両方を試し、単独導入で補助ファイル欠落を検出。更新方式まで一体化しない。
- 根拠　[verify-delivery](raw/verify-delivery.md)　関連　[O01](operations.md#o01)、[V01](development.md#v01)

<a id="rf04"></a>
## RF04　応答の読み切り規則が経路ごとに異なる

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`providers/_base.py:376`](../../src/quotacanvas/providers/_base.py#L376) / [`providers/muse.py:194`](../../src/quotacanvas/providers/muse.py#L194)

同じ本文制限の目的に対し、受信ごとの期限管理、read1、直接readが混在。遅い通信に差が出る。

- 改善案　上限・締切を引数にした読取を抽出し、認証、再試行、解釈、送信先制約は各入口に残す。
- 回帰確認と注意点　共通読取と既存3入口で小分け、サイズ境界、途中切断、転送拒否を比較。成功時の戻り型を保つ。
- 根拠　[verify-poll](raw/verify-poll.md)　関連　[O04](operations.md#o04)、[AR02](architecture.md#ar02)

<a id="rf05"></a>
## RF05　保存日時の変換規則が3か所に複製されている

重要度 低 ／ P3 ／ 再現 ／ 規模 S 　[`history.py:53`](../../src/quotacanvas/history.py#L53) / [`periods.py:47`](../../src/quotacanvas/periods.py#L47) / [`lastgood.py:33`](../../src/quotacanvas/lastgood.py#L33) _as_utc・_to_iso・_parse_iso

3関数の構文木が各保存先で一致し、合成日時の解釈も一致した。境界修正の漏れが生じやすい。

- 改善案　共通の保存日時変換に限定して集め、値が省略可能か、不正な行をどう扱うかは各形式に残す。
- 回帰確認と注意点　D08の後に旧形式の時差なし、Zとz、時差付き、変換範囲外を往復。利用者が指定した現地時刻のパーサは切り離す。
- 根拠　[maintainability](raw/maintainability.md)　関連　[D08](database.md#d08)、[B20](bugs.md#b20)

<a id="rf06"></a>
## RF06　子の期限管理に呼ばれない旧メソッドが残る

重要度 低 ／ P3 ／ 静的確認 ／ 規模 S 　[`EngineClient.swift:25`](../../app/Sources/QuotaCanvasApp/EngineClient.swift#L25) ChildRun.markTimedOut / [`EngineClient.swift:282`](../../app/Sources/QuotaCanvasApp/EngineClient.swift#L282)

非公開型のメソッドに参照がなく、実際のタイマーは回収前の確認とフラグ更新・シグナル送信を一つのロック内で行う。

- 改善案　Swift側だけで旧メソッドの除去を検討。ロック内から再度ロックするメソッドを呼ばない。
- 回帰確認と注意点　期限直前の終了・孫の残存・通常完了を回帰試験と実行形式ビルドで確認。公開され得るPythonの補助関数を同時に消さない。
- 根拠　[maintainability](raw/maintainability.md)　関連　[O09](operations.md#o09)、[B04](bugs.md#b04)
