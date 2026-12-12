# 構造と依存の計測

基準コミットの追跡一覧で Python の構文木を作り、内部の import 文をパッケージに対して解決した。関数内・型検査用・再公開を含め、重複と自分自身への辺を除く。動的に組み立てる import、外部からの呼出回数、実行時の依存の強さは測らない。

- src 以下の Python 54 モジュール、静的な内部参照 214 本。直接参照先は CLI が28、取得レジストリが18、状態生成と Claude 取得が各10。参照先の数は複雑さの手掛かりで、単独では欠陥としない。
- 相互にたどれる集合は config、gate、providers、providers.claude、providers.codex、providers.grok、providers.local、refresh、status の9モジュール。例えば providers.claude:839 → refresh:18 → status:23 → providers の登録という参照がある。config:864 と gate:45 などに遅延読込と型検査専用の辺があるため、起動不能の循環とは判定しない。
- 行数は定義の開始から終了までのコメントと空行を含む。cli.main 498行、render._draw_service_card 332行、config.format_toml 297行、render._draw_small_panel 217行、gate.evaluate 216行、config._build 215行、pacing.compute_pace 184行。変更の理由と境界テストがある箇所から整理する。
- 登録表は providers/__init__.py:49 と config.py:39 で13の標準サービスを列挙し、ローカルサーバーは構成名ごとに追加する。APIキー式の追加アカウントは accounts.py で対象を制限する。すべてを同じ認証方式にする根拠はない。
- 既存の監査台帳と管理番号は、基準版の全追跡パス・main 履歴の docs/audit、ledger、roadmap 該当パスに見つからなかった。test_review_* は回帰テストである。今回の初版以外の個人用メモ・未追跡ファイルや他の作業ツリーを調査対象にしていない。
