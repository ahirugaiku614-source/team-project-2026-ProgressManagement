# Chat message retention

The backend removes project-chat and direct-message rows whose `created_at` is
at least 30 days old. `updated_at` is not used as the retention clock. Each run
deletes in batches of 1,000 inside one transaction, so an error rolls back both
tables together. Conversation, project, user, and team rows are not deleted.

The scheduler starts with the FastAPI backend, runs once immediately to catch
up after downtime, and then waits 24 hours between runs. PostgreSQL advisory
locks elect one scheduler leader across Uvicorn workers and backend containers.
A second transaction-scoped lock protects the deletion itself. No scheduler
package or Compose service is required.

The existing message indexes begin with `project_id` or `conversation_id`.
Before deploying this cleanup on a database with substantial message history,
review and explicitly apply
`backend/migrations/007_message_retention_indexes.sql` to the intended
application database. It only adds indexes; it does not delete data. The
application does not apply this migration automatically. For example, after
verifying the target connection:

```sh
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f backend/migrations/007_message_retention_indexes.sql
```

Inspect backend logs for the cleanup timestamp, per-table deletion counts, and
success or failure status. Message bodies and authentication credentials are
never included in these logs. Scheduled cleanup begins when the backend starts;
deploy this behavior with the understanding that messages already older than
30 days will then be removed.

Run the isolated tests from `backend` with:

```sh
python -m unittest discover -s tests -p "test_message_retention*.py" -v
```
