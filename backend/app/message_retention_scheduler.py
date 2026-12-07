import logging
import threading

from sqlalchemy import text

from app.message_retention import delete_expired_messages


logger = logging.getLogger("uvicorn.error")

SCHEDULER_LOCK_ID = 72634192050
DAILY_INTERVAL_SECONDS = 24 * 60 * 60
LOCK_RETRY_SECONDS = 30


def _try_acquire_scheduler_lock(connection):
    acquired = connection.execute(
        text("SELECT pg_try_advisory_lock(:lock_id)"),
        {"lock_id": SCHEDULER_LOCK_ID},
    ).scalar()
    connection.commit()
    return bool(acquired)


def _release_scheduler_lock(connection):
    connection.execute(
        text("SELECT pg_advisory_unlock(:lock_id)"),
        {"lock_id": SCHEDULER_LOCK_ID},
    )
    connection.commit()


class MessageRetentionScheduler:
    def __init__(
        self,
        engine,
        cleanup=delete_expired_messages,
        interval_seconds=DAILY_INTERVAL_SECONDS,
        retry_seconds=LOCK_RETRY_SECONDS,
    ):
        self.engine = engine
        self.cleanup = cleanup
        self.interval_seconds = interval_seconds
        self.retry_seconds = retry_seconds
        self._stop_event = threading.Event()
        self._thread = None

    def start(self):
        if self.engine.dialect.name != "postgresql":
            return False
        if self._thread is not None and self._thread.is_alive():
            return False

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="message-retention",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self):
        self._stop_event.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=10)

    def _run_as_leader(self, connection):
        while not self._stop_event.is_set():
            connection.execute(text("SELECT 1"))
            connection.commit()
            try:
                self.cleanup()
            except Exception:
                logger.warning(
                    "Message retention failed; the leader will retry after the daily interval"
                )
            if self._stop_event.wait(self.interval_seconds):
                return

    def _run(self):
        while not self._stop_event.is_set():
            connection = None
            acquired = False
            try:
                connection = self.engine.connect()
                acquired = _try_acquire_scheduler_lock(connection)
                if not acquired:
                    connection.close()
                    connection = None
                    self._stop_event.wait(self.retry_seconds)
                    continue
                logger.info("Message retention scheduler acquired the PostgreSQL leader lock")
                self._run_as_leader(connection)
            except Exception:
                logger.exception("Message retention scheduler connection failed")
                self._stop_event.wait(self.retry_seconds)
            finally:
                if connection is not None:
                    if acquired:
                        try:
                            _release_scheduler_lock(connection)
                        except Exception:
                            logger.exception("Could not release the message retention leader lock")
                    connection.close()
