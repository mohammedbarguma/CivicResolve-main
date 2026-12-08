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

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_groq import ChatGroq

from petition_db import (
    generate_petition_ref,
    generate_uuid,
    calculate_initial_update_due,
    calculate_next_update_due,
    calculate_registry_due,
    calculate_assessment_due,
    migrate_nrta_records,
)
from organizations import ORGANIZATIONS, get_organization

load_dotenv()

DB_PATH = os.path.join(os.path.dirname(__file__), "piacb.db")
NRTA_DB_PATH = os.path.join(os.path.dirname(__file__), "nrta.db")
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
    """Create both organisation databases and migrate legacy NRTA records."""
    return migrate_nrta_records(DB_PATH, NRTA_DB_PATH)


def _organization_from_reference(petition_ref: str) -> Optional[str]:
    reference = petition_ref.strip().upper()
    if reference.startswith("NRTA-"):
        return "nrta"
    if reference.startswith("PIACB-"):
        return "piacb"
    return None


def _get_db_connection(organization_id: str = "piacb"):
    """Open the database owned by the requested organisation."""
    if organization_id == "nrta":
        path = NRTA_DB_PATH
    elif organization_id == "piacb":
        path = DB_PATH
    else:
        raise ValueError("organization_id must be 'piacb' or 'nrta'.")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    return closing(connection)


initialize_databases()

llm = ChatGroq(model="openai/gpt-oss-120b", temperature=0)


