import os
import sqlite3
import tempfile
import unittest

from petition_db import (
    ensure_petitions_schema,
    migrate_nimc_records,
    migrate_nrta_records,
)


class NrtaDatabaseMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.source_path = os.path.join(self.temp_dir.name, "piacb.db")
        self.target_path = os.path.join(self.temp_dir.name, "nrta.db")

    def tearDown(self):
        self.temp_dir.cleanup()

    def create_database(self, path):
        connection = sqlite3.connect(path)
        ensure_petitions_schema(connection)
        connection.commit()
        return connection

    def insert_petition(self, connection, organization_id, petition_ref):
        connection.execute(
            """
            INSERT INTO petitions (
                id, petition_ref, organization_id, complaint_title,
                complaint_description, category, priority, status
            ) VALUES (?, ?, ?, ?, ?, ?, 'NORMAL', 'RECEIVED')
            """,
            (
                f"id-{petition_ref}",
                petition_ref,
                organization_id,
                "Test petition",
                "Test description",
                "Test category",
            ),
        )

    def test_initializes_independent_nrta_schema_and_seed(self):
        migrate_nrta_records(self.source_path, self.target_path)

        target = sqlite3.connect(self.target_path)
        try:
            tables = {
                row[0]
                for row in target.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertTrue(
                {
                    "organisations",
                    "organisation_services",
                    "complaint_categories",
                    "nrta_petitions",
                    "petition_status_history",
                    "petition_attachments",
                    "petition_internal_notes",
                    "email_notifications",
                    "organisation_staff",
                    "audit_logs",
                }.issubset(tables)
            )
            self.assertEqual(
                target.execute(
                    "SELECT id, name, acronym, contact_email FROM organisations"
                ).fetchone(),
                (
                    "org_nrta_001",
                    "National Road Transport & Licensing Authority",
                    "NRTA",
                    "aishasaidujajere88@gmail.com",
                ),
            )
            target.execute("PRAGMA foreign_keys = ON")
            with self.assertRaises(sqlite3.IntegrityError):
                target.execute(
                    """
                    INSERT INTO organisation_services (
                        organisation_id, service_code, service_name
                    ) VALUES ('missing-org', 'test', 'Test service')
                    """
                )
        finally:
            target.close()

    def test_adds_phone_column_to_existing_petitions_schema(self):
        connection = sqlite3.connect(self.source_path)
        connection.execute(
            """
            CREATE TABLE petitions (
                id TEXT PRIMARY KEY,
                petition_ref TEXT UNIQUE NOT NULL,
                status TEXT,
                next_update_due TEXT,
                category TEXT
            )
            """
        )

        ensure_petitions_schema(connection)

        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(petitions)")
        }
        self.assertIn("complainant_phone", columns)
        connection.close()

    def test_moves_nrta_records_and_related_rows_idempotently(self):
        source = self.create_database(self.source_path)
        self.insert_petition(source, "piacb", "PIACB-2026-100001")
        self.insert_petition(source, "nrta", "NRTA-2026-100002")
        source.execute(
            """
            INSERT INTO petition_updates (id, petition_id, status, public_message)
            VALUES ('update-nrta', 'id-NRTA-2026-100002', 'RECEIVED', 'Received')
            """
        )
        source.execute(
            """
            INSERT INTO followup_events (id, petition_id, event_type, recipient)
            VALUES ('event-nrta', 'id-NRTA-2026-100002', 'STATUS_UPDATE', 'demo@example.test')
            """
        )
        source.execute(
            """
            INSERT INTO audit_log (id, petition_id, actor, action)
            VALUES ('audit-nrta', 'id-NRTA-2026-100002', 'test', 'REGISTERED')
            """
        )
        source.commit()
        source.close()

        self.assertEqual(
            migrate_nrta_records(self.source_path, self.target_path),
            1,
        )
        self.assertEqual(
            migrate_nrta_records(self.source_path, self.target_path),
            0,
        )

        source = sqlite3.connect(self.source_path)
        target = sqlite3.connect(self.target_path)
        try:
            self.assertEqual(
                source.execute(
                    "SELECT organization_id, COUNT(*) FROM petitions GROUP BY organization_id"
                ).fetchall(),
                [("piacb", 1)],
            )
            self.assertEqual(
                target.execute(
                    "SELECT organization_id, petition_ref FROM petitions"
                ).fetchall(),
                [("nrta", "NRTA-2026-100002")],
            )
            for table in ("petition_updates", "followup_events", "audit_log"):
                self.assertEqual(target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1)
                self.assertEqual(source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        finally:
            source.close()
            target.close()

    def test_refuses_to_merge_into_nonempty_nrta_database(self):
        source = self.create_database(self.source_path)
        self.insert_petition(source, "nrta", "NRTA-2026-100003")
        source.commit()
        source.close()

        target = self.create_database(self.target_path)
        self.insert_petition(target, "nrta", "NRTA-2026-100004")
        target.commit()
        target.close()

        with self.assertRaisesRegex(RuntimeError, "already contains records"):
            migrate_nrta_records(self.source_path, self.target_path)

        source = sqlite3.connect(self.source_path)
        try:
            self.assertEqual(
                source.execute(
                    "SELECT COUNT(*) FROM petitions WHERE organization_id = 'nrta'"
                ).fetchone()[0],
                1,
            )
        finally:
            source.close()

    def test_moves_nimc_records_and_related_rows_to_independent_database(self):
        target_path = os.path.join(self.temp_dir.name, "nimc.db")
        source = self.create_database(self.source_path)
        self.insert_petition(source, "nimc", "NIMC-2026-100005")
        self.insert_petition(source, "nrta", "NRTA-2026-100006")
        source.execute(
            """
            INSERT INTO petition_updates (id, petition_id, status, public_message)
            VALUES ('update-nimc', 'id-NIMC-2026-100005', 'RECEIVED', 'Received')
            """
        )
        source.execute(
            """
            INSERT INTO followup_events (id, petition_id, event_type, recipient)
            VALUES ('event-nimc', 'id-NIMC-2026-100005', 'STATUS_UPDATE', 'demo@example.test')
            """
        )
        source.execute(
            """
            INSERT INTO audit_log (id, petition_id, actor, action)
            VALUES ('audit-nimc', 'id-NIMC-2026-100005', 'test', 'REGISTERED')
            """
        )
        source.commit()
        source.close()

        self.assertEqual(
            migrate_nimc_records(self.source_path, target_path),
            1,
        )
        self.assertEqual(
            migrate_nimc_records(self.source_path, target_path),
            0,
        )

        source = sqlite3.connect(self.source_path)
        target = sqlite3.connect(target_path)
        try:
            self.assertEqual(
                source.execute(
                    "SELECT organization_id, petition_ref FROM petitions"
                ).fetchall(),
                [("nrta", "NRTA-2026-100006")],
            )
            self.assertEqual(
                target.execute(
                    "SELECT organization_id, petition_ref FROM petitions"
                ).fetchall(),
                [("nimc", "NIMC-2026-100005")],
            )
            for table in ("petition_updates", "followup_events", "audit_log"):
                self.assertEqual(
                    target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                    0,
                )
        finally:
            source.close()
            target.close()


if __name__ == "__main__":
    unittest.main()
