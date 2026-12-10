import os
import sqlite3
from datetime import datetime, timedelta
from typing import Callable, Optional
import uuid

from nrta_db import ensure_nrta_schema


def ensure_petitions_schema(connection: sqlite3.Connection) -> None:
    """Create the CivicResolve database schema (SQLite-compatible)."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS petitions (
            id TEXT PRIMARY KEY,
            petition_ref TEXT UNIQUE NOT NULL,
            organization_id TEXT NOT NULL DEFAULT 'piacb',
            organization_name TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            complainant_name TEXT,
            complainant_email TEXT,
            complainant_phone TEXT,
            anonymous INTEGER NOT NULL DEFAULT 0,
            complaint_title TEXT NOT NULL,
            complaint_description TEXT NOT NULL,
            category TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'NORMAL',
            alleged_entity TEXT,
            agency_involved TEXT,
            location TEXT,
            incident_period TEXT,
            assigned_department TEXT,
            assigned_officer_id TEXT,
            status TEXT NOT NULL DEFAULT 'RECEIVED',
            acknowledgement_sent INTEGER NOT NULL DEFAULT 0,
            initial_update_due TEXT,
            next_update_due TEXT,
            last_update_at TEXT,
            last_followup_at TEXT,
            followup_count INTEGER NOT NULL DEFAULT 0,
            closure_date TEXT,
            closure_reason TEXT,
            public_summary TEXT,
            confidentiality_flag INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS petition_updates (
            id TEXT PRIMARY KEY,
            petition_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            status TEXT NOT NULL,
            public_message TEXT,
            internal_note TEXT,
            is_public INTEGER NOT NULL DEFAULT 0,
            actor_id TEXT,
            FOREIGN KEY (petition_id) REFERENCES petitions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS followup_events (
            id TEXT PRIMARY KEY,
            petition_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            event_type TEXT NOT NULL,
            recipient TEXT,
            message_summary TEXT,
            dry_run INTEGER NOT NULL DEFAULT 1,
            approval_status TEXT NOT NULL DEFAULT 'PENDING',
            result TEXT,
            error_message TEXT,
            FOREIGN KEY (petition_id) REFERENCES petitions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            petition_id TEXT,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY (petition_id) REFERENCES petitions(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_petitions_status ON petitions(status);
        CREATE INDEX IF NOT EXISTS idx_petitions_due ON petitions(next_update_due);
        CREATE INDEX IF NOT EXISTS idx_petitions_category ON petitions(category);
        CREATE INDEX IF NOT EXISTS idx_petitions_ref ON petitions(petition_ref);
        CREATE INDEX IF NOT EXISTS idx_updates_petition ON petition_updates(petition_id);
        CREATE INDEX IF NOT EXISTS idx_followup_petition ON followup_events(petition_id);
        CREATE INDEX IF NOT EXISTS idx_audit_petition ON audit_log(petition_id);
        """
    )
    existing_columns = {
        row[1]
        for row in connection.execute("PRAGMA table_info(petitions)").fetchall()
    }
    if "organization_id" not in existing_columns:
        connection.execute(
            "ALTER TABLE petitions ADD COLUMN organization_id TEXT NOT NULL DEFAULT 'piacb'"
        )
    if "organization_name" not in existing_columns:
        connection.execute("ALTER TABLE petitions ADD COLUMN organization_name TEXT")
    if "complainant_phone" not in existing_columns:
        connection.execute("ALTER TABLE petitions ADD COLUMN complainant_phone TEXT")


