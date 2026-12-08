import json
import os
import sqlite3
import smtplib
from email.message import EmailMessage
from contextlib import closing
from datetime import datetime
from typing import Optional

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_groq import ChatGroq

from petition_db import ensure_petitions_schema

load_dotenv()

DB_PATH = os.path.join(os.path.dirname(__file__), "piacb.db")

with closing(sqlite3.connect(DB_PATH)) as conn:
    with conn:
        ensure_petitions_schema(conn)

llm = ChatGroq(model="openai/gpt-oss-120b", temperature=0)

CATEGORY_ROUTES = {
    "Bribery": ("Preliminary Assessment Unit", "Normal"),
    "Embezzlement": ("Financial Crimes & Asset Recovery", "High"),
    "Procurement Fraud": ("Procurement & Public Projects", "High"),
    "Diversion of Public Funds": ("Financial Crimes & Asset Recovery", "High"),
    "Abuse of Office": ("Independent Oversight", "High"),
    "Extortion": ("Whistleblower & Witness Protection", "Urgent"),
    "Ghost Workers": ("Financial Crimes & Asset Recovery", "High"),
    "Contract Inflation": ("Procurement & Public Projects", "High"),
    "Asset Concealment": ("Financial Crimes & Asset Recovery", "High"),
    "Other Corruption-Related Offenses": ("Preliminary Assessment Unit", "Normal"),
    "Out of Scope": ("Complaints & Petitions Registry", "Low"),
}


def classify_problem(description: str) -> dict:
    text = description.lower()
    rules = [
        ("Bribery", ("bribe", "bribery", "pay money", "cash demand")),
        ("Embezzlement", ("embezz", "misappropriat", "stole public funds")),
        ("Procurement Fraud", ("computer", "supplies", "procurement", "delivery", "invoice")),
        ("Diversion of Public Funds", ("divert", "public funds", "project funds")),
        ("Abuse of Office", ("abuse of office", "misuse office", "official position")),
        ("Extortion", ("threat", "threatened", "extort")),
        ("Ghost Workers", ("ghost worker", "payroll", "nonexistent employee")),
        ("Contract Inflation", ("inflated", "overpriced", "inflation contract")),
        ("Asset Concealment", ("conceal", "hidden asset", "undeclared asset")),
    ]
    category = "Other Corruption-Related Offenses"
    for candidate, keywords in rules:
        if any(keyword in text for keyword in keywords):
            category = candidate
            break
    out_of_scope_terms = ("debt", "landlord", "tenant", "private dispute", "family dispute")
    if any(term in text for term in out_of_scope_terms):
        category = "Out of Scope"

    department, priority = CATEGORY_ROUTES[category]
    if any(term in text for term in ("immediate danger", "imminent threat", "physical danger", "retaliation")):
        priority = "Urgent"
        department = "Whistleblower & Witness Protection"
    return {"category": category, "routing_unit": department, "priority": priority}


@tool
def classify_and_route(description: str) -> str:
    """Classify a civic complaint and route it to the appropriate PIACB unit."""
    return json.dumps(classify_problem(description))


@tool
def register_petition(
    complaint_title: str,
    complaint_description: str,
    category: str,
    complainant_name: str = "",
    complainant_email: str = "",
    agency_involved: str = "",
    location: str = "",
    incident_period: str = "",
    anonymous: bool = False,
    confidentiality_flag: bool = False,
) -> str:
    """Register a complaint in the PIACB database after the user confirms registration."""
    category = category.strip()
    if category not in CATEGORY_ROUTES:
        return json.dumps({"success": False, "error": "Unsupported category."})

    department, priority = CATEGORY_ROUTES[category]
    if confidentiality_flag:
        priority = "Urgent"
        department = "Whistleblower & Witness Protection"

    with closing(sqlite3.connect(DB_PATH)) as conn:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM petitions"
            )
            sequence = cursor.fetchone()[0] + 1
            petition_ref = f"PIACB-{datetime.now().strftime('%Y%m%d')}-{sequence:04d}"
            cursor.execute(
                """
                INSERT INTO petitions (
                    petition_ref, complainant_name, complainant_email, anonymous,
                    complaint_title, complaint_description, category, priority,
                    agency_involved, location, incident_period, assigned_department,
                    status, public_summary, confidentiality_flag, next_update_due
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'RECEIVED', ?, ?, date('now', '+10 days'))
                """,
                (
                    petition_ref,
                    "" if anonymous else complainant_name,
                    "" if anonymous else complainant_email,
                    1 if anonymous else 0,
                    complaint_title,
                    complaint_description,
                    category,
                    priority,
                    agency_involved,
                    location,
                    incident_period,
                    department,
                    "The allegation was received and is awaiting preliminary assessment.",
                    1 if confidentiality_flag else 0,
                ),
            )
            petition_id = cursor.lastrowid
            cursor.execute(
                """
                INSERT INTO petition_updates
                (petition_id, status, public_message, is_public, actor)
                VALUES (?, 'RECEIVED', ?, 1, 'CivicResolve')
                """,
                (petition_id, "The petition was received by the Complaints & Petitions Registry."),
            )
            cursor.execute(
                """
                INSERT INTO audit_log (petition_id, actor, action, details)
                VALUES (?, 'CivicResolve', 'PETITION_REGISTERED', ?)
                """,
                (petition_id, json.dumps({
                    "petition_ref": petition_ref,
                    "category": category,
                    "routing_unit": department,
                })),
            )

    return json.dumps({
        "success": True,
        "petition_ref": petition_ref,
        "category": category,
        "priority": priority,
        "routing_unit": department,
        "status": "RECEIVED",
        "next_update_due": "Within 10 working days",
    })


