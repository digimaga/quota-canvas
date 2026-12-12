# セキュリティ台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="s01"></a>
## S01　別端末向けの非暗号化通信にも認証情報を付ける

重要度 高 ／ P1 ／ 再現 ／ 規模 M 　[`providers/local.py:213`](../../src/quotacanvas/providers/local.py#L213) fetch_one / [`config.py:985`](../../src/quotacanvas/config.py#L985)

ダミーのHTTP宛てでも模擬送信先に認証ヘッダーが渡った。別送信先への転送防止は初回接続に効かない。実漏えいは未確認。

- 改善案　別端末への鍵付き通信は暗号化を既定とし、端末内通信の扱いと既存設定の移行を決める。
- 回帰確認と注意点　実通信なしで鍵あり・なし、端末内外、HTTPSを比較。無認証の既存ローカル構成を維持。
- 根拠　[privacy §9（62行）](raw/privacy.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[O04](operations.md#o04)、[M02](documentation.md#m02)

<a id="s02"></a>
## S02　内部状態の新規作成権限が環境に依存する

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`atomic.py:17`](../../src/quotacanvas/atomic.py#L17) atomic_write / [`history.py:408`](../../src/quotacanvas/history.py#L408) / [`cli.py:1132`](../../src/quotacanvas/cli.py#L1132)

合成環境で作成制限なしなら0666、既存0644を置換しても0644。親ディレクトリの制限次第で利用状況が読める余地がある。

- 改善案　内部状態は作成時から所有者限定にし、追記と整理で統一。明示的な共有出力は別方針にする。
- 回帰確認と注意点　初回・既存・追記・診断途中失敗でモードと旧出力の保全を確認。共有出力の意図を無断で変更しない。
- 根拠　[privacy §1（20行）](raw/privacy.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[D01](database.md#d01)、[X01](technical-debt.md#x01)

<a id="s03"></a>
## S03　診断で除いた値がログや表示状態に残り得る

重要度 中 ／ P1 ／ 静的確認 ／ 規模 M 　[`cli.py:557`](../../src/quotacanvas/cli.py#L557),899 / [`status.py:269`](../../src/quotacanvas/status.py#L269),403 / [`config.py:937`](../../src/quotacanvas/config.py#L937)

設定例外と取得元の理由が一部の永続出力にそのまま入る。診断用分類と規則が異なる。実秘密が記録された事実は未確認。

- 改善案　出力先別に必要な項目を決め、未知理由を公開用分類へ変換し、反復する警告の量も抑える。
- 回帰確認と注意点　仮の入力値と固有文字を付けた初回・前回成功ありの失敗で、診断・ログ・状態を突合。失敗種別は残す。
- 根拠　[privacy §2（26行）](raw/privacy.md)、[privacy §3（31行）](raw/privacy.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[S02](security.md#s02)、[V02](development.md#v02)

<a id="s04"></a>
## S04　削除したアカウントの成功値と検出情報が残る

重要度 中 ／ P2 ／ 要検証・仕様確認 ／ 規模 M 　[`lastgood.py:258`](../../src/quotacanvas/lastgood.py#L258) / [`detect_cache.py:137`](../../src/quotacanvas/detect_cache.py#L137)

入力に含まれない項目も保持するため、設定から恒久的に外した項目と一時的な取得漏れを区別できない。保持期間は要判断。

- 改善案　設定変更の確定時に整理対象を示し、期限と復旧の扱いを定義する。
- 回帰確認と注意点　無効化・削除・設定失敗・別の書き手を比較。取得に現れなかっただけの項目は消さない。
- 根拠　[privacy §4（36行）](raw/privacy.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[D02](database.md#d02)、[B16](bugs.md#b16)

<a id="s05"></a>
## S05　開始時のAI向け文脈に自由記述まで含まれる

重要度 中 ／ P2 ／ 要検証・仕様確認 ／ 規模 M 　[`cli.py:1621`](../../src/quotacanvas/cli.py#L1621) _cmd_routing_hook / [`gate.py:1523`](../../src/quotacanvas/gate.py#L1523)

モデルの備考・実行欄・利用状況が開始時の文脈に入る。古い状態でも台帳が付く。受信側の送信・保持は未確認。

- 改善案　渡す項目を列挙し、詳細情報と省略できる情報を区別する。既定を変えるかは仕様確認する。
- 回帰確認と注意点　合成備考で通常・古い・無効を比較。通常の一覧と開始文脈の用途差を維持する。
- 根拠　[privacy §7（52行）](raw/privacy.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[M03](documentation.md#m03)、[O09](operations.md#o09)

<a id="s06"></a>
## S06　Museの削除処理が一部だけ完了する

重要度 中 ／ P1 ／ 静的確認 ／ 規模 M 　[`MuseLoginView.swift:105`](../../app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift#L105) deleteCredential

旧キーの削除失敗で現セッションの削除に進めず、最終段の失敗ではセッション消去後も利用量が残る。変更通知は全成功時のみ。

- 改善案　取得停止を保ち、独立した各処理の結果を返して未完了分を再試行できるようにする。
- 回帰確認と注意点　段ごとの失敗、再操作、取得中の削除を代役で確認。削除済み情報を勝手に復元しない。
- 根拠　[APP-10（71行）](raw/app.md)、[privacy §5（41行）](raw/privacy.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[X03](technical-debt.md#x03)、[M01](documentation.md#m01)
