"""Google Sheets persistence for CivicResolve's existing database worksheets.

Records stay inside the PIACB_Database, NRTA_Database, and NIMC_Database
worksheets. Table headers are detected at runtime so appending one record never
overwrites another table section in the same worksheet.
"""

import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Optional

import gspread
from google.oauth2.credentials import Credentials

from organizations import get_organization

SHEET_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]

ORGANIZATION_WORKSHEET_NAMES = {
    "piacb": "PIACB_Database",
    "nrta": "NRTA_Database",
    "nimc": "NIMC_Database",
}

# Required header sets distinguish table sections from titles and data rows.
TABLE_SIGNATURES = {
    "petitions": {"petitionref", "category", "priority", "status", "summary"},
    "applications": {"applicationref", "submitteddate", "servicetype", "status"},
    "enrolments": {"receiptid", "fullname", "emailaddress", "createddate", "status"},
    "followups": {
        "messageid",
        "referenceid",
        "sentdate",
        "recipientemail",
        "subject",
        "status",
        "messagesummary",
        "followupreason",
    },
    "updates": {
        "updateid",
        "referenceid",
        "createddate",
        "status",
        "publicmessage",
        "ispublic",
    },
    "audits": {"auditid", "createddate", "action", "details"},
}

UPDATE_HEADERS = [
    "Update_ID",
    "Reference_ID",
    "Created_Date",
    "Status",
    "Public_Message",
    "Internal_Note",
    "Is_Public",
    "Actor_ID",
]
AUDIT_HEADERS = [
    "Audit_ID",
    "Reference_ID",
    "Created_Date",
    "Actor",
    "Action",
    "Details",
]


def sheets_enabled() -> bool:
    backend = os.getenv("DATA_BACKEND", "").strip().lower()
    return backend == "googlesheets" and bool(
        os.getenv("GOOGLE_SHEET_ID", "").strip()
    )


def load_oauth_credentials() -> Credentials:
    token_path = os.getenv(
        "GOOGLE_OAUTH_TOKEN_PATH",
        os.path.join(os.path.dirname(__file__), ".google-oauth-token.json"),
    )
    if not os.path.isfile(token_path):
        raise RuntimeError(
            "Google OAuth token not found. Run google_sheets_oauth_setup.py "
            "and keep the generated token file outside source control."
        )

    with open(token_path, "r", encoding="utf-8") as token_file:
        token_data = json.load(token_file)

    required = ("client_id", "client_secret", "refresh_token")
    missing = [key for key in required if not token_data.get(key)]
    if missing:
        raise RuntimeError(
            "Google OAuth token is incomplete. Missing: " + ", ".join(missing)
        )

    return Credentials(
        token=token_data.get("token"),
        refresh_token=token_data["refresh_token"],
        token_uri=token_data.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=token_data["client_id"],
        client_secret=token_data["client_secret"],
        scopes=SHEET_SCOPES,
    )


