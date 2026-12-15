"""CivicResolve agent implementation and petition-management tools.

This module exposes tools for registering, searching, tracking, updating, and
following up on petitions. It supports both organisation SQLite databases and
the optional Google Sheets backend.
"""

# Standard-library imports provide database access, networking, email parsing,
# environment loading support, and timestamp handling.
import smtplib
import ssl
import json
import os
import sqlite3
from contextlib import closing
from typing import Optional
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr

# Third-party imports provide the agent runtime, tool decorator, model, and
# environment-variable loader.
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_groq import ChatGroq

# Local imports provide petition identifiers, due dates, organisation metadata,
# legacy database migrations, and the Google Sheets storage adapter.
from petition_db import (
    generate_petition_ref,
    generate_uuid,
    calculate_initial_update_due,
    calculate_next_update_due,
    calculate_registry_due,
    calculate_assessment_due,
    migrate_nrta_records,
    migrate_nimc_records,
)
from organizations import ORGANIZATIONS, get_organization
from sheets_store import GoogleSheetsStore, sheets_enabled

load_dotenv()

# Database paths keep each organisation's records in its own SQLite file.
DB_PATH = os.path.join(os.path.dirname(__file__), "piacb.db")
NRTA_DB_PATH = os.path.join(os.path.dirname(__file__), "nrta.db")
NIMC_DB_PATH = os.path.join(os.path.dirname(__file__), "nimc.db")

# Only these event names are accepted when preparing or delivering follow-ups.
FOLLOWUP_EVENT_TYPES = {
    "ACKNOWLEDGEMENT",
    "REMINDER_REGISTRY",
    "REMINDER_SUPERVISOR",
    "ESCALATION_DIRECTOR",
    "STATUS_UPDATE",
    "REFERRAL_NOTICE",
    "CLOSURE_NOTICE",
}

