import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Optional

import gspread
from google.oauth2.credentials import Credentials


SHEET_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]

ORGANIZATION_WORKSHEET_NAMES = {
    "piacb": "PIACB",
    "nrta": "NRTA",
    "nimc": "NIMC",
}
ORGANIZATION_RECORD_TYPES = ("UPDATES", "FOLLOWUPS", "AUDIT")
LEGACY_UPDATES_WORKSHEET = "UPDATES"
LEGACY_FOLLOWUPS_WORKSHEET = "FOLLOWUPS"
NIMC_ENROLMENT_WORKSHEET = "NIMC_ENROLMENTS"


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

        for organization_worksheet in ORGANIZATION_WORKSHEET_NAMES.values():
            self._get_worksheet(organization_worksheet)
            for record_type in ORGANIZATION_RECORD_TYPES:
                self._get_worksheet(f"{organization_worksheet}_{record_type}")
        self._get_worksheet(NIMC_ENROLMENT_WORKSHEET)

    @staticmethod
    def _organization_worksheet_name(
        organization_id: str,
        record_type: str = "PETITIONS",
    ) -> str:
        try:
            worksheet_name = ORGANIZATION_WORKSHEET_NAMES[organization_id]
        except KeyError as error:
            raise ValueError(
                f"Unsupported organization ID: {organization_id}"
            ) from error
        if record_type == "PETITIONS":
            return worksheet_name
        if record_type not in ORGANIZATION_RECORD_TYPES:
            raise ValueError(f"Unsupported organization record type: {record_type}")
        return f"{worksheet_name}_{record_type}"

    def _get_worksheet(self, name: str) -> gspread.Worksheet:
        if name in self._worksheet_cache:
            return self._worksheet_cache[name]

        try:
            worksheet = self.spreadsheet.worksheet(name)
        except gspread.WorksheetNotFound:
            worksheet = self.spreadsheet.add_worksheet(
                title=name,
                rows=100,
                cols=8,
            )
        if worksheet.row_count < 1:
            worksheet.resize(rows=100, cols=8)
        if worksheet.row_values(1) != ["id", "created_at", "record_type", "json"]:
            worksheet.update("A1:D1", [["id", "created_at", "record_type", "json"]])
        self._worksheet_cache[name] = worksheet
        return worksheet

    def _get_existing_worksheet(self, name: str) -> Optional[gspread.Worksheet]:
        if name in self._worksheet_cache:
            return self._worksheet_cache[name]
        try:
            worksheet = self.spreadsheet.worksheet(name)
        except gspread.WorksheetNotFound:
            return None
        self._worksheet_cache[name] = worksheet
        return worksheet

    def _append(
        self,
        worksheet_name: str,
        record_id: str,
        record_type: str,
        record: dict[str, Any],
    ) -> None:
        worksheet = self._get_worksheet(worksheet_name)
        worksheet.append_row(
            [
                record_id,
                record.get("created_at", datetime.now().isoformat()),
                record_type,
                json.dumps(record, ensure_ascii=False),
            ],
            value_input_option="RAW",
        )

    def register_petition(self, petition: dict[str, Any]) -> None:
        organization_id = petition["organization_id"]
        worksheet_name = self._organization_worksheet_name(organization_id)
        self._append(
            worksheet_name,
            petition["id"],
            "petition",
            petition,
        )

    def get_petition(
        self,
        organization_id: str,
        petition_ref: str,
    ) -> Optional[dict[str, Any]]:
        worksheet = self._get_worksheet(
            self._organization_worksheet_name(organization_id)
        )
        for row in reversed(worksheet.get_all_values()[1:]):
            if len(row) < 4 or row[2] != "petition":
                continue
            record = json.loads(row[3])
            if record.get("petition_ref", "").upper() == petition_ref.upper():
                return record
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
            for row in worksheet.get_all_values()[1:]:
                if len(row) < 4 or row[2] != "petition":
                    continue
                record = json.loads(row[3])
                searchable = " ".join(
                    str(record.get(field, "") or "")
                    for field in (
                        "complaint_title",
                        "complaint_description",
                        "category",
                        "agency_involved",
                    )
                ).lower()
                if query and query not in searchable:
                    continue
                if category and category.lower() not in str(record.get("category", "")).lower():
                    continue
                if status and status != record.get("status"):
                    continue
                if complainant_email and complainant_email != record.get("complainant_email"):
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
        record = self.get_petition(organization_id, petition_ref)
        if not record:
            return False
        record["status"] = status
        record["updated_at"] = now
        record["next_update_due"] = next_update_due
        record["last_update_at"] = now
        self._append(
            self._organization_worksheet_name(organization_id),
            record["id"],
            "petition",
            record,
        )
        return True

    def add_update(
        self,
        organization_id: str,
        petition_id: str,
        update: dict[str, Any],
    ) -> None:
        self._append(
            self._organization_worksheet_name(organization_id, "UPDATES"),
            petition_id,
            "petition_update",
            {
                **update,
                "organization_id": organization_id,
                "petition_id": petition_id,
            },
        )

    def get_updates(
        self,
        organization_id: str,
        petition_id: str,
        public_only: bool = False,
    ) -> list[dict[str, Any]]:
        updates = []
        worksheet_names = [
            self._organization_worksheet_name(organization_id, "UPDATES")
        ]
        worksheet_names.append(LEGACY_UPDATES_WORKSHEET)
        for worksheet_name in worksheet_names:
            worksheet = (
                self._get_worksheet(worksheet_name)
                if worksheet_name.endswith("_UPDATES")
                else self._get_existing_worksheet(worksheet_name)
            )
            if worksheet is None:
                continue
            for row in worksheet.get_all_values()[1:]:
                if len(row) < 4 or row[2] != "petition_update":
                    continue
                record = json.loads(row[3])
                if record.get("organization_id") != organization_id:
                    continue
                if record.get("petition_id") != petition_id:
                    continue
                if public_only and not record.get("is_public"):
                    continue
                updates.append(record)
        updates.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return updates

    def add_followup(
        self,
        organization_id: str,
        petition_id: str,
        event: dict[str, Any],
    ) -> None:
        self._append(
            self._organization_worksheet_name(organization_id, "FOLLOWUPS"),
            event["id"],
            "followup",
            {
                **event,
                "organization_id": organization_id,
                "petition_id": petition_id,
            },
        )

    def update_followup(
        self,
        organization_id: str,
        event_id: str,
        updates: dict[str, Any],
    ) -> None:
        worksheet_names = [
            self._organization_worksheet_name(organization_id, "FOLLOWUPS"),
            LEGACY_FOLLOWUPS_WORKSHEET,
        ]
        for worksheet_name in worksheet_names:
            worksheet = (
                self._get_worksheet(worksheet_name)
                if worksheet_name.endswith("_FOLLOWUPS")
                else self._get_existing_worksheet(worksheet_name)
            )
            if worksheet is None:
                continue
            for index, row in enumerate(worksheet.get_all_values()[1:], start=2):
                if len(row) < 4 or row[0] != event_id:
                    continue
                record = json.loads(row[3])
                if record.get("organization_id") != organization_id:
                    continue
                record.update(updates)
                worksheet.update(
                    f"A{index}:D{index}",
                    [[
                        event_id,
                        record.get("created_at", datetime.now().isoformat()),
                        "followup",
                        json.dumps(record, ensure_ascii=False),
                    ]],
                    value_input_option="RAW",
                )
                return

    def get_followups(
        self,
        organization_id: str,
        petition_id: str,
    ) -> list[dict[str, Any]]:
        events = []
        worksheet_names = [
            self._organization_worksheet_name(organization_id, "FOLLOWUPS"),
            "FOLLOWUPS",
        ]
        for worksheet_name in worksheet_names:
            worksheet = (
                self._get_worksheet(worksheet_name)
                if worksheet_name.endswith("_FOLLOWUPS")
                else self._get_existing_worksheet(worksheet_name)
            )
            if worksheet is None:
                continue
            for row in worksheet.get_all_values()[1:]:
                if len(row) < 4 or row[2] != "followup":
                    continue
                record = json.loads(row[3])
                if record.get("organization_id") != organization_id:
                    continue
                if record.get("petition_id") != petition_id:
                    continue
                events.append(record)
        events.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return events

    def add_audit(
        self,
        organization_id: str,
        petition_id: Optional[str],
        audit: dict[str, Any],
    ) -> None:
        self._append(
            self._organization_worksheet_name(organization_id, "AUDIT"),
            audit["id"],
            "audit",
            {
                **audit,
                "organization_id": organization_id,
                "petition_id": petition_id,
            },
        )

    def create_enrolment(self, enrolment: dict[str, Any]) -> str:
        application_id = enrolment["application_id"]
        self._append(
            NIMC_ENROLMENT_WORKSHEET,
            application_id,
            "nimc_demo_enrolment",
            enrolment,
        )
        return application_id

    def migrate_sqlite(self, sqlite_paths: dict[str, str]) -> int:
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
                for row in connection.execute(
                    "SELECT * FROM petitions"
                ):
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
