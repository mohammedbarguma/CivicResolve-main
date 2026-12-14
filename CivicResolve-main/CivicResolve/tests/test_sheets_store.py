import unittest

import gspread

from sheets_store import GoogleSheetsStore, ORGANIZATION_WORKSHEET_NAMES


def build_worksheet(name):
    rows = [[""] * 26 for _ in range(20)]
    if name == "PIACB_Database":
        rows[0][:13] = [
            "Petition_Ref",
            "Profile",
            "Created_Date",
            "Category",
            "Priority",
            "Status",
            "Summary",
            "Location",
            "Incident_Period",
            "Alleged_Entity",
            "Anonymous",
            "Contact_Email",
            "Email_Consent",
        ]
        rows[17][:8] = [
            "Message_ID",
            "Reference_ID",
            "Sent_Date",
            "Recipient_Email",
            "Subject",
            "Status",
            "Message_Summary",
            "Followup_Reason",
        ]
    elif name == "NRTA_Database":
        petition_headers = [
            "Petition_Ref",
            "Created_Date",
            "Category",
            "Priority",
            "Status",
            "Summary",
            "Location",
            "Petitioner_Name",
            "Contact_Email",
            "Petitioner_Phone",
            "Assigned_Department",
            "Assigned_Officer",
        ]
        rows[6][:12] = petition_headers
        rows[6][12:19] = [
            "Petition_Ref",
            "Created_Date",
            "Category",
            "Priority",
            "Status",
            "Summary",
            "Location",
        ]
        rows[12][:9] = [
            "Application_Ref",
            "Submitted_Date",
            "Service_Type",
            "Status",
            "Applicant_Name",
            "Contact_Email",
            "Applicant_Phone",
            "Location",
            "Assigned_Officer",
        ]
        rows[19][:8] = [
            "Message_ID",
            "Reference_ID",
            "Sent_Date",
            "Recipient_Email",
            "Subject",
            "Status",
            "Message_Summary",
            "Followup_Reason",
        ]
        rows[19][19:26] = [
            "Message_ID",
            "Reference_ID",
            "Sent_Date",
            "Recipient_Email",
            "Subject",
            "Status",
            "Message_Summary",
        ]
    else:
        rows[6][:12] = [
            "Petition_Ref",
            "Created_Date",
            "Category",
            "Priority",
            "Status",
            "Summary",
            "Location",
            "Petitioner_Name",
            "Contact_Email",
            "Petitioner_Phone",
            "Assigned_Department",
            "Assigned_Officer",
        ]
        rows[11][:9] = [
            "Receipt_ID",
            "Full_Name",
            "Email_Address",
            "Phone_Number",
            "State_Region",
            "LGA",
            "Local_Storage_Consent",
            "Created_Date",
            "Status",
        ]
        rows[19][:8] = [
            "Message_ID",
            "Reference_ID",
            "Sent_Date",
            "Recipient_Email",
            "Subject",
            "Status",
            "Message_Summary",
            "Followup_Reason",
        ]
    return MemoryWorksheet(rows)


class MemoryWorksheet:
    def __init__(self, rows):
        self.rows = rows

    def get_all_values(self):
        return self.rows

    def append_row(self, row, value_input_option=None):
        self.rows.append(list(row))

    def insert_rows(self, rows, row, value_input_option=None):
        for offset, values in enumerate(rows):
            self.rows.insert(row - 1 + offset, list(values))

    def update(self, range_name, values, value_input_option=None):
        start, end = range_name.split(":")
        start_column, start_row = self._parse_cell(start)
        end_column, end_row = self._parse_cell(end)
        for row_offset, values_row in enumerate(values):
            target_row = start_row - 1 + row_offset
            while len(self.rows) <= target_row:
                self.rows.append([])
            while len(self.rows[target_row]) < end_column:
                self.rows[target_row].append("")
            for column_offset, value in enumerate(values_row):
                self.rows[target_row][start_column - 1 + column_offset] = value

    @staticmethod
    def _parse_cell(cell):
        letters = "".join(character for character in cell if character.isalpha())
        row = int("".join(character for character in cell if character.isdigit()))
        column = 0
        for character in letters:
            column = column * 26 + ord(character.upper()) - 64
        return column, row


class MemorySpreadsheet:
    def __init__(self):
        self.worksheets = {
            name: build_worksheet(name)
            for name in ORGANIZATION_WORKSHEET_NAMES.values()
        }

    def worksheet(self, name):
        if name not in self.worksheets:
            raise gspread.WorksheetNotFound(name)
        return self.worksheets[name]

    def add_worksheet(self, **kwargs):
        raise AssertionError("CivicResolve must not create worksheets.")


class GoogleSheetsStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = GoogleSheetsStore.__new__(GoogleSheetsStore)
        self.store.spreadsheet = MemorySpreadsheet()
        self.store._worksheet_cache = {}

    def test_petitions_use_existing_organization_database_tables(self):
        for organization_id, worksheet_name in ORGANIZATION_WORKSHEET_NAMES.items():
            petition = {
                "id": f"{organization_id.upper()}-2026-123456",
                "petition_ref": f"{organization_id.upper()}-2026-123456",
                "organization_id": organization_id,
                "created_at": "2026-12-14T10:00:00",
                "complaint_title": "Synthetic test petition",
                "complaint_description": "A test description.",
                "category": "Test category",
                "priority": "HIGH",
                "status": "RECEIVED",
                "complainant_name": "Test User",
                "complainant_email": "test@example.org",
                "complainant_phone": "555-0100",
                "assigned_department": "Test Department",
            }

            self.store.register_petition(petition)

            stored = self.store.get_petition(
                organization_id,
                petition["petition_ref"],
            )
            self.assertEqual(stored["petition_ref"], petition["petition_ref"])
            self.assertEqual(stored["complaint_title"], "Synthetic test petition")
            self.assertEqual(stored["complainant_email"], "test@example.org")
            worksheet = self.store._get_worksheet(worksheet_name)
            self.assertEqual(
                worksheet.rows[0 if organization_id == "piacb" else 6][:1],
                ["Petition_Ref"],
            )
            self.assertEqual(len(self.store.spreadsheet.worksheets), 3)

    def test_followups_updates_and_audits_share_the_database_worksheet(self):
        petition_ref = "NRTA-2026-123456"
        worksheet = self.store._get_worksheet("NRTA_Database")
        self.store.register_petition(
            {
                "id": petition_ref,
                "petition_ref": petition_ref,
                "organization_id": "nrta",
                "created_at": "2026-12-14T10:00:00",
                "complaint_title": "Test petition",
                "complaint_description": "Test description",
                "category": "Test category",
                "priority": "NORMAL",
                "status": "RECEIVED",
            }
        )
        self.store.add_followup(
            "nrta",
            petition_ref,
            {
                "id": "event-1",
                "created_at": "2026-12-14T10:01:00",
                "event_type": "ACKNOWLEDGEMENT",
                "approval_status": "PROCESSING",
                "dry_run": True,
            },
        )
        self.store.update_followup(
            "nrta",
            "event-1",
            {"approval_status": "SENT", "result": "Delivered"},
        )
        self.store.add_update(
            "nrta",
            petition_ref,
            {
                "id": "update-1",
                "created_at": "2026-12-14T10:02:00",
                "status": "UNDER_INVESTIGATION",
                "public_message": "Review started.",
                "is_public": True,
            },
        )
        self.store.add_audit(
            "nrta",
            petition_ref,
            {
                "id": "audit-1",
                "created_at": "2026-12-14T10:03:00",
                "actor": "CivicResolve",
                "action": "STATUS_UPDATE",
                "details": '{"status":"UNDER_INVESTIGATION"}',
            },
        )

        followups = self.store.get_followups("nrta", petition_ref)
        updates = self.store.get_updates("nrta", petition_ref, public_only=True)
        self.assertEqual(followups[0]["approval_status"], "SENT")
        self.assertTrue(followups[0]["dry_run"])
        self.assertEqual(followups[0]["result"], "Delivered")
        self.assertEqual(updates[0]["public_message"], "Review started.")
        self.assertTrue(
            self.store.update_petition_status(
                "nrta",
                petition_ref,
                "UNDER_INVESTIGATION",
                None,
                "2026-12-14T10:04:00",
            )
        )
        self.assertEqual(
            self.store.get_petition("nrta", petition_ref)["status"],
            "UNDER_INVESTIGATION",
        )
        self.assertEqual(len(self.store.spreadsheet.worksheets), 3)
        self.assertTrue(
            any("Audit_ID" in row for row in worksheet.rows)
        )

    def test_nimc_enrolments_append_to_existing_enrolment_table(self):
        enrolment = {
            "application_id": "NIMC-DEMO-TEST001",
            "full_name": "Synthetic User",
            "email": "test@example.org",
            "phone": "555-0100",
            "state_or_region": "Test State",
            "local_government": "Test LGA",
            "submitted_at": "2026-12-14T10:00:00",
            "status": "DEMO_SUBMITTED",
        }

        self.assertEqual(
            self.store.create_enrolment(enrolment),
            enrolment["application_id"],
        )

        rows = self.store._get_worksheet("NIMC_Database").rows
        self.assertEqual(rows[11][0], "Receipt_ID")
        self.assertEqual(rows[12][0], enrolment["application_id"])
        self.assertEqual(rows[12][1], "Synthetic User")
        self.assertEqual(len(self.store.spreadsheet.worksheets), 3)

    def test_missing_database_worksheet_is_not_created(self):
        with self.assertRaisesRegex(RuntimeError, "will not create worksheets"):
            self.store._get_worksheet("NRTA")


if __name__ == "__main__":
    unittest.main()