def _migrate_organization_records(
    source_path: str,
    target_path: str,
    organization_id: str,
    organization_name: str,
    target_schema_initializer: Optional[Callable[[sqlite3.Connection], None]] = None,
) -> int:
    """Move an organisation's petitions and related records into its own database."""
    source_path = os.path.abspath(source_path)
    target_path = os.path.abspath(target_path)
    if source_path == target_path:
        raise ValueError(
            f"PIACB and {organization_name} database paths must be different."
        )

    for path in (source_path, target_path):
        connection = sqlite3.connect(path)
        try:
            ensure_petitions_schema(connection)
            if path == target_path and target_schema_initializer:
                target_schema_initializer(connection)
            connection.commit()
        finally:
            connection.close()

    connection = sqlite3.connect(source_path)
    attached = False
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("ATTACH DATABASE ? AS organization_target", (target_path,))
        attached = True
        connection.execute("BEGIN IMMEDIATE")

        petition_count = connection.execute(
            "SELECT COUNT(*) FROM main.petitions WHERE organization_id = ?",
            (organization_id,),
        ).fetchone()[0]
        if not petition_count:
            connection.commit()
            return 0

        target_counts = {
            table: connection.execute(
                f"SELECT COUNT(*) FROM organization_target.{table}"
            ).fetchone()[0]
            for table in ("petitions", "petition_updates", "followup_events", "audit_log")
        }
        if any(target_counts.values()):
            raise RuntimeError(
                f"{organization_name} database already contains records; "
                "refusing to merge during migration."
            )

        tables = ("petitions", "petition_updates", "followup_events", "audit_log")
        for table in tables:
            source_columns = [
                row[1] for row in connection.execute(f"PRAGMA main.table_info({table})")
            ]
            target_columns = [
                row[1]
                for row in connection.execute(
                    f"PRAGMA organization_target.table_info({table})"
                )
            ]
            if set(source_columns) != set(target_columns):
                raise RuntimeError(
                    f"Cannot migrate {organization_name} records because the "
                    f"{table} schemas differ."
                )

            columns = ", ".join(f'"{column}"' for column in target_columns)
            if table == "petitions":
                predicate = "organization_id = ?"
            else:
                predicate = (
                    "petition_id IN (SELECT id FROM main.petitions "
                    "WHERE organization_id = ?)"
                )
            connection.execute(
                f"INSERT INTO organization_target.{table} ({columns}) "
                f"SELECT {columns} FROM main.{table} WHERE {predicate}",
                (organization_id,),
            )

        migrated_count = connection.execute(
            "SELECT COUNT(*) FROM organization_target.petitions"
        ).fetchone()[0]
        if migrated_count != petition_count:
            raise RuntimeError(
                f"{organization_name} petition count did not match after migration."
            )

        for table in ("audit_log", "followup_events", "petition_updates", "petitions"):
            if table == "petitions":
                predicate = "organization_id = ?"
            else:
                predicate = (
                    "petition_id IN (SELECT id FROM main.petitions "
                    "WHERE organization_id = ?)"
                )
            connection.execute(
                f"DELETE FROM main.{table} WHERE {predicate}",
                (organization_id,),
            )

        connection.commit()
        return migrated_count
    except Exception:
        connection.rollback()
        raise
    finally:
        try:
            if attached:
                connection.execute("DETACH DATABASE organization_target")
        finally:
            connection.close()


def migrate_nrta_records(source_path: str, target_path: str) -> int:
    """Move NRTA petitions and related records into their own SQLite database."""
    return _migrate_organization_records(
        source_path,
        target_path,
        "nrta",
        "NRTA",
        target_schema_initializer=ensure_nrta_schema,
    )


def migrate_nimc_records(source_path: str, target_path: str) -> int:
    """Move NIMC demo petitions and related records into their own database."""
    return _migrate_organization_records(
        source_path,
        target_path,
        "nimc",
        "NIMC demo",
    )


def generate_petition_ref(prefix: str = "PIACB") -> str:
    """Generate an organization-style petition reference."""
    import random
    year = datetime.now().year
    num = random.randint(100000, 999999)
    return f"{prefix}-{year}-{num}"


def generate_uuid() -> str:
    """Generate a UUID-like string."""
    return str(uuid.uuid4())


def calculate_initial_update_due(created_at: str) -> str:
    """Calculate initial update due date (10 working days from creation)."""
    dt = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
    due = dt
    working_days = 0
    while working_days < 10:
        due += timedelta(days=1)
        if due.weekday() < 5:  # Monday-Friday
            working_days += 1
    return due.isoformat()


def calculate_next_update_due(from_date: str) -> str:
    """Calculate next update due (15 working days from given date)."""
    dt = datetime.fromisoformat(from_date.replace('Z', '+00:00'))
    due = dt
    working_days = 0
    while working_days < 15:
        due += timedelta(days=1)
        if due.weekday() < 5:
            working_days += 1
    return due.isoformat()


def calculate_registry_due(created_at: str) -> str:
    """Calculate registry review due (2 working days)."""
    dt = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
    due = dt
    working_days = 0
    while working_days < 2:
        due += timedelta(days=1)
        if due.weekday() < 5:
            working_days += 1
    return due.isoformat()


def calculate_assessment_due(created_at: str) -> str:
    """Calculate preliminary assessment due (5 working days)."""
    dt = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
    due = dt
    working_days = 0
    while working_days < 5:
        due += timedelta(days=1)
        if due.weekday() < 5:
            working_days += 1
    return due.isoformat()