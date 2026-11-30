# native作業基準取得のP1修正とLinux再開手順

## 修正の範囲

PR #22の623a984ee559c799e45dafa20b9fd0e46934cb28を起点とする。
画面のrefreshWorkが通常入口専用の旧Project editor APIを呼び、native入口では404で作業基準まで破棄していた。
作業基準と同じTeam・Project・Taskのwork-bases/environmentへGETする最小修正を行った。
利用者は認証tokenからサーバー側で特定する。任意メンバーID・旧APIへのfallback・認可緩和は追加しない。
403や503では作業基準・環境・確認IDを破棄し、失敗のまま表示する。保存・取得だけで提出しない。
方式Cの固定Git証拠・確認ID・明示提出・提出時の再収集禁止・mode666拒否・通常provider既定拒否は変更しない。

独立統合案の22ファイルは取り込まない。PR #23に関係する登録・Team/Projectモデル・012移行は含めない。
独立worktreeの同じrefreshWork修正は、将来の統合時に二重適用せず、確定版との差分から除く。
Home仮表示・Project選択引き継ぎ・チャンク最適化は別工程とする。

## 証拠と成果物

新規frontend契約試験は旧コードで1 FAILを再確認し、修正後に正常系・403・503を確認する。
既存フロントエンド試験には方式C、確認後の編集、A/Bレビュー・承認・統合・新世代取得が含まれる。
通常・デモ・native buildを検証する。合成成功を実code-server成功とは扱わない。
実行件数と確定commit、ZIP全対象件数、SHA-256、Git blob照合結果は付属release JSONと作業報告に記録する。

成果物名は `stage11p1-release-01.zip`。既存build_handoff.pyでcommit後に作成し、
verify_handoff_commit.pyで管理者が信頼する確定commitと全ファイルを照合する。
manifestの自己申告commitだけを真正性の根拠にしない。既存SSHホスト鍵の厳格照合を維持し、新規受信領域へ転送する。
Linuxでは別送manifestとZIP内manifestの一致・SHAを照合後、不存在の新しいsourceへunpack_handoff.pyで展開する。
Codexの今回のSSH操作は新規受信領域への転送・照合だけであり、展開・起動はしない。

## 既存環境の個別再利用判定

| 対象 | 今回の差分と判定 |
| --- | --- |
| backendアプリ・requirements・SQL・Dockerfile | 実行時入力は不変。通常認証・合成認証・RPC・収集・Git保存・DB schemaは不変 |
| backend image | testsもCOPYするため追加route試験の分だけ完全なbuild入力は異なる。新commit全COPY一致を要求する正式imageは新buildが必要。旧imageを新commit全件一致と記録しない。実行時アプリ一致を個別検証して旧imageをMVP用に再利用する場合、旧image IDとこの試験専用差分を明示して管理者が判断する。新試験は新sourceで実行し、旧image内で実施済みとは扱わない |
| frontend成果物 | workflow入力が変わるため旧native成果物は再利用不可。新sourceでnpm run build:nativeを実行し、別の新規成果物パスへ保存する。旧成果物・mount元を上書きしない |
| code-server・nginx・PostgreSQL image | 入力不変。旧手順の固定RepoDigest・inspect・用途・アーキテクチャを確認して再利用 |
| layout37・workspace・volume | schemaとパス契約は不変。既存状態・owner/mode・用途・リンク・rootless mapを確認。既存volumeにchmod/chownしない。初期化済みを空扱いしない |
| 鍵・台帳・TLS・DB secret | 形式・用途・配置契約は不変。権限・用途別一致・有効期限・台帳状態が正常なら再利用。上書きprovision・台帳リセットはしない |
| runtime・prepare/connected設定・network | schema不変。旧秘密envは編集せず、必要なsource/frontendパスだけ新しいpublic overrideへ指定。phaseとmount整合を確認。空networkはinternal・projectラベル・接続先まで確認して判断 |

backend imageを新buildする場合は既存build_image.pyで新しいreceiptを作り、終了0とimage inspect一致を要求する。
旧image・receipt・DB・設定を削除しない。PR #23の012移行は今回適用しない。

## Ubuntu担当AIの再開順序

1. 新規受信領域のrelease JSON・SHA256SUMS・ZIP・manifest・展開器・手順書を照合する。旧Stage10E領域は保持する。
2. 新規sourceへ検証・展開する。上表に沿ってbackend再利用か新buildかを明示し、native frontendは新sourceで必ず再buildする。
3. docs/stage10d-handoff.mdのStage10E修正済みCompose・tmpfs・nginx temp・socket-gateway設定と再利用条件を使う。設定全文や鍵を表示しない。
4. DBだけ起動し、現状を確認して001～011・fixture・prepareを未実施分だけ進める。既存fixtureの再作成・既存DBへの無条件追記は禁止。
5. prepare nginx -t、初期化worker/API/gateway、A/B作業環境準備、bases export、connected設定設置、connected nginx -t、collector/session-gateway/memberを順に検証する。
6. WindowsブラウザーのA/B別プロファイルで認証し、担当Taskの作業基準と環境を取得できることを確認する。旧editor APIへfallbackしていないことも確認する。
7. Aが実code-serverで新規作成・既存編集・保存しUID/GIDとmodeを確認する。666なら停止する。保存→固定→差分確認→明示提出を行い、固定後の保存・未保存編集が混入しないことを確認する。
8. Bが差分確認→承認または修正依頼→承認済みの統合→新世代の最新版取得を行う。未提出コードを上書きしないことを確認する。
9. A/B分離、WebSocket失効、台帳再起動、Landlock/SO_PEERCRED/HMAC拒否系、PostgreSQL/Git競合を変更影響に応じて検証する。

権限拒否、証拠不一致、未確認の既存状態、666、失効後接続継続、build失敗、結果不明で停止する。
自動再収集・別ID再提出・秘密値表示・旧領域上書き・安全条件緩和は禁止。
実Linuxの展開・起動・ブラウザー成功は今回未確認。A2未完了、B1未承認、SSH255原因分類Hを維持する。
