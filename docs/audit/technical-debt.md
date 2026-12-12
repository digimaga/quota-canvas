# 技術的負債台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="x01"></a>
## X01　異常停止後の一時ファイルと電源断の保証が曖昧

重要度 低 ／ P3 ／ 要検証・仕様確認 ／ 規模 M 　[`atomic.py:25`](../../src/quotacanvas/atomic.py#L25) / [`config.py:1655`](../../src/quotacanvas/config.py#L1655)

置換直前の強制終了で旧内容が残り作業ファイルも残った。電源断時の永続性は未検証。

- 改善案　保存先別に必要な耐久性を決め、所有と非使用が分かる残存物だけ回収する。
- 回帰確認と注意点　通常例外・強制終了・再起動を分け、他の書き手の一時物を消さない。同期追加の遅延を測る。
- 根拠　[verify-storage](raw/verify-storage.md)、[engine](raw/engine.md)　関連　[S02](security.md#s02)、[O11](operations.md#o11)

<a id="x02"></a>
## X02　編集用の空列と保存後の配置が異なる

重要度 低 ／ P3 ／ 要検証・仕様確認 ／ 規模 S 　[`LayoutSettingsView.swift:917`](../../app/Sources/QuotaCanvasApp/Views/LayoutSettingsView.swift#L917) panelsForSave

中央を空けると保存後は列が詰まり、編集中は空列を維持。明記された挙動で、表示上どこまで予告するかは未定。

- 改善案　実際の出力順を別途示すかを決め、編集中の空分割と退避を保護する。
- 回帰確認と注意点　中央削除・空の二段・タブ再生成を比較。成功時の一律再構築は行わない。
- 根拠　[APP-06（43行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B02](bugs.md#b02)

<a id="x03"></a>
## X03　受付・ログイン画面の終了と実反映の区別が弱い

重要度 中 ／ P2 ／ 要検証・仕様確認 ／ 規模 M 　[`EngineRefreshButton.swift:37`](../../app/Sources/QuotaCanvasApp/Views/EngineRefreshButton.swift#L37) / [`MuseLoginView.swift:170`](../../app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift#L170)

手動要求後の再読込は6秒まで。Museの画面を閉じても取得未確認の場合がある。受付を成功とする現契約の変更要否は未定。

- 改善案　受付、未確認、最新結果を区別し、更新時刻または取込結果を購読して表示する。
- 回帰確認と注意点　6秒超・常駐なし・未ログイン・解析失敗・成功を試す。実行中の連続取得を増やさない。
- 根拠　[APP-09（64行）](raw/app.md)、[APP-19（134行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[O09](operations.md#o09)、[S06](security.md#s06)

<a id="x04"></a>
## X04　USB再接続後の二度目の失敗では明示解放しない

重要度 低 ／ P3 ／ 要検証・仕様確認 ／ 規模 S 　[`cli.py:639`](../../src/quotacanvas/cli.py#L639) / [`src/turzx/screen.py:62`](../../src/turzx/screen.py#L62)

再送側で参照を外し破棄に依存。資源が残り続ける事実は未確認。

- 改善案　解放責任をScreenの終了処理にまとめる必要性を判定する。
- 回帰確認と注意点　機器の代役で初回失敗・再送失敗・通常終了の解放回数を測り、二重解放を防ぐ。
- 根拠　[render](raw/render.md)、[verify-delivery](raw/verify-delivery.md)　関連　[RF01](refactoring.md#rf01)

<a id="x05"></a>
## X05　リセット時刻不明の枯渇と保存済み推薦の扱いが曖昧

重要度 中 ／ P2 ／ 要検証・仕様確認 ／ 規模 S 　[`pacing.py:283`](../../src/quotacanvas/pacing.py#L283) compute_pace / [`gate.py:728`](../../src/quotacanvas/gate.py#L728) / [`cli.py:1243`](../../src/quotacanvas/cli.py#L1243)

使用率100%で時刻なしは既定下限で停止、下限0では go/unknown。pick は20分内の保存推奨を再利用し、直後のモード変更を反映しない。

- 改善案　実測枯渇と予測不能を分けるか、保存推奨の期限を短くするかを個別に明文化する。
- 回帰確認と注意点　下限0と既定、クレジットあり、時刻切替前後を照合。失敗時の不要な再取得を増やさない。
- 根拠　[verify-boundaries](raw/verify-boundaries.md)、[verify-poll](raw/verify-poll.md)　関連　[AR01](architecture.md#ar01)、[M03](documentation.md#m03)
