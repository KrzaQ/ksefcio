import os
from contextlib import asynccontextmanager

import aiosqlite

DB_PATH = os.environ.get("KSEFCIO_DB_PATH", "ksefcio.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    identity TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    wrapped_aes_key BLOB,
    cert_fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity TEXT NOT NULL REFERENCES users(identity),
    nip TEXT NOT NULL,
    ksef_ref TEXT NOT NULL,
    ignored INTEGER NOT NULL DEFAULT 0,
    paid INTEGER NOT NULL DEFAULT 0,
    encrypted_blob BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(identity, nip, ksef_ref)
);

CREATE INDEX IF NOT EXISTS idx_invoices_identity_nip ON invoices(identity, nip);

-- Outbound invoices awaiting human review. Deliberately has no status column:
-- existence is the state. A row means "pending review"; rejecting or sending
-- deletes it, and a sent invoice comes back from KSeF on the next sync.
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity TEXT NOT NULL REFERENCES users(identity),
    nip TEXT NOT NULL,
    draft_id TEXT NOT NULL,
    encrypted_blob BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(identity, nip, draft_id)
);

CREATE INDEX IF NOT EXISTS idx_drafts_identity_nip ON drafts(identity, nip);
"""


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript(SCHEMA)
        await db.commit()


async def get_db():
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        yield db
    finally:
        await db.close()


# --- Users ---


async def get_user(db: aiosqlite.Connection, identity: str) -> dict | None:
    cursor = await db.execute("SELECT * FROM users WHERE identity = ?", (identity,))
    row = await cursor.fetchone()
    return dict(row) if row else None


async def upsert_user(db: aiosqlite.Connection, identity: str, name: str, cert_fingerprint: str) -> dict:
    await db.execute(
        """INSERT INTO users (identity, name, cert_fingerprint)
           VALUES (?, ?, ?)
           ON CONFLICT(identity) DO UPDATE SET
             name = excluded.name,
             cert_fingerprint = excluded.cert_fingerprint,
             updated_at = datetime('now')""",
        (identity, name, cert_fingerprint),
    )
    await db.commit()
    return await get_user(db, identity)


async def update_wrapped_key(
    db: aiosqlite.Connection, identity: str, wrapped_aes_key: bytes, cert_fingerprint: str
):
    await db.execute(
        """UPDATE users
           SET wrapped_aes_key = ?, cert_fingerprint = ?, updated_at = datetime('now')
           WHERE identity = ?""",
        (wrapped_aes_key, cert_fingerprint, identity),
    )
    await db.commit()


# --- Invoices ---


async def get_user_nips(db: aiosqlite.Connection, identity: str) -> list[str]:
    """NIPs this identity has data for. Includes NIPs that only have drafts —
    otherwise a first outbound invoice for a new NIP would be invisible until
    something had already been received under it."""
    cursor = await db.execute(
        """SELECT nip FROM invoices WHERE identity = ?
           UNION
           SELECT nip FROM drafts WHERE identity = ?
           ORDER BY nip""",
        (identity, identity),
    )
    rows = await cursor.fetchall()
    return [row["nip"] for row in rows]


async def get_invoices(
    db: aiosqlite.Connection, identity: str, nip: str, include_ignored: bool = False
) -> list[dict]:
    if include_ignored:
        cursor = await db.execute(
            "SELECT * FROM invoices WHERE identity = ? AND nip = ? ORDER BY created_at DESC",
            (identity, nip),
        )
    else:
        cursor = await db.execute(
            "SELECT * FROM invoices WHERE identity = ? AND nip = ? AND ignored = 0 ORDER BY created_at DESC",
            (identity, nip),
        )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def upsert_invoice(
    db: aiosqlite.Connection, identity: str, nip: str, ksef_ref: str, encrypted_blob: bytes
) -> dict:
    await db.execute(
        """INSERT INTO invoices (identity, nip, ksef_ref, encrypted_blob)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(identity, nip, ksef_ref) DO UPDATE SET
             encrypted_blob = excluded.encrypted_blob,
             updated_at = datetime('now')""",
        (identity, nip, ksef_ref, encrypted_blob),
    )
    await db.commit()
    cursor = await db.execute(
        "SELECT * FROM invoices WHERE identity = ? AND nip = ? AND ksef_ref = ?", (identity, nip, ksef_ref)
    )
    row = await cursor.fetchone()
    return dict(row)


async def update_invoice_flags(
    db: aiosqlite.Connection,
    identity: str,
    nip: str,
    ksef_ref: str,
    ignored: bool | None = None,
    paid: bool | None = None,
):
    updates = []
    params = []
    if ignored is not None:
        updates.append("ignored = ?")
        params.append(int(ignored))
    if paid is not None:
        updates.append("paid = ?")
        params.append(int(paid))
    if not updates:
        return
    updates.append("updated_at = datetime('now')")
    params.extend([identity, nip, ksef_ref])
    await db.execute(
        f"UPDATE invoices SET {', '.join(updates)} WHERE identity = ? AND nip = ? AND ksef_ref = ?",
        params,
    )
    await db.commit()


# --- Drafts ---


async def get_drafts(db: aiosqlite.Connection, identity: str, nip: str) -> list[dict]:
    cursor = await db.execute(
        "SELECT * FROM drafts WHERE identity = ? AND nip = ? ORDER BY created_at DESC",
        (identity, nip),
    )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_draft(
    db: aiosqlite.Connection, identity: str, nip: str, draft_id: str
) -> dict | None:
    cursor = await db.execute(
        "SELECT * FROM drafts WHERE identity = ? AND nip = ? AND draft_id = ?",
        (identity, nip, draft_id),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def upsert_draft(
    db: aiosqlite.Connection, identity: str, nip: str, draft_id: str, encrypted_blob: bytes
) -> dict:
    await db.execute(
        """INSERT INTO drafts (identity, nip, draft_id, encrypted_blob)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(identity, nip, draft_id) DO UPDATE SET
             encrypted_blob = excluded.encrypted_blob,
             updated_at = datetime('now')""",
        (identity, nip, draft_id, encrypted_blob),
    )
    await db.commit()
    return await get_draft(db, identity, nip, draft_id)


async def delete_draft(
    db: aiosqlite.Connection, identity: str, nip: str, draft_id: str
) -> bool:
    """Returns False if there was nothing to delete, so callers can 404 rather
    than reporting success for a draft that was already gone."""
    cursor = await db.execute(
        "DELETE FROM drafts WHERE identity = ? AND nip = ? AND draft_id = ?",
        (identity, nip, draft_id),
    )
    await db.commit()
    return cursor.rowcount > 0
