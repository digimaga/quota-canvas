# 文書・仕様台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="m01"></a>
## M01　Museの導入例が現在のCLIで失敗する

重要度 中 ／ P1 ／ 再現 ／ 規模 S 　[`README.md:122`](../../README.md#L122) / [`README.ja.md:122`](../../README.ja.md#L122) / [`cli.py:1917`](../../src/quotacanvas/cli.py#L1917)

set-key muse はキー不要として終了1。入力前に拒否され、記載の手順では設定できない。

- 改善案　両言語の例をアプリ内の設定→サービス→Museのログイン案内に揃える。
- 回帰確認と注意点　旧例を残さず現行画面と照合。ほかのキー方式の手順を消さない。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[distribution](raw/distribution.md)　関連　[S06](security.md#s06)、[V01](development.md#v01)

<a id="m02"></a>
## M02　アプリ契約の冒頭と個別仕様・実装が食い違う

重要度 中 ／ P1 ／ 静的確認 ／ 規模 S 　[`docs/app-contract.md:3`](../../docs/app-contract.md#L3),364,825 / [`app/README.md:38`](../../app/README.md#L38)

通信先・ファイル数・同梱版・設定更新・表示項目が旧説明のまま。反映要求は30秒未満でも後で取得する。

- 改善案　現行の境界、Muse例外、更新延期、second_window、設定差分、履歴の保留方式を整理する。
- 回帰確認と注意点　各契約から実入口とテストを辿り、旧版の互換説明を明示して残す。
- 根拠　[app](raw/app.md)、[verify-poll](raw/verify-poll.md)、[verify-storage](raw/verify-storage.md)　関連　[AR03](architecture.md#ar03)、[D04](database.md#d04)

<a id="m03"></a>
## M03　停止の例外と一時許可の適用範囲が読み取れない

重要度 中 ／ P2 ／ 静的確認 ／ 規模 S 　[`integrations/orca/README.md:65`](../../integrations/orca/README.md#L65),77 / [`plugins/quota-canvas-routing/README.md:55`](../../plugins/quota-canvas-routing/README.md#L55)

起動時は停止し送信時だけ一時許可する。判定不能時の例外や、枯渇以外も終了3になる条件が説明外。

- 改善案　入口ごとの判定、終了値、許可範囲と古い状態の文脈を表にする。挙動変更は別判断。
- 回帰確認と注意点　同じ一時許可で起動・送信・開始フックを比較。権限を説明に合わせて拡張しない。
- 根拠　[R5（31行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[AR01](architecture.md#ar01)、[S05](security.md#s05)

<a id="m04"></a>
## M04　手動セットアップの前提と失敗理由が不明確

重要度 低 ／ P2 ／ 静的確認 ／ 規模 S 　[`scripts/setup.sh:6`](../../scripts/setup.sh#L6),40 / [`README.ja.md:78`](../../README.ja.md#L78)

HomebrewとPythonの最低版が導入節で不明。pip が存在しても取得失敗時の案内が未導入扱いになる場合がある。

- 改善案　手動導入と同梱版の前提を分け、未検出と導入失敗の表示を分離する。
- 回帰確認と注意点　brewなし・旧Python・取得失敗・uv代替をスタブで確認。元の失敗理由を消さない。
- 根拠　[distribution](raw/distribution.md)　関連　[V01](development.md#v01)

<a id="m05"></a>
## M05　推定リセットと待機中の診断の読み方が分かりにくい

重要度 低 ／ P2 ／ 要検証・仕様確認 ／ 規模 S 　[`notifications.py:273`](../../src/quotacanvas/notifications.py#L273) plan / [`doctor.py:123`](../../src/quotacanvas/doctor.py#L123) _fetch_details

429中の推定境界でリセット通知が出る。診断は保存済み成功と現在の待機を併記する。どちらも現行の契約に沿う。

- 改善案　推定と実測、直近成功と現在の待機を文面で区別する。配送条件の変更は別判断。
- 回帰確認と注意点　推定から実測への遷移で重複を防ぎ、古い期限と新しい成功を同時に見せても解釈できることを確認。
- 根拠　[verify-poll](raw/verify-poll.md)　関連　[B06](bugs.md#b06)、[O06](operations.md#o06)

<a id="m06"></a>
## M06　Geminiの互換設定に残る停止動作が説明されていない

重要度 低 ／ P2 ／ 再現 ／ 規模 S 　[`config.example.toml:238`](../../config.example.toml#L238) / [`config.py:1441`](../../src/quotacanvas/config.py#L1441) / [`cli.py:2332`](../../src/quotacanvas/cli.py#L2332) / [`providers/gemini.py:119`](../../src/quotacanvas/providers/gemini.py#L119) set_token_refresh

設定例と生成文は現在使われないと説明する。常駐での適用時はoffで実行中の取得用CLIの停止を試みる。停止関数の代役はcliで0回、offで1回。

- 改善案　トークンの更新を外部CLIが担当することと、off適用時の停止処理を例と生成文に併記する。
- 回帰確認と注意点　起動・再読込・設定の再出力を照合し、互換値の読込と既存の取得動作を維持。実プロセスの停止は未検証。
- 根拠　[maintainability](raw/maintainability.md)　関連　[M02](documentation.md#m02)、[V03](development.md#v03)
