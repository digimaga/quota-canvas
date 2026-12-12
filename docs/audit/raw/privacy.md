# プライバシーと障害耐性の追加レビュー

基準は `5b611ee`。追跡済みの契約、実装、テスト定義を静的に照合した。実環境や外部サービスを使った検証は行っていない。行番号は基準コミットのもの。

## 確認した保護

- 診断コマンドは保存済みの結果とローカルの認証有無を読み、固定の種別・時刻・待機情報に絞る。認証元は分類名にし、ローカルサーバー名と生エラーは除く。古い状態形式や秘匿の回帰テスト定義もある。`docs/app-contract.md:463`、`src/quotacanvas/doctor.py:48`、`src/quotacanvas/doctor.py:123`、`src/quotacanvas/doctor.py:158`、`tests/test_doctor.py:311`。
- 検出キャッシュは診断とは別で、表示用の認証元、プラン、窓、失敗理由、各取得時刻を扱う。取得時刻の比較で古い並行処理が新しい結果を置き換えない。再起動監視の状態にはアプリの起動先、プロセス番号、起動時刻、手動終了フラグを保存し、これとは別の目印とメモリ内の時刻で再起動間隔を制限する。`docs/app-contract.md:328`、`src/quotacanvas/providers/__init__.py:166`、`app/Sources/QuotaCanvasApp/AppStateFile.swift:12`、`src/quotacanvas/app_watchdog.py:103`。
- 設定画面と CLI は保存するキーを標準入力で渡す。キーチェーンへの保存は値を引数やエラーに載せず、読み戻して確認する。読み取り失敗の待機は項目単位で、明示削除の入口は別にある。`app/Sources/QuotaCanvasApp/EngineClient.swift:572`、`src/quotacanvas/keychain.py:9`、`src/quotacanvas/keychain.py:116`、`src/quotacanvas/keychain.py:141`。
- Devin のデスクトップ状態 DB は読み取り専用で認証に必要な行だけ参照する。CLI 由来の送信先は HTTPS と許可済みドメインに限る。共通 HTTP クライアントはスキーム・ホスト・ポートが変わるリダイレクトを拒む。`src/quotacanvas/providers/devin.py:84`、`src/quotacanvas/providers/devin.py:118`、`src/quotacanvas/providers/_base.py:147`、`src/quotacanvas/providers/_base.py:187`。
- Muse の WebKit は専用の永続領域を持つ。Python 側の保存形式は取得時刻・状態・抽出した値に限定し、契約では本文と Cookie を保持しない。設定からの削除は進行中の取り込み完了を待つ。`docs/app-contract.md:589`、`app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift:92`、`app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift:125`、`src/quotacanvas/providers/muse.py:608`。
- 外部イベントフックは既定無効。起動時は許可項目だけを標準入力で渡し、親の環境変数と子の出力を引き継がない。台帳はイベントを照合するハッシュと期限を持ち、所有者だけが読み書きできる。`docs/app-contract.md:385`、`docs/app-contract.md:399`、`src/quotacanvas/hooks.py:71`、`src/quotacanvas/hooks.py:242`、`src/quotacanvas/hooks.py:302`、`src/quotacanvas/hooks.py:619`、`tests/test_hooks.py:127`、`tests/test_hooks.py:1100`。
- 権限の境界はログインユーザー。常駐プロセスはユーザー用 LaunchAgent で起動し、イベントフックの子プロセスにも別ユーザーやファイルアクセス制限を設定していない。フックの環境を絞る保護は引き渡す値に適用され、設定で選んだコマンドは実行ユーザーの権限を持つ。`scripts/install-agent.sh:2`、`src/quotacanvas/hooks.py:599`、`src/quotacanvas/hooks.py:619`。
- 利用枠の判定は古い取得結果を判別し、最後の成功値を表示に使い続ける場合も、その値を現在の残量として扱わない。認証更新で起動する CLI は環境変数を許可リストで絞る。`src/quotacanvas/gate.py:278`、`src/quotacanvas/gate.py:1332`、`src/quotacanvas/platform_support/process.py:28`、`src/quotacanvas/providers/claude.py:702`。
- 通知は OS の許可を確認し、再ログイン候補にエラー本文を含めず、追加 API アカウントを候補から除く。OS には通知の題名・本文・イベントキーを渡す。アプリ自身は通知済みキーを最大400件保存し、キーには枠識別子と時刻、リセット権の種別では権利タイトルも入る。`docs/app-contract.md:533`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:15`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:46`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:146`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:195`、`src/quotacanvas/notifications.py:283`、`src/quotacanvas/notifications.py:313`。
- 利用履歴は枠 ID・時刻・使用率・リセット時刻に絞る。観測履歴は既定35日で記録時に整理し、終了期間は枠ごとに最新20件。保留は最大32件で、未保存の場合は再試行する。エクスポートは保存済み履歴から生成し、入力ファイルへの出力を拒む。`docs/app-contract.md:351`、`docs/app-contract.md:565`、`src/quotacanvas/history.py:45`、`src/quotacanvas/history.py:363`、`src/quotacanvas/history.py:417`、`src/quotacanvas/periods.py:222`、`src/quotacanvas/history_export.py:48`。

