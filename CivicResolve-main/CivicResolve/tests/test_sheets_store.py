import unittest

from sheets_store import (
    LEGACY_FOLLOWUPS_WORKSHEET,
    LEGACY_UPDATES_WORKSHEET,
    NIMC_ENROLMENT_WORKSHEET,
    ORGANIZATION_RECORD_TYPES,
    ORGANIZATION_WORKSHEET_NAMES,
    GoogleSheetsStore,
)


class MemoryWorksheet:
    def __init__(self):
        self.rows = [["id", "created_at", "record_type", "json"]]

    @property
    def row_count(self):
        return 100

    def row_values(self, row_number):
        return self.rows[row_number - 1]

    def append_row(self, row, value_input_option=None):
        self.rows.append(row)

    def get_all_values(self):
        return self.rows

    def update(self, range_name, values, value_input_option=None):
        row_number = int(range_name.split(":")[0][1:])
        self.rows[row_number - 1] = values[0]


class GoogleSheetsStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = GoogleSheetsStore.__new__(GoogleSheetsStore)
        self.store._worksheet_cache = {
            LEGACY_FOLLOWUPS_WORKSHEET: MemoryWorksheet(),
            LEGACY_UPDATES_WORKSHEET: MemoryWorksheet(),
            NIMC_ENROLMENT_WORKSHEET: MemoryWorksheet(),
        }
        for organization_worksheet in ORGANIZATION_WORKSHEET_NAMES.values():
            self.store._worksheet_cache[organization_worksheet] = MemoryWorksheet()
            for record_type in ORGANIZATION_RECORD_TYPES:
                self.store._worksheet_cache[
                    f"{organization_worksheet}_{record_type}"
                ] = MemoryWorksheet()

    def test_petitions_are_written_to_the_responsible_organization(self):
        for organization_id, worksheet_name in ORGANIZATION_WORKSHEET_NAMES.items():
            petition = {
                "id": f"id-{organization_id}",
                "petition_ref": f"{organization_id.upper()}-2026-123456",
                "organization_id": organization_id,
                "status": "RECEIVED",
            }

            self.store.register_petition(petition)

            self.assertEqual(
                self.store.get_petition(
                    organization_id,
                    petition["petition_ref"],
                ),
                petition,
            )
            self.assertEqual(len(self.store._worksheet_cache[worksheet_name].rows), 2)

    def test_followups_and_audits_use_organization_specific_sheets(self):
        for organization_id, organization_worksheet in ORGANIZATION_WORKSHEET_NAMES.items():
            petition_id = f"petition-{organization_id}"
            event = {
                "id": f"followup-{organization_id}",
                "created_at": "2026-12-14T10:00:00",
                "event_type": "STATUS_UPDATE",
                "approval_status": "PROCESSING",
            }
            audit = {
                "id": f"audit-{organization_id}",
                "created_at": "2026-12-14T10:00:00",
                "action": "FOLLOWUP_EMAIL_PROCESSING",
            }

            self.store.add_followup(organization_id, petition_id, event)
            self.store.add_audit(organization_id, petition_id, audit)
            self.store.update_followup(
                organization_id,
                event["id"],
                {"approval_status": "SENT"},
            )

            followups = self.store.get_followups(organization_id, petition_id)
            self.assertEqual(len(followups), 1)
            self.assertEqual(followups[0]["organization_id"], organization_id)
            self.assertEqual(followups[0]["approval_status"], "SENT")
            self.assertEqual(
                self.store._worksheet_cache[
                    f"{organization_worksheet}_AUDIT"
                ].rows[1][2],
                "audit",
            )

        self.assertEqual(
            len(self.store._worksheet_cache[LEGACY_FOLLOWUPS_WORKSHEET].rows),
            1,
        )

    def test_updates_are_written_to_organization_specific_sheets(self):
        self.store.add_update(
            "nimc",
            "petition-nimc",
            {
                "id": "update-nimc",
                "created_at": "2026-12-14T10:00:00",
                "status": "RECEIVED",
                "public_message": "Received",
                "is_public": True,
            },
        )

        updates = self.store.get_updates("nimc", "petition-nimc", public_only=True)

        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["organization_id"], "nimc")
        self.assertEqual(
            self.store._worksheet_cache["NIMC_UPDATES"].rows[1][2],
            "petition_update",
        )
        self.assertEqual(
            len(self.store._worksheet_cache[LEGACY_UPDATES_WORKSHEET].rows),
            1,
        )


if __name__ == "__main__":
    unittest.main()