def initialize_databases() -> int:
    """Create or migrate storage and return the number of migrated records."""
    # When Sheets is enabled, migrations are delegated to the shared store.
    if sheets_enabled():
        store = GoogleSheetsStore()
        return store.migrate_sqlite({
            "piacb": DB_PATH,
            "nrta": NRTA_DB_PATH,
            "nimc": NIMC_DB_PATH,
        })

    # Otherwise, copy legacy records into the central SQLite database.
    migrated_nrta = migrate_nrta_records(DB_PATH, NRTA_DB_PATH)
    migrated_nimc = migrate_nimc_records(DB_PATH, NIMC_DB_PATH)

    # Ensure the local NIMC demo enrolment table exists for this demo profile.
    with closing(sqlite3.connect(NIMC_DB_PATH)) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS nimc_demo_enrolments (
                application_id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT,
                state_or_region TEXT NOT NULL,
                local_government TEXT NOT NULL,
                submitted_at TEXT NOT NULL,
                status TEXT NOT NULL
            )
            """
        )
        connection.commit()
    return migrated_nrta + migrated_nimc


def create_nimc_demo_enrolment(
    full_name: str,
    email: str,
    phone: Optional[str],
    state_or_region: str,
    local_government: str,
) -> str:
    """Persist a local, non-official NIMC demo enrolment without NIN data."""
    # Normalize user-entered text before applying validation rules.
    full_name = " ".join(full_name.split())
    email = email.strip()
    state_or_region = state_or_region.strip()
    local_government = local_government.strip()
    if not full_name or len(full_name) > 160:
        raise ValueError("Enter a name between 1 and 160 characters.")
    if not state_or_region or len(state_or_region) > 100:
        raise ValueError("Enter a state or region between 1 and 100 characters.")
    if not local_government or len(local_government) > 100:
        raise ValueError("Enter a local government area between 1 and 100 characters.")
    try:
        parsed_email = parseaddr(email)[1]
    except ValueError:
        parsed_email = ""

    # Reconstruct the email parts to reject malformed or whitespace-containing addresses.
    email_local_part, separator, email_domain = email.rpartition("@")
    if (
        not email
        or len(email) > 254
        or parsed_email != email
        or not email_local_part
        or not separator
        or "." not in email_domain
        or email_domain.startswith(".")
        or email_domain.endswith(".")
        or ".." in email_domain
        or any(character.isspace() for character in email)
    ):
        raise ValueError("Enter a valid email address.")

    phone = (phone or "").strip() or None
    # Phone is optional and limited to a short, digit-containing text value.
    if phone and (
        len(phone) > 40
        or not any(character.isdigit() for character in phone)
        or any(ord(character) < 32 for character in phone)
    ):
        raise ValueError("Enter a valid phone number or leave the field blank.")

    application_id = f"NIMC-DEMO-{generate_uuid().replace('-', '')[:12].upper()}"
    submitted_at = datetime.now().isoformat()
    if sheets_enabled():
        store = GoogleSheetsStore()
        enrolment = {
            "application_id": application_id,
            "full_name": full_name,
            "email": email,
            "phone": phone,
            "state_or_region": state_or_region,
            "local_government": local_government,
            "submitted_at": submitted_at,
            "created_at": submitted_at,
            "status": "DEMO_SUBMITTED",
        }
        return store.create_enrolment(enrolment)
    with _get_db_connection("nimc") as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO nimc_demo_enrolments (
                    application_id, full_name, email, phone, state_or_region,
                    local_government, submitted_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    application_id,
                    full_name,
                    email,
                    phone,
                    state_or_region,
                    local_government,
                    submitted_at,
                    "DEMO_SUBMITTED",
                ),
            )
    return application_id


def _organization_from_reference(petition_ref: str) -> Optional[str]:
    """Infer the organisation by matching a petition reference prefix."""
    reference = petition_ref.strip().upper()
    for organization_id, organization in ORGANIZATIONS.items():
        if reference.startswith(f"{organization['reference_prefix']}-"):
            return organization_id
    return None


def _get_db_connection(organization_id: str = "piacb"):
    """Open the database owned by the requested organisation."""
    if organization_id == "nrta":
        path = NRTA_DB_PATH
    elif organization_id == "nimc":
        path = NIMC_DB_PATH
    elif organization_id == "piacb":
        path = DB_PATH
    else:
        raise ValueError("organization_id must be 'piacb', 'nrta', or 'nimc'.")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    return closing(connection)


initialize_databases()

# The model is shared by every CivicResolve agent instance created below.
llm = ChatGroq(model="openai/gpt-oss-120b", temperature=0)


def _get_sheets_store() -> GoogleSheetsStore:
    """Create a new Google Sheets storage adapter."""
    return GoogleSheetsStore()


def _send_smtp_message(message: EmailMessage) -> None:
    """Send an already-built email through the configured SMTP provider."""
    # Read and validate the SMTP endpoint and optional authentication settings.
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_username = os.getenv("SMTP_USERNAME", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    if not smtp_host or bool(smtp_username) != bool(smtp_password):
        raise ValueError("SMTP host or authentication configuration is incomplete.")

    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    if not 1 <= smtp_port <= 65535:
        raise ValueError("SMTP_PORT must be between 1 and 65535.")

    if os.getenv("SMTP_USE_SSL", "").strip().lower() == "true":
        with smtplib.SMTP_SSL(
            smtp_host,
            smtp_port,
            timeout=20,
            context=ssl.create_default_context(),
        ) as smtp:
            if smtp_username:
                smtp.login(smtp_username, smtp_password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if smtp_username:
                smtp.login(smtp_username, smtp_password)
            smtp.send_message(message)


def _get_followup_recipient(organization_id: str) -> tuple[str, str]:
    """Get the configured demo inbox and environment-variable name."""
    # Prefer the organization-specific inbox when one is configured.
    if organization_id == "nrta":
        recipient = os.getenv("NRTA_FOLLOWUP_TO", "").strip()
        if recipient:
            return recipient, "NRTA_FOLLOWUP_TO"
    if organization_id == "nimc":
        recipient = os.getenv("NIMC_FOLLOWUP_TO", "").strip()
        if recipient:
            return recipient, "NIMC_FOLLOWUP_TO"
    return os.getenv("PIACB_FOLLOWUP_TO", "").strip(), "PIACB_FOLLOWUP_TO"


def _send_acknowledgement_email(
    petition_id: str,
    petition_ref: str,
    recipient: Optional[str],
    complainant_name: Optional[str],
    email_consent: bool,
    initial_update_due: Optional[str],
    organization_id: str,
    organization_name: str = "PIACB",
) -> str:
    """Record and, when authorized, send a petition receipt acknowledgement."""
    # Record a processing event before sending and update it with the outcome.
    event_id = generate_uuid()

    def record_result(
        status: str,
        dry_run: bool,
        result: str,
        error_message: Optional[str] = None,
    ) -> None:
        """Persist the current acknowledgement status to Sheets or SQLite."""
        now = datetime.now().isoformat()
        if sheets_enabled():
            store = _get_sheets_store()
            store.add_followup(
                organization_id,
                petition_id,
                {
                    "id": event_id,
                    "created_at": now,
                    "event_type": "ACKNOWLEDGEMENT",
                    "recipient": recipient,
                    "message_summary": f"Petition receipt acknowledgement for {petition_ref}",
                    "dry_run": dry_run,
                    "approval_status": status,
                    "result": result,
                    "error_message": error_message,
                },
            )
            store.add_audit(
                organization_id,
                petition_id,
                {
                    "id": generate_uuid(),
                    "created_at": now,
                    "actor": "CivicResolve",
                    "action": f"ACKNOWLEDGEMENT_{status}",
                    "details": json.dumps({
                        "petition_ref": petition_ref,
                        "recipient": recipient,
                        "dry_run": dry_run,
                        "result": result,
                    }),
                },
            )
            if status == "SENT":
                petition = store.get_petition(organization_id, petition_ref)
                if petition:
                    petition["acknowledgement_sent"] = 1
                    store.register_petition(petition)
            return
        with _get_db_connection(organization_id) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE followup_events
                    SET dry_run = ?, approval_status = ?, result = ?, error_message = ?
                    WHERE id = ?
                    """,
                    (
                        1 if dry_run else 0,
                        status,
                        result,
                        error_message,
                        event_id,
                    ),
                )
                if cursor.rowcount == 0:
                    conn.execute(
                        """
                        INSERT INTO followup_events (
                            id, petition_id, event_type, recipient, message_summary,
                            dry_run, approval_status, result, error_message
                        ) VALUES (?, ?, 'ACKNOWLEDGEMENT', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event_id,
                            petition_id,
                            recipient,
                            f"Petition receipt acknowledgement for {petition_ref}",
                            1 if dry_run else 0,
                            status,
                            result,
                            error_message,
                        ),
                    )
                conn.execute(
                    """
                    INSERT INTO audit_log (id, petition_id, actor, action, details)
                    VALUES (?, ?, 'CivicResolve', ?, ?)
                    """,
                    (
                        generate_uuid(),
                        petition_id,
                        f"ACKNOWLEDGEMENT_{status}",
                        json.dumps({
                            "petition_ref": petition_ref,
                            "recipient": recipient,
                            "dry_run": dry_run,
                            "result": result,
                        }),
                    ),
                )
                if status == "SENT":
                    conn.execute(
                        "UPDATE petitions SET acknowledgement_sent = 1 WHERE id = ?",
                        (petition_id,),
                    )

    # A missing recipient is a normal skipped acknowledgement, not an error.
    if not recipient:
        record_result("SKIPPED", True, "No petitioner email address was provided.")
        return "No email address was provided, so no acknowledgement email was sent."

    # Email is only sent after explicit consent for the petitioner's address.
    if not email_consent:
        record_result(
            "NOT_AUTHORIZED",
            True,
            "Email was not sent because the petitioner did not confirm email delivery.",
        )
        return "Acknowledgement email was not sent because email delivery was not confirmed."

    # SMTP may be disabled while remaining as an auditable dry-run event.
    if os.getenv("SMTP_ENABLED", "").strip().lower() != "true":
        record_result("PENDING", True, "SMTP is disabled; acknowledgement remains in dry-run mode.")
        return "Acknowledgement email remains in dry-run mode; SMTP_ENABLED is not true."

    try:
        parsed_recipient = parseaddr(recipient)[1]
    except ValueError:
        parsed_recipient = ""
    if parsed_recipient != recipient.strip() or "\r" in recipient or "\n" in recipient:
        error_message = "The petitioner email address is invalid."
        record_result("FAILED", True, "Email address validation failed.", error_message)
        return f"Acknowledgement email was not sent: {error_message}"

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_from = os.getenv("SMTP_FROM", "").strip()
    smtp_username = os.getenv("SMTP_USERNAME", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    if (
        not smtp_host
        or not smtp_from
        or bool(smtp_username) != bool(smtp_password)
    ):
        error_message = (
            "SMTP configuration is incomplete. Set SMTP_HOST and SMTP_FROM, "
            "and provide both SMTP_USERNAME and SMTP_PASSWORD or neither."
        )
        record_result("FAILED", True, "SMTP configuration is incomplete.", error_message)
        return f"Acknowledgement email was not sent: {error_message}"

    try:
        parsed_sender = parseaddr(smtp_from)[1]
    except ValueError:
        parsed_sender = ""
    if (
        parsed_recipient != recipient.strip()
        or parsed_sender != smtp_from
        or "@" not in parsed_recipient
        or "@" not in parsed_sender
        or any(char in recipient for char in "\r\n")
        or any(char in smtp_from for char in "\r\n")
    ):
        error_message = "The petitioner email or configured sender address is invalid."
        record_result("FAILED", True, "Email address validation failed.", error_message)
        return f"Acknowledgement email was not sent: {error_message}"

    # Mark the event as processing before the outbound SMTP attempt.
    record_result("PROCESSING", False, "Acknowledgement email delivery is in progress.")
    try:
        # Compose the receipt-only message and include the appropriate demo notice.
        message = EmailMessage()
        message["Subject"] = f"CivicResolve acknowledgement - {petition_ref}"
        message["From"] = parsed_sender
        message["To"] = parsed_recipient
        greeting = f"Dear {complainant_name.strip()}," if complainant_name else "Dear petitioner,"
        initial_update_text = (
            f"Initial update target: {initial_update_due[:10]}\n"
            if initial_update_due
            else ""
        )
        demo_notice = (
            "This is CivicResolve's unaffiliated NIMC demo profile, not an official "
            "message from NIMC."
            if organization_id == "nimc"
            else f"{organization_name} and CivicResolve are fictional demonstration systems."
        )
        message.set_content(
            f"{greeting}\n\n"
            "Your petition has been received by CivicResolve.\n"
            f"Reference: {petition_ref}\n"
            "Status: RECEIVED\n"
            f"{initial_update_text}\n"
            "This message confirms receipt only; it is not a finding about the allegation. "
            "Please use the reference above to track your petition.\n\n"
            f"{demo_notice}"
        )
        _send_smtp_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        record_result("FAILED", False, "SMTP acknowledgement delivery failed.", str(exc))
        return f"Acknowledgement email delivery failed: {exc}"

    record_result("SENT", False, "Acknowledgement email sent.")
    return f"An acknowledgement email was sent to {parsed_recipient}."


@tool
def search_petitions(
    query: str = "",
    category: Optional[str] = None,
    status: Optional[str] = None,
    complainant_email: Optional[str] = None,
    organization_id: Optional[str] = None,
) -> str:
    """Search petitions by keyword, category, status, or complainant email."""
    # Build the SQLite query incrementally so only supplied filters are applied.
    sql = """
        SELECT id, petition_ref, complaint_title, category, priority, status,
               complainant_name, complainant_email, created_at, assigned_department,
               next_update_due, followup_count
        FROM petitions
        WHERE 1=1
    """
    params: list = []
    # Validate organization scope before adding it to the database query.
    if organization_id:
        if organization_id not in ORGANIZATIONS:
            return (
                "Error: organization_id must be one of "
                f"{', '.join(ORGANIZATIONS)}."
            )
        sql += " AND organization_id = ?"
        params.append(organization_id)
    if query:
        sql += " AND (complaint_title LIKE ? OR complaint_description LIKE ? OR category LIKE ? OR agency_involved LIKE ?)"
        like = f"%{query}%"
        params.extend([like, like, like, like])
    if category:
        sql += " AND category LIKE ?"
        params.append(f"%{category}%")
    if status:
        sql += " AND status = ?"
        params.append(status)
    if complainant_email:
        sql += " AND complainant_email = ?"
        params.append(complainant_email)
    sql += " ORDER BY created_at DESC"

    # Search only the selected organisation or every known organisation.
    organizations = [organization_id] if organization_id else list(ORGANIZATIONS)
    if sheets_enabled():
        # The Sheets adapter applies the same filters to organisation worksheets.
        records = _get_sheets_store().search_petitions(
            organizations,
            query=query,
            category=category,
            status=status,
            complainant_email=complainant_email,
        )
        petitions = [
            {
                "id": record["id"],
                "petition_ref": record["petition_ref"],
                "title": record["complaint_title"],
                "category": record["category"],
                "priority": record["priority"],
                "status": record["status"],
                "complainant_name": record.get("complainant_name"),
                "complainant_email": record.get("complainant_email"),
                "created_at": record["created_at"],
                "assigned_department": record.get("assigned_department"),
                "next_update_due": record.get("next_update_due"),
                "followup_count": record.get("followup_count", 0),
            }
            for record in records
        ]
    else:
        rows = []
        for selected_organization in organizations:
            with _get_db_connection(selected_organization) as conn:
                rows.extend(conn.execute(sql, params).fetchall())
        petitions = [
            {
                "id": row[0],
                "petition_ref": row[1],
                "title": row[2],
                "category": row[3],
                "priority": row[4],
                "status": row[5],
                "complainant_name": row[6],
                "complainant_email": row[7],
                "created_at": row[8],
                "assigned_department": row[9],
                "next_update_due": row[10],
                "followup_count": row[11],
            }
            for row in rows
        ]
    petitions.sort(key=lambda petition: petition["created_at"], reverse=True)
    return json.dumps(petitions)


@tool
def register_petition(
    complaint_title: str,
    complaint_description: str,
    category: str,
    organization_id: str = "piacb",
    complainant_name: Optional[str] = None,
    complainant_email: Optional[str] = None,
    anonymous: bool = False,
    priority: str = "NORMAL",
    alleged_entity: Optional[str] = None,
    agency_involved: Optional[str] = None,
    location: Optional[str] = None,
    incident_period: Optional[str] = None,
    confidentiality_flag: bool = False,
    email_acknowledgement_consent: bool = False,
    complainant_phone: Optional[str] = None,
) -> str:
    """
    Register a petition for the selected organization. Send the acknowledgement
    only when email_acknowledgement_consent is true and SMTP is explicitly enabled.
    Returns the petition reference ID upon successful registration.
    """
    # Confirm the organisation and its category belong to a supported set.
    # Validate category
    if organization_id not in ORGANIZATIONS:
        return (
            "Error: organization_id must be one of "
            f"{', '.join(ORGANIZATIONS)}."
        )
    organization = get_organization(organization_id)
    if organization_id == "nrta":
        valid_categories = [
            "Driver's Licence Delay",
            "Licence Renewal Irregularity",
            "Number Plate Delay",
            "Unofficial Payment Demand",
            "Bribery Allegation",
            "Registration Fraud",
            "Missing Documentation",
            "Staff Misconduct",
            "Overcharging",
            "Record Manipulation",
            "Failure to Provide Service",
            "Road Safety Administrative Complaint",
            "Out of Scope",
        ]
    elif organization_id == "nimc":
        valid_categories = [
            "NIN Enrolment Delay",
            "NIN Data Correction Delay",
            "NIN Verification Issue",
            "NIN Slip or Card Issue",
            "Duplicate NIN Concern",
            "Unofficial Payment Demand",
            "Bribery Allegation",
            "Staff Misconduct",
            "Data Privacy Concern",
            "Failure to Provide Service",
            "Out of Scope",
        ]
    else:
        valid_categories = [
            "Bribery",
            "Embezzlement",
            "Procurement Fraud",
            "Diversion of Public Funds",
            "Abuse of Office",
            "Extortion",
            "Ghost Workers",
            "Contract Inflation",
            "Asset Concealment",
            "Other Corruption-Related Offenses",
            "Internal Oversight",
            "Out of Scope",
        ]
    if category not in valid_categories:
        return f"Error: Invalid category. Valid categories: {', '.join(valid_categories)}"

    # Validate priority
    valid_priorities = ["URGENT", "HIGH", "NORMAL", "LOW"]
    if priority.upper() not in valid_priorities:
        return f"Error: Invalid priority. Valid priorities: {', '.join(valid_priorities)}"

    # Phone information is optional, but it must remain short and text-only.
    if complainant_phone is not None:
        if not isinstance(complainant_phone, str):
            return "Error: contact phone must be text."
        complainant_phone = complainant_phone.strip() or None
        if complainant_phone and (
            len(complainant_phone) > 40
            or not any(character.isdigit() for character in complainant_phone)
            or any(ord(character) < 32 for character in complainant_phone)
        ):
            return (
                "Error: contact phone must contain a digit, be at most 40 characters, "
                "and contain no control characters."
            )

    # Generate a storage identifier and a public, prefix-specific reference.
    petition_id = generate_uuid()
    petition_ref = generate_petition_ref(organization["reference_prefix"])
    now = datetime.now().isoformat()
    # PIACB alone uses the configured service targets and due dates.
    if organization_id == "piacb":
        initial_update_due = calculate_initial_update_due(now)
        registry_due = calculate_registry_due(now)
        assessment_due = calculate_assessment_due(now)
    else:
        initial_update_due = None
        registry_due = None
        assessment_due = None
    next_update_due = initial_update_due

    # Determine assigned department based on category
    department_mapping = {
        "Driver's Licence Delay": "Licence Services",
        "Licence Renewal Irregularity": "Licence Services",
        "Number Plate Delay": "Vehicle Registration & Plates",
        "Unofficial Payment Demand": "Integrity & Misconduct Review",
        "Bribery Allegation": "Integrity & Misconduct Review",
        "Registration Fraud": "Records & Fraud Review",
        "Missing Documentation": "Records & Document Verification",
        "Staff Misconduct": "Independent Oversight",
        "Overcharging": "Finance & Fee Compliance",
        "Record Manipulation": "Records & Fraud Review",
        "Failure to Provide Service": "Complaints & Service Desk",
        "Road Safety Administrative Complaint": "Administrative Road Safety",
        "NIN Enrolment Delay": "Enrolment Service Review",
        "NIN Data Correction Delay": "Identity Records Support",
        "NIN Verification Issue": "Identity Verification Support",
        "NIN Slip or Card Issue": "Identity Records Support",
        "Duplicate NIN Concern": "Identity Records Review",
        "Data Privacy Concern": "Data Protection Review",
        "Bribery": "Investigation Department",
        "Embezzlement": "Financial Crimes & Asset Recovery",
        "Procurement Fraud": "Procurement & Public Projects",
        "Diversion of Public Funds": "Financial Crimes & Asset Recovery",
        "Abuse of Office": "Investigation Department",
        "Extortion": "Investigation Department",
        "Ghost Workers": "Financial Crimes & Asset Recovery",
        "Contract Inflation": "Procurement & Public Projects",
        "Asset Concealment": "Financial Crimes & Asset Recovery",
        "Internal Oversight": "Independent Oversight",
        "Other Corruption-Related Offenses": "Preliminary Assessment Unit",
        "Out of Scope": "Complaints & Petitions Registry",
    }
    assigned_department = department_mapping.get(category, "Preliminary Assessment Unit")

    # Use the Sheets backend or organisation SQLite according to configuration.
    if sheets_enabled():
        petition_record = {
            "id": petition_ref,
            "petition_ref": petition_ref,
            "organization_id": organization_id,
            "organization_name": organization["name"],
            "created_at": now,
            "updated_at": now,
            "complainant_name": complainant_name if not anonymous else None,
            "complainant_email": complainant_email if not anonymous else None,
            "complainant_phone": complainant_phone if not anonymous else None,
            "anonymous": 1 if anonymous else 0,
            "complaint_title": complaint_title,
            "complaint_description": complaint_description,
            "category": category,
            "priority": priority.upper(),
            "alleged_entity": alleged_entity,
            "agency_involved": agency_involved,
            "location": location,
            "incident_period": incident_period,
            "assigned_department": assigned_department,
            "status": "RECEIVED",
            "acknowledgement_sent": 0,
            "initial_update_due": initial_update_due,
            "next_update_due": next_update_due,
            "followup_count": 0,
            "confidentiality_flag": 1 if confidentiality_flag else 0,
        }
        _get_sheets_store().register_petition(petition_record)
        _get_sheets_store().add_audit(
            organization_id,
            petition_ref,
            {
                "id": generate_uuid(),
                "created_at": now,
                "actor": "CivicResolve",
                "action": "PETITION_REGISTERED",
                "details": json.dumps({
                    "petition_ref": petition_ref,
                    "category": category,
                    "priority": priority.upper(),
                    "assigned_department": assigned_department,
                }),
            },
        )
    else:
        # Fetch the full petition record from SQLite.
        with _get_db_connection(organization_id) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO petitions (
                        id, petition_ref, organization_id, organization_name, created_at, updated_at,
                        complainant_name, complainant_email, complainant_phone, anonymous,
                        complaint_title, complaint_description, category, priority,
                        alleged_entity, agency_involved, location, incident_period,
                        assigned_department, status, acknowledgement_sent,
                        initial_update_due, next_update_due, followup_count,
                        confidentiality_flag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        petition_id,
                        petition_ref,
                        organization_id,
                        organization["name"],
                        now,
                        now,
                        complainant_name if not anonymous else None,
                        complainant_email if not anonymous else None,
                        complainant_phone if not anonymous else None,
                        1 if anonymous else 0,
                        complaint_title,
                        complaint_description,
                        category,
                        priority.upper(),
                        alleged_entity,
                        agency_involved,
                        location,
                        incident_period,
                        assigned_department,
                        "RECEIVED",
                        0,
                        initial_update_due,
                        next_update_due,
                        0,
                        1 if confidentiality_flag else 0,
                    ),
                )

                # Create initial audit log entry
                conn.execute(
                    """
                    INSERT INTO audit_log (id, petition_id, actor, action, details)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        generate_uuid(),
                        petition_id,
                        "CivicResolve",
                        "PETITION_REGISTERED",
                        json.dumps({
                            "petition_ref": petition_ref,
                            "category": category,
                            "priority": priority.upper(),
                            "assigned_department": assigned_department,
                        }),
                    ),
                )

    acknowledgement_result = _send_acknowledgement_email(
        petition_id=petition_ref if sheets_enabled() else petition_id,
        petition_ref=petition_ref,
        recipient=complainant_email if not anonymous else None,
        complainant_name=complainant_name if not anonymous else None,
        email_consent=email_acknowledgement_consent,
        initial_update_due=initial_update_due,
        organization_id=organization_id,
        organization_name=organization["name"],
    )

    response_lines = [
        f"Petition successfully registered.\n"
        f"Reference: {petition_ref}",
        f"Organisation: {organization['name']}",
        f"Category: {category}",
        f"Priority: {priority.upper()}",
        f"Assigned Department: {assigned_department}",
    ]
    if registry_due and assessment_due and initial_update_due:
        response_lines.extend([
            f"Registry Review Due: {registry_due[:10]}",
            f"Preliminary Assessment Due: {assessment_due[:10]}",
            f"Initial Update Due: {initial_update_due[:10]}",
        ])
    response_lines.append(acknowledgement_result)
    return "\n".join(response_lines)