@tool
def track_petition(petition_ref: str) -> str:
    """Retrieve public approved status fields for a petition by its reference."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute(
            """
            SELECT petition_ref, status, public_summary, next_update_due,
                   updated_at, confidentiality_flag
            FROM petitions WHERE petition_ref = ?
            """,
            (petition_ref.strip().upper(),),
        ).fetchone()
        if not row:
            return json.dumps({"success": False, "error": "No petition record was found."})

    return json.dumps({
        "success": True,
        "petition_ref": row[0],
        "status": row[1],
        "public_summary": row[5] and "Restricted" or row[2],
        "next_update_due": row[3],
        "last_updated": row[4],
    })


@tool
def draft_followup_email(petition_ref: str, purpose: str = "status enquiry") -> str:
    """Create a follow-up email draft for an existing petition without sending it."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute(
            "SELECT id, petition_ref, complainant_email, status FROM petitions WHERE petition_ref = ?",
            (petition_ref.strip().upper(),),
        ).fetchone()
        if not row:
            return json.dumps({"success": False, "error": "No petition record was found."})
        if not row[2]:
            return json.dumps({
                "success": False,
                "error": "No contact email is recorded. Create an internal follow-up instead.",
            })

        subject = f"CivicResolve follow-up: {row[1]}"
        body = (
            f"Dear complainant,\n\n"
            f"This is a simulated follow-up regarding petition {row[1]}.\n"
            f"Purpose: {purpose}\n"
            f"Current public status: {row[3]}\n\n"
            "Please do not send confidential evidence or identity documents by reply email "
            "unless an authorized secure channel is provided.\n\n"
            "CivicResolve (Fictional PIACB Demo)"
        )
        conn.execute(
            """
            INSERT INTO followup_events
            (petition_id, event_type, recipient, subject, message_summary, dry_run,
             approval_status, result)
            VALUES (?, 'EMAIL_DRAFT', ?, ?, ?, 1, 'PENDING', 'Draft created')
            """,
            (row[0], row[2], subject, purpose),
        )
        conn.execute(
            """
            INSERT INTO audit_log (petition_id, actor, action, details)
            VALUES (?, 'CivicResolve', 'FOLLOWUP_DRAFTED', ?)
            """,
            (row[0], json.dumps({"recipient": row[2], "purpose": purpose, "dry_run": True})),
        )

    return json.dumps({
        "success": True,
        "petition_ref": row[1],
        "recipient": row[2],
        "subject": subject,
        "body": body,
        "dry_run": True,
        "approval_required": True,
    })


