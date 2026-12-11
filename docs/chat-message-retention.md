# Chat message retention

The backend removes project-chat and direct-message rows whose `created_at` is
at least 30 days old. `updated_at` is not used as the retention clock. Each run
deletes in batches of 1,000 inside one transaction, so an error rolls back both
tables together. Conversation, project, user, and team rows are not deleted.

The scheduler starts with the regular Firebase backend, runs once immediately to catch
up after downtime, and then waits 24 hours between runs. PostgreSQL advisory
locks elect one scheduler leader across Uvicorn workers and backend containers.
The lease-only backend does not run the scheduler. A second transaction-scoped lock protects the deletion itself. No scheduler
package or Compose service is required.

The existing message indexes begin with `project_id` or `conversation_id`.
Before deploying this cleanup on a database with substantial message history,
review and explicitly apply
`backend/migrations/017_message_retention_indexes.sql` to the intended
application database. It only adds indexes; it does not delete data. The
application does not apply this migration automatically. For example, after
verifying the target connection:

```sh
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f backend/migrations/017_message_retention_indexes.sql
```

## チャット機能マイグレーション（`015`〜`017`）の統合適用・検証手順

`005_chat_messages.sql`〜`007_message_retention_indexes.sql` は `main` の `005`〜`007`（提出・レビュー系）との番号衝突を避け、現行 `014_auto_workspace_provisioning.sql` に続けるため、`015`〜`017` へ採番しています（`012_registration_idempotency.sql` は共通ベースと完全同一のため変更なし）。

### 1. 事前スキーマ・存在確認（全パターン共通）

本リポジトリは自動マイグレーション台帳を持たないため、適用前に必ず対象 DB の既存テーブル・制約・インデックスを確認します。

```sql
-- 既存オブジェクト確認
SELECT tablename FROM pg_tables
WHERE schemaname = current_schema()
  AND tablename IN ('chat_messages', 'direct_conversations', 'direct_messages');

-- カラム・制約・インデックス定義の一致確認
SELECT c.relname AS table_name, a.attname AS column_name,
       pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type, a.attnotnull
FROM pg_class c
JOIN pg_attribute a ON a.attrelid = c.oid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema()
  AND c.relname IN ('chat_messages', 'direct_conversations', 'direct_messages')
  AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY c.relname, a.attnum;

SELECT conrelid::regclass AS table_name, conname, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid::regclass::text IN ('chat_messages', 'direct_conversations', 'direct_messages')
ORDER BY 1, 2;

SELECT tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname = current_schema()
  AND tablename IN ('chat_messages', 'direct_conversations', 'direct_messages')
ORDER BY tablename, indexname;
```

### 2. DB 状態別の適用方針

1. **新規 DB へ `001`〜`017` を適用する場合**
   - 基本6表（users、teams、team_members、projects、tasks、code_files）を従来の初期化手順で作成した後、`001`〜`013` → `014_auto_workspace_provisioning.sql` → `015_chat_messages.sql` → `016_direct_messages.sql` → `017_message_retention_indexes.sql` の順に `psql -v ON_ERROR_STOP=1 -f ...` で適用します（`017` は `015`・`016` のテーブル作成後に実行必須）。
2. **旧番号 `006_direct_messages.sql` をすでに適用済みの DB**
   - **`016_direct_messages.sql` を無確認で再実行しないでください**（`IF NOT EXISTS` を付けない限り `relation "direct_conversations" already exists` で停止します）。
   - 上記「1. 事前スキーマ確認」で `direct_conversations`・`direct_messages` のカラム型・`uq_direct_conversation_members`・`ck_direct_conversation_user_order`・`ck_direct_message_content`・`ix_direct_conversations_*`・`ix_direct_messages_conversation_created` が `016_direct_messages.sql` と完全一致することを確認できれば、`016` は適用済みとみなしてスキップし、未適用なら `017_message_retention_indexes.sql` のみ適用します。
3. **チャット用テーブルのみ、または一部の index だけが存在する DB**
   - まず上記 SQL で既存テーブルのカラム・`CHECK`/`UNIQUE`/`FOREIGN KEY` 制約定義が期待スキーマと一致するか検証します（定義が異なる場合は手動調整・バックアップ取得なしに上書きしない）。
   - `chat_messages` のみ存在し `direct_conversations`/`direct_messages` が未作成なら、`016_direct_messages.sql` と `017_message_retention_indexes.sql` を適用します。
   - テーブルは期待定義どおりで一部 index だけが欠落している場合は、`016_direct_messages.sql` を丸ごと再実行せず、欠落している `CREATE INDEX IF NOT EXISTS ...`（または `017_message_retention_indexes.sql`）のみをレビュー後に適用します。

### 3. ロールバック上の注意

- `015`〜`017` はテーブル・インデックス追加のみのマイグレーションであり、既存行を書き換えません。
- 本番／検証 DB にチャット投稿データが既に存在する場合、`DROP TABLE` による機械的な切り戻しはデータ消失を招くため禁止し、適用前の `pg_dump` バックアップからの復元またはアプリケーション側の機能停止で対応してください。

Inspect backend logs for the cleanup timestamp, per-table deletion counts, and
success or failure status. Message bodies and authentication credentials are
never included in these logs. Scheduled cleanup begins when the backend starts;
deploy this behavior with the understanding that messages already older than
30 days will then be removed.

Run the isolated tests from `backend` with:

```sh
python -m unittest discover -s tests -p "test_message_retention*.py" -v
```
