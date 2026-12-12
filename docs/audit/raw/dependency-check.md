# 依存関係と公表情報の照合

2026-12-12 に開発用仮想環境の配布メタデータ、`pyproject.toml:1–25`、`app/scripts/build.sh:60–120`、公開情報を照合した。ローカルの依存一覧そのものを照合サービスに送っていない。実機配布物の中身は未確認。

| 対象 | 確認結果と判断 |
| --- | --- |
| turzx 0.5.0 | Python 3.11以上。セットアップ時に setuptools 68以上と wheel を利用。SwiftPM は外部パッケージ宣言なし。画像生成とUSBアクセスが主な外部依存で、取得のHTTPやファイル処理は主に標準機能。 |
| turingscreencli 0.1.0 | 依存指定と導入済みのVCS記録がともに `ffc652ab7fa421ff57e7a2bf67c20bfccb884784`。MIT。pyusb、Pillow、pycryptodome が必要。プロトコル実装の置換には機器確認が必要で、重複宣言だけを理由に外せない。[公開状況](https://github.com/phstudy/turing-smart-screen-cli/security)では公開アドバイザリを確認できず。 |
| Pillow 13.0.0 | 導入版の表記は MIT-CMU。下限9.0.0は既知の修正前の版も許す。[TIFFの修正情報](https://github.com/python-pillow/Pillow/security/advisories/GHSA-c6hw-5grf-ff96) と [複数フレームの修正情報](https://github.com/python-pillow/Pillow/security/advisories/GHSA-v9pv-5gc8-w2m6) はいずれも修正版を13.0.0とする。確認環境は該当する旧版ではない。`src/turzx/screen.py:88` はパス入力で画像を開くが、通常の常駐描画はメモリ画像で、現行処理が複数フレームを順に読む根拠はない。[非推奨一覧](https://pillow.readthedocs.io/en/stable/deprecations.html#image-getdata) と実行警告を照合。 |
| PyUSB 1.3.1 | 下限1.2.1。端末接続とプロトコルの両方が利用。[ライセンス](https://github.com/pyusb/pyusb/blob/master/LICENSE) と [公表ページ](https://github.com/pyusb/pyusb/security) を確認。掲載されたアドバイザリは見つからなかった。機器接続は未実施。 |
| PyCryptodome 4.2.0 | 間接依存。導入版の表記は BSD-2-Clause AND Unlicense AND MIT。下限3.15.0は [3.19.1未満に関する情報](https://github.com/advisories/GHSA-j225-cvw7-qrx7) の範囲も許す。導入版はその範囲外。該当する暗号処理が実際に使われるかは未検証。 |
| 同梱環境 | 配布スクリプトは Python 3.13.17 と libusb 1.0.30 の元資料をハッシュで照合する。開発用 Python 3.14.7 と区別する。libusb は [同版の COPYING](https://raw.githubusercontent.com/libusb/libusb/v1.0.30/COPYING) が LGPL 2.1。[公表ページ](https://github.com/libusb/libusb/security) には掲載なし。配布前に実際の同梱物と告知・ライセンス資料の対応を確認する。 |

上表は公表例と特定の入口を確認したもの。すべてのCVE、OSやネイティブの間接依存、全版、配布パッケージの告知や法的適合、今後の保守継続まで判定していない。インストール可能な版の範囲と実際に導入済みの版を分け、配布物を作るときに解決結果を検査する。新しい版の存在だけでは更新理由にしない。