## 根拠のある改善

### 1. ローカル状態と書き出しのアクセス権（確度 高）

- 共通の原子的書き込みは権限未指定時、新規作成で実行環境の `umask` に従い、更新時は従来の権限を引き継ぐ。状態 JSON、表示画像、最後の成功値、検出キャッシュ、履歴の保留と書き出しが該当する。履歴本体は初回追記でも所有者限定を明示しない。到達できるディレクトリでは他ユーザーに利用時刻・枠名・残量の読み取りを許しうる。実際のアクセス可否は親ディレクトリの権限にも依存する。`src/quotacanvas/atomic.py:10`、`src/quotacanvas/status.py:441`、`src/quotacanvas/lastgood.py:263`、`src/quotacanvas/detect_cache.py:197`、`src/quotacanvas/history.py:389`、`src/quotacanvas/history.py:401`、`src/quotacanvas/history_export.py:115`。
- 判断の入口は状態・履歴の各書き手と書き出し先。内部ファイルは既存フック台帳のように作成時から `0600` にし、履歴の追記と整理にも適用する。ファイルへ書き出す場合の既定は所有者限定とし、共有用途は権限の扱いを仕様で決める。仮の保存先で緩い `umask` と旧来の広い権限を模擬し、初回・置換・追記・読み戻しを確認する。
- 診断ファイルは排他的に作成して既存ファイルを守る。一方、権限は作成時の既定に任せ、書き込み途中で失敗した場合に部分ファイルを削除しない。診断日時や認証の有無も含むため、所有者限定と、失敗時に部分ファイルを残さない新規保存を組み合わせる。途中失敗後に同じ出力名で再試行でき、既存ファイルは保たれることを仮の保存先で確認する。`src/quotacanvas/cli.py:1128`、`tests/test_doctor.py:355`。

### 2. 常駐ログに設定値やローカルパスを出す経路（確度 高）

- 設定の検証エラーには設定パスと入力値を埋め込む箇所があり、常駐の再読み込み失敗時は例外文をそのまま記録する。とくに URL とメトリクスのパスは診断で省いている種類の値。履歴の入出力失敗も例外文を保持し、シェルと GUI の起動経路はいずれも標準出力・標準エラーをファイルへ向ける。`src/quotacanvas/config.py:937`、`src/quotacanvas/config.py:948`、`src/quotacanvas/cli.py:899`、`src/quotacanvas/history.py:339`、`scripts/install-agent.sh:60`、`app/Sources/QuotaCanvasApp/AppEngineAgent.swift:110`。
- 判断の入口は設定再読み込みの警告と永続ログの組み立て。自動運転の警告を操作名と固定のエラー分類に絞り、同じ失敗の連続記録とログファイルの容量・世代に上限を設ける。仮の設定値と仮のパスを含む例外を注入し、前回設定で運転を継続しながらログに両方が出ず、一定量で整理されることを確認する。