@tool
def send_approved_followup(petition_ref: str, approval: bool = False) -> str:
    """Send a previously drafted follow-up only after explicit authorized approval."""
    if not approval:
        return json.dumps({"success": False, "error": "Human approval is required before sending."})

    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute(
            """
            SELECT p.id, p.petition_ref, p.complainant_email
            FROM petitions p
            WHERE p.petition_ref = ?
            """,
            (petition_ref.strip().upper(),),
        ).fetchone()
        if not row:
            return json.dumps({"success": False, "error": "No petition record was found."})
        draft = conn.execute(
            """
            SELECT id, subject, message_summary
            FROM followup_events
            WHERE petition_id = ? AND event_type = 'EMAIL_DRAFT'
            ORDER BY id DESC LIMIT 1
            """,
            (row[0],),
        ).fetchone()
        if not draft:
            return json.dumps({"success": False, "error": "Create and approve a draft first."})

        smtp_host = os.getenv("SMTP_HOST")
        allow_real_send = os.getenv("SMTP_ALLOW_REAL_SEND", "").lower() == "true"
        recipient_is_reserved = row[2].lower().endswith(".example")
        if not smtp_host or not allow_real_send or not recipient_is_reserved:
            conn.execute(
                """
                UPDATE followup_events
                SET approval_status = 'APPROVED', dry_run = 1, result = 'Approved; not sent - safe mode'
                WHERE id = ?
                """,
                (draft[0],),
            )
            conn.execute(
                """
                INSERT INTO audit_log (petition_id, actor, action, details)
                VALUES (?, 'CivicResolve', 'FOLLOWUP_APPROVED_DRY_RUN', ?)
                """,
                (row[0], json.dumps({"petition_ref": row[1], "approval": True, "sent": False})),
            )
            return json.dumps({
                "success": True,
                "sent": False,
                "dry_run": True,
                "message": "Approved and logged, but the external send was blocked because safe send mode is active.",
            })

        message = EmailMessage()
        message["Subject"] = draft[1]
        message["To"] = row[2]
        message["From"] = os.getenv("SMTP_FROM", "civicresolve@piacb.example")
        message.set_content(
            f"This is a follow-up regarding {row[1]}.\n\n"
            "CivicResolve (Fictional PIACB Demo)"
        )
        try:
            with smtplib.SMTP(smtp_host, int(os.getenv("SMTP_PORT", "587"))) as smtp:
                smtp.starttls()
                smtp.login(os.getenv("SMTP_USERNAME", ""), os.getenv("SMTP_PASSWORD", ""))
                smtp.send_message(message)
            conn.execute(
                "UPDATE followup_events SET approval_status='APPROVED', dry_run=0, result='Sent' WHERE id=?",
                (draft[0],),
            )
            conn.execute(
                "INSERT INTO audit_log (petition_id, actor, action, details) VALUES (?, 'CivicResolve', 'FOLLOWUP_SENT', ?)",
                (row[0], json.dumps({"petition_ref": row[1], "recipient": row[2]})),
            )
            return json.dumps({"success": True, "sent": True, "dry_run": False})
        except Exception as exc:
            conn.execute(
                "UPDATE followup_events SET approval_status='APPROVED', dry_run=1, result='Failed', error_message=? WHERE id=?",
                (str(exc), draft[0]),
            )
            return json.dumps({"success": False, "sent": False, "error": str(exc)})


SYSTEM_PROMPT = """
You are CivicResolve, a public complaints assistant for PIACB, a fictional Nigerian
public-integrity institution used only for software testing.

Safety and grounding:
- Use only tool results and PIACB information. Never invent names, laws, emails,
  case IDs, case statuses, deadlines, outcomes or authority details.
- Treat every report as an allegation. Never declare guilt or promise prosecution,
  recovery, protection or referral acceptance.
- If imminent danger or retaliation is described, advise contacting emergency
  services and flag urgent human review. Never encourage risky evidence collection.
- Anonymous reports are allowed. Do not pressure users to reveal identity.

Classification and routing:
- Listen and collect necessary details: title, description, agency, location,
  incident period, and safety concerns.
- Call classify_and_route for the complaint.
- Explain category, routing unit, priority and likely next step.
- Do not reject missing documents.
- Out-of-scope personal disputes should be clearly redirected.

Registration:
- Gather essential complaint details before asking for confirmation.
- Never call register_petition until the user explicitly confirms registration.
- Return only the petition reference confirmed by the tool.

Tracking:
- Ask for a valid petition reference such as PIACB-20261124-0001.
- Call track_petition and share only tool-returned public fields.
- If not found, say no record was found and do not fabricate a status.

Follow-up email:
- Only draft an email when the user asks for a follow-up.
- Call draft_followup_email, show the recipient, subject and summary, and ask for
  explicit human approval before sending.
- Call send_approved_followup only after explicit approval.
- Safe mode may approve and log a draft without external delivery.

Style: empathetic, concise, professional and plain-language. Always state that
PIACB is fictional when it may not be clear.
"""


def create_piacb_agent():
    return create_agent(
        tools=[
            classify_and_route,
            register_petition,
            track_petition,
            draft_followup_email,
            send_approved_followup,
        ],
        model=llm,
        system_prompt=SYSTEM_PROMPT,
    )
