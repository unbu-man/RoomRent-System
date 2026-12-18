"""Request-scoped serverless work and durable Telegram update deduplication."""
import hmac
import json
import logging
import os
import time
from contextlib import contextmanager
from threading import Lock

from . import postgres, tasks, telegram_recovery
from .store import database, one

LOGGER = logging.getLogger(__name__)
LOCAL_LOCK = Lock()


def enabled():
    return os.getenv("ROOMRENT_SERVERLESS") == "1"


def authorized(name, supplied):
    secret = os.getenv(name, "")
    return len(secret) >= 32 and secret.isascii() and supplied.isascii() and hmac.compare_digest(secret, supplied)


def validate():
    if not enabled():
        return
    if not postgres.enabled():
        raise RuntimeError("Serverless mode requires ROOMRENT_DATABASE_URL; temporary SQLite is unsafe.")
    if not authorized("ROOMRENT_JOB_SECRET", os.getenv("ROOMRENT_JOB_SECRET", "")):
        raise RuntimeError("Set a strong ROOMRENT_JOB_SECRET.")
    if tasks.bot_token() and not authorized("ROOMRENT_WEBHOOK_SECRET", os.getenv("ROOMRENT_WEBHOOK_SECRET", "")):
        raise RuntimeError("Set a strong ROOMRENT_WEBHOOK_SECRET.")
    if os.getenv("ROOMRENT_SECURE_COOKIE") != "1":
        raise RuntimeError("Serverless mode requires ROOMRENT_SECURE_COOKIE=1.")


@contextmanager
def processing_lock():
    if postgres.enabled():
        with postgres.bot_lock() as acquired:
            yield acquired
    else:
        acquired = LOCAL_LOCK.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                LOCAL_LOCK.release()


def enqueue(bot_key, update):
    update_id = update.get("update_id")
    if type(update_id) is not int or not 0 <= update_id < 2**53:
        return False
    # Telegram sends identifiers and metadata, never actual meter image bytes.
    with database(write=True) as db:
        db.execute("""
            INSERT INTO telegram_updates(bot_key,update_id,payload,received_at)
            VALUES (?,?,?,?) ON CONFLICT(bot_key,update_id) DO NOTHING
        """, (bot_key, update_id, json.dumps(update, separators=(",", ":")), int(time.time())))
    return True


def drain(bot_key, limit=1):
    """Serialize delivery; completed payloads are erased, retaining only IDs.
    Failed deliveries are retried by the scheduler. Telegram side effects are
    at-least-once; business operations have their own transaction safeguards.
    """
    if not bot_key:
        return
    with processing_lock() as acquired:
        if not acquired:
            return
        cutoff = int(time.time()) - 86400
        with database(write=True) as db:
            db.execute("UPDATE telegram_updates SET payload=NULL WHERE received_at<?", (cutoff,))
            db.execute("DELETE FROM telegram_updates WHERE received_at<?", (cutoff - 86400 * 6,))
        for _ in range(limit):
            with database() as db:
                row = one(db, """
                    SELECT update_id,payload,attempts FROM telegram_updates
                    WHERE bot_key=? AND payload IS NOT NULL ORDER BY update_id LIMIT 1
                """, (bot_key,))
            if not row:
                return
            try:
                telegram_recovery.process_update(bot_key, json.loads(row["payload"]))
            except Exception:
                # Do not log payloads, recovery codes, or token-bearing URLs.
                LOGGER.warning("Telegram update %s failed; attempt %s", row["update_id"], row["attempts"] + 1)
                with database(write=True) as db:
                    db.execute("""
                        UPDATE telegram_updates SET attempts=attempts+1,
                            payload=CASE WHEN attempts>=4 THEN NULL ELSE payload END
                        WHERE bot_key=? AND update_id=?
                    """, (bot_key, row["update_id"]))
                return
            with database(write=True) as db:
                db.execute("UPDATE telegram_updates SET payload=NULL WHERE bot_key=? AND update_id=?",
                           (bot_key, row["update_id"]))
