# パフォーマンス台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="p01"></a>
## P01　同じ取得周期で全履歴を繰り返し解析する

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`cli.py:566`](../../src/quotacanvas/cli.py#L566) Poller.fetch / [`history.py:181`](../../src/quotacanvas/history.py#L181) record

合成5万行・約4.95 MBで3回記録と最後の参照に全読込5回、約2.37秒。追記ごとに解析結果を破棄する。実運用時間は未測定。

- 改善案　一巡の成功窓をまとめて記録し、排他中の読込を整理にも再利用する。
- 回帰確認と注意点　同じ入力で全読込回数・経過・出力同値を比較し、失敗した提供元や閉じた期間を欠落させない。
- 根拠　[verify-storage](raw/verify-storage.md)、[engine](raw/engine.md)　関連　[D01](database.md#d01)、[D04](database.md#d04)

<a id="p02"></a>
## P02　長期の配達失敗と既出キーの保持が増える

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`NotificationCoordinator.swift:176`](../../app/Sources/QuotaCanvasApp/NotificationCoordinator.swift#L176) / [`hooks.py:715`](../../src/quotacanvas/hooks.py#L715)

計画待ち上限とは別に失敗辞書を保持。外部フックも既出キーを保持する。実メモリ増加量は未計測。

- 改善案　候補と対応するエラーに期限・上限を定め、既出キーは重複防止期間を考慮して整理する。
- 回帰確認と注意点　連続失敗・認可失効・履歴期限・再起動を固定時計で比較。配送済みイベントを再送しない。
- 根拠　[privacy §6（46行）](raw/privacy.md)、[verify-poll](raw/verify-poll.md)　関連　[B14](bugs.md#b14)、[O06](operations.md#o06)

<a id="p03"></a>
## P03　全件再検出と書き出しの負荷が未評価

重要度 低 ／ P3 ／ 要検証・仕様確認 ／ 規模 M 　[`ServiceSettingsView.swift:37`](../../app/Sources/QuotaCanvasApp/Views/ServiceSettingsView.swift#L37) / [`history_export.py:48`](../../src/quotacanvas/history_export.py#L48)

Muse通知から全検出への経路と、出力時の全件辞書化・CSV整列がある。頻度・ピークメモリ・費用は未測定。

- 改善案　検出回数と履歴件数別のメモリを別々に測り、必要な経路だけ部分更新や逐次出力にする。
- 回帰確認と注意点　合成の同時通知・多量データで要求回数とメモリを測る。順序・列・改行と更新漏れを比較。
- 根拠　[APP-07（50行）](raw/app.md)、[engine](raw/engine.md)　関連　[B11](bugs.md#b11)、[P01](performance.md#p01)
