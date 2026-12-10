import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import civicresolve_agent
from langchain_core.messages import AIMessage, ToolMessage
from streamlit.testing.v1 import AppTest


class DraftAgent:
    def __init__(self, draft, response="A follow-up draft is ready for review."):
        self.draft = draft
        self.response = response

    def invoke(self, messages):
        return {
            "messages": [
                ToolMessage(
                    content=json.dumps(self.draft),
                    tool_call_id="test-followup-draft",
                    name="prepare_followup_email",
                ),
                AIMessage(content=self.response),
            ]
        }


class FollowupDialogTests(unittest.TestCase):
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

    def create_petition(self):
        with patch.dict(os.environ, {"SMTP_ENABLED": "false"}):
            result = civicresolve_agent.register_petition.invoke(
                {
                    "complaint_title": "Synthetic follow-up test",
                    "complaint_description": "Synthetic test data.",
                    "category": "Other Corruption-Related Offenses",
                    "complainant_name": "Test Petitioner",
                    "complainant_email": "petitioner@example.test",
                    "anonymous": False,
                    "email_acknowledgement_consent": False,
                }
            )
        return result.split("Reference: ")[1].splitlines()[0]

    def draft(self, petition_ref):
        return {
            "type": "followup_draft",
            "petition_ref": petition_ref,
            "event_type": "STATUS_UPDATE",
            "recipient": "piacb-demo@example.test",
            "subject": "Request for petition status",
            "message_body": "Please provide an update for my petition.",
        }

    def create_app_test(self, draft):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        app.session_state["pending_followup_draft"] = draft
        return app.run()

    def test_legacy_organization_selection_is_removed(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        app.session_state["messages"] = [{"role": "user", "content": "Previous chat"}]
        app.session_state["organization_id"] = "nrta"
        app.run()

        self.assertFalse(app.exception)
        self.assertNotIn("organization_id", app.session_state)
        self.assertEqual(app.session_state["messages"], [])
        self.assertFalse(
            {"PIACB", "NRTA"}.intersection(button.label for button in app.button)
        )
        self.assertIn("identify the likely organisation", "\n".join(
            element.value for element in app.markdown if hasattr(element, "value")
        ).lower())

    def test_cancel_closes_dialog_without_sending(self):
        draft = self.draft(self.create_petition())
        with patch.dict(
            os.environ,
            {
                "SMTP_ENABLED": "true",
                "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
                "SMTP_HOST": "smtp.example.test",
                "SMTP_FROM": "civicresolve@example.test",
            },
        ), patch("civicresolve_agent._send_smtp_message") as smtp_sender:
            app = self.create_app_test(draft)
            self.assertFalse(app.exception)
            app.button(key="cancel_followup").click().run()

        smtp_sender.assert_not_called()
        self.assertIsNone(app.session_state["pending_followup_draft"])
        self.assertIn("cancelled", app.session_state["messages"][-1]["content"])

    def test_generated_draft_opens_approval_dialog(self):
        draft = self.draft("PIACB-2026-123456")
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        app.session_state["_civic_agent"] = DraftAgent(draft)
        app.session_state["_agent_prompt_version"] = (
            "automatic-organization-routing-v12-nimc-local-enrolment"
        )
        app.session_state["_agent_tool_version"] = (
            "organization-database-separation-v3-contact-phone"
        )
        app.run()
        app.chat_input[0].set_value("Prepare a follow-up email.").run()

        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["pending_followup_draft"], draft)
        self.assertIn("Approve and send", [button.label for button in app.button])
        self.assertIn("Cancel", [button.label for button in app.button])

    def test_followup_tool_error_is_reported_without_model_fallback(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        app.session_state["_civic_agent"] = DraftAgent(
            {
                "type": "followup_error",
                "message": "Configure a valid NRTA_FOLLOWUP_TO demo inbox.",
            },
            response="Here is a copy-paste email you can send.",
        )
        app.session_state["_agent_prompt_version"] = (
            "automatic-organization-routing-v12-nimc-local-enrolment"
        )
        app.session_state["_agent_tool_version"] = (
            "organization-database-separation-v3-contact-phone"
        )
        app.run()
        app.chat_input[0].set_value("Send a follow-up email.").run()

        self.assertFalse(app.exception)
        self.assertIsNone(app.session_state["pending_followup_draft"])
        self.assertIn(
            "Configure a valid NRTA_FOLLOWUP_TO demo inbox",
            app.session_state["messages"][-1]["content"],
        )
        self.assertNotIn(
            "copy-paste",
            app.session_state["messages"][-1]["content"],
        )

    def test_tool_version_refresh_preserves_chat_history(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        existing_messages = [{"role": "user", "content": "Existing conversation"}]
        app.session_state["messages"] = existing_messages
        app.session_state["_agent_prompt_version"] = (
            "automatic-organization-routing-v12-nimc-local-enrolment"
        )
        app.session_state["_agent_tool_version"] = "previous-tool-version"

        with patch(
            "civicresolve_agent.create_civicresolve_agent", return_value=object()
        ) as create_agent:
            app.run()

        self.assertFalse(app.exception)
        create_agent.assert_called_once()
        self.assertEqual(app.session_state["messages"], existing_messages)
        self.assertIs(app.session_state["_civic_agent"], create_agent.return_value)

    def test_approve_button_sends_the_displayed_draft(self):
        draft = self.draft(self.create_petition())
        with patch.dict(
            os.environ,
            {
                "SMTP_ENABLED": "true",
                "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
                "SMTP_HOST": "smtp.example.test",
                "SMTP_FROM": "civicresolve@example.test",
            },
        ), patch("civicresolve_agent._send_smtp_message") as smtp_sender:
            app = self.create_app_test(draft)
            self.assertFalse(app.exception)
            app.button(key="approve_followup").click().run()

        smtp_sender.assert_called_once()
        self.assertEqual(
            smtp_sender.call_args.args[0].get_content().strip(),
            "Please provide an update for my petition.",
        )
        self.assertIsNone(app.session_state["pending_followup_draft"])
        self.assertIn("SMTP accepted the message", app.session_state["messages"][-1]["content"])

    def test_approval_sends_optional_sender_contact_shown_in_preview(self):
        draft = self.draft(self.create_petition())
        with patch.dict(
            os.environ,
            {
                "SMTP_ENABLED": "true",
                "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
                "SMTP_HOST": "smtp.example.test",
                "SMTP_FROM": "civicresolve@example.test",
            },
        ), patch("civicresolve_agent._send_smtp_message") as smtp_sender:
            app = self.create_app_test(draft)
            app.text_input[0].set_value("  Amina  Bello  ").run()
            app.text_input[1].set_value("amina@example.test").run()

            self.assertFalse(app.exception)
            self.assertIn(
                "Sincerely,\nAmina Bello\namina@example.test",
                app.text_area[0].value,
            )
            app.button(key="approve_followup").click().run()

        smtp_sender.assert_called_once()
        self.assertIn(
            "Sincerely,\nAmina Bello\namina@example.test",
            smtp_sender.call_args.args[0].get_content(),
        )
        self.assertEqual(
            smtp_sender.call_args.args[0]["To"],
            "piacb-demo@example.test",
        )

    def test_does_not_display_demo_contact_numbers_without_a_request(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        app.session_state["_agent_prompt_version"] = (
            "automatic-organization-routing-v12-nimc-local-enrolment"
        )
        app.session_state["_agent_tool_version"] = (
            "organization-database-separation-v3-contact-phone"
        )
        app.run()

        self.assertFalse(app.exception)
        rendered_markdown = "\n".join(
            element.value for element in app.markdown if hasattr(element, "value")
        )
        self.assertNotIn("+23411223344", rendered_markdown)
        self.assertNotIn("+23499887766", rendered_markdown)

    def test_prompt_version_refresh_recreates_agent_and_clears_old_chat(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        app.session_state["_civic_agent"] = object()
        app.session_state["_agent_prompt_version"] = (
            "automatic-organization-routing-v9-step-by-step"
        )
        app.session_state["_agent_tool_version"] = (
            "organization-database-separation-v3-contact-phone"
        )
        app.session_state["messages"] = [{"role": "user", "content": "Old prompt"}]

        with patch(
            "civicresolve_agent.create_civicresolve_agent", return_value=object()
        ) as create_agent:
            app.run()

        self.assertFalse(app.exception)
        create_agent.assert_called_once_with()
        self.assertEqual(
            app.session_state["_agent_prompt_version"],
            "automatic-organization-routing-v12-nimc-local-enrolment",
        )
        self.assertEqual(app.session_state["messages"], [])

    def test_invalid_sender_email_cannot_be_approved(self):
        draft = self.draft(self.create_petition())
        with patch.dict(
            os.environ,
            {
                "SMTP_ENABLED": "true",
                "PIACB_FOLLOWUP_TO": "piacb-demo@example.test",
                "SMTP_HOST": "smtp.example.test",
                "SMTP_FROM": "civicresolve@example.test",
            },
        ), patch("civicresolve_agent._send_smtp_message") as smtp_sender:
            app = self.create_app_test(draft)
            app.text_input[1].set_value("not-an-email").run()

            self.assertFalse(app.exception)
            self.assertTrue(app.button(key="approve_followup").disabled)

        smtp_sender.assert_not_called()


if __name__ == "__main__":
    unittest.main()