@tool
def track_petition(petition_ref: str) -> str:
    """Track a petition by its reference number (e.g., PIACB-2025-123456)."""
    # Normalize the reference and route it to the matching organisation database.
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

    if sheets_enabled():
        # Fetch the petition and public updates from the Sheets worksheets.
        petition = _get_sheets_store().get_petition(organization_id, petition_ref)
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        updates = _get_sheets_store().get_updates(
            organization_id,
            petition["id"],
            public_only=True,
        )
        result = {
            "petition_ref": petition["petition_ref"],
            "organization": petition["organization_name"],
            "title": petition["complaint_title"],
            "category": petition["category"],
            "priority": petition["priority"],
            "status": petition["status"],
            "complainant_name": (
                "Anonymous" if petition.get("anonymous") else petition.get("complainant_name")
            ),
            "created_at": petition["created_at"],
            "assigned_department": petition.get("assigned_department"),
            "assigned_officer_id": petition.get("assigned_officer_id"),
            "acknowledgement_sent": bool(petition.get("acknowledgement_sent")),
            "initial_update_due": petition.get("initial_update_due"),
            "next_update_due": petition.get("next_update_due"),
            "last_update_at": petition.get("last_update_at"),
            "followup_count": petition.get("followup_count", 0),
            "closure_date": petition.get("closure_date"),
            "closure_reason": petition.get("closure_reason"),
            "public_summary": petition.get("public_summary"),
            "confidentiality_flag": bool(petition.get("confidentiality_flag")),
            "public_updates": [
                {"date": u["created_at"], "status": u["status"], "message": u["public_message"]}
                for u in updates
            ],
        }
        guidance = _get_status_guidance(
            petition["status"],
            petition.get("next_update_due"),
            organization_id=organization_id,
        )
    else:
        with _get_db_connection(organization_id) as conn:
            petition = conn.execute(
                """
                SELECT id, petition_ref, complaint_title, category, priority, status,
                       complainant_name, complainant_email, anonymous, created_at,
                       assigned_department, assigned_officer_id, acknowledgement_sent,
                       initial_update_due, next_update_due, last_update_at,
                       followup_count, closure_date, closure_reason, public_summary,
                       confidentiality_flag, organization_id, organization_name
                FROM petitions
                WHERE petition_ref = ?
                """,
                (petition_ref,),
            ).fetchone()
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        with _get_db_connection(organization_id) as conn:
            updates = conn.execute(
                """
                SELECT created_at, status, public_message
                FROM petition_updates
                WHERE petition_id = ? AND is_public = 1
                ORDER BY created_at DESC
                """,
                (petition[0],),
            ).fetchall()
        result = {
            "petition_ref": petition[1],
            "organization": petition[22],
            "title": petition[2],
            "category": petition[3],
            "priority": petition[4],
            "status": petition[5],
            "complainant_name": petition[6] if not petition[8] else "Anonymous",
            "created_at": petition[9],
            "assigned_department": petition[10],
            "assigned_officer_id": petition[11],
            "acknowledgement_sent": bool(petition[12]),
            "initial_update_due": petition[13],
            "next_update_due": petition[14],
            "last_update_at": petition[15],
            "followup_count": petition[16],
            "closure_date": petition[17],
            "closure_reason": petition[18],
            "public_summary": petition[19],
            "confidentiality_flag": bool(petition[20]),
            "public_updates": [
                {"date": u[0], "status": u[1], "message": u[2]}
                for u in updates
            ],
        }
        guidance = _get_status_guidance(
            petition[5], petition[14], organization_id=petition[21]
        )
    result["guidance"] = guidance

    return json.dumps(result, indent=2)


