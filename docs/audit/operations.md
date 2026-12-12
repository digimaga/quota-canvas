# 障害耐性・運用台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="o01"></a>
## O01　常駐の停止失敗を成功と報告し、再登録失敗も戻せない

重要度 高 ／ P0 ／ 再現 ／ 規模 M 　[`scripts/install-agent.sh:22`](../../scripts/install-agent.sh#L22),65 / [`scripts/install-auto-update.sh:12`](../../scripts/install-auto-update.sh#L12),49

代役で停止が77でも解除は0で removed と表示し定義を削除。再導入では停止成功後に旧定義を新定義で上書きし、登録が78で失敗しても旧登録が復旧しない。

- 改善案　未登録だけを例外扱いし、停止確認と旧定義の退避後に切替。失敗なら元の登録へ復旧し結果を報告する。
- 回帰確認と注意点　両スクリプトの初回・未登録・停止拒否・登録拒否・復旧拒否と通常解除を照合。新旧を二重起動しない。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[distribution](raw/distribution.md)　関連　[O02](operations.md#o02)、[RF03](refactoring.md#rf03)

<a id="o02"></a>
## O02　アプリの常駐モード変更に復旧手順がない

重要度 高 ／ P1 ／ 静的確認 ／ 規模 M 　[`AppEngineAgent.swift:76`](../../app/Sources/QuotaCanvasApp/AppEngineAgent.swift#L76) reconcileOnQueue

同梱エンジンの画面有無を切替中、旧側を削除後に新規登録が失敗すると両方停止。起動コマンド待ちにも上限がない。

- 改善案　旧定義と稼働状態を控え、操作期限と切替失敗時の復帰を管理する。
- 回帰確認と注意点　代替コマンドで書込・起動・復帰の失敗と待機超過を確認。開発用や既存登録に干渉しない。
- 根拠　[APP-08（57行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[O01](operations.md#o01)

<a id="o03"></a>
## O03　Claude・Codex の無内容応答が直前の正常値を消す

重要度 高 ／ P1 ／ 再現 ／ 規模 M 　[`providers/claude.py:1072`](../../src/quotacanvas/providers/claude.py#L1072) _get_usage / [`providers/codex.py:852`](../../src/quotacanvas/providers/codex.py#L852) _fetch_oauth

空オブジェクトを成功に変換し Poller が置換。Codexは補助情報だけでも主応答の欠落が隠れる。

- 改善案　提供元ごとに主応答を検証し、解釈不能なら直前の値を失敗表示付きで維持する。
- 回帰確認と注意点　成功→空→復旧を保存先まで確認。明示的なゼロ・無制限・残高だけの正当な応答を空と混同しない。
- 根拠　[providers](raw/providers.md)、[verify-poll](raw/verify-poll.md)　関連　[D02](database.md#d02)、[T03](tests.md#t03)

<a id="o04"></a>
## O04　少量ずつ届く応答で取得期限を超える

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`providers/muse.py:194`](../../src/quotacanvas/providers/muse.py#L194) _read_bounded / [`providers/local.py:167`](../../src/quotacanvas/providers/local.py#L167) / [`service_status.py:147`](../../src/quotacanvas/service_status.py#L147)

接続済みソケット対でMuseは0.15秒の期限に約0.56秒、ローカルと障害情報は無通信上限0.09秒で約0.28秒。後二者に総期限の保証はない。

- 改善案　本文読取に単調時計の共通期限を渡し、接続・ヘッダー・並列処理を含む上限の範囲も区別する。
- 回帰確認と注意点　小分け受信と正常な遅延、並列中止、途中転送を比較。各形式のサイズ上限と同一送信先の制約を維持。
- 根拠　[verify-poll](raw/verify-poll.md)、[providers](raw/providers.md)　関連　[RF04](refactoring.md#rf04)、[P03](performance.md#p03)

<a id="o05"></a>
## O05　手動終了と自動再起動が競合する

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`app_watchdog.py:86`](../../src/quotacanvas/app_watchdog.py#L86) _check / [`AppStateFile.swift:23`](../../app/Sources/QuotaCanvasApp/AppStateFile.swift#L23)

判定中に終了意思を書いても代役の起動1回。監視側二つで2回。終了記録の保存失敗も無視される。

- 改善案　起動直前に状態を再確認して試行予約を排他し、終了意思の保存失敗を知らせる。
- 回帰確認と注意点　終了競合、二監視、保存拒否、正常な異常終了の再起動を比較。PID再利用だけで再起動しない。
- 根拠　[verify-poll](raw/verify-poll.md)、[privacy §8（57行）](raw/privacy.md)、[verify-app](raw/verify-app.md)　関連　[O02](operations.md#o02)

<a id="o06"></a>
## O06　未知の通知一件が後続の計画を止める

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`NotificationCoordinator.swift:97`](../../app/Sources/QuotaCanvasApp/NotificationCoordinator.swift#L97) drain / [`NotificationPlanner.swift:26`](../../app/Sources/QuotaCanvasApp/NotificationPlanner.swift#L26)

新版CLIの未知種別などで一括変換に失敗すると先頭が残り後続も進まない。現行版同士の正常応答では未発生。

- 改善案　恒久的な候補形式の不一致を個別に記録し、計画コマンドの一時障害だけを順序付きで再試行する。
- 回帰確認と注意点　未知と正常の混在→次計画で後続が届くこと、既配送分を二重送信しないことを確認。
- 根拠　[APP-12（85行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B14](bugs.md#b14)、[P02](performance.md#p02)

<a id="o07"></a>
## O07　Pi の予約交代と待機通信の寿命が一致しない

重要度 中 ／ P2 ／ 要検証・仕様確認 ／ 規模 M 　[`integrations/pi/ds-gate-lease.ts:184`](../../integrations/pi/ds-gate-lease.ts#L184),264 ensure

同時送信が可能な場合、後続が先行分の予約を外し得る。待機状態の通信は取得完了時に中止されない。ホストの並行保証は未確認。

- 改善案　先行送信の完了境界を確認し、状態取得は個別に中止可能にする。
- 回帰確認と注意点　模擬ホストで送信中の交代・未応答・404・取消を再現。既存の要求間交代を止めない。
- 根拠　[R6（37行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[T05](tests.md#t05)、[B25](bugs.md#b25)

<a id="o08"></a>
## O08　連携導入やアプリ組立の途中で前版を失う

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`integrations/pi/install.sh:20`](../../integrations/pi/install.sh#L20) / [`integrations/opencode/install.sh:16`](../../integrations/opencode/install.sh#L16) / [`app/scripts/build.sh:23`](../../app/scripts/build.sh#L23)

退避や旧成果物削除を先に行い、後続失敗で欠落・新旧混在。DMG作成は署名を見ても同梱エンジン有無を区別しない。

- 改善案　各入口で別名に全成果物を準備し検査後に切替。通常配布と開発用を識別する。
- 回帰確認と注意点　2ファイル目で失敗、並行配置、前版保持、エンジンなしを確認。既存バックアップを上書きしない。
- 根拠　[R12（69行）](raw/routing.md)、[APP-20（141行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[L01](dependencies.md#l01)、[RF03](refactoring.md#rf03)

<a id="o09"></a>
## O09　子処理の失敗を成功した応答と取り違える

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`EngineClient.swift:196`](../../app/Sources/QuotaCanvasApp/EngineClient.swift#L196) runChild / [`plugins/quota-canvas-routing/scripts/session-start.sh:25`](../../plugins/quota-canvas-routing/scripts/session-start.sh#L25)

Swiftでは入力パイプと終了確認の異常、refresh 応答の必須値欠損を見逃す経路がある。開始フックは失敗前の部分出力も流す。

- 改善案　各入口で終了結果と応答を確かめてから採用し、出力に上限を置く。
- 回帰確認と注意点　空JSON・途中失敗・大量出力・終了確認不能を代役で試す。開始フックの無出力成功契約を守る。
- 根拠　[APP-14（99行）](raw/app.md)、[verify-app](raw/verify-app.md)、[R13（75行）](raw/routing.md)　関連　[S05](security.md#s05)、[X03](technical-debt.md#x03)

<a id="o10"></a>
## O10　補助出力の保存失敗や電源監視の失敗から自動復旧しない

重要度 低 ／ P3 ／ 要検証・仕様確認 ／ 規模 S 　[`cli.py:618`](../../src/quotacanvas/cli.py#L618) _output / [`macpower.py:199`](../../src/quotacanvas/macpower.py#L199) start_watch

画像保存の例外が送画前に常駐へ戻る。電源監視は登録に失敗すると再登録せず照会のみで続く。継続要件は未確定。

- 改善案　補助機能別に継続と再試行の条件を定め、失敗の位置を記録する。
- 回帰確認と注意点　代役で書込不可と一時的な登録失敗からの回復を確認。単発コマンドの失敗は隠さない。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[RF01](refactoring.md#rf01)、[X01](technical-debt.md#x01)

<a id="o11"></a>
## O11　更新用作業領域の作成が他の実行中領域を消す

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`platform_support/process.py:334`](../../src/quotacanvas/platform_support/process.py#L334) claude_refresh_dir

隔離ホームで二度割り当てると先の合成ファイルが消えた。プロセス内のロックでは別実行を保護できない。

- 改善案　自分で確保した領域だけを終了時に片付け、異常終了後の回収は非使用を確認して行う。
- 回帰確認と注意点　二つの割当と終了を交差させ、他方が残ることと所有者・リンク検査の維持を確認。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[X01](technical-debt.md#x01)
