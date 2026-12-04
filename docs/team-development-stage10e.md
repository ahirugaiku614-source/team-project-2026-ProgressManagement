# Stage 10-E：実機配置ブロッカーの限定修正

## 変更

1. compose.yaml、stage10.yaml、stage10c.yamlのtmpfs指定を、各mountにつき1つの引用済み文字列に修正した。容量・rw/noexec/nosuid/nodevは変更していない。
2. prepare/connected両nginx templateにfastcgi/uwsgi/scgi一時領域を追加し、すべて既存/tmp tmpfs配下へ向けた。非root・read-only・cap_drop ALLを維持した。
3. stage10d.yamlだけでsession-gateway commandを上書きし、実際の生成・設置ファイルsocket-gateway.jsonを読み込むようにした。stage10.yaml単独の既存settings.json契約は変更していない。
4. 実Compose JSON化で、後段stage10c.yamlのA/B group_add再追加がmerge後の重複となり、Compose 5.5.0で拒否されることを確認した。後段の冗長指定だけを削除し、stage10.yamlから両groupを継承した。権限を増やしていない。

backend/app、backend/tests、DBモデル・移行、認証・provider、frontend実装・build設定・lock、backend build入力は変更していない。既存mode 666拒否・Landlock・UID/GID・通常Firebase認証・通常provider拒否も変更していない。

## 検証

配置ツールの既存20件と新規5件、計 **25 PASS / 0 FAIL / 0 ERROR / 0 SKIP**。

- PyYAMLで全Stage 10 YAMLを実際に解析し、未引用flow形式が複数要素になる負例も確認。
- ローカルDocker Compose 5.5.0のconfig --format jsonを、秘密設定/.envを読まない合成値で実行。daemonの起動・コンテナ作成はしない。
- merge後のtmpfsの要素数・全flags・容量、read-only・cap_drop・nonroot・network隔離・groupの重複排除を検証。
- 生成器からprepare/connected両nginx設定を作り、5種類のtemp pathを照合。
- 実installerをWindowsの一時領域で動かし、生成先→owner設定要求→ComposeのRO mount→commandの読み込み先→SocketGateway schemaの対応を検証。Linux専用mode/O_NOFOLLOW/chown/auditは明示fixtureに分離し、この試験をLinux権限保証とは扱わない。

最初の新規試験では、backend tmpfsの期待値を誤って64mとした1 FAILと、WindowsにO_NOFOLLOWがないfixtureの1 ERRORを確認した。元の実定義128mを保持する期待値と、WindowsのOS属性fixtureを修正した。製品の容量や安全条件を試験へ合わせて変更していない。

ローカルDocker daemonの読み取り確認では利用可能だったが、固定済みnginx imageは0件だった。未知のimageを取得・起動せず、実imageによるnginx -tは未実施としてUbuntuへ引き継ぐ。過去の全バックエンド・フロントエンド回帰結果は再利用し、配置外の全試験は繰り返していない。

## 再開・再利用

正本手順書はdocs/stage10d-handoff.md。更新版ZIPはstage10e-release-01.zipで、commit確定後に203ソースファイルの一覧・バイトSHA・Git blobを検証する。実commitと転送照合は付属release JSONと作業報告へ記録する。

既存backend imageのbuild入力とfrontend入力は同一なので、receipt・image ID・実ソース等の対応を確認できれば再build不要。新sourceのCompose/templatesを使い、既存native成果物・秘密設定・layoutは用途・状態・権限まで照合して条件付き再利用する。0700監査のDAC_READ_SEARCHはRO mountの短命監査だけ、CHOWN/DAC_OVERRIDEは新規設定設置の短命処理だけで、常駐サービスへは追加しない。

全サービス未起動というUbuntu側報告に従い、db単体起動・移行・fixtureから再開する。旧source/runtime/秘密設定へ上書きせず、新しいpublic override envで今回のツールとphase設定を指定する。prepare/connected両nginx -t、保存後mode、A/B分離、WebSocket失効、実PostgreSQL/Git競合、ブラウザー通し操作は未検証であり、次のUbuntu担当AIの工程である。

A2未完了、B1未承認、SSH255原因分類Hを維持する。