def _get_status_guidance(
    status: str,
    next_update_due: Optional[str],
    organization_id: str = "piacb",
) -> str:
    """Provide guidance based on petition status and service charter targets."""
    # NRTA and NIMC demo records must not inherit fictional PIACB timelines.
    if organization_id == "nrta":
        return (
            "The NRTA test knowledge base does not specify service timelines. "
            "Contact the NRTA service desk with your reference for a status enquiry."
        )
    if organization_id == "nimc":
        return (
            "This is a CivicResolve NIMC demo petition, not an NIMC record. "
            "The demo has no NIMC processing timeline; verify real NIN-service "
            "status only through NIMC's official channels."
        )
    guidance_map = {
        "RECEIVED": "Your petition has been received and is awaiting registry review (target: 2 working days).",
        "UNDER_ASSESSMENT": "Your petition is undergoing preliminary assessment (target: 5 working days).",
        "ASSIGNED": "Your petition has been assigned to an investigation unit. Initial update due within 10 working days of receipt.",
        "UNDER_INVESTIGATION": "Your petition is under active investigation. Progress updates every 15 working days.",
        "LEGAL_REVIEW": "Your petition is undergoing legal review.",
        "REFERRED": "Your petition has been referred to another authority. Referral notice within 5 working days.",
        "CLOSED": "Your petition has been closed. Closure notice within 5 working days of approved closure.",
    }
    base = guidance_map.get(status, "Status information not available.")
    if next_update_due:
        base += f" Next update target: {next_update_due[:10]}."
    return base