### 3. 診断と表示状態でエラーの保存範囲が異なる（確度 高、実際に機密が入るかは未確認）

- `provider_fetches` は公開用の分類を通す一方、同じ JSON の `errors` と残高の `stale_error` は元の文言を保存する。取得失敗時の警告も元の文言を使う。取得側は短い理由にする実装を持つが、保存や記録の入口で固定語彙を強制していない。`src/quotacanvas/status.py:269`、`src/quotacanvas/status.py:290`、`src/quotacanvas/status.py:403`、`src/quotacanvas/cli.py:552`、`src/quotacanvas/providers/_base.py:633`。
- 判断の入口は取得結果から状態・ログへの変換。表示に必要な既知の理由と鮮度を残し、未知の理由は既存の `public_error` に基づく固定文言に落とす。仮の識別子を含む初回失敗と最後の成功値を伴う失敗を注入し、状態・ログに識別子が残らず、画面の失敗表示と通知の判定が保たれることを確認する。

### 4. 現役でないアカウントの利用データが整理されない（確度 高）

- 最後の成功値は取得元 ID ごとに、表示名・枠・残高・リセット権の情報を保存する。設定を読み直しても過去の成功値の集合は整理せず、検出キャッシュも新しい取得に含まれない項目を残す。失敗中に表示を継続するのは現行仕様だが、恒久的に外したアカウントと一時的に取得していないアカウントの区別が保存処理にない。`docs/app-contract.md:328`、`src/quotacanvas/lastgood.py:56`、`src/quotacanvas/lastgood.py:258`、`src/quotacanvas/cli.py:558`、`src/quotacanvas/cli.py:2321`、`src/quotacanvas/detect_cache.py:137`。
- 判断の入口は正常な設定再読み込みと起動時の設定確定。構成から削除した追加アカウントだけをキャッシュから整理する。無効化中の値や履歴に適用する保持方針は仕様に明記する。仮の二つのアカウントで、削除対象だけが再起動後もキャッシュに戻らず、一時障害や設定解析失敗で別アカウントの値を失わないことを確認する。

### 5. Muse の旧キー削除に失敗すると現行セッションの削除も止まる（確度 高）

- 設定画面は専用 WebKit 領域のログインと利用枠ファイルの両方を削除すると説明する。実装は取得の完了を待つが、現在のログインには使わない旧キーの削除に失敗すると、その後の WebKit データと利用枠ファイルの削除へ進まない。`app/Sources/QuotaCanvasApp/Views/ServiceSettingsView.swift:423`、`app/Sources/QuotaCanvasApp/Views/MuseLoginView.swift:105`、`src/quotacanvas/keychain.py:141`。
- 判断の入口は `deleteCredential`。取得との直列化を維持し、独立した後片付けをすべて試み、失敗した項目を利用者に返す。仮のエンジンと WebKit 削除関数で、旧キーの削除だけが失敗し現行の両方は削除される場合と、利用枠ファイルだけが削除できず再実行で回復する場合を確認する。既存の競合テストにも通す。`app/scripts/RegressionTests.swift:1135`。

### 6. 通知失敗の保留が長期化すると保持が増える（確度 高）

