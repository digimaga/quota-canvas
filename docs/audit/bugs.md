# バグ・不具合台帳

[総覧・評価基準](README.md) ｜ [実行順と並行作業](roadmap.md) ｜ [検証記録](progress.md)

各項目は基準版で未対応。関連番号は同時に検証する候補で、実装の前提と同じファイルを触る順序はロードマップにまとめた。記録へのリンクは発見時のメモを含み、採否はこの台帳を優先する。

<a id="b01"></a>
## B01　複数の利用枠で停止が一括解除される

重要度 高 ／ P0 ／ 再現 ／ 規模 M 　[`gate.py:1357`](../../src/quotacanvas/gate.py#L1357) evaluate

振り分けと use_credits を有効にし、週間枠の残量0%と残り1時間の5時間枠4%を併用。短期単独は stop/below_floor、残高を許可し両方渡すと go/credits。代表だけ解除し、開始制限が消える。

- 改善案　窓と提供元ごとに解除可否を適用後、残る停止を優先する。
- 回帰確認と注意点　同一・別提供元、片側残高なし、両方解除可を check と保存結果で比較。関連する全提供元が許可済みという条件と古い残高の保護を維持。
- 根拠　[R3（20行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[T03](tests.md#t03)、[AR01](architecture.md#ar01)

<a id="b02"></a>
## B02　配置読込中の操作で手動設定が空になる

重要度 高 ／ P0 ／ 静的確認 ／ 規模 S 　[`LayoutSettingsView.swift:155`](../../app/Sources/QuotaCanvasApp/Views/LayoutSettingsView.swift#L155) load / commit

既存配置取得後、検出完了前に「2 段に分ける」を押すと未復元の配列を保存できる。この保存が成功すると手動の並びを失う。

- 改善案　復元前の変更と保存を抑え、検出失敗でも元の配置を維持する。
- 回帰確認と注意点　検出応答を遅延して途中の保存0回と再読込後の全列を確認。通常の空列編集を壊さない。
- 根拠　[APP-21（148行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[T04](tests.md#t04)、[X02](technical-debt.md#x02)

<a id="b03"></a>
## B03　有料設定の保存失敗後も表示が確定したように残る

重要度 高 ／ P0 ／ 静的確認 ／ 規模 M 　[`RoutingSettingsView.swift:707`](../../app/Sources/QuotaCanvasApp/Views/RoutingSettingsView.swift#L707) saveRouting / resyncRoutingState

画面を先に変え、保存と読戻しの両方が失敗。エラーを閉じた後も実際は許可中の設定が無効に見え得る。課金発生の実例は未確認。

- 改善案　最後の確定値と未確認の編集を分け、復旧時に再取得してメニューとも同期する。
- 回帰確認と注意点　オン・オフ両方向の二重失敗→別項目成功→復旧を試す。遅い応答で新操作を戻さない。
- 根拠　[APP-18（127行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B09](bugs.md#b09)、[T04](tests.md#t04)

<a id="b04"></a>
## B04　設定を読んだエンジンと保存先が入れ替わる

重要度 高 ／ P1 ／ 静的確認 ／ 規模 M 　[`EngineClient.swift:512`](../../app/Sources/QuotaCanvasApp/EngineClient.swift#L512) updateConfig / saveChanges

CLI A の読込中に B を選ぶと、実行ごとにパスを解決するため A 起点の変更が B へ届き得る。

- 改善案　読込・差分保存・再照会で選択先を固定し、旧画面の下書きは切替を検出する。
- 回帰確認と注意点　一時設定を分けた代替CLIで読込順を逆転。Bが無変更で旧下書きを黙って捨てない。
- 根拠　[APP-17（120行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B03](bugs.md#b03)、[AR03](architecture.md#ar03)

<a id="b05"></a>
## B05　定期取得が次の描画まで遅れる

重要度 高 ／ P1 ／ 再現 ／ 規模 S 　[`cli.py:2516`](../../src/quotacanvas/cli.py#L2516) main

偽時計で run --interval 60 --redraw 600 とし他の起床条件を除くと、次の取得が600秒後。待機候補に next_fetch がない。

- 改善案　起床中の最小期限に定期取得も含めて鮮度を保つ。
- 回帰確認と注意点　短い・同じ・長い描画間隔と復帰を試す。睡眠中の空回り、429中の再取得を防ぐ。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[B06](bugs.md#b06)、[RF01](refactoring.md#rf01)

<a id="b06"></a>
## B06　表示用の推定がリセット後の再取得を消す

重要度 中 ／ P1 ／ 再現 ／ 規模 M 　[`cli.py:583`](../../src/quotacanvas/cli.py#L583) Poller.fetch / ResetFetches

2分前の実測境界を取得すると繰越後の未来時刻で due が偽。起動直後や復旧時の再確認が遅れる。

- 改善案　境界判定には実測を渡し、表示・推薦の直前で推定を作る。
- 回帰確認と注意点　既知境界・初回・429・過去境界65件を試す。64件の試行履歴から漏れて即時再取得を繰り返さない。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[B05](bugs.md#b05)、[RF01](refactoring.md#rf01)

<a id="b07"></a>
## B07　5時間枠が表示候補から漏れる

重要度 中 ／ P1 ／ 再現 ／ 規模 S 　[`render.py:1109`](../../src/quotacanvas/render.py#L1109) auto_layout / [`cli.py:860`](../../src/quotacanvas/cli.py#L860)

Claude・Geminiの週4枠と短期枠をカード化すると、選択前の3件制限で短期枠が落ちる。手動のサブ自動選択でも同じ。

- 改善案　割当済みを除いた全候補で短期を優先後に3件へ絞る。
- 回帰確認と注意点　各パーサから描画と status の両方を照合。明示指定と別パネルの予約を維持。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[render](raw/render.md)　関連　[RF02](refactoring.md#rf02)、[T01](tests.md#t01)

<a id="b08"></a>
## B08　残高だけのカードから障害表示が消える

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`render.py:2426`](../../src/quotacanvas/render.py#L2426) _draw_balance_card

合成Codex残高で大・小とも障害印0件、使用量カードは各1件。見出しで状態を読まない。

- 改善案　通常カードと同じ印と幅計算を使って障害を表示する。
- 回帰確認と注意点　正常・障害・古い値を各サイズ別に照合し、長い名称を切らない。
- 根拠　[verify-delivery](raw/verify-delivery.md)、[render](raw/render.md)　関連　[T01](tests.md#t01)、[RF02](refactoring.md#rf02)

<a id="b09"></a>
## B09　停止ボタンが古い画面値から書込みを決める

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`MenuPopoverView.swift:452`](../../app/Sources/QuotaCanvasApp/Views/MenuPopoverView.swift#L452) togglePause

設定は停止中、保存状態なしで画面は稼働と見なす。反転値が再び停止となり再開できない。

- 改善案　表示の操作意図と最新の設定が違えば再同期し、保存確認後に反映する。
- 回帰確認と注意点　欠損・旧値・連打・二画面操作を試す。最新値の無条件反転で意図に反する起動をしない。
- 根拠　[APP-11（78行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B03](bugs.md#b03)

<a id="b10"></a>
## B10　言語設定が保存失敗後も次回起動に残る

重要度 中 ／ P2 ／ 静的確認 ／ 規模 S 　[`SettingsView.swift:195`](../../app/Sources/QuotaCanvasApp/Views/SettingsView.swift#L195) languageSection / save

言語選択で AppleLanguages を先に更新。TOML 保存失敗後、選択表示だけが戻って次回の言語がずれる。

- 改善案　保存済み言語から次回設定を同期する。
- 回帰確認と注意点　独立の設定領域で ja・en・自動と失敗後の再起動を試す。利用者のOS全体の設定を変えない。
- 根拠　[APP-05（36行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B04](bugs.md#b04)

<a id="b11"></a>
## B11　古いプレビューや検出結果で最新表示を上書きできる

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`FramePreviewView.swift:50`](../../app/Sources/QuotaCanvasApp/Views/FramePreviewView.swift#L50) load / [`ServiceSettingsView.swift:251`](../../app/Sources/QuotaCanvasApp/Views/ServiceSettingsView.swift#L251) reloadDetect

タイマー・手動・Muse通知の完了順に結果を適用する。新しい要求の後に古い結果が戻るほか、別世代の画像と時刻が混ざる。

- 改善案　画面ごとに要求の世代を管理し同一ファイルから画像と属性を読む。重複検出を合流する。
- 回帰確認と注意点　二要求を逆順に完了し、欠損時の前回表示と実行中表示を確認。新しい正当な要求まで抑止しない。
- 根拠　[APP-03（22行）](raw/app.md)、[APP-07（50行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[P03](performance.md#p03)

<a id="b12"></a>
## B12　未検出の窓が「全選択」に戻す操作を妨げる

重要度 中 ／ P2 ／ 静的確認 ／ 規模 S 　[`ServiceSettingsView.swift:171`](../../app/Sources/QuotaCanvasApp/Views/ServiceSettingsView.swift#L171) effectiveWindowSelection

旧窓Xを残したまま現在のAとBを全選択してもA/B/Xで固定され、後日のCを表示できない。

- 改善案　未検出分を明示し全窓へのリセットを用意する。
- 回帰確認と注意点　一時欠損→復旧、全解除、C追加を試す。通常編集でXを勝手に削らない。
- 根拠　[APP-16（113行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B11](bugs.md#b11)

<a id="b13"></a>
## B13　壊れた高解像度画像が通常画像も隠す

重要度 中 ／ P2 ／ 静的確認 ／ 規模 S 　[`DesktopOverlay.swift:201`](../../app/Sources/QuotaCanvasApp/DesktopOverlay.swift#L201) loadFrame

新しい desktop.png を選んでから復号失敗や消失が起こると、有効な frame.png があってもパネルを隠す。

- 改善案　高解像度取得に失敗したとき通常候補も試す。
- 回帰確認と注意点　破損・同時削除・両方欠損で代替表示と無表示を区別。古い世代の再表示を防ぐ。
- 根拠　[APP-15（106行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[B11](bugs.md#b11)

<a id="b14"></a>
## B14　通知をオフにしても以前の配達失敗が残る

重要度 中 ／ P1 ／ 静的確認 ／ 規模 S 　[`NotificationCoordinator.swift:127`](../../app/Sources/QuotaCanvasApp/NotificationCoordinator.swift#L127) deliver

配達失敗Aの後に無効化。候補なし又はBのみの場合はAを消さず、再有効化で古いAが届き得る。

- 改善案　無効時に保留と対応エラーを一緒に破棄し今回分のキーを記録する。
- 回帰確認と注意点　失敗→無効→再有効で再配達0。権限待ちや正常な一時失敗の再試行を残す。
- 根拠　[APP-02（15行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[O06](operations.md#o06)、[P02](performance.md#p02)

<a id="b15"></a>
## B15　日時が未来でもアプリが新鮮と判定する

重要度 中 ／ P2 ／ 静的確認 ／ 規模 S 　[`StatusStore.swift:103`](../../app/Sources/QuotaCanvasApp/StatusStore.swift#L103) engineIsStale / [`RoutingSettingsView.swift:803`](../../app/Sources/QuotaCanvasApp/Views/RoutingSettingsView.swift#L803)

翌日の updated_at を Python は stale 扱い。Swiftは経過時間の上限しか見ず、時計を戻すと古い判断を有効と見せる。

- 改善案　未来方向の許容差を共有して時計ずれを示す。
- 回帰確認と注意点　負の経過・許容値の内外・欠損をCLIと両表示で比較。種類別の有効期間を保つ。
- 根拠　[APP-13（92行）](raw/app.md)、[verify-app](raw/verify-app.md)　関連　[AR01](architecture.md#ar01)、[D05](database.md#d05)

<a id="b16"></a>
## B16　プラン名がログイン切替前のままになる

重要度 低 ／ P2 ／ 再現 ／ 規模 S 　[`providers/gemini.py:452`](../../src/quotacanvas/providers/gemini.py#L452) _plan_name

6時間内のA→Bで照会が1回、どちらもA。キャッシュがアカウントを見ない。枠自体の誤りは未確認。

- 改善案　安全な切替指標で表示名を無効化し、判別不能なら断定しない。
- 回帰確認と注意点　同一更新・切替・読取不可を比較し、毎回の鍵照会や秘密保存を増やさない。
- 根拠　[providers](raw/providers.md)、[verify-poll](raw/verify-poll.md)　関連　[S04](security.md#s04)

<a id="b17"></a>
## B17　監視のみの指定が推薦と表示に伝わらない

重要度 中 ／ P1 ／ 再現 ／ 規模 S 　[`gate.py:979`](../../src/quotacanvas/gate.py#L979) off_providers / [`recommend.py:155`](../../src/quotacanvas/recommend.py#L155)

cod* の前方一致は監視のみの指定を判定側で disabled としても、除外集合は文字列のままで codex を含まない。

- 改善案　監視と使い切りの対象解決を同じ規則にし、表示と推薦にも適用する。
- 回帰確認と注意点　単独・複数・一部だけ監視・追加アカウントを照合し過剰除外を防ぐ。
- 根拠　[R4（25行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[B01](bugs.md#b01)、[AR01](architecture.md#ar01)

<a id="b18"></a>
## B18　異常な窓が無関係な停止判定も無効にする

重要度 高 ／ P1 ／ 再現 ／ 規模 M 　[`gate.py:1214`](../../src/quotacanvas/gate.py#L1214) evaluate / [`cli.py:1539`](../../src/quotacanvas/cli.py#L1539)

壊れた状態の provider が配列だと TypeError、過大な length で OverflowError。判定全体が続行に倒れ正常な枯渇まで落ちる。

- 改善案　読込時に窓単位で型・範囲を検証し、判定不能を該当先に限定する。
- 回帰確認と注意点　正常な停止の前後に異常窓を置き、該当先だけ不明、他は終了3を確認。旧形式のカードも維持。
- 根拠　[R8（48行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[B01](bugs.md#b01)、[B19](bugs.md#b19)、[B27](bugs.md#b27)

<a id="b19"></a>
## B19　極端な数値と日時で計画・設定の処理が中断する

重要度 中 ／ P2 ／ 再現 ／ 規模 M 　[`pacing.py:381`](../../src/quotacanvas/pacing.py#L381) compute_pace / [`config.py:1061`](../../src/quotacanvas/config.py#L1061) _float_in / [`cli.py:118`](../../src/quotacanvas/cli.py#L118),1196

使用率1e-12の短期予測、最大日時への30秒加算、400桁超の設定・通知時刻・窓長の変換で OverflowError。構造化エラーを迂回。

- 改善案　期限内に達するか先に判定し、変換不能は境界ごとの設定エラーまたは値不明に限定する。
- 回帰確認と注意点　睡眠帯・期限一致・正常窓混在・通知と設定の各JSONを試す。古い有効設定を残す。
- 根拠　[R2（14行）](raw/routing.md)、[verify-poll](raw/verify-poll.md)、[verify-routing](raw/verify-routing.md)　関連　[B18](bugs.md#b18)、[RF01](refactoring.md#rf01)

<a id="b20"></a>
## B20　夏時間をまたぐ指定時刻が1時間ずれる

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`gate.py:182`](../../src/quotacanvas/gate.py#L182) parse_until

春の切替前夜から翌09時を指定すると固定オフセットのまま保存され現地10時。期限付き優先が長引く。

- 改善案　時刻だけの入力は対象日の地域規則で解決する。
- 回帰確認と注意点　春・秋、重複・欠落時刻、当日一致を比較。明示オフセット指定を変えない。
- 根拠　[R16（91行）](raw/routing.md)、[verify-boundaries](raw/verify-boundaries.md)　関連　[AR01](architecture.md#ar01)

<a id="b21"></a>
## B21　同じ更新要求を二つの常駐処理が受け取る

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`refresh.py:56`](../../src/quotacanvas/refresh.py#L56) consume_refresh_request

確認と削除の間に他方が消費すると、削除済み例外も成功と見なし両者が真になる。

- 改善案　すでに消費された場合だけ偽を返し取得の重複を防ぐ。
- 回帰確認と注意点　二消費側の割込み・再発行・権限エラーで試す。既存の合流と失敗抑止を保つ。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[D02](database.md#d02)

<a id="b22"></a>
## B22　同じ大きさと更新時刻の設定置換を見逃す

重要度 中 ／ P2 ／ 再現 ／ 規模 S 　[`config.py:360`](../../src/quotacanvas/config.py#L360) is_stale / [`filecache.py:26`](../../src/quotacanvas/filecache.py#L26)

時刻を保持した同サイズの復元で paused が変わっても再読込が走らない。比較対象が時刻とサイズのみ。

- 改善案　開いたファイルとパスで機器番号・ファイル番号も比較する。
- 回帰確認と注意点　同時刻置換、通常編集、解析失敗直後の修正版を確認。常時再読込を避ける。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[D06](database.md#d06)

<a id="b23"></a>
## B23　障害情報の一括取得失敗後も正常と見える

重要度 低 ／ P2 ／ 再現 ／ 規模 S 　[`service_status.py:452`](../../src/quotacanvas/service_status.py#L452) ServiceStatusMonitor

全体例外や結果の欠落時、過去の正常値を古いと表示せず、初回は空。通常の個別エラー処理を通らない。

- 改善案　欠落した取得先だけ失敗として前回値に印を付ける。
- 回帰確認と注意点　初回・正常→欠落→復旧と一部欠落を確認。成功先や使用可否に波及させない。
- 根拠　[verify-poll](raw/verify-poll.md)、[engine](raw/engine.md)　関連　[B08](bugs.md#b08)

<a id="b24"></a>
## B24　設定IDの型違いで中継が応答不能になり得る

重要度 中 ／ P2 ／ 再現 ／ 規模 M 　[`integrations/t3/acp_model_policy.py:125`](../../integrations/t3/acp_model_policy.py#L125) is_model_switch

配列の configId や候補IDで集合参照が TypeError。入力側の例外捕捉外となる。実ホストの異常値は未確認。

- 改善案　要求と候補の境界で文字列を検証し、不正な一件と後続を分ける。
- 回帰確認と注意点　不正→正常の連続要求で応答・子終了を確認。選択肢が空の時に元の制限外候補を戻さない。
- 根拠　[R7（43行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[T03](tests.md#t03)

<a id="b25"></a>
## B25　Pi の設定異常が不明判定に収まらない

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`integrations/pi/quota-guard.ts:22`](../../integrations/pi/quota-guard.ts#L22),35

設定からの不正な名前で子起動の同期例外が拒否になる。終了要求に応じない子では待ち続ける可能性もある。

- 改善案　有効名・通常ファイル・サイズを検査し、同期失敗と待機期限を同じ不明判定へ変換する。
- 回帰確認と注意点　無効名、遅い代役、正常な停止を比較。確定停止を続行に変えない。
- 根拠　[R11（64行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[O07](operations.md#o07)

<a id="b26"></a>
## B26　Orca の一時許可だけ無効名を受け付ける

重要度 低 ／ P2 ／ 再現 ／ 規模 S 　[`integrations/orca/orca-agent-gate:328`](../../integrations/orca/orca-agent-gate#L328) valid_worker

単一・二重のドットが許可側で有効、起動側では無効。通常の名前エラーで止まらない。

- 改善案　起動・照会・許可・解除で検査を共用する。
- 回帰確認と注意点　無効な2名と有効な複合名を全入口で実行し、拒否時にファイルが変わらないことを確認。
- 根拠　[R5（31行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[M03](documentation.md#m03)

<a id="b27"></a>
## B27　主状態の読取が終わらないと予備を使えない

重要度 中 ／ P2 ／ 静的確認 ／ 規模 M 　[`gate.py:299`](../../src/quotacanvas/gate.py#L299) load_status / [`cli.py:1452`](../../src/quotacanvas/cli.py#L1452)

主状態を種類・容量の制限なしに開き全体を読む。通常と異なる入力では読取が待ち続け、戻り値で判断する予備への切替に進めない可能性がある。実運用での発生は未確認。

- 改善案　読取入口で通常ファイルと許容サイズを確認し、読めない場合は既存の予備選択に返す。差し替え中も上限を守る。
- 回帰確認と注意点　通常・未作成・種類違い・容量境界を代役で比較し、適切な予備の採用と正常な大規模構成の維持を確認。
- 根拠　[R8（48行）](raw/routing.md)、[verify-routing](raw/verify-routing.md)　関連　[B18](bugs.md#b18)、[AR01](architecture.md#ar01)
