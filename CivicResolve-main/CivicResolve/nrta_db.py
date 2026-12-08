import sqlite3


def ensure_nrta_schema(connection: sqlite3.Connection) -> None:
    """Create the independent NRTA test schema and seed its fictional agency."""
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS organisations (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            acronym TEXT NOT NULL UNIQUE,
            description TEXT,
            contact_email TEXT,
            organisation_type TEXT DEFAULT 'government_agency',
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS organisation_services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            organisation_id TEXT NOT NULL,
            service_code TEXT NOT NULL,
            service_name TEXT NOT NULL,
            description TEXT,
            is_active INTEGER DEFAULT 1,
            FOREIGN KEY (organisation_id) REFERENCES organisations(id),
            UNIQUE (organisation_id, service_code)
        );

        CREATE TABLE IF NOT EXISTS complaint_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            organisation_id TEXT NOT NULL,
            category_code TEXT NOT NULL,
            category_name TEXT NOT NULL,
            description TEXT,
            default_priority TEXT DEFAULT 'normal',
            keywords TEXT,
            FOREIGN KEY (organisation_id) REFERENCES organisations(id),
            UNIQUE (organisation_id, category_code)
        );

        CREATE TABLE IF NOT EXISTS nrta_petitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            petition_ref TEXT UNIQUE NOT NULL,
            organisation_id TEXT NOT NULL,
            petitioner_name TEXT,
            petitioner_email TEXT,
            petitioner_phone TEXT,
            is_anonymous INTEGER DEFAULT 0,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            service_id INTEGER,
            category_id INTEGER,
            application_reference TEXT,
            alleged_entity TEXT,
            incident_location TEXT,
            incident_date TEXT,
            confidentiality_requested INTEGER DEFAULT 0,
            retaliation_risk INTEGER DEFAULT 0,
            previously_reported INTEGER DEFAULT 0,
            priority TEXT DEFAULT 'normal',
            status TEXT DEFAULT 'submitted',
            assigned_department TEXT,
            assigned_officer TEXT,
            acknowledgement_sent INTEGER DEFAULT 0,
            acknowledgement_sent_at TEXT,
            resolution_summary TEXT,
            submitted_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (organisation_id) REFERENCES organisations(id),
            FOREIGN KEY (service_id) REFERENCES organisation_services(id),
            FOREIGN KEY (category_id) REFERENCES complaint_categories(id)
        );

        CREATE TABLE IF NOT EXISTS petition_status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            petition_id INTEGER NOT NULL,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            changed_by TEXT,
            remarks TEXT,
            changed_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petition_id) REFERENCES nrta_petitions(id)
        );

        CREATE TABLE IF NOT EXISTS petition_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            petition_id INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            mime_type TEXT,
            file_size INTEGER,
            uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petition_id) REFERENCES nrta_petitions(id)
        );

        CREATE TABLE IF NOT EXISTS petition_internal_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            petition_id INTEGER NOT NULL,
            note TEXT NOT NULL,
            note_type TEXT DEFAULT 'internal',
            created_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petition_id) REFERENCES nrta_petitions(id)
        );

        CREATE TABLE IF NOT EXISTS email_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            petition_id INTEGER NOT NULL,
            recipient_email TEXT NOT NULL,
            subject TEXT,
            notification_type TEXT NOT NULL,
            delivery_status TEXT DEFAULT 'pending',
            error_message TEXT,
            sent_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petition_id) REFERENCES nrta_petitions(id)
        );

        CREATE TABLE IF NOT EXISTS organisation_staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            organisation_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT DEFAULT 'officer',
            is_active INTEGER DEFAULT 1,
            FOREIGN KEY (organisation_id) REFERENCES organisations(id),
            UNIQUE (organisation_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            organisation_id TEXT,
            petition_id INTEGER,
            actor_id TEXT,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (organisation_id) REFERENCES organisations(id),
            FOREIGN KEY (petition_id) REFERENCES nrta_petitions(id)
        );

        CREATE INDEX IF NOT EXISTS idx_nrta_petitions_ref
        ON nrta_petitions(petition_ref);
        CREATE INDEX IF NOT EXISTS idx_nrta_petitions_status
        ON nrta_petitions(status);
        CREATE INDEX IF NOT EXISTS idx_nrta_petitions_email
        ON nrta_petitions(petitioner_email);
        CREATE INDEX IF NOT EXISTS idx_nrta_petitions_date
        ON nrta_petitions(submitted_at);
        CREATE INDEX IF NOT EXISTS idx_nrta_history_petition
        ON petition_status_history(petition_id);
        """
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO organisations (
            id, name, acronym, description, contact_email
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            "org_nrta_001",
            "National Road Transport & Licensing Authority",
            "NRTA",
            "Fictional road transport and licensing agency for CivicResolve testing.",
            "aishasaidujajere88@gmail.com",
        ),
    )
