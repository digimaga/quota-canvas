# 依存ライブラリ台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

[バージョン、公表情報と適用範囲](raw/dependency-check.md) を参照。

<a id="l01"></a>
## L01　配布ごとに依存パッケージの解決結果が変わる

重要度 中 ／ P1 ／ 静的確認 ／ 規模 M 　[`pyproject.toml:10`](../../pyproject.toml#L10) / [`app/scripts/build.sh:77`](../../app/scripts/build.sh#L77)

ドライバはコミット固定だが画像・USB・間接暗号ライブラリは範囲指定。開発と配布のPython版も違い同じ配布物を復元しにくい。

- 改善案　配布時の解決版と検証用ハッシュ・ライセンス一覧を保存し、検証した組合せを再利用する。
- 回帰確認と注意点　同じ入力で2回の一覧と同梱CLIを比較。開発環境を配布環境の機種に固定しない。
- 根拠　[dependency-check](raw/dependency-check.md)、[distribution](raw/distribution.md)　関連　[O08](operations.md#o08)、[L02](dependencies.md#l02)

<a id="l02"></a>
## L02　表示試験が廃止予定の画像APIに依存する

重要度 低 ／ P2 ／ 再現 ／ 規模 S 　[`tests/test_render_small_panel.py:164`](../../tests/test_render_small_panel.py#L164)

現在のPillowで getdata の非推奨警告が1件。宣言範囲には代替API登場前の版も含む。

- 改善案　既存の最低版を考慮して画素取得を切り替え、互換期間を明記する。
- 回帰確認と注意点　最低対応版と検証版で画素順・色と警告を比較。新APIだけを前提にしない。
- 根拠　[dependency-check](raw/dependency-check.md)、[checks](raw/checks.md)　関連　[L01](dependencies.md#l01)、[T07](tests.md#t07)
