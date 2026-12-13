# 自動配備用Editor

初回配備の前に、Provisionerと同じrootless Dockerで次のコマンドをリポジトリのルートから実行する。ビルドコンテキストにはDockerfileだけを渡す。

```sh
docker --host "$DOCKER_HOST" build -t team-editor-standard:4.145.2-r1 - < labs/team-development/Dockerfile.editor-standard
docker --host "$DOCKER_HOST" image inspect --format '{{.Id}}' team-editor-standard:4.145.2-r1
```

`DOCKER_HOST` には配備先のrootless Unix socketを明示する。ビルド元のcode-serverはDockerfileのdigestで固定する。新規配備にローカルのビルド結果を厳密に固定する場合、上で得た完全なイメージIDをProvisioner設定の `standard_editor_image` に指定する。省略時は上記タグを使用する。新規Editorは自動pullしない。既存設定の `editor_image` は旧Editorの完了証跡をLOOKUPするために保持する。

新規Editorのメモリ上限は暫定2 GiB、PID上限は256。12 GiB VMでの既定の予約枠はDBあたり3組で、Editorと192 MiBのCollectorの上限合計は6.5625 GiBとなる。配備前に残り5.4375 GiBでOS、DB、管理サービス、同居環境を収容できるか確認する。既存EditorやUNKNOWNが占有する枠を維持し、既定数の引下げによる自動停止は行わない。

Provisioner設定の `personal_password_network.management_network` には、GatewayとSession Gatewayが共有し、`session-gateway` のaliasが登録された管理ネットワーク名を指定する。省略時は従来の `docker_network` を使う。28478では前者が `ff-e2e-20261212-manager`、後者が `ff-e2e-20261212-editors`。共有TCP Editorの起動・復旧には引き続き後者を使う。

Workspace Trustは初期のRestricted Modeを維持する。コードの作成者と内容を確認できた利用者だけが、対象の作業フォルダーを個別に信頼する。

隔離Chrome試験ではEmmet展開、JavaScript補完、構文診断、自動整形を確認した。信頼解除までのピークは1.86 GiB・162タスク（スレッドを含む）。長時間利用、大規模プロジェクト、複数Editorの同時稼働は未検証。
