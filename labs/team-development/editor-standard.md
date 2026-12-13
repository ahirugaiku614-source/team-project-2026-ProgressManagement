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
チーム削除用のProvisioner設定 `team_cleanup_management_containers` には、workspaceなどの親ディレクトリをmountする管理コンテナの完全な固定IDを、起動契約を確認して登録する。停止・保全中のコンテナも照合対象となる。対象自身のディレクトリやその配下をmountする別コンテナがある場合、削除は保留される。管理コンテナの交換時は固定IDを再確認する。UNKNOWNや旧契約を照合できない場合は証跡と予約を保持する。
28478のTask8・9のCollectorは `/run/collector/collect.sock` を永続bind mountに作成する。通常停止でもパスが残り、既存パスを検出すると次回起動を拒否する。容量確保の一時休止はEditorだけを対象とし、Collectorは稼働を維持する。
