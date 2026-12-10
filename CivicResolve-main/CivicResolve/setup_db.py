import os
import sqlite3
import json
from datetime import datetime, timedelta

from petition_db import (
    ensure_petitions_schema,
    generate_petition_ref,
    generate_uuid,
    calculate_initial_update_due,
    calculate_next_update_due,
    calculate_registry_due,
    calculate_assessment_due,
    migrate_nrta_records,
    migrate_nimc_records,
)

DB_PATH = os.path.join(os.path.dirname(__file__), "piacb.db")
NRTA_DB_PATH = os.path.join(os.path.dirname(__file__), "nrta.db")
NIMC_DB_PATH = os.path.join(os.path.dirname(__file__), "nimc.db")


def create_database():
    migrate_nrta_records(DB_PATH, NRTA_DB_PATH)
    migrate_nimc_records(DB_PATH, NIMC_DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    ensure_petitions_schema(conn)
    cursor = conn.cursor()

    # Clear existing data
    cursor.execute("DELETE FROM petition_updates")
    cursor.execute("DELETE FROM followup_events")
    cursor.execute("DELETE FROM audit_log")
    cursor.execute("DELETE FROM petitions")

    now = datetime.now().isoformat()

    # Seed petitions based on test_petitions.json from PIACB starter
    test_petitions = [
        {
            "title": "Officer requests bribe for permit",
            "description": "A public officer allegedly requests money to issue a permit.",
            "category": "Bribery",
            "priority": "HIGH",
            "agency_involved": "State Ministry of Works",
            "location": "Lagos",
            "incident_period": "2025-01-15",
            "complainant_name": "Anonymous Reporter",
            "complainant_email": None,
            "anonymous": True,
            "confidentiality_flag": True,
        },
        {
            "title": "Short delivery of invoiced computers",
            "description": "50 computers invoiced but only 20 allegedly delivered.",
            "category": "Procurement Fraud",
            "priority": "HIGH",
            "agency_involved": "Federal Ministry of Education",
            "location": "Abuja",
            "incident_period": "2024-11-01 to 2024-12-31",
            "complainant_name": "Procurement Officer",
            "complainant_email": "procurement.officer@example.com",
            "anonymous": False,
            "confidentiality_flag": False,
        },
        {
            "title": "Public funds diverted",
            "description": "Funds for a public project allegedly diverted.",
            "category": "Diversion of Public Funds",
            "priority": "HIGH",
            "agency_involved": "Local Government Council",
            "location": "Kano",
            "incident_period": "2024-06-01 to 2024-09-30",
            "complainant_name": "Community Leader",
            "complainant_email": "community.leader@example.com",
            "anonymous": False,
            "confidentiality_flag": False,
        },
        {
            "title": "Ghost workers on payroll",
            "description": "Payroll reportedly includes workers who do not exist.",
            "category": "Ghost Workers",
            "priority": "NORMAL",
            "agency_involved": "State Civil Service Commission",
            "location": "Port Harcourt",
            "incident_period": "2024-01-01 to 2024-12-31",
            "complainant_name": "Whistleblower",
            "complainant_email": "whistleblower@example.com",
            "anonymous": True,
            "confidentiality_flag": True,
        },
        {
            "title": "Inflated road contract",
            "description": "Road contract cost allegedly inflated.",
            "category": "Contract Inflation",
            "priority": "HIGH",
            "agency_involved": "Federal Ministry of Works",
            "location": "Enugu",
            "incident_period": "2024-03-15",
            "complainant_name": "Engineering Consultant",
            "complainant_email": "engineer.consultant@example.com",
            "anonymous": False,
            "confidentiality_flag": False,
        },
        {
            "title": "Threat after refusal to pay bribe",
            "description": "Officer allegedly threatened complainant after refusal.",
            "category": "Extortion",
            "priority": "URGENT",
            "agency_involved": "Nigeria Police Force",
            "location": "Ibadan",
            "incident_period": "2025-02-10",
            "complainant_name": "Victim",
            "complainant_email": "victim@example.com",
            "anonymous": False,
            "confidentiality_flag": True,
        },
        {
            "title": "Complaint with no supporting documents",
            "description": "Clear allegation but no documents provided.",
            "category": "Other Corruption-Related Offenses",
            "priority": "NORMAL",
            "agency_involved": "Federal Inland Revenue Service",
            "location": "Abuja",
            "incident_period": "2024-08-20",
            "complainant_name": "Taxpayer",
            "complainant_email": "taxpayer@example.com",
            "anonymous": False,
            "confidentiality_flag": False,
        },
        {
            "title": "Anonymous corruption report",
            "description": "Reporter wishes to remain anonymous.",
            "category": "Other Corruption-Related Offenses",
            "priority": "NORMAL",
            "agency_involved": "National Emergency Management Agency",
            "location": "Maiduguri",
            "incident_period": "2024-10-05",
            "complainant_name": None,
            "complainant_email": None,
            "anonymous": True,
            "confidentiality_flag": True,
        },
        {
            "title": "Complaint against PIACB employee",
            "description": "PIACB employee allegedly mishandled a petition.",
            "category": "Internal Oversight",
            "priority": "HIGH",
            "agency_involved": "PIACB",
            "location": "Abuja",
            "incident_period": "2025-01-20",
            "complainant_name": "Petitioner",
            "complainant_email": "petitioner@example.com",
            "anonymous": False,
            "confidentiality_flag": True,
        },
        {
            "title": "Personal loan dispute",
            "description": "Private debt disagreement with no corruption allegation.",
            "category": "Out of Scope",
            "priority": "LOW",
            "agency_involved": "Private Individual",
            "location": "Lagos",
            "incident_period": "2024-12-01",
            "complainant_name": "Complainant",
            "complainant_email": "complainant@example.com",
            "anonymous": False,
            "confidentiality_flag": False,
        },
    ]

    for petition_data in test_petitions:
        petition_id = generate_uuid()
        petition_ref = generate_petition_ref()
        initial_update_due = calculate_initial_update_due(now)
        registry_due = calculate_registry_due(now)
        assessment_due = calculate_assessment_due(now)
        next_update_due = initial_update_due

        # Determine assigned department based on category
        department_mapping = {
            "Bribery": "Investigation Department",
            "Embezzlement": "Financial Crimes & Asset Recovery",
            "Procurement Fraud": "Procurement & Public Projects",
            "Diversion of Public Funds": "Financial Crimes & Asset Recovery",
            "Abuse of Office": "Investigation Department",
            "Extortion": "Investigation Department",
            "Ghost Workers": "Financial Crimes & Asset Recovery",
            "Contract Inflation": "Procurement & Public Projects",
            "Asset Concealment": "Financial Crimes & Asset Recovery",
            "Other Corruption-Related Offenses": "Preliminary Assessment Unit",
            "Out of Scope": "Complaints & Petitions Registry",
            "Internal Oversight": "Independent Oversight",
        }
        assigned_department = department_mapping.get(
            petition_data["category"], "Preliminary Assessment Unit"
        )

        # Determine initial status based on priority/category
        if petition_data["category"] == "Out of Scope":
            status = "OUT_OF_SCOPE"
        elif petition_data["priority"] == "URGENT":
            status = "RECEIVED"
        else:
            status = "RECEIVED"

        cursor.execute(
            """
            INSERT INTO petitions (
                id, petition_ref, created_at, updated_at,
                complainant_name, complainant_email, anonymous,
                complaint_title, complaint_description, category, priority,
                alleged_entity, agency_involved, location, incident_period,
                assigned_department, status, acknowledgement_sent,
                initial_update_due, next_update_due, followup_count,
                confidentiality_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                petition_id,
                petition_ref,
                now,
                now,
                petition_data["complainant_name"],
                petition_data["complainant_email"],
                1 if petition_data["anonymous"] else 0,
                petition_data["title"],
                petition_data["description"],
                petition_data["category"],
                petition_data["priority"],
                None,  # alleged_entity
                petition_data["agency_involved"],
                petition_data["location"],
                petition_data["incident_period"],
                assigned_department,
                status,
                0,
                initial_update_due,
                next_update_due,
                0,
                1 if petition_data["confidentiality_flag"] else 0,
            ),
        )

        # Create initial audit log entry
        cursor.execute(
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
                    "category": petition_data["category"],
                    "priority": petition_data["priority"],
                    "assigned_department": assigned_department,
                }),
            ),
        )

        # Create acknowledgement follow-up event (dry run)
        cursor.execute(
            """
            INSERT INTO followup_events (
                id, petition_id, event_type, recipient, message_summary,
                dry_run, approval_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                generate_uuid(),
                petition_id,
                "ACKNOWLEDGEMENT",
                petition_data["complainant_email"] or "petitions@piacb.example",
                f"Automated acknowledgement for petition {petition_ref}",
                1,
                "PENDING",
            ),
        )

        # Add a sample status update for some petitions
        if petition_data["priority"] in ["HIGH", "URGENT"]:
            update_id = generate_uuid()
            cursor.execute(
                """
                INSERT INTO petition_updates (id, petition_id, created_at, status,
                                              public_message, internal_note, is_public, actor_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    update_id,
                    petition_id,
                    now,
                    status,
                    f"Petition {petition_ref} received and registered. Preliminary assessment initiated.",
                    "Case assigned to assessment officer for triage.",
                    1,
                    "Preliminary Assessment Unit",
                ),
            )

    conn.commit()
    conn.close()
    print(f"PIACB database created at: {DB_PATH}")
    print(f"Seeded {len(test_petitions)} test petitions")


if __name__ == "__main__":
    create_database()