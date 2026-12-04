# Stage 10-E更新：合成認証を用いた実機MVPの引き渡し

## 2026-11-30：native作業基準取得のP1修正版を使う場合

新しい正式成果物は `stage11p1-release-01.zip`、付属記録は `stage11p1-release-01.json`。
今回の再開点・再利用判定・停止条件は、同梱 `docs/team-development-stage11-p1.md` を先に読む。
以下のStage10Eの説明・ファイル名は旧リリースの記録として保持する。旧ZIPを上書きしない。
新成果物は確定commitのGit blobと全対象ファイルを照合する。PR #23の登録・統合変更は含めない。

この手順の展開・配置・起動はUbuntu担当AIが別途承認後に実行する。Codexの引き渡し作業はcommit・push・新規受信領域への転送までで、サービスを起動しない。実施したcommitと転送ハッシュは付属の `stage10e-release-01.json` と作業報告を参照する。runcは合成専用であり、実利用者へ公開しない。PR #21・#23、既存A/Bデモ、旧volume、旧DB data、旧source、旧layoutを削除・上書きしない。

## 入口と信頼境界

- 通常入口 `app.main:app` はFirebase初期化を維持する。通常起動から合成認証へのfallbackはない。
- 合成実機入口は `app.synthetic_asgi:app`。Linux非root、明示承認、専用PostgreSQL名、専用fixture marker、管理UID所有のprivate設定をすべて要求する。Firebaseが既に読み込まれていても拒否する。
- 共通の製品routeは `app/application_routes.py` に一度だけ定義する。認証以外の認可、DB、Git、固定スナップショット、レビュー、承認、統合を置換しない。
- `synthetic_auth.py` はA/B別PBKDF2資格情報、サーバー生成opaque token、digestだけのSQLite保存、15分期限、永続的失効、試行制限を実装する。UID入力を資格情報にしない。
- 編集セッションは `synthetic_application.bound_sessions` でログイン台帳へ結合する。ログアウト・期限切れ後はcookieによる新規接続と継続WebSocketのgate照会も拒否する。DB上の所属・担当・作業基準・失効・方式の検証も維持する。dirty=falseは生成しない。
- 合成画面は `frontend/stage10d-native.html`。実APIへ接続する。既存のmemory APIデモとは別buildであり、Firebase SDK、API偽装、失敗時の架空データは使わない。
- code-server 4.145.2の既定Cookie名は、[対象版の公式ソース](https://github.com/coder/code-server/blob/v4.145.2/src/common/http.ts)で確認した `code-server-session`。今回の生成設定ではcookie-suffixを付けない。WebSocket gatewayはこの名前だけを転送し、管理側のwork_editor Cookieを転送対象にしない。実接続の成功は別途ブラウザー試験で確認する。

## 成果物とcommitの対応

今回の正式ZIPは `frontend/artifacts/stage10e-release-01.zip`。以前のStage 10-D成果物は保全し、既存sourceへは上書きしない。正式ZIPはcommit後に生成し、203ソースファイルすべてを確定commitと照合する。`stage10-manifest.json` は全ファイルのバイトSHA-256、Git属性と明示的なcore.autocrlf=trueで正規化したblob ID、対象HEAD、`COMMITTED` 状態を持つ。WindowsとLinuxの改行設定差を照合時に吸収する。

Windowsで確定commitから正式ZIPを作り、信頼済みのローカルGitで次を実行する。ZIP自身に書かれたcommit IDを信用して比較先を選ばない。照合結果・対象commit・ZIPのSHA-256は付属のrelease JSONへ記録する。JSON自体は署名ではなく、既存SSHホスト鍵の厳格照合で保護された転送と、作業報告の値も照合する。

```sh
python3 labs/team-development/verify_handoff_commit.py \
  --archive NEW_ARCHIVE --repository TRUSTED_LOCAL_REPOSITORY --trusted-commit APPROVED_FULL_COMMIT
```

全対象ファイルのハッシュとGit blobが指定commitに一致した場合だけ `COMMIT_MATCH` となる。転送承認後、既存SSHホスト鍵の厳格照合、接続・実行期限、新規受信領域、転送前後のSHA-256比較を使う。失敗時の自動再送は禁止。展開は同梱 `unpack_handoff.py` で**不存在の新規先**へ行う。旧173ファイルの展開先は上書きしない。

Ubuntuでは、まず受信したZIP・手順書・展開器・manifestのSHA-256を作業報告／release JSONと照合する。ZIPの `stage10-manifest.json` と別送manifestが同一であることも確認する。その後だけ次を実行する。信頼済みGitがUbuntuにもある場合は、上記commit照合も実行できる。ない場合もWindowsで実施済みの201件照合結果と認証済み転送を確認し、commit IDだけを信頼根拠にしない。

```sh
python3 unpack_handoff.py --archive stage10e-release-01.zip --destination NEW_NONEXISTENT_STAGE10E_SOURCE
```

展開後の `docs/stage10d-handoff.md` が正本である。新規source内の配置ツールを使用し、以前のsourceへコピーしない。

## Stage 10-E：既存準備を維持した再開点

共有された現在のsourceは `/home/linux/stage10d-source-20261128-6d5150a713c9`、layoutは `/home/linux/stage10d-isolated-20261129`、runtimeは `/home/linux/stage10d-runtime-20261129`。全サービス未起動、DB移行・fixture・prepare/connected設定設置は未実施という報告である。これらをCodexが再検証したとは扱わない。

今回の差分はCompose、nginx template、配置契約試験、文書だけで、backendアプリ・移行SQL・backend/tests・requirements・Dockerfile・Docker除外規則・frontend入力は変更していない。release JSONにも旧commitとのbuild入力比較を記録する。**commitが変わっただけで再build・再初期化しない。**

| 既存成果 | 再利用の条件 | 不一致・不明の場合 |
| --- | --- | --- |
| backend image `sha256:8ce7e4d8c52aa405b1934576379800ccfc8d4a5a991784c53ae3f1f5f58d625e` | `backend-build-receipt.json`の終了0とinspect ID一致を確認し、固定base・requirements・Dockerfile・全COPY入力が旧commitと同一。下記のimage内ソース比較も成功 | 旧image/receiptは保持し、新しいreceipt名で正常buildする |
| 取得済みcode-server/PostgreSQL/nginx image | 保存した固定RepoDigest・版・アーキテクチャとinspectが一致。可変タグに戻さない | 未確認のimageで起動しない |
| native frontend成果物 | frontend/src、package/lock、HTML、native Vite設定が同一。旧buildのHTMLから参照するassetが存在し、成果物の記録と一致 | 別出力先へ再build。旧成果物を削除しない |
| layout37領域 | rootless map・37メタデータに加え、作成記録・用途・実際の残存状態が整合。作業rootは未初期化、phase設定親は不存在 | メタデータ一致だけで再利用せず、新規layoutを選ぶ |
| 鍵・台帳・TLS・DB secret | 正しい役割UID/GID・private mode・通常ファイル・単一リンク、用途別鍵の対が一致、台帳schemaと受付状態が想定どおり。TLS鍵/証明書の対・SAN・有効期限、DB secretの対応も確認。値・鍵digestは表示しない | 上書き・再provisionしない。原因確認後、必要な用途だけ新規領域で準備する |
| runtime/stage10d.env | schema、実ID、owner、mount、image、phaseパスを確認。元の秘密設定はそのまま保持 | 公開パスだけの新規override envを作り、元ファイルを編集しない |
| 空network `stage10d-synthetic-mvp_manager` | internal=true、同じCompose project/networkラベル、接続先0件、想定設定と一致 | 削除・pruneせず停止して調査。必要なら別project名で新規networkを使う |

image再利用時は、既存imageを非root・read-only・networkなしの短命検査コンテナで確認できる。`NEW_SOURCE`は今回の新規展開先。比較用backendディレクトリは展開器が作った公開ソースだけで、秘密設定をmountしない。以下は製品サーバーや利用者コードを実行しない。

```sh
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --user "$MANAGER_UID:$MANAGER_GID" \
  --mount type=bind,src="$NEW_SOURCE/backend",dst=/expected,readonly \
  "$TEAM_BACKEND_IMAGE" python -B -c '
from pathlib import Path
import hashlib,json
root=Path("/expected")
files=[root/"requirements.txt"]
for part in ("app","migrations","tests"):
    files += [p for p in (root/part).rglob("*") if p.is_file()]
assert files
for path in files:
    actual=Path("/app")/path.relative_to(root)
    assert actual.is_file() and not actual.is_symlink()
    assert hashlib.sha256(path.read_bytes()).digest()==hashlib.sha256(actual.read_bytes()).digest()
print(json.dumps({"status":"IMAGE_SOURCES_MATCH","files":len(files)}))'
```

`TEAM_FRONTEND_DIST`は再利用を確認した旧native成果物のパスを保持する。新sourceには生成assetを梱包していないので、新sourceへ機械的に全パスを置き換えない。`TOOLS`と`STAGE10_TOOL_ROOT`は新sourceの `labs/team-development` に切り替え、nginx/Composeは必ず今回のものを読む。

`PRIVATE_ENV`は保持済みstage10d.envを指す。次の公開パスだけを新規0600の `PUBLIC_OVERRIDE` に記録する。prepare/connectedで別ファイルとし、既存ファイルにはリダイレクトしない。秘密値・鍵・DB URLはコピーしない。`TOOLS="$NEW_SOURCE/labs/team-development"` はshell側でも設定する。

| override変数 | prepare | connected |
| --- | --- | --- |
| STAGE10_TOOL_ROOT | 新source/labs/team-development | 同左 |
| WORKSPACE_BACKEND_SETTINGS | layout/manager/config/stage10d-prepare | layout/manager/config/stage10d-connected |
| WORKSPACE_A_SETTINGS / WORKSPACE_B_SETTINGS | layout/aまたはb/config/stage10d-prepare | layout/aまたはb/config/stage10d-connected |
| TEAM_GATEWAY_CONFIG | layout/gateway/config/stage10d-prepare/nginx.conf | layout/gateway/config/stage10d-connected/nginx.conf |
| EDITOR_SOCKET_GATEWAY_SETTINGS | まだ起動しない | layout/gateway/config/stage10d-connected |
| COLLECTOR_A_SETTINGS / COLLECTOR_B_SETTINGS | まだ起動しない | layout/aまたはb/collector-config/stage10d-connected |
| MEMBER_A_CONFIG / MEMBER_B_CONFIG | まだ起動しない | layout/aまたはb/editor-config/stage10d-connected |
| MEMBER_A_WORKSPACE / MEMBER_B_WORKSPACE | member/collectorは起動しない | layout/aまたはb/root/w-実際のworkspace UUID |

表のlayoutは保持済みLAYOUTの絶対パスへ置き換える。workspace UUIDは認可済みbasis exportだけから採用する。owner・modeと内容を照合できた旧鍵・台帳・TLS・DB secretのパス、およびfrontend成果物は元envから継承し、無条件に新sourceへ書き換えない。

再開順序は、成果物照合・新規展開 → 再利用監査 → 新しいpublic override env作成 → Compose JSON実値確認 → **dbだけ起動** → 001～011とfixture → prepare設定生成/設置 → prepare nginx -t → 初期化worker/API/gateway起動 → A/Bの作業環境準備 → basis export/connected設定設置 → connected nginx -t → session-gateway/collector/code-server起動 → ブラウザー通し試験とする。未実施のDB移行・fixtureを飛ばしてAPIを起動しない。旧成功済み検証は入力・image・設定の対応を確認して再利用し、認証・mount・保存mode・WebSocket失効と実DB/Git競合を優先して再検証する。

### 0700監査と最小capability

rootless内UID0でも、別のUID所有の0700親を通常の検索権限では通過できないため、読取り監査に `DAC_READ_SEARCH` が必要になる。[Linux capabilitiesマニュアル](https://man7.org/linux/man-pages/man7/capabilities.7.html)のとおり、これは読取り・directory検索を許可する。書込みを伴う `DAC_OVERRIDE` と区別する。

```sh
docker run --rm --network none --read-only --user 0:0 --cap-drop ALL --cap-add DAC_READ_SEARCH \
  --security-opt no-new-privileges:true \
  --mount type=bind,src="$LAYOUT",dst=/stage10,readonly \
  --mount type=bind,src="$TOOLS",dst=/tools,readonly \
  "$TEAM_BACKEND_IMAGE" python -B /tools/audit_layout.py --root /stage10
```

このcapabilityは監査専用の短命コンテナだけに付ける。mountもROにし、network・Docker socket・追加の秘密領域は渡さない。常駐backend/worker/nginx/session-gatewayには追加しない。新規設定を設置する別の短命処理だけは、従来どおりCHOWN/DAC_OVERRIDEで新規ファイルを作る。既存秘密ファイルのchmod/chown・上書きは行わない。

### JSON実値とnginx -tのゲート

`C config --quiet`だけでは完了としない。`C`は後述の4ファイル・2 envファイルを固定する関数。設定全文をログや通常ファイルへ出さず、次でtmpfsだけを検査する。

```sh
C config --format json | python3 -c '
import json,sys
services=json.load(sys.stdin)["services"]
for name,service in services.items():
    if "tmpfs" not in service: continue
    value=service["tmpfs"]
    assert len(value)==1 and value[0].startswith("/tmp:rw,noexec,nosuid,nodev,size=")
    print(name,value)
command=services["session-gateway"]["command"]
assert command[command.index("--settings")+1]=="/run/workspace-config/socket-gateway.json"'
```

backendのtmpfsは元の128m、DBは64m、初期化worker各32m、collector各16m、editor各64m、nginx16mを維持する。A/B接続groupはstage10.yamlから1回だけ継承する。session-gatewayの `EDITOR_SOCKET_GATEWAY_SETTINGS` は `gateway/config/stage10d-connected` 親を指し、そこに設置された `socket-gateway.json` をRO mount経由で読む。JSON schema・owner/GID・0600/0700・読取り境界は維持する。

prepare/connectedの各設定設置後に、対応する `TEAM_GATEWAY_CONFIG` で次を実行する。固定nginx image・非root・RO root・最小/tmp tmpfsという実際の制約下で試す。名前解決用hostsは構文検査専用loopbackであり、製品サービスに接続しない。

```sh
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --user "$GATEWAY_UID:$GATEWAY_GID" --tmpfs "/tmp:rw,noexec,nosuid,nodev,size=16m" \
  --add-host backend:127.0.0.1 --add-host member-a:127.0.0.1 \
  --add-host member-b:127.0.0.1 --add-host session-gateway:127.0.0.1 \
  --mount type=bind,src="$TEAM_GATEWAY_CONFIG",dst=/etc/nginx/nginx.conf,readonly \
  --mount type=bind,src="$TEAM_GATEWAY_TLS",dst=/run/tls,readonly \
  --entrypoint nginx "$STAGE10_GATEWAY_IMAGE" -t -c /etc/nginx/nginx.conf
```

両方の終了0を要求する。今回Windowsには固定nginx imageがなく、この実image検査は未実施。JSONとtemplateの試験だけでLinux成功と報告しない。

## 既存Linux環境の取り扱い

共有済みの174 PASS／1 SKIP、実Landlock・UDS・SO_PEERCRED・HMAC v2、PostgreSQL 001～011成功は前工程の証拠であり、今回の新入口の成功ではない。

旧layout 37領域は、rootless準備namespace内で `audit_layout.py --root /stage10` を実行して所有者・mode・リンクを読み取り確認できる。成功表示は `METADATA_MATCH_ONLY` で、再利用許可ではない。旧鍵・台帳・DB marker・Git・設定の由来が不明、部分初期化あり、設定が既存の場合は、新しいlayoutと新しい合成DB/Git/vaultを選ぶ。旧領域を空にしたり修復したりしない。

停止済み既存PostgreSQLのdataは保持する。既存DBにfixtureを追記しない。fixtureは空の専用DBだけに作る。新規DBを同じ承認済み合成PostgreSQLインスタンスに作るか、新規data領域のインスタンスを使うかは、環境側で承認して記録する。

rootless mapはnamespace 0→host1000、1→host100000から65536個。非zero namespace UIDのhost値は `99999 + namespace_UID`。A/B/manager/gateway/dbは異なるUID/GIDを割り当てる。DBのメンバーIDとは別。既存volumeのchmod/chownは禁止する。

## imageとbuild完了

- code-server: `codercom/code-server:4.145.2@sha256:aaad9c5f5ecb70713188e8466060f186b08bd328cd3e1bcffc4a2a2dca33c14b`
- PostgreSQL: `postgres:16.16-alpine@sha256:9d9e487c1bd6413c52ccb3c02f46c8e37fa1e1d1a32a84519eb4e68d0ad1da30`
- backend base: 管理者が取得・確認した `python:3.11-slim...@sha256:...` を必須引数にする。確認できていないdigestは捏造しない。
- gateway: 管理者が承認したnginxの固定RepoDigestを `STAGE10_GATEWAY_IMAGE` と `TEAM_GATEWAY_IMAGE` に同じ値で指定する。TLS、auth_request module、非root起動対応を確認する。未確認の可変タグで起動しない。

```sh
python3 labs/team-development/build_image.py --base "$PINNED_PYTHON_BASE" --receipt "$NEW_BUILD_RECEIPT"
```

`Dockerfile.stage10d` を使用し、build終了0、新規iidfile、image inspect一致が揃って初めて成功。出力image IDを `TEAM_BACKEND_IMAGE` に固定する。以前のimageが存在しても、export時 `context canceled` は成功ではない。旧imageを削除しない。build失敗時の生ログを共有せず、秘密値を除いた原因を確認する。

## 配置・起動の実行順序

以下のコマンドは承認済みの新規合成領域にだけ適用する。`docs/stage10c-handoff.md` のrootless準備、用途別鍵の分離・配送、UDS、TLS、台帳provision、マイグレーション、RO mount手順を再利用する。製品コードの手編集は不要。設定生成器の出力を使い、旧説明用複合JSONをASGIへ直接渡さない。

1. 新規sourceを検証・展開し、`npm ci`（必要時）と `npm run build:native` を実行する。公開mountは `frontend/artifacts/stage10d-native`。通常 `dist` やmemoryデモを混在させない。
2. 新規／再利用承認済みlayoutのmetadataを照合する。新規の合成auth vault（manager UID所有0700）と設定bundle領域を別に確保する。用途別鍵と各SQLite台帳は既存 `provision_private.py` で不存在先にだけ作る。workerとmanagerへ配送する同用途の鍵の一致を値を出さず照合する。初期化・収集・応答・認可・A/Bの用途を共有しない。
3. 新規合成PostgreSQLへ001～011を順番に適用する。専用DB名は `stage10_synthetic_...`、コンテナ内host名は `db` または `stage10-db`。DB資格情報はmanager/dbだけに渡し、環境全体やCompose展開全文をログへ出さない。
4. manager UIDで、DBと新規Git rootをmountした一回限りの管理コンテナから実行する。vault内にADMITTEDが残ったら再実行しない。

   ```sh
   STAGE10_SYNTHETIC_APPROVED=1 python -B -m app.synthetic_fixture \
     --private-directory /run/synthetic-auth --git-root /var/lib/team-projects
   ```

   `accounts.json`（hash）、`auth.sqlite`、`fixture.json`、管理者だけが読む `operator-credentials.json` を0600で作る。A/BのUser、Team、Project、担当Task、登録対象、共有Git基準を作る。専用marker表が1個追加されるため、通常22表から合成fixture環境では23表となる。通常DB用マイグレーションの変更ではない。元のDBに行があれば拒否する。
5. rootless内の5役割のUIDを記録したprivate `ids.json` を作る。以下の生成器を明示承認フラグ付きで実行する。秘密値・設定全文を表示しない。

   ```sh
   STAGE10_SYNTHETIC_APPROVED=1 PYTHONPATH=/app python -B /tools/native_settings.py \
     --fixture /run/synthetic-auth/fixture.json --ids /run/private/ids.json --output /run/private/bundle-prepare
   ```

   初期化前のbundleはeditor経路を持たない準備用nginxと、正しいASGI schemaを生成する。`install_native_configs.py --layout /stage10 --bundle /bundle --phase prepare` をrootless準備namespaceで実行すると、新規 `stage10d-prepare` 設定親だけに設置する。読み取り・新規ファイル所有者設定に必要なCHOWN/DAC_OVERRIDEだけをこの一回限りの準備コンテナへ付与し、常駐サービスには付与しない。既存先があれば拒否する。
6. Composeは `compose.yaml` → `stage10.yaml` → `stage10c.yaml` → `stage10d.yaml` の順。Compose 2.24.4以上が必要。`!override` でbackendのFirebase credential mountを除去する。baseファイルの補間に必要な `TEAM_FIREBASE_CREDENTIAL_FILE` には非実在の拒否用sentinel `/REFUSED-NO-FIREBASE` を指定する。**最終構成にこのmountが残る場合は起動しない**。`docker compose ... config --quiet` で構文を確認し、資格情報を伏せたmount・image・port・userだけを別途確認する。
7. 各設定変数は生成された親を指定する。準備時は `WORKSPACE_BACKEND_SETTINGS=.../manager/config/stage10d-prepare`、workspace A/B settingsは各 `config/stage10d-prepare`、gateway configは `gateway/config/stage10d-prepare/nginx.conf`。`SYNTHETIC_AUTH_ROOT` はvault。`TEAM_TLS_PORT=28443`、originは **`https://localhost:28443`** に統一する。TLSは新規テスト証明書、ブラウザーでfingerprintを確認してこのoriginだけを信頼する。A/Bの本製品認証とcode-serverの個別passwordは別用途。
8. 初期化前はdb・workspace-a/b・backend・gatewayだけを明示起動する。Compose変数の未初期化workspace欄は新規専用rootのplaceholderとし、member/collector/session-gatewayを起動しない。公開はloopback TLS gatewayだけ。ブラウザーでA/Bそれぞれログインし、自分の担当Taskから「作業環境を準備」を実行する。
9. managerの一回限りの管理コンテナで、準備済みbasisを**読取り専用**で出力する。

   ```sh
   STAGE10_SYNTHETIC_APPROVED=1 python -B -m app.synthetic_bases \
     --fixture /run/synthetic-auth/fixture.json --output /run/synthetic-auth/bases.json
   STAGE10_SYNTHETIC_APPROVED=1 PYTHONPATH=/app python -B /tools/native_settings.py \
     --fixture /run/synthetic-auth/fixture.json --ids /run/private/ids.json \
     --bases /run/synthetic-auth/bases.json --output /run/private/bundle-connected
   ```

10. `install_native_configs.py ... --phase connected` で新規 `stage10d-connected` 親へ設置する。設定mount先をconnected親に変更し、新構成のbackend/gatewayだけを対象限定で止めて再作成する。これはLinux側の別途承認後の操作であり、旧A/Bは操作しない。workspace設定の内容は同じでも旧設定ファイルを上書きしない。
11. `MEMBER_A_WORKSPACE=$NEWROOT/a/root/w-<Aのworkspace UUID>`、Bも同様。UUIDはDB exportから採用し、パス存在・owner・mode・リンク・mount IDを確認する。w-UUIDだけをeditorへRW、collectorへRO。collector親root、Git、DB、Docker socket、鍵・台帳はeditorへ渡さない。
12. collector A/B、session-gateway、member A/Bを明示起動する。全起動・停止コマンドに同じ新規Compose project名・4設定ファイル・明示service名を指定する。停止は当該サービスだけの `stop` を使い、`down -v`、prune、旧コンテナ操作は行わない。

## ブラウザーで確認する合否基準

既存のLinux 174 PASS／1 SKIPを最初からすべて繰り返すより、新規の合成ASGI・fixture・設定schema・認証付きgateway、実保存mode、セッション失効、新規DB/Git競合試験を優先する。変更のないLandlock・UDS・SO_PEERCRED・HMAC v2・リンク拒否も、新image／新設定で最低限の正常・拒否smokeを行う。既存証拠を再利用する場合はソースblob・image・kernel・mount・設定の対応を確認し、差があれば該当試験を追加する。

1. AとBは別ブラウザープロファイルでログインする。AのpasswordでBとして認証できない。未認証・他メンバーのworkspace・他Taskは401/403。合成環境のbannerが常に見える。
2. Aがcode-serverで新規作成、既存demo.txtの編集、再保存、別名保存を行う。本文は報告せず、保存後のUID/GID・mode・リンク数だけを確認する。600/644等のgroup/other書込み禁止、単一リンクを要求する。新規管理領域のlauncherはumask077。666へ戻る場合は停止し、収集器の条件を緩めない。既存666 volumeを修復しない。
3. 保存済み内容を収集・固定して一覧と差分を確認する。その後の追加編集・保存や未保存バッファが、確認済みスナップショットへ混入しない。明示提出前にChangeRequestは作られず、提出時に再収集しない。
4. Bが既存ChangeRequestの差分を確認し、承認／修正依頼、承認後の共有コードへの反映を実行する。自己承認不可・権限維持・main/base不一致時の拒否を確認する。Taskを自動完了しない。
5. Bの最新版取得は新世代を作る。未保存バッファを取得せず、保存済み未提出変更があれば拒否し、旧workspaceを残す。自動配備が未接続なら新しいw-UUIDへのmount・固定gateway routeの再生成は管理者が対象限定で行う。旧世代を上書きしない。
6. code-serverの実WebSocket接続中に合成ログアウト、DB編集セッション失効、期限切れ、Team所属解除を行い、gate拒否と継続接続切断を実証する。設定上の監視間隔だけで切断成功とは扱わない。直接公開portによる迂回があれば不合格。
7. 通信断後は既存request IDのGET結果照会のみ。自動再収集・別IDでの再提出なし。台帳再起動後の再利用拒否、強制期限後のworker終了／UNKNOWN、Landlock、SO_PEERCRED、UID/GID不一致、HMAC改変、RO mount、symlink/hardlink/bind mount拒否を再実証する。
8. PostgreSQL/Git実競合は `test_stage10b_postgres.py` の新規 `test_real_db_git_opposite_order_exits_without_deadlock` と既存並行・復旧suiteを専用DBで実行する。実PostgreSQL行ロックと実Gitロックを別threadで逆順に取得し、Git非待機拒否後のDB解放で両処理が終了することを要求する。Windowsではこの新規native試験はSKIPであり、実証は未完了。

管理コンテナ内（/app）で、専用DB URLを秘密設定から環境へ注入した後だけ実行する。URLや環境全体を表示しない。

```sh
STAGE10_SYNTHETIC_POSTGRES=approved python -B -m unittest discover -s tests -p test_stage10b_postgres.py
```

全Compose操作の対象を固定するため、承認されたshellで次の関数を使える。未設定の変数は手順で確定し、既存project名と重複させない。

```sh
C() {
  docker compose --project-name stage10d-synthetic-mvp --env-file "$PRIVATE_ENV" --env-file "$PUBLIC_OVERRIDE" \
    -f "$TOOLS/compose.yaml" -f "$TOOLS/stage10.yaml" -f "$TOOLS/stage10c.yaml" -f "$TOOLS/stage10d.yaml" \
    --profile stage10-approved --profile stage10-isolated "$@"
}
C config --quiet
# prepare設定を設置後だけ
C up -d db workspace-a workspace-b backend gateway
# connected設定・実workspaceのmountを確定後だけ（旧A/Bではない）
C stop backend gateway
C up -d backend gateway collector-a collector-b session-gateway member-a member-b
# 検証終了後、今回のサービスだけを停止。volumeを消さない。
C stop member-a member-b collector-a collector-b session-gateway gateway backend workspace-a workspace-b db
```

## 停止条件と残課題

資格情報の漏出、他メンバー領域への到達、旧領域変更、666保存、直接接続迂回、失効後の接続継続、台帳異常、証拠不一致、build非0、image未固定、unknown結果の再実行、soft lockup／メモリ圧迫の兆候で停止する。既存データを削除して解消しない。

今回のWindows検証は新しいLinux配置の成功ではない。imageは上記の再利用条件を満たせば再build不要。prepare/connectedのnginx -t、設定設置、PostgreSQL fixture、実TLS/WebSocketとブラウザー保存権限、実DB/Git競合の実証が残る。A2未完了、B1未承認、SSH255原因分類Hを維持する。
