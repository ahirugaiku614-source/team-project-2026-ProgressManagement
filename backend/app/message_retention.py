import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, text

from app import models
from app.db.database import SessionLocal


logger = logging.getLogger("uvicorn.error")

RETENTION_DAYS = 30
DELETE_BATCH_SIZE = 1000
RETENTION_CLEANUP_LOCK_ID = 72634192051


def _delete_expired_in_batches(session, model, cutoff, batch_size):
    deleted_count = 0
    while True:
        message_ids = session.execute(
            select(model.id)
            .where(model.created_at <= cutoff)
            .order_by(model.created_at, model.id)
            .limit(batch_size)
        ).scalars().all()
        if not message_ids:
            return deleted_count

        result = session.execute(delete(model).where(model.id.in_(message_ids)))
        deleted_count += result.rowcount if result.rowcount is not None else len(message_ids)


def delete_expired_messages(session_factory=SessionLocal, now=None, batch_size=DELETE_BATCH_SIZE):
    if batch_size < 1:
        raise ValueError("batch_size must be greater than zero")

    run_at = now or datetime.now(timezone.utc)
    if run_at.tzinfo is None:
        run_at = run_at.replace(tzinfo=timezone.utc)
    else:
        run_at = run_at.astimezone(timezone.utc)
    cutoff = run_at.replace(tzinfo=None) - timedelta(days=RETENTION_DAYS)
    project_deleted = 0
    direct_deleted = 0
    project_attempted = 0
    direct_attempted = 0
    skipped = False
    session = session_factory()

    try:
        with session.begin():
            if session.get_bind().dialect.name == "postgresql":
                acquired = session.execute(
                    text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                    {"lock_id": RETENTION_CLEANUP_LOCK_ID},
                ).scalar()
                if not acquired:
                    skipped = True
            if not skipped:
                project_deleted = _delete_expired_in_batches(
                    session, models.ChatMessage, cutoff, batch_size
                )
                project_attempted = project_deleted
                direct_deleted = _delete_expired_in_batches(
                    session, models.DirectMessage, cutoff, batch_size
                )
                direct_attempted = direct_deleted
    except Exception:
        session.rollback()
        logger.exception(
            "Message retention failed at %s: project_deleted=0 direct_deleted=0 "
            "project_attempted=%d direct_attempted=%d rolled_back=true status=failed",
            run_at.isoformat(),
            project_attempted,
            direct_attempted,
        )
        raise
    finally:
        session.close()

    if skipped:
        logger.info(
            "Message retention skipped at %s: another cleanup is active",
            run_at.isoformat(),
        )
        return {"project_deleted": 0, "direct_deleted": 0}

    logger.info(
        "Message retention completed at %s: project_deleted=%d direct_deleted=%d status=success",
        run_at.isoformat(),
        project_deleted,
        direct_deleted,
    )
    return {"project_deleted": project_deleted, "direct_deleted": direct_deleted}