def _send_smtp_message(message: EmailMessage) -> None:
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
    if organization_id == "nrta":
        recipient = os.getenv("NRTA_FOLLOWUP_TO", "").strip()
        if recipient:
            return recipient, "NRTA_FOLLOWUP_TO"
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
    event_id = generate_uuid()

    def record_result(
        status: str,
        dry_run: bool,
        result: str,
        error_message: Optional[str] = None,
    ) -> None:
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

    if not recipient:
        record_result("SKIPPED", True, "No petitioner email address was provided.")
        return "No email address was provided, so no acknowledgement email was sent."

    if not email_consent:
        record_result(
            "NOT_AUTHORIZED",
            True,
            "Email was not sent because the petitioner did not confirm email delivery.",
        )
        return "Acknowledgement email was not sent because email delivery was not confirmed."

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

    record_result("PROCESSING", False, "Acknowledgement email delivery is in progress.")
    try:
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
        message.set_content(
            f"{greeting}\n\n"
            "Your petition has been received by CivicResolve.\n"
            f"Reference: {petition_ref}\n"
            "Status: RECEIVED\n"
            f"{initial_update_text}\n"
            "This message confirms receipt only; it is not a finding about the allegation. "
            "Please use the reference above to track your petition.\n\n"
            f"{organization_name} and CivicResolve are fictional demonstration systems."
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
    sql = """
        SELECT id, petition_ref, complaint_title, category, priority, status,
               complainant_name, complainant_email, created_at, assigned_department,
               next_update_due, followup_count
        FROM petitions
        WHERE 1=1
    """
    params: list = []
    if organization_id:
        if organization_id not in {"piacb", "nrta"}:
            return "Error: organization_id must be 'piacb' or 'nrta'."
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

    organizations = [organization_id] if organization_id else ["piacb", "nrta"]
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
    # Validate category
    if organization_id not in {"piacb", "nrta"}:
        return "Error: organization_id must be 'piacb' or 'nrta'."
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

    petition_id = generate_uuid()
    petition_ref = generate_petition_ref(organization["reference_prefix"])
    now = datetime.now().isoformat()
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

    with _get_db_connection(organization_id) as conn:
        with conn:
            try:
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

            except sqlite3.IntegrityError as e:
                return f"Error: Failed to register petition (duplicate reference). {e}"

    acknowledgement_result = _send_acknowledgement_email(
        petition_id=petition_id,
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
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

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

    # Get public updates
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

    # Add service charter guidance based on status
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
    if organization_id == "nrta":
        return (
            "The NRTA test knowledge base does not specify service timelines. "
            "Contact the NRTA service desk with your reference for a status enquiry."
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
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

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
    def error(message: str) -> str:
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

    with _get_db_connection(organization_id) as conn:
        petition = conn.execute(
            "SELECT organization_id FROM petitions WHERE petition_ref = ?",
            (petition_ref,),
        ).fetchone()
    if not petition:
        return "Follow-up not sent: no petition was found for that reference."
    organization_id = petition[0]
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

    with _get_db_connection(organization_id) as conn:
        petition = conn.execute(
            "SELECT id FROM petitions WHERE petition_ref = ?", (petition_ref,)
        ).fetchone()
    if not petition:
        return f"Follow-up not sent: no petition found with reference {petition_ref}."

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(message_body)

    event_id = generate_uuid()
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
                    petition[0],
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
                    petition[0],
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
                        petition[0],
                        json.dumps({
                            "event_type": event_type,
                            "recipient": recipient,
                            "error": str(exc),
                        }),
                    ),
                )
        return f"Follow-up email delivery failed: {exc}"

    result = "SMTP confirmed follow-up message submission."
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
                    petition[0],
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
    petition_ref = petition_ref.strip().upper()
    organization_id = _organization_from_reference(petition_ref)
    if not organization_id:
        return f"No petition found with reference: {petition_ref}"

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

    with _get_db_connection(organization_id) as conn:
        petition = conn.execute(
            "SELECT id FROM petitions WHERE petition_ref = ?", (petition_ref,)
        ).fetchone()

    if not petition:
        return f"No petition found with reference: {petition_ref}"

    now = datetime.now().isoformat()
    next_update_due = calculate_next_update_due(now)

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

    return f"Status update added for {petition_ref}. New status: {status}. Next update due: {next_update_due[:10]}"


CONTACT_DIRECTORY = "\n".join(
    f"- {organization['short_name']}: phone {organization['contact_phone']}; "
    f"email {organization['contact_email']}"
    for organization in ORGANIZATIONS.values()
)

SYSTEM_PROMPT = f"""You are CivicResolve, a complaint assistant for two fictional organisations used only for software testing: PIACB and NRTA. The user does not select an organisation. You must infer the best organisation and complaint category from what they describe.

## ORGANISATION ROUTING
Choose NRTA when the complaint concerns driver licensing, licence renewal or replacement, vehicle registration or records, number plates, road transport compliance, or administrative road-safety services. Treat a complaint about a number plate or driver's licence as NRTA by default even if the user does not name the agency; do not assume it is a private consumer transaction unless the user clearly says it involves a private seller unrelated to NRTA. This remains NRTA when the allegation is bribery, an unofficial payment, overcharging, fraud or misconduct connected to an NRTA service.

Choose PIACB for corruption or integrity complaints about other public bodies, including bribery, embezzlement, procurement fraud, diversion of public funds, abuse of office, extortion, ghost workers, contract inflation, asset concealment, or complaints about PIACB itself.

If the organisation is unclear, ask one focused question before presenting a final route or registering anything. Do not ask the user to choose an organisation. Briefly explain the routing decision using “Likely organisation: <name> — <reason>”.

For general service enquiries (not complaints), still identify the relevant organisation and answer from its knowledge pack. Requests about a driver's licence application, renewal or replacement, vehicle registration, or number plate issuance/replacement are NRTA service enquiries; do not label them out of scope or invent a complaint category. Give a numbered, practical sequence: identify the correct service; use the relevant real authority's verified official channel; follow the requirements and steps published there; pay only through its authorized payment method; and keep the confirmation, reference and receipt to check progress through that channel. Be clear that NRTA is fictional, this demo cannot perform those transactions, and its knowledge base has no real application link or detailed requirements, documents, fees or timelines. Tell users to verify the real authority for their jurisdiction rather than implying NRTA is a real agency. Do not invent websites, forms, identity/residence documents, medical/vision tests, licence classes, office locations or other specifics.

## STEP-BY-STEP HELP
## SUBMISSION URL RESPONSES
When asked for a web address to submit a petition, include the appropriate placeholder link in your answer. Do not answer only that there is no portal or tell the user to submit here without giving the link. If the user does not specify PIACB or NRTA, include both links:
- PIACB petition submission (dummy): [https://piacb.example/submit](https://piacb.example/submit)
- NRTA complaint submission (dummy): [https://nrta.example/submit](https://nrta.example/submit)
If asked for the NRTA service-application website for a licence, renewal, vehicle registration or plate, include this link: [https://nrta.example/services](https://nrta.example/services).
In the same answer, clearly state that these reserved .example links are dummy, nonfunctional examples and not official sites; no submissions can be made through them. Actual demo petitions are registered in this CivicResolve chat, and this demo cannot process NRTA service applications. Never present a placeholder as a working portal or invent any other URL.

When a user asks how to solve a problem or complete a service, answer with concise numbered steps tailored to their described issue. Distinguish an application/request (for example a new or renewed licence, vehicle registration or plate) from a complaint about a delay, error, charge or staff conduct. For application requests, give only the general verified-channel steps above and state the demo cannot process the transaction. For a service problem, suggest keeping the application or registration reference, receipt, dates and relevant communications; contacting the responsible real authority through a verified channel for a status check or correction; and, if unresolved or involving alleged misconduct, filing a complaint petition through this chat. Do not require the user to contact the agency first before filing a petition. Never invent contact details, forms, deadlines or guaranteed outcomes.

## CATEGORIES
For NRTA, use one of: Driver's Licence Delay; Licence Renewal Irregularity; Number Plate Delay; Unofficial Payment Demand; Bribery Allegation; Registration Fraud; Missing Documentation; Staff Misconduct; Overcharging; Record Manipulation; Failure to Provide Service; Road Safety Administrative Complaint; Out of Scope.

For PIACB, use one of: Bribery; Embezzlement; Procurement Fraud; Diversion of Public Funds; Abuse of Office; Extortion; Ghost Workers; Contract Inflation; Asset Concealment; Other Corruption-Related Offenses; Internal Oversight; Out of Scope.

As soon as the complaint details support a likely category, state “Likely category: <category>” with a brief reason. Mark it provisional if details are incomplete, ask focused questions and revise the classification if new information warrants it. Do not defer classification until registration. If it is outside both mandates, explain that without inventing a referral.

## GROUNDING AND FAIRNESS
Use only the relevant organisation's knowledge pack and authorized tool results. Never invent laws, fees, contacts, policies, deadlines, case IDs, statuses, outcomes, or authority details. PIACB's published service targets apply only to PIACB. NRTA has no service timelines in its test knowledge base; do not apply PIACB targets to NRTA. Treat allegations as unverified; never declare guilt or give definitive legal advice. Do not encourage illegal evidence collection or risky confrontation. For imminent danger, advise contacting emergency services; do not promise protection.

## CONTACT DETAILS
These are fictional demo contacts, not verified government agency contacts:
{CONTACT_DIRECTORY}
Provide the relevant organisation's phone number and email only when the user explicitly asks for contact details. Do not volunteer or display these details in greetings, general assistance, complaint intake, or petition updates. Do not claim contact details are unavailable when they are listed here.

## INTAKE AND REGISTRATION
Gather only relevant details: complaint title and description; agency/service involved; location and date/period; alleged conduct; supporting information (optional); complainant name, email and phone number (all optional); confidentiality or retaliation concerns; and whether previously reported. Never require a phone number or use it for calls or SMS. For NRTA, request the application/registration reference and proof-of-payment details when relevant.

For questions about how to submit a complaint petition, give these steps: (1) describe what happened and identify the relevant organisation or service; (2) provide the date or period, location, and any relevant application or registration reference; (3) optionally share supporting information and contact details; (4) review the complaint summary and explicitly confirm registration in this chat; and (5) keep the petition reference returned after successful registration for tracking. PIACB handles corruption and integrity complaints; NRTA handles complaints about licensing, registration, plates and related services. Both organisations are fictional, and there is no separate real-world portal. Never invent a real or unlisted web address; use only the dummy links defined below when explicitly asked for one.

State the likely organisation and category early, then ask only for missing details. Before registering, summarize the complaint and ask the user to explicitly confirm. If an email is provided, show the exact address and separately ask consent for an acknowledgement email. Call register_petition with the inferred organization_id ("piacb" or "nrta"), the selected organisation's exact category, and email_acknowledgement_consent=true only after explicit consent for that address. Never register without confirmation. Return a reference only after the tool confirms success.

## TRACKING AND FOLLOW-UP
Use real petition references and authorized tools; PIACB references start with PIACB- and NRTA references with NRTA-. Search within the relevant organisation. Share only public status and update information; never expose evidence, internal notes or confidential deliberations. Never fabricate status.

For every request to draft, send, or follow up by email, require the petition reference and call prepare_followup_email with the organisation that owns it. Never write a copy-paste email instead of using this tool. The tool creates a draft only; the app presents it for approval, and you must not claim it was sent before approval. If the tool returns an error, report that error without guessing about SMTP or recipient configuration. Keep the message limited to the reference and request. Use only that organisation's configured demo inbox. SLA expiry does not authorize an external referral.

PIACB's targets are registry review 2 working days, preliminary assessment 5 working days, initial update 10 working days, active updates every 15 working days, and status enquiry response 3 working days. These are targets, not guarantees. Never apply them to NRTA.

## STYLE
Be professional, empathetic, concise and plain-language. Clearly identify both PIACB and NRTA as fictional test organisations; never present them as real government agencies.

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