# アーキテクチャ・ディレクトリ構造台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="ar01"></a>
## AR01　起動と送信で同じ利用枠の判断が食い違う

重要度 高 ／ P1 ／ 再現 ／ 規模 L 　[`integrations/orca/orca-agent-gate:365`](../../integrations/orca/orca-agent-gate#L365) read_verdict / [`gate.py:225`](../../src/quotacanvas/gate.py#L225)

リセットを越えるとCLIは fresh に進むが送信側は保存済み stop。Orca の結果を読む Pi と OpenCode でも送信可否に影響し得る。古い状態の扱いと一時許可は別に検証する。

- 改善案　同一の評価結果を取得できる入口を設け、保存コピーしかない時は時刻・期限・不明の契約を明示する。
- 回帰確認と注意点　同じ状態で直前・一致・直後、古い停止、予備、優先期限を比較。Orca固有の許可と同時数上限を維持。
- 根拠　[R1（7行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[B01](bugs.md#b01)、[B17](bugs.md#b17)、[M03](documentation.md#m03)

<a id="ar02"></a>
## AR02　更新要求が表示状態の依存を引き込む

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`refresh.py:18`](../../src/quotacanvas/refresh.py#L18) / [`status.py:23`](../../src/quotacanvas/status.py#L23) / [`providers/claude.py:839`](../../src/quotacanvas/providers/claude.py#L839)

要求マーカーの基準パス参照で表示状態と取得モジュールに戻る。遅延importで起動時の循環を回避している。

- 改善案　既存の platform_support/paths.py にパスの取得を寄せ、更新要求から状態組立への依存を外す。
- 回帰確認と注意点　異なるimport順と一時ホームで同じマーカーを読み書きできることを確認。既存定数の利用元を残して段階移行。
- 根拠　[structure](raw/structure.md)　関連　[RF01](refactoring.md#rf01)、[RF04](refactoring.md#rf04)

<a id="ar03"></a>
## AR03　設定の変換と画面の差分適用が複数箇所で変わる

重要度 中 ／ P2 ／ 静的確認 ／ 規模 L 　[`config.py:474`](../../src/quotacanvas/config.py#L474) _build / [`config.py:1203`](../../src/quotacanvas/config.py#L1203) format_toml / [`ConfigDocument.swift:26`](../../app/Sources/QuotaCanvasApp/ConfigDocument.swift#L26)

検証215行・TOML出力297行に加えSwiftに既定値・差分表現があり、列や設定項目の追加に両言語の照合が要る。

- 改善案　Pythonで検証済みの設定を基準にし、項目群ごとに読書きの往復例を持つ。Swiftで同一の規則を再実装しない。
- 回帰確認と注意点　空・欠落・未知項目・配列と2画面の変更を往復し、古いJSONの互換とロック範囲を維持。
- 根拠　[structure](raw/structure.md)、[verify-app](raw/verify-app.md)　関連　[B04](bugs.md#b04)、[D09](database.md#d09)、[M02](documentation.md#m02)