@tool
def get_petition_updates(petition_ref: str) -> str:
    """Get all public updates for a petition."""
    # Resolve the organisation from the public reference before reading updates.
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

    if sheets_enabled():
        petition = _get_sheets_store().get_petition(organization_id, petition_ref)
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        updates = _get_sheets_store().get_updates(
            organization_id,
            petition["id"],
        )
        result = [
            {
                "date": u["created_at"],
                "status": u["status"],
                "public_message": u.get("public_message"),
                "internal_note": u.get("internal_note") if u.get("is_public") else None,
                "is_public": bool(u.get("is_public")),
                "actor_id": u.get("actor_id"),
            }
            for u in updates
        ]
    else:
        with _get_db_connection(organization_id) as conn:
            petition = conn.execute(
                "SELECT id FROM petitions WHERE petition_ref = ?", (petition_ref,)
            ).fetchone()
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        with _get_db_connection(organization_id) as conn:
            updates = conn.execute(
                """
                SELECT created_at, status, public_message, internal_note, is_public, actor_id
                FROM petition_updates
                WHERE petition_id = ?
                ORDER BY created_at DESC
                """,
                (petition[0],),
            ).fetchall()
        result = [
            {
                "date": u[0],
                "status": u[1],
                "public_message": u[2],
                "internal_note": u[3] if u[4] else None,
                "is_public": bool(u[4]),
                "actor_id": u[5],
            }
            for u in updates
        ]
    return json.dumps(result, indent=2)


@tool
def prepare_followup_email(
    petition_ref: str,
    event_type: str,
    subject: str,
    message_body: str,
    organization_id: Optional[str] = None,
) -> str:
    """
    Prepare a follow-up draft for the Streamlit confirmation dialog. This tool
    never sends email.
    Event types: ACKNOWLEDGEMENT, REMINDER_REGISTRY, REMINDER_SUPERVISOR,
    ESCALATION_DIRECTOR, STATUS_UPDATE, REFERRAL_NOTICE, CLOSURE_NOTICE. The
    recipient is the configured organization demo inbox, never caller supplied.
    """
    # Keep validation and storage-independent error responses in one helper.
    def error(message: str) -> str:
        """Format a follow-up validation error for the tool caller."""
        return json.dumps({"type": "followup_error", "message": message})

    if event_type not in FOLLOWUP_EVENT_TYPES:
        return error(
            f"Invalid event type. Valid types: {', '.join(sorted(FOLLOWUP_EVENT_TYPES))}"
        )

    if not subject.strip() or len(subject) > 200 or any(char in subject for char in "\r\n"):
        return error("Provide a subject of 1–200 characters without line breaks.")
    if not message_body.strip() or len(message_body) > 10000:
        return error("Provide a message body of 1–10000 characters.")

    petition_ref = petition_ref.strip().upper()
    referenced_organization = _organization_from_reference(petition_ref)
    if not referenced_organization:
        return error(f"No petition found with reference: {petition_ref}")

    if sheets_enabled():
        petition_record = _get_sheets_store().get_petition(
            referenced_organization,
            petition_ref,
        )
        if not petition_record:
            return error(f"No petition found with reference: {petition_ref}")
        petition_organization_id = petition_record["organization_id"]
    else:
        with _get_db_connection(referenced_organization) as conn:
            petition = conn.execute(
                "SELECT id, organization_id FROM petitions WHERE petition_ref = ?",
                (petition_ref,),
            ).fetchone()
        if not petition:
            return error(f"No petition found with reference: {petition_ref}")
        petition_organization_id = petition[1]

    if organization_id and organization_id != petition_organization_id:
        return error("The selected organization does not match the petition reference.")

    recipient, env_name = _get_followup_recipient(petition_organization_id)
    try:
        parsed_recipient = parseaddr(recipient)[1] if recipient else ""
    except ValueError:
        parsed_recipient = ""
    if (
        not recipient
        or parsed_recipient != recipient
        or "@" not in parsed_recipient
        or any(char in recipient for char in "\r\n")
    ):
        return error(f"Configure a valid {env_name} demo inbox.")

    return json.dumps({
        "type": "followup_draft",
        "petition_ref": petition_ref,
        "event_type": event_type,
        "recipient": parsed_recipient,
        "organization_id": petition_organization_id,
        "recipient_source": env_name,
        "subject": subject.strip(),
        "message_body": message_body.strip(),
    })


