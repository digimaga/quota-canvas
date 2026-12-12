# テスト品質台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="t01"></a>
## T01　表示の片側だけ壊れても合格する

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`tests/test_review_render.py:69`](../../tests/test_review_render.py#L69) test_render_nonfinite_percent_shows_unknown_not_zero

通常と小の描画記録を合算するため片方の疑問符だけで合格できる。代役で欠陥を見逃すことを確認。

- 改善案　サイズ別の記録と判定に分け、不明表示と誤った割合の禁止を双方で検査する。
- 回帰確認と注意点　片方だけ不明表示を外す代役で片方だけ不合格を確認。画素一致の既存試験は残す。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[python-tests](raw/python-tests.md)　関連　[B07](bugs.md#b07)、[B08](bugs.md#b08)

<a id="t02"></a>
## T02　通常描画時のフック回帰試験が途中で止まる

重要度 高 ／ P0 ／ 再現 ／ 規模 S 　[`tests/test_hooks.py:356`](../../tests/test_hooks.py#L356) test_run_loop_connects_hook_runner / [`cli.py:2482`](../../src/quotacanvas/cli.py#L2482)

paused=False の代役に burn_mode がなく TypeError。通常描画時だけ、保存後の処理と終了確認に届かない。実関数は引数を受ける。

- 改善案　代役を実シグネチャに合わせ、値も検査する。単に未知の引数を無視しない。
- 回帰確認と注意点　停止・通常・使い切り対象で保存成功→フック→終了の順と各1回を共通の記録で確認し全体を再実行。製品側の引数は残す。
- 根拠　[checks](raw/checks.md)、[test-contracts](raw/test-contracts.md)　関連　[T03](tests.md#t03)、[RF01](refactoring.md#rf01)

<a id="t03"></a>
## T03　保存と実判定をつなぐ試験が薄い

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`tests/test_cli.py:692`](../../tests/test_cli.py#L692) / [`tests/test_local.py:788`](../../tests/test_local.py#L788)

常駐試験は推薦と保存を差し替え、ローカル枠除外は名前だけを検査。誤った割当を代入しても後者が通った。

- 改善案　合成取得だけを置換し一巡の状態を保存・再読込して推薦と利用可否を比較。既定ワーカーは割当IDも見る。
- 回帰確認と注意点　枯渇・残高併用・追加アカウント・ローカルのみを通す。引数の一致を守る既存単体試験は残す。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[python-tests](raw/python-tests.md)　関連　[B01](bugs.md#b01)、[B18](bugs.md#b18)、[T02](tests.md#t02)

<a id="t04"></a>
## T04　画面の配線確認だけでは保存順序の逆転を検出できない

重要度 中 ／ P1 ／ 静的確認 ／ 規模 M 　[`app/scripts/check-ui-regressions.py:545`](../../app/scripts/check-ui-regressions.py#L545) / [`app/scripts/RegressionTests.swift:60`](../../app/scripts/RegressionTests.swift#L60)

文字列から操作の接続を調べる検査と個別関数の試験では、遅い検出と保存の交差や実リソース欠落が観測されない。

- 改善案　既存の代替CLIで読込中の操作と保存失敗からの復帰を試し、主要ラベルの参照先も検証する。
- 回帰確認と注意点　A/Bの完了順、旧版応答、両言語から同時にキーを欠く例で検出する。入口の接続確認は維持。
- 根拠　[app](raw/app.md)、[test-contracts](raw/test-contracts.md)　関連　[B02](bugs.md#b02)、[B03](bugs.md#b03)

<a id="t05"></a>
## T05　時刻・完了順・ローカル時刻帯の前提が試験結果を変える

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`integrations/pi/ds-gate-lease.test.ts:122`](../../integrations/pi/ds-gate-lease.test.ts#L122) / [`tests/test_providers.py:398`](../../tests/test_providers.py#L398) / [`tests/test_render_parts.py:301`](../../tests/test_render_parts.py#L301)

Piで更新3回を待つ試験が初回のみ時間切れ。Pythonは完了順を逆転させない代役でも通過。初回の遅延原因は断定できない。別の画素比較は2枚とも Asia/Tokyo で一致し UTC で不一致。

- 改善案　経過時間を操作できる時計と完了合図で順序を固定し、期限の実測試験を別に残す。基準画像を作った時刻帯に限り比較時に固定する。
- 回帰確認と注意点　負荷の有無と並列・直列で再試行し、終了確認と返却順を個別照合。UTC・日本時間で画像試験を比較し、実際の時刻変換の検査は独立に残す。
- 根拠　[checks](raw/checks.md)、[verify-delivery](raw/verify-delivery.md)　関連　[O07](operations.md#o07)、[T03](tests.md#t03)

<a id="t06"></a>
## T06　試験で実ホームと外向き通信を一括遮断していない

重要度 中 ／ P1 ／ 静的確認 ／ 規模 M 　[`tests/conftest.py:95`](../../tests/conftest.py#L95),212

鍵と障害情報などを部分的に置換。OS言語照会や個別の未置換経路が実環境に依存する。実際の外部送信は未確認。

- 改善案　専用ホームと仮資格情報で起動し、外向き通信を拒否して必要な端末内通信と代役だけを許可する。
- 回帰確認と注意点　鍵の実呼出0とローカルHTTP試験を両立し、子プロセス確認用の ps を妨げない。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[checks](raw/checks.md)　関連　[V01](development.md#v01)

<a id="t07"></a>
## T07　固定条件の試験が重複し日本語表示を保証しない

重要度 低 ／ P3 ／ 静的確認 ／ 規模 S 　[`tests/test_calendar.py:310`](../../tests/test_calendar.py#L310) / [`tests/test_layout_columns.py:215`](../../tests/test_layout_columns.py#L215) / [`tests/test_render_parts.py:301`](../../tests/test_render_parts.py#L301)

値だけ異なる列数やサイズ試験があり、固定フォントの画像一致では実フォントの見切れは分からない。構文完全一致の削除候補なし。

- 改善案　同じ仕様の境界を名前付きの表にし、利用可能時は日本語文字の幅も確認する。
- 回帰確認と注意点　大・小、5列・6列と両基準画像の検査数を保持。別サービスの終了登録は統合しない。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[python-tests](raw/python-tests.md)　関連　[T01](tests.md#t01)、[L02](dependencies.md#l02)