- 計画待ちの状態は最大30件だが、配達失敗の候補とエラーは別の辞書に入り、受理・破棄まで件数や経過時間で整理されない。新しいキーの配達が続けて失敗すると、本文と OS のエラー文がプロセス内に蓄積する。計画側も先頭の解釈が恒久的に失敗すると、後続はその読み取りで処理されない。`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:21`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:73`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:97`、`app/Sources/QuotaCanvasApp/NotificationCoordinator.swift:176`。
- 判断の入口は計画と配達を管理する `NotificationCoordinator`。候補に有効期限・件数上限を設け、対応するエラーも同時に整理する。計画では一時失敗の順序付き再試行を維持し、形式が不正と確定した読取結果の扱いを定める。注入した時刻と連続失敗で保持上限、期限内の再配達、古いイベントが回復時に通知されないことを確認する。`app/scripts/RegressionTests.swift:793`。
- 通知済みキーに権利タイトルを平文で残す必要はない。キーの生成箇所で文字列の照合に必要なハッシュに置き換え、移行時は旧キーも受け付ける。仮の異なるタイトルで別イベントを識別でき、旧キーで受理済みの通知も再送されないことを確認する。`src/quotacanvas/notifications.py:313`。

### 7. セッション開始フックが AI セッションに渡す情報の範囲（確度 高）

- このフックはイベント通知用の外部フックとは別の入口。CLI 自身は利用枠を取得しに行かず、AI セッションへ渡す `additionalContext` に残量やローカル稼働数を含む判定行と、設定の `invoke`・`note` を含むモデル台帳を入れる。古い状態でもモデル台帳を付加するため、判定できない旨だけを渡すという説明ともずれる。セッションを受け取る側での送信・保持は今回確認していない。`plugins/quota-canvas-routing/README.md:7`、`README.ja.md:373`、`src/quotacanvas/cli.py:1621`、`src/quotacanvas/gate.py:1523`、`src/quotacanvas/gate.py:1550`。
- 判断の入口は `_cmd_routing_hook` の文脈生成。既定で判定に必要な識別子と判定値に絞り、詳細な利用数や自由記述を後続のセッションに渡す場合の目的と設定方法を明記する。仮の備考と仮のローカル稼働数を設定し、新鮮・古い・無効の各状態の JSON と通常の `routing line` を確認する。

### 8. 手動終了フラグの保存失敗が利用者に伝わらない（確度 高）

- 手動終了では自動起動しない仕様だが、アプリは終了状態の保存失敗を無視する。その時点で以前の `user_quit=false` が残れば、監視側はアプリが消えた後に再起動対象と判断する。監視側が起動先の候補に求める条件は `.app` のディレクトリであることなので、状態の所有者限定を徹底し、起動前にアプリ識別子も照合する余地がある。`docs/app-contract.md:13`、`app/Sources/QuotaCanvasApp/AppStateFile.swift:23`、`app/Sources/QuotaCanvasApp/AppStateFile.swift:53`、`src/quotacanvas/app_watchdog.py:86`、`src/quotacanvas/app_watchdog.py:99`。
- 判断の入口はアプリの終了処理と監視側の起動直前。書き込み結果を終了処理に返し、手動終了を保存できない場合に通常終了扱いを続けるか利用者に伝える。仮の書き込み失敗、正規のアプリ識別子、別の識別子で、自動起動の呼び出しだけを代替して確認する。

### 9. ローカル取得のキー送信と平文 HTTP の組み合わせ（確度 高）

- ローカルサーバーの設定は HTTP と HTTPS の両方を許し、キーが見つかると両方の認証ヘッダーを設定する。送信先が別のホストへ変わるリダイレクトは拒むが、最初の設定先が HTTP のときは、この組み合わせを拒む判定がない。`config.example.toml:302`、`src/quotacanvas/config.py:985`、`src/quotacanvas/providers/local.py:167`、`src/quotacanvas/providers/local.py:213`。
- 判断の入口は `fetch_one` のリクエスト構築前。キーなしの HTTP を保ち、キー付きで別ホストへ接続する場合は HTTPS を既定にする。同じ端末で完結する HTTP を認める範囲と、既存の LAN 利用への移行方法を仕様で決める。仮の HTTP クライアントで、キー付きの非暗号化接続が既定で開かれず、HTTPS とキーなしの既存設定が利用できることを確認する。