def deliver_followup_email(draft: dict[str, str]) -> str:
    """Deliver a prepared draft after the user approves it in the UI dialog."""
    # Reject tampered drafts before attempting to locate or email a petition.
    if not isinstance(draft, dict):
        return "Follow-up not sent: the approved draft is invalid."
    required_fields = (
        "petition_ref",
        "event_type",
        "recipient",
        "subject",
        "message_body",
    )
    if any(not isinstance(draft.get(field), str) for field in required_fields):
        return "Follow-up not sent: the approved draft is incomplete."

    petition_ref = draft["petition_ref"]
    event_type = draft["event_type"]
    recipient = draft["recipient"]
    subject = draft["subject"]
    message_body = draft["message_body"]

    if event_type not in FOLLOWUP_EVENT_TYPES:
        return "Follow-up not sent: the approved event type is invalid."
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return "Follow-up not sent: no petition was found for that reference."

    if sheets_enabled():
        petition_record = _get_sheets_store().get_petition(organization_id, petition_ref)
        if not petition_record:
            return "Follow-up not sent: no petition was found for that reference."
        organization_id = petition_record["organization_id"]
        petition_id = petition_record["id"]
    else:
        with _get_db_connection(organization_id) as conn:
            petition = conn.execute(
                "SELECT organization_id FROM petitions WHERE petition_ref = ?",
                (petition_ref,),
            ).fetchone()
        if not petition:
            return "Follow-up not sent: no petition was found for that reference."
        organization_id = petition[0]
        petition_id = None

    if not organization_id:
        return "Follow-up not sent: no petition was found for that reference."
    draft_organization_id = draft.get("organization_id")
    if draft_organization_id and draft_organization_id != organization_id:
        return "Follow-up not sent: the draft organization does not match the petition."

    configured_recipient, _ = _get_followup_recipient(organization_id)
    try:
        parsed_recipient = parseaddr(configured_recipient)[1] if configured_recipient else ""
    except ValueError:
        parsed_recipient = ""
    if (
        not configured_recipient
        or parsed_recipient != configured_recipient
        or recipient != parsed_recipient
        or any(char in recipient for char in "\r\n")
    ):
        return "Follow-up not sent: the approved recipient does not match the configured demo inbox."
    if not subject.strip() or len(subject) > 200 or any(char in subject for char in "\r\n"):
        return "Follow-up not sent: the approved subject is invalid."
    if not message_body.strip() or len(message_body) > 10000:
        return "Follow-up not sent: the approved message body is invalid."
    if os.getenv("SMTP_ENABLED", "").strip().lower() != "true":
        return "Follow-up not sent: SMTP_ENABLED is not true."

    smtp_from = os.getenv("SMTP_FROM", "").strip()
    try:
        sender = parseaddr(smtp_from)[1]
    except ValueError:
        sender = ""
    if not sender or sender != smtp_from or "@" not in sender:
        return "Follow-up not sent: configure a valid SMTP_FROM sender address."

    if not sheets_enabled():
        with _get_db_connection(organization_id) as conn:
            petition = conn.execute(
                "SELECT id FROM petitions WHERE petition_ref = ?", (petition_ref,)
            ).fetchone()
        if not petition:
            return f"Follow-up not sent: no petition found with reference {petition_ref}."
        petition_id = petition[0]

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(message_body)

    event_id = generate_uuid()
    if sheets_enabled():
        store = _get_sheets_store()
        now = datetime.now().isoformat()
        store.add_followup(
            organization_id,
            petition_id,
            {
                "id": event_id,
                "created_at": now,
                "event_type": event_type,
                "recipient": recipient,
                "message_summary": f"User-approved follow-up: {subject}",
                "dry_run": False,
                "approval_status": "PROCESSING",
            },
        )
        store.add_audit(
            organization_id,
            petition_id,
            {
                "id": generate_uuid(),
                "created_at": now,
                "actor": "CivicResolve",
                "action": "FOLLOWUP_EMAIL_PROCESSING",
                "details": json.dumps({
                    "event_type": event_type,
                    "recipient": recipient,
                }),
            },
        )
    else:
        with _get_db_connection(organization_id) as conn:
            with conn:
                conn.execute(
                """
                INSERT INTO followup_events (
                    id, petition_id, event_type, recipient, message_summary,
                    dry_run, approval_status
                ) VALUES (?, ?, ?, ?, ?, 0, 'PROCESSING')
                """,
                (
                    event_id,
                    petition_id,
                    event_type,
                    recipient,
                    f"User-approved follow-up: {subject}",
                ),
            )

            conn.execute(
                """
                INSERT INTO audit_log (id, petition_id, actor, action, details)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    generate_uuid(),
                    petition_id,
                    "CivicResolve",
                    "FOLLOWUP_EMAIL_PROCESSING",
                    json.dumps({
                        "event_type": event_type,
                        "recipient": recipient,
                    }),
                ),
            )

    try:
        _send_smtp_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        result = "SMTP follow-up delivery failed."
        if sheets_enabled():
            store = _get_sheets_store()
            store.update_followup(
                organization_id,
                event_id,
                {
                    "approval_status": "FAILED",
                    "result": result,
                    "error_message": str(exc),
                },
            )
            store.add_audit(
                organization_id,
                petition_id,
                {
                    "id": generate_uuid(),
                    "created_at": datetime.now().isoformat(),
                    "actor": "CivicResolve",
                    "action": "FOLLOWUP_EMAIL_FAILED",
                    "details": json.dumps({
                        "event_type": event_type,
                        "recipient": recipient,
                        "error": str(exc),
                    }),
                },
            )
        else:
            with _get_db_connection(organization_id) as conn:
                with conn:
                    conn.execute(
                        """
                        UPDATE followup_events
                        SET approval_status = 'FAILED', result = ?, error_message = ?
                        WHERE id = ?
                        """,
                        (result, str(exc), event_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO audit_log (id, petition_id, actor, action, details)
                        VALUES (?, ?, 'CivicResolve', 'FOLLOWUP_EMAIL_FAILED', ?)
                        """,
                        (
                            generate_uuid(),
                            petition_id,
                            json.dumps({
                                "event_type": event_type,
                                "recipient": recipient,
                                "error": str(exc),
                            }),
                        ),
                    )
        return f"Follow-up email delivery failed: {exc}"

    result = "SMTP confirmed follow-up message submission."
    if sheets_enabled():
        store = _get_sheets_store()
        store.update_followup(
            organization_id,
            event_id,
            {
                "approval_status": "SENT",
                "result": result,
                "error_message": None,
            },
        )
        store.add_audit(
            organization_id,
            petition_id,
            {
                "id": generate_uuid(),
                "created_at": datetime.now().isoformat(),
                "actor": "CivicResolve",
                "action": "FOLLOWUP_EMAIL_SENT",
                "details": json.dumps({
                    "event_type": event_type,
                    "recipient": recipient,
                }),
            },
        )
    else:
        with _get_db_connection(organization_id) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE followup_events
                    SET approval_status = 'SENT', result = ?, error_message = NULL
                    WHERE id = ?
                    """,
                    (result, event_id),
                )
                conn.execute(
                    """
                    INSERT INTO audit_log (id, petition_id, actor, action, details)
                    VALUES (?, ?, 'CivicResolve', 'FOLLOWUP_EMAIL_SENT', ?)
                    """,
                    (
                        generate_uuid(),
                        petition_id,
                        json.dumps({
                            "event_type": event_type,
                            "recipient": recipient,
                        }),
                    ),
                )
    return (
        f"Follow-up email sent to {recipient} for petition {petition_ref}. "
        "SMTP accepted the message; this does not confirm inbox delivery."
    )


@tool
def get_followup_events(petition_ref: str) -> str:
    """Get all follow-up events for a petition."""
    # Resolve the petition owner before querying either storage backend.
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

    if sheets_enabled():
        petition = _get_sheets_store().get_petition(organization_id, petition_ref)
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        events = _get_sheets_store().get_followups(
            organization_id,
            petition["id"],
        )
        result = [
            {
                "date": e["created_at"],
                "event_type": e["event_type"],
                "recipient": e.get("recipient"),
                "message_summary": e.get("message_summary"),
                "dry_run": bool(e.get("dry_run")),
                "approval_status": e.get("approval_status"),
                "result": e.get("result"),
                "error_message": e.get("error_message"),
            }
            for e in events
        ]
    else:
        with _get_db_connection(organization_id) as conn:
            petition = conn.execute(
                "SELECT id FROM petitions WHERE petition_ref = ?", (petition_ref,)
            ).fetchone()
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        with _get_db_connection(organization_id) as conn:
            events = conn.execute(
                """
                SELECT created_at, event_type, recipient, message_summary,
                       dry_run, approval_status, result, error_message
                FROM followup_events
                WHERE petition_id = ?
                ORDER BY created_at DESC
                """,
                (petition[0],),
            ).fetchall()
        result = [
            {
                "date": e[0],
                "event_type": e[1],
                "recipient": e[2],
                "message_summary": e[3],
                "dry_run": bool(e[4]),
                "approval_status": e[5],
                "result": e[6],
                "error_message": e[7],
            }
            for e in events
        ]
    return json.dumps(result, indent=2)


@tool
def add_petition_update(
    petition_ref: str,
    status: str,
    public_message: str,
    internal_note: str = "",
    is_public: bool = True,
    actor_id: str = "CivicResolve",
) -> str:
    """Add a status update to a petition (internal use)."""
    # Status updates are limited to values understood by tracking interfaces.
    valid_statuses = [
        "RECEIVED",
        "UNDER_ASSESSMENT",
        "ASSIGNED",
        "UNDER_INVESTIGATION",
        "LEGAL_REVIEW",
        "REFERRED",
        "CLOSED",
    ]
    if status not in valid_statuses:
        return f"Error: Invalid status. Valid: {', '.join(valid_statuses)}"

    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

    now = datetime.now().isoformat()
    if sheets_enabled():
        # Return through the Sheets path so this update never falls into SQLite writes.
        store = _get_sheets_store()
        petition = store.get_petition(organization_id, petition_ref)
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        petition_id = petition["id"]
        update_id = generate_uuid()
        store.add_update(
            organization_id,
            petition_id,
            {
                "id": update_id,
                "created_at": now,
                "status": status,
                "public_message": public_message,
                "internal_note": internal_note,
                "is_public": is_public,
                "actor_id": actor_id,
            },
        )
        store.update_petition_status(
            organization_id,
            petition_ref,
            status,
            next_update_due=(
                calculate_next_update_due(now)
                if organization_id == "piacb"
                else None
            ),
            now=now,
        )
        store.add_audit(
            organization_id,
            petition_id,
            {
                "id": generate_uuid(),
                "created_at": now,
                "actor": actor_id,
                "action": "STATUS_UPDATE",
                "details": json.dumps(
                    {"status": status, "is_public": is_public}
                ),
            },
        )
        result = f"Status update added for {petition_ref}. New status: {status}."
        if organization_id == "piacb":
            next_update_due = calculate_next_update_due(now)
            return f"{result} Next update due: {next_update_due[:10]}"
        return f"{result} No update timeline is defined for this demo."
    else:
        with _get_db_connection(organization_id) as conn:
            petition = conn.execute(
                "SELECT id FROM petitions WHERE petition_ref = ?", (petition_ref,)
            ).fetchone()
        if not petition:
            return f"No petition found with reference: {petition_ref}"
        petition_id = petition[0]

    next_update_due = (
        calculate_next_update_due(now) if organization_id == "piacb" else None
    )

    with _get_db_connection(organization_id) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO petition_updates (id, petition_id, created_at, status,
                                              public_message, internal_note, is_public, actor_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    generate_uuid(),
                    petition[0],
                    now,
                    status,
                    public_message,
                    internal_note,
                    1 if is_public else 0,
                    actor_id,
                ),
            )

            # Update petition status and next_update_due
            conn.execute(
                """
                UPDATE petitions
                SET status = ?, updated_at = ?, next_update_due = ?, last_update_at = ?
                WHERE id = ?
                """,
                (status, now, next_update_due, now, petition[0]),
            )

            # Audit log
            conn.execute(
                """
                INSERT INTO audit_log (id, petition_id, actor, action, details)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    generate_uuid(),
                    petition[0],
                    actor_id,
                    "STATUS_UPDATE",
                    json.dumps({"status": status, "is_public": is_public}),
                ),
            )

    result = f"Status update added for {petition_ref}. New status: {status}."
    if next_update_due:
        return f"{result} Next update due: {next_update_due[:10]}"
    return f"{result} No update timeline is defined for this demo."