class GoogleSheetsStore:
    def __init__(self) -> None:
        sheet_id = os.getenv("GOOGLE_SHEET_ID", "").strip()
        if not sheet_id:
            raise RuntimeError("Set GOOGLE_SHEET_ID in the local environment.")

        credentials = load_oauth_credentials()
        client = gspread.authorize(credentials)
        self.spreadsheet = client.open_by_key(sheet_id)
        self._worksheet_cache: dict[str, gspread.Worksheet] = {}
        for name in ORGANIZATION_WORKSHEET_NAMES.values():
            self._get_worksheet(name)

    @staticmethod
    def _organization_worksheet_name(
        organization_id: str,
        record_type: str = "PETITIONS",
    ) -> str:
        # Record types are table sections, not separate worksheets.
        if record_type not in {
            "PETITIONS",
            "UPDATES",
            "FOLLOWUPS",
            "AUDIT",
            "ENROLMENTS",
        }:
            raise ValueError(f"Unsupported organization record type: {record_type}")
        try:
            return ORGANIZATION_WORKSHEET_NAMES[organization_id]
        except KeyError as error:
            raise ValueError(
                f"Unsupported organization ID: {organization_id}"
            ) from error

    def _get_worksheet(self, name: str) -> gspread.Worksheet:
        if name in self._worksheet_cache:
            return self._worksheet_cache[name]
        try:
            worksheet = self.spreadsheet.worksheet(name)
        except gspread.WorksheetNotFound as error:
            raise RuntimeError(
                f"Required database worksheet {name!r} does not exist. "
                "CivicResolve will not create worksheets automatically."
            ) from error
        self._worksheet_cache[name] = worksheet
        return worksheet

    @staticmethod
    def _normalize_header(value: Any) -> str:
        return "".join(character.lower() for character in str(value) if character.isalnum())

    @classmethod
    def _header_matches(cls, row: list[str], table_type: str) -> bool:
        headers = {cls._normalize_header(value) for value in row if value}
        return TABLE_SIGNATURES[table_type].issubset(headers)

    @classmethod
    def _header_columns(cls, row: list[str]) -> dict[str, int]:
        columns: dict[str, int] = {}
        for index, value in enumerate(row):
            normalized = cls._normalize_header(value)
            if normalized:
                # Some database sheets repeat tables side by side; use the main block.
                columns.setdefault(normalized, index)
        return columns

    def _find_table(
        self,
        worksheet: gspread.Worksheet,
        table_type: str,
    ) -> Optional[tuple[int, dict[str, int], list[str]]]:
        rows = worksheet.get_all_values()
        for row_number, row in enumerate(rows, start=1):
            if self._header_matches(row, table_type):
                return row_number, self._header_columns(row), row
        return None

    def _table_boundary(
        self,
        rows: list[list[str]],
        header_row: int,
    ) -> Optional[int]:
        for row_number, row in enumerate(rows, start=1):
            if row_number <= header_row:
                continue
            # Stop before the next recognized table so appends cannot cross sections.
            if any(self._header_matches(row, name) for name in TABLE_SIGNATURES):
                return row_number
        return None

    @staticmethod
    def _column_letter(column_number: int) -> str:
        letters = ""
        while column_number:
            column_number, remainder = divmod(column_number - 1, 26)
            letters = chr(65 + remainder) + letters
        return letters

    @staticmethod
    def _cell_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "Yes" if value else "No"
        return str(value)

    @staticmethod
    def _parse_bool(value: Any) -> bool:
        return str(value or "").strip().lower() in {"1", "true", "yes", "y"}

    @staticmethod
    def _date_value(value: Any) -> str:
        return str(value or "")[:10]

    @staticmethod
    def _summary(petition: dict[str, Any]) -> str:
        # The existing petition tables provide one Summary column for both fields.
        title = str(petition.get("complaint_title") or "").strip()
        description = str(petition.get("complaint_description") or "").strip()
        if title and description and title != description:
            return f"{title}\n\n{description}"
        return title or description

    @staticmethod
    def _split_summary(summary: str, category: str) -> tuple[str, str]:
        if "\n\n" in summary:
            return tuple(summary.split("\n\n", 1))  # type: ignore[return-value]
        return category or "Petition", summary

    def _row_values(
        self,
        columns: dict[str, int],
        values: dict[str, Any],
    ) -> list[str]:
        if not columns:
            raise RuntimeError("The destination table does not have any columns.")
        row = [""] * (max(columns.values()) + 1)
        for field, value in values.items():
            column = columns.get(self._normalize_header(field))
            if column is not None:
                row[column] = self._cell_text(value)
        return row

    def _write_table_row(
        self,
        worksheet: gspread.Worksheet,
        table_type: str,
        values: dict[str, Any],
        key_field: str,
        key_value: str,
    ) -> int:
        # Use the record key to make retries update the same row rather than duplicate it.
        table = self._find_table(worksheet, table_type)
        if table is None:
            headers = UPDATE_HEADERS if table_type == "updates" else AUDIT_HEADERS
            worksheet.append_row(headers, value_input_option="RAW")
            table = self._find_table(worksheet, table_type)
            if table is None:
                raise RuntimeError(f"Could not create the {table_type} table.")

        header_row, columns, _ = table
        key_column = columns.get(self._normalize_header(key_field))
        if key_column is None:
            raise RuntimeError(
                f"The {table_type} table is missing its {key_field!r} column."
            )

        rows = worksheet.get_all_values()
        boundary = self._table_boundary(rows, header_row)
        last_row = (boundary - 1) if boundary is not None else len(rows)
        target_row = None
        for row_number in range(header_row + 1, last_row + 1):
            row = rows[row_number - 1]
            if key_column < len(row) and row[key_column] == key_value:
                target_row = row_number
                break

        if target_row is None:
            for row_number in range(header_row + 1, last_row + 1):
                row = rows[row_number - 1]
                if not any(
                    index < len(row) and row[index].strip()
                    for index in columns.values()
                ):
                    target_row = row_number
                    break

        row_values = self._row_values(columns, values)
        end_column = self._column_letter(len(row_values))
        if target_row is None:
            target_row = last_row + 1
            if boundary is not None:
                # Grow this table immediately before the next table's header.
                worksheet.insert_rows(
                    [[""] * len(row_values)],
                    row=boundary,
                    value_input_option="RAW",
                )
                target_row = boundary

        worksheet.update(
            range_name=f"A{target_row}:{end_column}{target_row}",
            values=[row_values],
            value_input_option="RAW",
        )
        return target_row

    def _iter_table(
        self,
        worksheet: gspread.Worksheet,
        table_type: str,
    ) -> list[tuple[dict[str, str], int]]:
        table = self._find_table(worksheet, table_type)
        if table is None:
            return []
        header_row, columns, _ = table
        rows = worksheet.get_all_values()
        boundary = self._table_boundary(rows, header_row)
        last_row = boundary - 1 if boundary is not None else len(rows)
        records: list[tuple[dict[str, str], int]] = []
        for row_number in range(header_row + 1, last_row + 1):
            row = rows[row_number - 1]
            if not any(value.strip() for value in row):
                continue
            record = {
                name: row[index] if index < len(row) else ""
                for name, index in columns.items()
            }
            # Sheets can contain section labels inside a table's vertical range.
            if table_type == "petitions" and not record.get(
                "petitionref", ""
            ).upper().startswith(("PIACB-", "NRTA-", "NIMC-")):
                continue
            records.append((record, row_number))
        return records

    def _petition_values(self, petition: dict[str, Any]) -> dict[str, Any]:
        organization_id = petition["organization_id"]
        return {
            "petition_ref": petition["petition_ref"],
            "profile": petition.get("profile") or organization_id.upper(),
            "created_date": self._date_value(
                petition.get("created_at") or petition.get("created_date")
            ),
            "category": petition.get("category"),
            "priority": petition.get("priority"),
            "status": petition.get("status"),
            "summary": self._summary(petition),
            "location": petition.get("location"),
            "incident_period": petition.get("incident_period"),
            "alleged_entity": petition.get("alleged_entity"),
            "anonymous": petition.get("anonymous", False),
            "contact_email": petition.get("complainant_email"),
            "email_consent": petition.get(
                "email_acknowledgement_consent",
                petition.get("email_consent", False),
            ),
            "petitioner_name": petition.get("complainant_name"),
            "petitioner_phone": petition.get("complainant_phone"),
            "assigned_department": petition.get("assigned_department"),
            "assigned_officer": petition.get("assigned_officer"),
        }

    def register_petition(self, petition: dict[str, Any]) -> None:
        organization_id = petition["organization_id"]
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id)
        )
        self._write_table_row(
            worksheet,
            "petitions",
            self._petition_values(petition),
            "petition_ref",
            petition["petition_ref"],
        )

    def _petition_from_row(
        self,
        organization_id: str,
        row: dict[str, str],
    ) -> dict[str, Any]:
        category = row.get("category", "")
        summary = row.get("summary", "")
        title, description = self._split_summary(summary, category)
        complainant_name = row.get("petitionername", "")
        complainant_email = row.get("contactemail", "")
        complainant_phone = row.get("petitionerphone", "")
        anonymous_value = row.get("anonymous")
        # NRTA/NIMC tables have no Anonymous column, so infer it from blank contacts.
        anonymous = (
            self._parse_bool(anonymous_value)
            if anonymous_value
            else not bool(complainant_name or complainant_email or complainant_phone)
        )
        return {
            "id": row.get("petitionref", ""),
            "petition_ref": row.get("petitionref", ""),
            "organization_id": organization_id,
            "organization_name": get_organization(organization_id)["name"],
            "created_at": row.get("createddate", ""),
            "updated_at": row.get("createddate", ""),
            "complainant_name": complainant_name or None,
            "complainant_email": complainant_email or None,
            "complainant_phone": complainant_phone or None,
            "anonymous": 1 if anonymous else 0,
            "complaint_title": title,
            "complaint_description": description,
            "category": category,
            "priority": row.get("priority", ""),
            "alleged_entity": row.get("allegedentity") or None,
            "agency_involved": None,
            "location": row.get("location") or None,
            "incident_period": row.get("incidentperiod") or None,
            "assigned_department": row.get("assigneddepartment") or None,
            "assigned_officer": row.get("assignedofficer") or None,
            "assigned_officer_id": row.get("assignedofficer") or None,
            "status": row.get("status", ""),
            "acknowledgement_sent": 0,
            "email_acknowledgement_consent": 1
            if self._parse_bool(row.get("emailconsent"))
            else 0,
            "initial_update_due": None,
            "next_update_due": None,
            "followup_count": 0,
            "confidentiality_flag": 0,
            "public_summary": summary,
            "last_update_at": None,
            "closure_date": None,
            "closure_reason": None,
        }

    def get_petition(
        self,
        organization_id: str,
        petition_ref: str,
    ) -> Optional[dict[str, Any]]:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id)
        )
        for row, _ in reversed(self._iter_table(worksheet, "petitions")):
            if row.get("petitionref", "").upper() == petition_ref.upper():
                return self._petition_from_row(organization_id, row)
        return None

    def search_petitions(
        self,
        organization_ids: list[str],
        query: str = "",
        category: Optional[str] = None,
        status: Optional[str] = None,
        complainant_email: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        query = query.lower()
        for organization_id in organization_ids:
            worksheet = self._get_worksheet(
                self._organization_worksheet_name(organization_id)
            )
            for row, _ in self._iter_table(worksheet, "petitions"):
                record = self._petition_from_row(organization_id, row)
                searchable = " ".join(
                    str(record.get(field) or "")
                    for field in (
                        "complaint_title",
                        "complaint_description",
                        "category",
                        "agency_involved",
                    )
                ).lower()
                if query and query not in searchable:
                    continue
                if category and category.lower() not in str(
                    record.get("category", "")
                ).lower():
                    continue
                if status and status != record.get("status"):
                    continue
                if complainant_email and complainant_email != record.get(
                    "complainant_email"
                ):
                    continue
                results.append(record)
        results.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return results

    def update_petition_status(
        self,
        organization_id: str,
        petition_ref: str,
        status: str,
        next_update_due: Optional[str],
        now: str,
    ) -> bool:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id)
        )
        table = self._find_table(worksheet, "petitions")
        if table is None:
            return False
        _, columns, _ = table
        reference_column = columns.get("petitionref")
        status_column = columns.get("status")
        if reference_column is None or status_column is None:
            raise RuntimeError("The petition table is missing required columns.")
        for row, row_number in reversed(self._iter_table(worksheet, "petitions")):
            if row.get("petitionref", "").upper() != petition_ref.upper():
                continue
            column = self._column_letter(status_column + 1)
            worksheet.update(
                range_name=f"{column}{row_number}:{column}{row_number}",
                values=[[status]],
                value_input_option="RAW",
            )
            return True
        return False

    def add_update(
        self,
        organization_id: str,
        petition_id: str,
        update: dict[str, Any],
    ) -> None:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id, "UPDATES")
        )
        self._write_table_row(
            worksheet,
            "updates",
            {
                "update_id": update["id"],
                "reference_id": petition_id,
                "created_date": update.get("created_at"),
                "status": update.get("status"),
                "public_message": update.get("public_message"),
                "internal_note": update.get("internal_note"),
                "is_public": update.get("is_public", False),
                "actor_id": update.get("actor_id"),
            },
            "update_id",
            update["id"],
        )

    def get_updates(
        self,
        organization_id: str,
        petition_id: str,
        public_only: bool = False,
    ) -> list[dict[str, Any]]:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id, "UPDATES")
        )
        updates = []
        for row, _ in self._iter_table(worksheet, "updates"):
            if row.get("referenceid") != petition_id:
                continue
            is_public = self._parse_bool(row.get("ispublic"))
            if public_only and not is_public:
                continue
            updates.append(
                {
                    "id": row.get("updateid", ""),
                    "organization_id": organization_id,
                    "petition_id": petition_id,
                    "created_at": row.get("createddate", ""),
                    "status": row.get("status", ""),
                    "public_message": row.get("publicmessage", ""),
                    "internal_note": row.get("internalnote", ""),
                    "is_public": is_public,
                    "actor_id": row.get("actorid", ""),
                }
            )
        updates.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return updates

    def add_followup(
        self,
        organization_id: str,
        petition_id: str,
        event: dict[str, Any],
    ) -> None:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id, "FOLLOWUPS")
        )
        table = self._find_table(worksheet, "followups")
        if table is None:
            raise RuntimeError(
                f"The {organization_id.upper()} database is missing its follow-up table."
            )
        header_row, columns, _ = table
        details_column = columns.get("eventdetailsjson")
        if details_column is None:
            # Column I is the unused space after the existing A:H follow-up table.
            # Keep the full event there because the visible table omits delivery metadata.
            details_column = 8
            if len(table[2]) > details_column and table[2][details_column].strip():
                raise RuntimeError(
                    "The existing follow-up table has no safe column for event details."
                )
            column = self._column_letter(details_column + 1)
            worksheet.update(
                range_name=f"{column}{header_row}:{column}{header_row}",
                values=[["Event_Details_JSON"]],
                value_input_option="RAW",
            )
            table = self._find_table(worksheet, "followups")
            if table is None:
                raise RuntimeError("Could not update the follow-up table headers.")
            _, columns, _ = table
        event_values = {
            "message_id": event["id"],
            "reference_id": petition_id,
            "sent_date": event.get("created_at"),
            "recipient_email": event.get("recipient"),
            "subject": event.get("subject") or event.get("event_type"),
            "status": event.get("approval_status"),
            "message_summary": event.get("message_summary") or event.get("result"),
            "followup_reason": event.get("event_type"),
            "event_details_json": json.dumps(event, ensure_ascii=False),
        }
        self._write_table_row(
            worksheet,
            "followups",
            event_values,
            "message_id",
            event["id"],
        )

    def update_followup(
        self,
        organization_id: str,
        event_id: str,
        updates: dict[str, Any],
    ) -> None:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id, "FOLLOWUPS")
        )
        table = self._find_table(worksheet, "followups")
        if table is None:
            return
        _, columns, _ = table
        details_column = columns.get("eventdetailsjson")
        for row, row_number in self._iter_table(worksheet, "followups"):
            if row.get("messageid") != event_id:
                continue
            details = {}
            if details_column is not None:
                raw_details = row.get("eventdetailsjson", "")
                if raw_details:
                    details = json.loads(raw_details)
            details.update(updates)
            self._write_table_row(
                worksheet,
                "followups",
                {
                    "message_id": event_id,
                    "reference_id": row.get("referenceid"),
                    "sent_date": row.get("sentdate"),
                    "recipient_email": row.get("recipientemail"),
                    "subject": row.get("subject"),
                    "status": updates.get("approval_status", row.get("status")),
                    "message_summary": row.get("messagesummary"),
                    "followup_reason": row.get("followupreason"),
                    "event_details_json": json.dumps(details, ensure_ascii=False),
                },
                "message_id",
                event_id,
            )
            return

    def get_followups(
        self,
        organization_id: str,
        petition_id: str,
    ) -> list[dict[str, Any]]:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id, "FOLLOWUPS")
        )
        table = self._find_table(worksheet, "followups")
        details_column = table[1].get("eventdetailsjson") if table else None
        events = []
        for row, _ in self._iter_table(worksheet, "followups"):
            if row.get("referenceid") != petition_id:
                continue
            details = {}
            if details_column is not None and row.get("eventdetailsjson"):
                details = json.loads(row["eventdetailsjson"])
            events.append(
                {
                    **details,
                    "id": row.get("messageid", ""),
                    "organization_id": organization_id,
                    "petition_id": petition_id,
                    "created_at": row.get("sentdate", ""),
                    "recipient": row.get("recipientemail", ""),
                    "subject": row.get("subject", ""),
                    "approval_status": row.get("status", ""),
                    "message_summary": row.get("messagesummary", ""),
                    "event_type": row.get("followupreason", ""),
                }
            )
        events.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return events

    def add_audit(
        self,
        organization_id: str,
        petition_id: Optional[str],
        audit: dict[str, Any],
    ) -> None:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id, "AUDIT")
        )
        self._write_table_row(
            worksheet,
            "audits",
            {
                "audit_id": audit["id"],
                "reference_id": petition_id or "",
                "created_date": audit.get("created_at"),
                "actor": audit.get("actor"),
                "action": audit.get("action"),
                "details": audit.get("details"),
            },
            "audit_id",
            audit["id"],
        )

    def create_enrolment(self, enrolment: dict[str, Any]) -> str:
        application_id = enrolment["application_id"]
        worksheet = self._get_worksheet(ORGANIZATION_WORKSHEET_NAMES["nimc"])
        self._write_table_row(
            worksheet,
            "enrolments",
            {
                "receipt_id": application_id,
                "full_name": enrolment.get("full_name"),
                "email_address": enrolment.get("email"),
                "phone_number": enrolment.get("phone"),
                "state_region": enrolment.get("state_or_region"),
                "lga": enrolment.get("local_government"),
                "local_storage_consent": "Yes",
                "created_date": self._date_value(
                    enrolment.get("created_at") or enrolment.get("submitted_at")
                ),
                "status": enrolment.get("status"),
            },
            "receipt_id",
            application_id,
        )
        return application_id

    def migrate_sqlite(self, sqlite_paths: dict[str, str]) -> int:
        # Import petitions only; leave the source SQLite files unchanged.
        migrated = 0
        for organization_id, sqlite_path in sqlite_paths.items():
            if not os.path.isfile(sqlite_path):
                continue
            connection = sqlite3.connect(sqlite_path)
            connection.row_factory = sqlite3.Row
            try:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                if "petitions" not in tables:
                    continue
                for row in connection.execute("SELECT * FROM petitions"):
                    record = dict(row)
                    record["organization_id"] = record.get(
                        "organization_id",
                        organization_id,
                    )
                    if record["organization_id"] != organization_id:
                        continue
                    if not self.get_petition(
                        organization_id,
                        record["petition_ref"],
                    ):
                        self.register_petition(record)
                        migrated += 1
            finally:
                connection.close()
        return migrated
