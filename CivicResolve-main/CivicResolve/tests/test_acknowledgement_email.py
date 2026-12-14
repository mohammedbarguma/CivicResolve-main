import json
import os
import smtplib
import tempfile
import unittest
from unittest.mock import Mock, patch

import civicresolve_agent


class AcknowledgementEmailTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = os.path.join(self.temp_dir.name, "test_piacb.db")
        self.nrta_database_path = os.path.join(self.temp_dir.name, "test_nrta.db")
        self.nimc_database_path = os.path.join(self.temp_dir.name, "test_nimc.db")
        self.database_patch = patch.object(civicresolve_agent, "DB_PATH", self.database_path)
        self.nrta_database_patch = patch.object(
            civicresolve_agent, "NRTA_DB_PATH", self.nrta_database_path
        )
        self.nimc_database_patch = patch.object(
            civicresolve_agent, "NIMC_DB_PATH", self.nimc_database_path
        )
        self.database_patch.start()
        self.nrta_database_patch.start()
        self.nimc_database_patch.start()
        civicresolve_agent.initialize_databases()

    def tearDown(self):
        self.nimc_database_patch.stop()
        self.nrta_database_patch.stop()
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def smtp_settings(self, **overrides):
        settings = {
            "SMTP_ENABLED": "true",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USERNAME": "test-user",
            "SMTP_PASSWORD": "test-password",
            "SMTP_FROM": "civicresolve@example.test",
            "SMTP_USE_SSL": "false",
            "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
        }
        settings.update(overrides)
        return settings

    def register_with_email(self, email_consent=True):
        return civicresolve_agent.register_petition.invoke(
            {
                "complaint_title": "Test petition",
                "complaint_description": "Sensitive complaint details must not appear in the receipt.",
                "category": "Other Corruption-Related Offenses",
                "complainant_name": "Test Petitioner",
                "complainant_email": "petitioner@example.test",
                "anonymous": False,
                "email_acknowledgement_consent": email_consent,
            }
        )

    def test_agent_prompt_routes_nimc_and_rejects_real_identity_data(self):
        self.assertIn("Choose the NIMC demo profile", civicresolve_agent.SYSTEM_PROMPT)
        self.assertIn(
            "Never request, repeat, validate, generate, or store a real NIN",
            civicresolve_agent.SYSTEM_PROMPT,
        )
        self.assertIn("https://nimc.example/services", civicresolve_agent.SYSTEM_PROMPT)
        self.assertIn(
            "not operated by, endorsed by, or connected to it",
            civicresolve_agent.SYSTEM_PROMPT,
        )
        self.assertIn("separate local demo form", civicresolve_agent.SYSTEM_PROMPT)
        self.assertIn(
            "not a NIN or official application reference",
            civicresolve_agent.SYSTEM_PROMPT,
        )

    def test_registers_nrta_complaint_with_nrta_reference(self):
        with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")):
            result = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "Number plate delay",
                    "complaint_description": "Payment was made but the plate was not issued.",
                    "category": "Number Plate Delay",
                    "organization_id": "nrta",
                    "complainant_name": "Test Petitioner",
                    "anonymous": False,
                }
            )

        petition_ref = result.split("Reference: ")[1].splitlines()[0]
        self.assertTrue(petition_ref.startswith("NRTA-"))
        self.assertIn("Vehicle Registration & Plates", result)
        self.assertNotIn("Due:", result)
        with civicresolve_agent._get_db_connection("nrta") as connection:
            row = connection.execute(
                "SELECT organization_id, organization_name, initial_update_due, next_update_due "
                "FROM petitions WHERE petition_ref = ?",
                (petition_ref,),
            ).fetchone()
        self.assertEqual(row[0], "nrta")
        self.assertIn("NRTA", row[1])
        self.assertIsNone(row[2])
        self.assertIsNone(row[3])
        with civicresolve_agent._get_db_connection("piacb") as connection:
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM petitions WHERE petition_ref = ?",
                    (petition_ref,),
                ).fetchone()
            )

    def test_registers_nimc_demo_complaint_in_its_own_database(self):
        with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")):
            result = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "NIN enrolment delay",
                    "complaint_description": "A demo complaint about a delayed enrolment service.",
                    "category": "NIN Enrolment Delay",
                    "organization_id": "nimc",
                    "anonymous": True,
                }
            )

        petition_ref = result.split("Reference: ")[1].splitlines()[0]
        self.assertTrue(petition_ref.startswith("NIMC-"))
        self.assertIn("Commission (NIMC) Demo Profile", result)
        self.assertNotIn("Due:", result)
        with civicresolve_agent._get_db_connection("nimc") as connection:
            row = connection.execute(
                """
                SELECT organization_id, organization_name, initial_update_due,
                       next_update_due
                FROM petitions WHERE petition_ref = ?
                """,
                (petition_ref,),
            ).fetchone()
        self.assertEqual(row[0], "nimc")
        self.assertIn("NIMC", row[1])
        self.assertIsNone(row[2])
        self.assertIsNone(row[3])
        for organization_id in ("piacb", "nrta"):
            with civicresolve_agent._get_db_connection(organization_id) as connection:
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM petitions WHERE petition_ref = ?",
                        (petition_ref,),
                    ).fetchone()
                )

    def test_optional_phone_is_stored_for_all_organizations(self):
        cases = (
            ("piacb", "Other Corruption-Related Offenses", "PIACB-2026-"),
            ("nrta", "Number Plate Delay", "NRTA-2026-"),
            ("nimc", "Data Privacy Concern", "NIMC-2026-"),
        )
        for organization_id, category, reference_prefix in cases:
            phone = "+234 800 123 4567"
            with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")):
                registration = civicresolve_agent.register_petition.invoke(
                    {
                        "complaint_title": "Phone contact test",
                        "complaint_description": "Synthetic test data.",
                        "category": category,
                        "organization_id": organization_id,
                        "complainant_phone": phone,
                    }
                )

            petition_ref = registration.split("Reference: ")[1].splitlines()[0]
            self.assertTrue(petition_ref.startswith(reference_prefix))
            with civicresolve_agent._get_db_connection(organization_id) as connection:
                stored_phone = connection.execute(
                    "SELECT complainant_phone FROM petitions WHERE petition_ref = ?",
                    (petition_ref,),
                ).fetchone()[0]
            self.assertEqual(stored_phone, phone)
            self.assertNotIn(
                phone,
                civicresolve_agent.track_petition.invoke(
                    {"petition_ref": petition_ref}
                ),
            )

    def test_anonymous_petition_does_not_store_phone(self):
        with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")):
            registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "Anonymous phone contact test",
                    "complaint_description": "Synthetic test data.",
                    "category": "Other Corruption-Related Offenses",
                    "complainant_phone": "+234 800 123 4567",
                    "anonymous": True,
                }
            )

        petition_ref = registration.split("Reference: ")[1].splitlines()[0]
        with civicresolve_agent._get_db_connection() as connection:
            row = connection.execute(
                "SELECT complainant_phone FROM petitions WHERE petition_ref = ?",
                (petition_ref,),
            ).fetchone()
        self.assertIsNone(row[0])

    def test_petition_searches_and_tracking_use_the_owning_database(self):
        registration_settings = self.smtp_settings(SMTP_ENABLED="false")
        with patch.dict(os.environ, registration_settings):
            nrta_registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "NRTA database routing test",
                    "complaint_description": "Test NRTA storage.",
                    "category": "Driver's Licence Delay",
                    "organization_id": "nrta",
                    "anonymous": True,
                }
            )
            nimc_registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "NIMC database routing test",
                    "complaint_description": "Test NIMC demo storage.",
                    "category": "NIN Verification Issue",
                    "organization_id": "nimc",
                    "anonymous": True,
                }
            )
            piacb_registration = self.register_with_email(email_consent=False)

        nrta_ref = nrta_registration.split("Reference: ")[1].splitlines()[0]
        nimc_ref = nimc_registration.split("Reference: ")[1].splitlines()[0]
        piacb_ref = piacb_registration.split("Reference: ")[1].splitlines()[0]
        nrta_results = json.loads(
            civicresolve_agent.search_petitions.invoke({"organization_id": "nrta"})
        )
        nimc_results = json.loads(
            civicresolve_agent.search_petitions.invoke({"organization_id": "nimc"})
        )
        all_results = json.loads(civicresolve_agent.search_petitions.invoke({}))
        nrta_status = json.loads(
            civicresolve_agent.track_petition.invoke({"petition_ref": nrta_ref})
        )
        nimc_status = json.loads(
            civicresolve_agent.track_petition.invoke({"petition_ref": nimc_ref})
        )

        self.assertEqual([row["petition_ref"] for row in nrta_results], [nrta_ref])
        self.assertEqual([row["petition_ref"] for row in nimc_results], [nimc_ref])
        self.assertEqual(
            {row["petition_ref"] for row in all_results},
            {nrta_ref, nimc_ref, piacb_ref},
        )
        self.assertIn("NRTA", nrta_status["organization"])
        self.assertIn("NIMC", nimc_status["organization"])
        self.assertIn("not an NIMC record", nimc_status["guidance"])

    def test_nimc_status_updates_do_not_use_piacb_service_targets(self):
        with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")):
            registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "NIN data correction delay",
                    "complaint_description": "Synthetic demo complaint.",
                    "category": "NIN Data Correction Delay",
                    "organization_id": "nimc",
                    "anonymous": True,
                }
            )
        petition_ref = registration.split("Reference: ")[1].splitlines()[0]

        result = civicresolve_agent.add_petition_update.invoke(
            {
                "petition_ref": petition_ref,
                "status": "UNDER_ASSESSMENT",
                "public_message": "The demo petition is under assessment.",
            }
        )
        status = json.loads(
            civicresolve_agent.track_petition.invoke(
                {"petition_ref": petition_ref}
            )
        )

        self.assertIn("No update timeline is defined", result)
        self.assertIsNone(status["next_update_due"])
        self.assertIn("no NIMC processing timeline", status["guidance"])

    def test_sheets_status_updates_do_not_fall_through_to_sqlite(self):
        petition_ref = "NRTA-2026-123456"
        store = Mock()
        store.get_petition.return_value = {"id": petition_ref}
        with (
            patch.object(civicresolve_agent, "sheets_enabled", return_value=True),
            patch.object(civicresolve_agent, "_get_sheets_store", return_value=store),
            patch.object(
                civicresolve_agent,
                "_get_db_connection",
                side_effect=AssertionError("Sheets updates must not use SQLite."),
            ),
        ):
            result = civicresolve_agent.add_petition_update.invoke(
                {
                    "petition_ref": petition_ref,
                    "status": "UNDER_INVESTIGATION",
                    "public_message": "Review started.",
                }
            )

        self.assertIn("Status update added", result)
        store.add_update.assert_called_once()
        store.update_petition_status.assert_called_once()
        store.add_audit.assert_called_once()

    def test_followup_infers_nrta_inbox_from_petition_reference(self):
        with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")):
            registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "Number plate delay",
                    "complaint_description": "Payment was made but no plate was issued.",
                    "category": "Number Plate Delay",
                    "organization_id": "nrta",
                    "anonymous": True,
                }
            )
        petition_ref = registration.split("Reference: ")[1].splitlines()[0]

        with patch.dict(
            os.environ,
            {
                "NRTA_FOLLOWUP_TO": "nrta-demo@example.test",
                "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
            },
        ):
            draft = json.loads(
                civicresolve_agent.prepare_followup_email.invoke(
                    {
                        "petition_ref": petition_ref,
                        "event_type": "STATUS_UPDATE",
                        "subject": "NRTA status request",
                        "message_body": "Please provide a status update.",
                    }
                )
            )

        self.assertEqual(draft["organization_id"], "nrta")
        self.assertEqual(draft["recipient"], "nrta-demo@example.test")

    def test_followup_uses_nimc_demo_inbox_and_database(self):
        registration_settings = self.smtp_settings(SMTP_ENABLED="false")
        registration_settings["NIMC_FOLLOWUP_TO"] = "nimc-demo@example.test"
        with patch.dict(os.environ, registration_settings):
            registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "NIN enrolment delay",
                    "complaint_description": "Synthetic demo complaint.",
                    "category": "NIN Enrolment Delay",
                    "organization_id": "nimc",
                    "anonymous": True,
                }
            )
        petition_ref = registration.split("Reference: ")[1].splitlines()[0]

        with patch.dict(
            os.environ,
            {
                "NIMC_FOLLOWUP_TO": "nimc-demo@example.test",
                "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
            },
        ):
            draft = json.loads(
                civicresolve_agent.prepare_followup_email.invoke(
                    {
                        "petition_ref": petition_ref,
                        "event_type": "STATUS_UPDATE",
                        "subject": "NIMC demo petition status request",
                        "message_body": "Please provide a status update.",
                    }
                )
            )

        self.assertEqual(draft["organization_id"], "nimc")
        self.assertEqual(draft["recipient"], "nimc-demo@example.test")
        self.assertEqual(draft["recipient_source"], "NIMC_FOLLOWUP_TO")

    def test_nimc_acknowledgement_identifies_the_unaffiliated_demo_profile(self):
        registration_details = {
            "complaint_title": "NIN enrolment delay",
            "complaint_description": "Synthetic demo complaint.",
            "category": "NIN Enrolment Delay",
            "organization_id": "nimc",
            "complainant_email": "petitioner@example.test",
            "email_acknowledgement_consent": True,
        }
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            result = civicresolve_agent.register_petition.invoke(registration_details)

        message = smtp_factory.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertIn("An acknowledgement email was sent", result)
        self.assertIn("unaffiliated NIMC demo profile", message.get_content())
        self.assertNotIn(
            "NIMC and CivicResolve are fictional demonstration systems",
            message.get_content(),
        )

    def test_confirmed_nrta_followup_sends_only_to_nrta_demo_inbox(self):
        registration_settings = self.smtp_settings(SMTP_ENABLED="false")
        registration_settings["NRTA_FOLLOWUP_TO"] = "nrta-demo@example.test"
        with patch.dict(os.environ, registration_settings):
            registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "Number plate delay",
                    "complaint_description": "Payment was made but no plate was issued.",
                    "category": "Number Plate Delay",
                    "organization_id": "nrta",
                    "anonymous": True,
                }
            )
        petition_ref = registration.split("Reference: ")[1].splitlines()[0]

        delivery_settings = self.smtp_settings(
            NRTA_FOLLOWUP_TO="nrta-demo@example.test"
        )
        with patch.dict(os.environ, delivery_settings), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            draft = json.loads(
                civicresolve_agent.prepare_followup_email.invoke(
                    {
                        "petition_ref": petition_ref,
                        "event_type": "STATUS_UPDATE",
                        "subject": "NRTA status request",
                        "message_body": "Please provide a status update.",
                    }
                )
            )
            result = civicresolve_agent.deliver_followup_email(draft)

        smtp = smtp_factory.return_value.__enter__.return_value
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(draft["recipient"], "nrta-demo@example.test")
        self.assertEqual(draft["recipient_source"], "NRTA_FOLLOWUP_TO")
        self.assertEqual(message["To"], "nrta-demo@example.test")
        self.assertIn("SMTP accepted the message", result)

    def test_nrta_followup_uses_shared_piacb_inbox_when_nrta_inbox_is_unset(self):
        registration_settings = self.smtp_settings(SMTP_ENABLED="false")
        registration_settings["NRTA_FOLLOWUP_TO"] = ""
        with patch.dict(os.environ, registration_settings):
            registration = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "Number plate delay",
                    "complaint_description": "Payment was made but no plate was issued.",
                    "category": "Number Plate Delay",
                    "organization_id": "nrta",
                    "anonymous": True,
                }
            )
        petition_ref = registration.split("Reference: ")[1].splitlines()[0]

        delivery_settings = self.smtp_settings()
        delivery_settings["NRTA_FOLLOWUP_TO"] = ""
        with patch.dict(os.environ, delivery_settings), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            draft = json.loads(
                civicresolve_agent.prepare_followup_email.invoke(
                    {
                        "petition_ref": petition_ref,
                        "event_type": "STATUS_UPDATE",
                        "subject": "NRTA status request",
                        "message_body": "Please provide a status update.",
                    }
                )
            )
            result = civicresolve_agent.deliver_followup_email(draft)

        smtp = smtp_factory.return_value.__enter__.return_value
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(draft["recipient_source"], "PIACB_FOLLOWUP_TO")
        self.assertEqual(message["To"], "piacb-demo@example.test")
        self.assertIn("SMTP accepted the message", result)

    def test_sends_receipt_and_records_success(self):
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            result = self.register_with_email()

        smtp = smtp_factory.return_value.__enter__.return_value
        message = smtp.send_message.call_args.args[0]
        self.assertIn("An acknowledgement email was sent", result)
        self.assertEqual(message["To"], "petitioner@example.test")
        self.assertEqual(message["From"], "civicresolve@example.test")
        self.assertIn("PIACB-", message["Subject"])
        self.assertIn("Reference:", message.get_content())
        self.assertNotIn("Sensitive complaint details", message.get_content())
        petition_ref = result.split("Reference: ")[1].splitlines()[0]
        with civicresolve_agent._get_db_connection() as connection:
            sent = connection.execute(
                "SELECT acknowledgement_sent FROM petitions WHERE petition_ref = ?",
                (petition_ref,),
            ).fetchone()
        self.assertEqual(sent[0], 1)

    def test_disabled_smtp_stays_in_dry_run(self):
        with patch.dict(os.environ, self.smtp_settings(SMTP_ENABLED="false")), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            result = self.register_with_email()

        smtp_factory.assert_not_called()
        self.assertIn("dry-run mode", result)

    def test_missing_consent_does_not_send(self):
        details = {
            "complaint_title": "Test petition",
            "complaint_description": "Test complaint",
            "category": "Other Corruption-Related Offenses",
            "complainant_name": "Test Petitioner",
            "complainant_email": "petitioner@example.test",
            "anonymous": False,
            "email_acknowledgement_consent": False,
        }
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            civicresolve_agent.register_petition.invoke(details)

        smtp_factory.assert_not_called()

    def test_invalid_recipient_does_not_send(self):
        details = {
            "complaint_title": "Test petition",
            "complaint_description": "Test complaint",
            "category": "Other Corruption-Related Offenses",
            "complainant_name": "Test Petitioner",
            "complainant_email": "petitioner@example.test\r\nBcc: other@example.test",
            "anonymous": False,
            "email_acknowledgement_consent": True,
        }
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            civicresolve_agent.register_petition.invoke(details)

        smtp_factory.assert_not_called()

    def test_smtp_failure_is_recorded_without_marking_sent(self):
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            smtp = smtp_factory.return_value.__enter__.return_value
            smtp.send_message.side_effect = smtplib.SMTPException("test failure")
            result = self.register_with_email()

        self.assertIn("delivery failed", result)
        with civicresolve_agent._get_db_connection() as connection:
            rows = connection.execute(
                "SELECT acknowledgement_sent FROM petitions"
            ).fetchone()
            event = connection.execute(
                "SELECT approval_status FROM followup_events ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(rows[0], 0)
        self.assertEqual(event[0], "FAILED")

    def test_implicit_tls_uses_smtp_ssl(self):
        with patch.dict(
            os.environ,
            self.smtp_settings(SMTP_PORT="465", SMTP_USE_SSL="true"),
        ), patch("civicresolve_agent.smtplib.SMTP") as smtp_factory, patch(
            "civicresolve_agent.smtplib.SMTP_SSL"
        ) as smtp_ssl_factory:
            result = self.register_with_email()

        smtp_factory.assert_not_called()
        smtp_ssl_factory.assert_called_once()
        self.assertIn("An acknowledgement email was sent", result)

    def test_followup_preview_does_not_send(self):
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            registration = self.register_with_email(email_consent=False)
            result = json.loads(civicresolve_agent.prepare_followup_email.invoke(
                {
                    "petition_ref": registration.split("Reference: ")[1].splitlines()[0],
                    "event_type": "STATUS_UPDATE",
                    "subject": "Request for petition status",
                    "message_body": "Please provide an update for my petition.",
                }
            ))

        smtp_factory.assert_not_called()
        self.assertEqual(result["type"], "followup_draft")
        self.assertEqual(result["recipient"], "piacb-demo@example.test")
        self.assertEqual(result["subject"], "Request for petition status")
        self.assertEqual(result["message_body"], "Please provide an update for my petition.")

    def test_confirmed_followup_sends_only_to_configured_demo_inbox(self):
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            registration = self.register_with_email(email_consent=False)
            petition_ref = registration.split("Reference: ")[1].splitlines()[0]
            draft = json.loads(civicresolve_agent.prepare_followup_email.invoke(
                {
                    "petition_ref": petition_ref,
                    "event_type": "STATUS_UPDATE",
                    "subject": "Request for petition status",
                    "message_body": "Please provide an update for my petition.",
                }
            ))
            result = civicresolve_agent.deliver_followup_email(draft)

        smtp = smtp_factory.return_value.__enter__.return_value
        message = smtp.send_message.call_args.args[0]
        self.assertIn("SMTP accepted the message", result)
        self.assertEqual(message["To"], "piacb-demo@example.test")
        self.assertEqual(message["From"], "civicresolve@example.test")
        self.assertEqual(message["Subject"], "Request for petition status")
        self.assertEqual(
            message.get_content().strip(),
            "Please provide an update for my petition.",
        )
        with civicresolve_agent._get_db_connection() as connection:
            event = connection.execute(
                """
                SELECT dry_run, approval_status, result
                FROM followup_events
                WHERE event_type = 'STATUS_UPDATE'
                """
            ).fetchone()
        self.assertEqual(event[0], 0)
        self.assertEqual(event[1], "SENT")
        self.assertIn("SMTP confirmed", event[2])

    def test_confirmed_followup_records_smtp_failure(self):
        with patch.dict(os.environ, self.smtp_settings()), patch(
            "civicresolve_agent.smtplib.SMTP"
        ) as smtp_factory:
            smtp_factory.return_value.__enter__.return_value.send_message.side_effect = (
                smtplib.SMTPException("test failure")
            )
            registration = self.register_with_email(email_consent=False)
            petition_ref = registration.split("Reference: ")[1].splitlines()[0]
            draft = json.loads(civicresolve_agent.prepare_followup_email.invoke(
                {
                    "petition_ref": petition_ref,
                    "event_type": "STATUS_UPDATE",
                    "subject": "Request for petition status",
                    "message_body": "Please provide an update for my petition.",
                }
            ))
            result = civicresolve_agent.deliver_followup_email(draft)

        self.assertIn("delivery failed", result)
        with civicresolve_agent._get_db_connection() as connection:
            status = connection.execute(
                """
                SELECT approval_status FROM followup_events
                WHERE event_type = 'STATUS_UPDATE'
                """
            ).fetchone()
        self.assertEqual(status[0], "FAILED")


if __name__ == "__main__":
    unittest.main()