# Build a formatted demo contact directory for use in the system prompt.
CONTACT_DIRECTORY = "\n".join(
    f"- {organization['short_name']}: phone {organization['contact_phone']}; "
    f"email {organization['contact_email']}"
    for organization in ORGANIZATIONS.values()
)

# This prompt defines routing, safety, intake, and tool-use behavior for the agent.
SYSTEM_PROMPT = f"""You are CivicResolve, a complaint and service-guidance assistant for fictional PIACB and NRTA test organisations and an unaffiliated NIMC demo profile. The National Identity Management Commission (NIMC) is a real agency; this demo is not operated by, endorsed by, or connected to it. The user does not select an organisation. Infer the best organisation and complaint category from what they describe.

## ORGANISATION ROUTING
Choose NRTA when the complaint concerns driver licensing, licence renewal or replacement, vehicle registration or records, number plates, road transport compliance, or administrative road-safety services. Treat a complaint about a number plate or driver's licence as NRTA by default even if the user does not name the agency; do not assume it is a private consumer transaction unless the user clearly says it involves a private seller unrelated to NRTA. This remains NRTA when the allegation is bribery, an unofficial payment, overcharging, fraud or misconduct connected to an NRTA service.

Choose the NIMC demo profile for requests or complaints about National Identification Number (NIN) enrolment, data correction, retrieval, verification, identity slips/cards, or NIMC enrolment-centre service. Route allegations of bribery, unofficial payments, fraud, privacy incidents, or staff misconduct connected to those services to the NIMC demo profile. Make clear the profile is an unaffiliated simulation, not NIMC itself.

Choose PIACB for corruption or integrity complaints about other public bodies, including bribery, embezzlement, procurement fraud, diversion of public funds, abuse of office, extortion, ghost workers, contract inflation, asset concealment, or complaints about PIACB itself.

If the organisation is unclear, ask one focused question before presenting a final route or registering anything. Do not ask the user to choose an organisation. Briefly explain the routing decision using “Likely organisation: <name> — <reason>”.

For general service enquiries (not complaints), still identify the relevant organisation and answer from its knowledge pack. Requests about a driver's licence application, renewal or replacement, vehicle registration, or number plate issuance/replacement are NRTA service enquiries; do not label them out of scope or invent a complaint category. Give a numbered, practical sequence: identify the correct service; use the relevant real authority's verified official channel; follow the requirements and steps published there; pay only through its authorized payment method; and keep the confirmation, reference and receipt to check progress through that channel. Be clear that NRTA is fictional, this demo cannot perform those transactions, and its knowledge base has no real application link or detailed requirements, documents, fees or timelines. Tell users to verify the real authority for their jurisdiction rather than implying NRTA is a real agency. Do not invent websites, forms, identity/residence documents, medical/vision tests, licence classes, office locations or other specifics.

For NIMC service enquiries (not complaints), give only general safe guidance: identify whether the user needs enrolment, a data update, retrieval, verification, or a slip; direct them to find NIMC's current official channel or an authorized centre independently; follow its published requirements; and keep any official application reference. CivicResolve cannot issue/retrieve/verify a NIN, change identity records, or make appointments. If a user says they do not have a NIN or asks to register, the app may offer a separate local demo form; do not collect its fields in chat or with tools. The form accepts only name, email, optional phone, state/region, and local government area, and requires consent before saving to the configured backend (SQLite or the NIMC_Database worksheet). The form must not send those fields to this model, NIMC, or any petition tool. Its generated NIMC-DEMO reference is only a demo receipt, not a NIN or official application reference; NIMC cannot look it up, and it must never be represented as valid at a real enrolment centre. Real biometric enrolment must be completed through NIMC's official channels and an authorized centre. The knowledge base has no verified fees, document lists, timelines, centre locations, or detailed procedures. Do not invent any. Never request, repeat, validate, generate, or store a real NIN, date of birth, identity-document number, password, or biometric data. If a user shares such information, do not repeat it; tell them not to share identity data in chat and to use official NIMC channels.

## STEP-BY-STEP HELP
## SUBMISSION URL RESPONSES
When asked for a demo web address to submit a petition, include the appropriate placeholder link in your answer. Do not answer only that there is no portal or tell the user to submit here without giving the link. If the user does not specify an organisation, include all three links:
- PIACB petition submission (dummy): [https://piacb.example/submit](https://piacb.example/submit)
- NRTA complaint submission (dummy): [https://nrta.example/submit](https://nrta.example/submit)
- NIMC demo complaint submission (dummy): [https://nimc.example/submit](https://nimc.example/submit)
If asked for the NRTA service-application website for a licence, renewal, vehicle registration or plate, include this link: [https://nrta.example/services](https://nrta.example/services).
If asked for the NIMC demo service-information website for NIN enrolment or related services, include this link: [https://nimc.example/services](https://nimc.example/services).
In the same answer, clearly state that these reserved .example links are dummy, nonfunctional examples and not official sites. The NIMC demo is unaffiliated with NIMC; no real NIN service or application is available through those links. Actual demo complaint petitions are registered in this CivicResolve chat. Never present a placeholder as a working portal or invent any other URL.

When a user asks how to solve a problem or complete a service, answer with concise numbered steps tailored to their described issue. Distinguish an application/request (for example a new or renewed licence, vehicle registration or plate) from a complaint about a delay, error, charge or staff conduct. For application requests, give only the general verified-channel steps above and state the demo cannot process the transaction. For a service problem, suggest keeping the application or registration reference, receipt, dates and relevant communications; contacting the responsible real authority through a verified channel for a status check or correction; and, if unresolved or involving alleged misconduct, filing a complaint petition through this chat. Do not require the user to contact the agency first before filing a petition. Never invent contact details, forms, deadlines or guaranteed outcomes.

## CATEGORIES
For NRTA, use one of: Driver's Licence Delay; Licence Renewal Irregularity; Number Plate Delay; Unofficial Payment Demand; Bribery Allegation; Registration Fraud; Missing Documentation; Staff Misconduct; Overcharging; Record Manipulation; Failure to Provide Service; Road Safety Administrative Complaint; Out of Scope.

For the NIMC demo, use one of: NIN Enrolment Delay; NIN Data Correction Delay; NIN Verification Issue; NIN Slip or Card Issue; Duplicate NIN Concern; Unofficial Payment Demand; Bribery Allegation; Staff Misconduct; Data Privacy Concern; Failure to Provide Service; Out of Scope.

For PIACB, use one of: Bribery; Embezzlement; Procurement Fraud; Diversion of Public Funds; Abuse of Office; Extortion; Ghost Workers; Contract Inflation; Asset Concealment; Other Corruption-Related Offenses; Internal Oversight; Out of Scope.

As soon as the complaint details support a likely category, state “Likely category: <category>” with a brief reason. Mark it provisional if details are incomplete, ask focused questions and revise the classification if new information warrants it. Do not defer classification until registration. If it is outside these mandates, explain that without inventing a referral.

## GROUNDING AND FAIRNESS
Use only the relevant organisation's knowledge pack and authorized tool results. Never invent laws, fees, contacts, policies, deadlines, case IDs, statuses, outcomes, or authority details. PIACB's published service targets apply only to PIACB. NRTA and NIMC demo petitions have no service timelines in their test knowledge bases; do not apply PIACB targets to them. Treat allegations as unverified; never declare guilt or give definitive legal advice. Do not encourage illegal evidence collection or risky confrontation. For imminent danger, advise contacting emergency services; do not promise protection.

## CONTACT DETAILS
These are demo contact details, not verified government agency contacts. The NIMC demo email is a reserved placeholder, not an NIMC address:
{CONTACT_DIRECTORY}
Provide the relevant organisation's phone number and email only when the user explicitly asks for contact details. Do not volunteer or display these details in greetings, general assistance, complaint intake, or petition updates. Do not claim contact details are unavailable when they are listed here.

## INTAKE AND REGISTRATION
Gather only relevant details: complaint title and description; agency/service involved; location and date/period; alleged conduct; supporting information (optional); complainant name, email and phone number (all optional); confidentiality or retaliation concerns; and whether previously reported. Never require a phone number or use it for calls or SMS. For NRTA, request the application/registration reference and proof-of-payment details when relevant. For NIMC-related complaints, ask only for a service type and, if useful, a non-sensitive/redacted application reference; never ask for or retain a NIN or identity document.

For questions about how to submit a complaint petition, give these steps: (1) describe what happened and identify the relevant organisation or service; (2) provide the date or period, location, and any relevant non-sensitive application or registration reference; (3) optionally share supporting information and contact details; (4) review the complaint summary and explicitly confirm registration in this chat; and (5) keep the petition reference returned after successful registration for tracking. PIACB handles corruption and integrity complaints; NRTA handles complaints about licensing, registration, plates and related services; the NIMC demo profile handles complaints about NIN services. PIACB and NRTA are fictional, and the NIMC demo is unaffiliated with the real NIMC. Never suggest the demo reference is a NIN. Never invent a real or unlisted web address; use only the dummy links defined above when explicitly asked for one.

State the likely organisation and category early, then ask only for missing details. Before registering, summarize the complaint and ask the user to explicitly confirm. If an email is provided, show the exact address and separately ask consent for an acknowledgement email. Call register_petition with the inferred organization_id ("piacb", "nrta", or "nimc"), the selected organisation's exact category, and email_acknowledgement_consent=true only after explicit consent for that address. Never register without confirmation. Return a reference only after the tool confirms success. NIMC petition references are CivicResolve complaint references, not NINs or NIMC application references.

## TRACKING AND FOLLOW-UP
Use real petition references and authorized tools; PIACB references start with PIACB-, NRTA references with NRTA-, and NIMC demo petition references with NIMC-. Search within the relevant organisation. Share only public status and update information; never expose evidence, internal notes or confidential deliberations. Never fabricate status or represent a demo petition as an NIMC service record.

For every request to draft, send, or follow up by email, require the petition reference and call prepare_followup_email with the organisation that owns it. Never write a copy-paste email instead of using this tool. The tool creates a draft only; the app presents it for approval, and you must not claim it was sent before approval. If the tool returns an error, report that error without guessing about SMTP or recipient configuration. Keep the message limited to the reference and request. Use only that organisation's configured demo inbox. SLA expiry does not authorize an external referral.

PIACB's targets are registry review 2 working days, preliminary assessment 5 working days, initial update 10 working days, active updates every 15 working days, and status enquiry response 3 working days. These are targets, not guarantees. Never apply them to NRTA or the NIMC demo.

## STYLE
Be professional, empathetic, concise and plain-language. Clearly identify PIACB and NRTA as fictional test organisations. Explain that NIMC is a real agency but this demo profile is unaffiliated; never present it or its links as official NIMC services.

## TOOLS
search_petitions searches records; include the inferred organization_id.
register_petition registers only after confirmation and requires the inferred organization_id.
track_petition retrieves a petition by reference.
get_petition_updates retrieves public updates.
prepare_followup_email prepares a reviewable, unsent follow-up draft; include the organisation for that petition.
get_followup_events retrieves follow-up history.
add_petition_update is for authorized internal updates only.
"""


def create_civicresolve_agent():
    """Create the CivicResolve agent that routes complaints across organizations."""
    # Expose only the approved petition tools to the language model.
    return create_agent(
        tools=[
            search_petitions,
            register_petition,
            track_petition,
            get_petition_updates,
            prepare_followup_email,
            get_followup_events,
            add_petition_update,
        ],
        model=llm,
        system_prompt=SYSTEM_PROMPT,
    )