# チーム・プロジェクト登録マイグレーション

## 1. 概要

チームおよびプロジェクトの登録処理において、
通信切断や再操作による重複作成を防止する。

対象ファイル：

backend/migrations/012_registration_idempotency.sql

本マイグレーションは運用者が明示的に適用する。
アプリケーション起動時には自動適用しない。

## 2. 変更内容

### teamsテーブル

- created_by：チーム作成者のユーザーID
- request_key：登録操作を識別するID
- created_byからusers.idへの外部キー

重複登録防止用の一意インデックス：

uq_team_registration_key

対象カラム：

- created_by
- request_key

### projectsテーブル

- request_key：登録操作を識別するID

重複登録防止用の一意インデックス：

uq_project_registration_key

対象カラム：

- team_id
- created_by
- request_key

## 3. 安全性

- 既存データを削除しない。
- 既存カラムの値を書き換えない。
- 追加カラムはNULLを許容する。
- 既存の登録データとの互換性を維持する。
- 同じマイグレーションを再適用できる。
- 不正なカラムやインデックス定義を検知する。
- 異常発生時はトランザクションをロールバックする。

既存のrequest_keyがNULLであるデータは、
今回の重複登録防止制約による重複判定の対象外となる。

## 4. 適用前の確認

対象データベースと接続ユーザーを確認する。

    SELECT current_database(), current_user;

実際に使用しているデータベースに適用する場合は、
事前に管理者の承認を得ること。

適用前にデータベースのバックアップを取得する。

適用対象のデータベースにusers、teams、projects
テーブルが存在することを確認する。

既存のマイグレーションについても、
適用状況を事前に確認する。

## 5. 新規データベースへの適用

1. PostgreSQLデータベースを作成する。
2. アプリケーションの初期テーブルを生成する。
3. 必要な既存マイグレーションを適用する。
4. 本マイグレーションを適用する。
5. カラムとインデックスを確認する。

空のデータベースに対して本SQLだけを
実行することは想定していない。

## 6. 既存データベースへの適用

1. 対象データベースを確認する。
2. 管理者の承認を得る。
3. バックアップを取得する。
4. 必要に応じてアプリケーションの書き込みを停止する。
5. 本マイグレーションを適用する。
6. データとテーブル定義を確認する。
7. アプリケーションの動作を確認する。

## 7. PostgreSQLでの適用方法

リポジトリのルートディレクトリから実行する。

    psql -X -v ON_ERROR_STOP=1 \
      -h <DB_HOST> \
      -U <DB_USER> \
      -d <DB_NAME> \
      -f backend/migrations/012_registration_idempotency.sql

接続先は実際の検証環境に合わせて指定する。

ON_ERROR_STOPを有効にすることで、
SQLエラー発生時に処理を停止する。

正常終了時はCOMMITが表示される。

## 8. Docker検証環境での適用方法

PR #23専用の検証用DBを使用する。

対象コンテナ：

team_progress_pr23_db

対象データベース：

pr23_test_db

対象ユーザー：

pr23_test_user

SQLファイルをコンテナにコピーする。

    docker cp ./backend/migrations/012_registration_idempotency.sql team_progress_pr23_db:/tmp/012_registration_idempotency.sql

マイグレーションを実行する。

    docker exec team_progress_pr23_db psql -X -v ON_ERROR_STOP=1 -U pr23_test_user -d pr23_test_db -f /tmp/012_registration_idempotency.sql

PowerShellでは終了コードを確認する。

    $LASTEXITCODE

正常終了時の終了コードは0となる。

## 9. 適用後の確認

teamsテーブルを確認する。

    \d teams

projectsテーブルを確認する。

    \d projects

以下の項目を確認する。

- teams.created_by
- teams.request_key
- projects.request_key
- uq_team_registration_key
- uq_project_registration_key
- teams.created_byの外部キー

適用前後のデータ件数と既存カラムの値を比較し、
既存データが保持されていることを確認する。

## 10. エラー発生時の対応

マイグレーションが異常終了した場合は、
エラーメッセージと終了コードを確認する。

不正なカラム定義やインデックスが存在する場合は、
自動的に削除・修正せず、管理者が調査する。

COMMIT前のエラーでは変更がロールバックされる。

原因を確認するまでは再実行しない。

適用成功後に元の構成へ戻す必要がある場合は、
管理者と復旧方法を協議する。

## 11. 自動テスト

対象ファイル：

backend/tests/test_registration_migration.py

Python標準のunittestを使用する。

PROJECT_TEST_DATABASE_URLには、
専用の検証用PostgreSQLを指定する。

実際に使用しているDBを指定してはならない。

backendディレクトリから実行する。

    python -m unittest discover -s tests -p "test_registration_migration.py" -v

テストがスキップされていないことも確認する。

確認項目：

1. 不正なカラム定義の検知
2. 不正なインデックス定義の検知
3. 異常時のロールバック
4. マイグレーションの再適用
5. 既存データの保持
6. チームの重複登録防止
7. プロジェクトの重複登録防止
8. チーム作成者の外部キー制約

## 12. 検証結果

PR #23専用の検証環境で以下を確認した。

- 初期テーブル生成後の新規DBへの適用：成功
- 適用済みDBへの再適用：成功
- 旧構成を再現したDBへの適用：成功
- 既存データの件数と内容の保持：成功
- 重複登録防止制約の確認：8項目成功
- 不正インデックス検知時のロールバック：成功
- unittestによる自動テスト：8件成功

自動テスト実行時間：2.367秒

実際に使用しているDBへの適用および
中央Linuxサーバーでの適用は未実施である。

## 13. 他のマイグレーションとの関係

既存のマイグレーション管理方式に合わせ、
backend/migrations配下に配置する。

他の開発ブランチとの番号競合を避けるため、
本マイグレーションの番号は012とする。

005から011までのマイグレーションは、
本修正では追加・変更しない。

旧registration_migration.sqlを適用済みの場合も、
本マイグレーションを適用して定義を確認できる。