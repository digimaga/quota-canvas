# 開発効率・AI保守性台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="v01"></a>
## V01　開発手順から実行できない検査がある

重要度 中 ／ P1 ／ 静的確認 ／ 規模 S 　[`README.md:435`](../../README.md#L435) / [`scripts/setup.sh:17`](../../scripts/setup.sh#L17) / [`pyproject.toml:10`](../../pyproject.toml#L10)

開発用pytest導入の記載がなく、英語版の二入口ではNodeの4ファイルが走らない。日本語版にも同じ案内がない。

- 改善案　導入前提と実行入口を日英で揃え、Python・Node・Swift・実行形式ビルドを分けて案内する。
- 回帰確認と注意点　空環境で各件数と失敗終了を照合。配布物に開発用依存を混ぜない。
- 根拠　[distribution](raw/distribution.md)、[checks](raw/checks.md)　関連　[T06](tests.md#t06)、[L01](dependencies.md#l01)

<a id="v02"></a>
## V02　変更点から確認先へ辿る案内が不足する

重要度 低 ／ P2 ／ 静的確認 ／ 規模 S 　[`AGENTS.md:1`](../../AGENTS.md#L1) / [`CLAUDE.md:1`](../../CLAUDE.md#L1)

機器と公開規則は明確だが、判定・保存・アプリ契約と試験の対応は分散。CLIは内部28モジュールを直接参照する。

- 改善案　既存文書に機能別の入口・保存先・試験への短い索引を置く。
- 回帰確認と注意点　提供元追加と窓追加の二作業で関連先を辿る。規則本文の重複を増やさない。
- 根拠　[structure](raw/structure.md)、[distribution](raw/distribution.md)　関連　[AR03](architecture.md#ar03)、[V01](development.md#v01)

<a id="v03"></a>
## V03　取得先を追加するときの説明が登録部分に限られる

重要度 低 ／ P2 ／ 静的確認 ／ 規模 S 　[`providers/__init__.py:7`](../../src/quotacanvas/providers/__init__.py#L7) / [`config.py:474`](../../src/quotacanvas/config.py#L474) / [`accounts.py:1`](../../src/quotacanvas/accounts.py#L1)

モジュール表への一行追加だけとの説明では、設定、追加アカウント対応、翻訳、検出・表示の境界を見落とし得る。

- 改善案　取得元ごとに必要な設定、認証方式、言語、状態形式、回帰試験を短く案内する。
- 回帰確認と注意点　既存の残高型と時間枠型を一例ずつたどり、必要のない登録や権限を増やさない。
- 根拠　[structure](raw/structure.md)、[providers](raw/providers.md)　関連　[V02](development.md#v02)、[AR03](architecture.md#ar03)
