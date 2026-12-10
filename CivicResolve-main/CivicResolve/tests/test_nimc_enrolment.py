import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import civicresolve_agent
from streamlit.testing.v1 import AppTest


class RespondingAgent:
    def __init__(self):
        self.calls = []

    def invoke(self, payload):
        self.calls.append(payload)
        return {"messages": [SimpleNamespace(content="Here are the steps.")]}


class UnusedAgent:
    def __init__(self):
        self.calls = []

    def invoke(self, payload):
        self.calls.append(payload)
        raise AssertionError("NIMC demo intake must not call the language model.")


class NimcEnrolmentTests(unittest.TestCase):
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

    def create_app(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path))
        agent = UnusedAgent()
        app.session_state["_civic_agent"] = agent
        app.session_state["_agent_prompt_version"] = (
            "automatic-organization-routing-v12-nimc-local-enrolment"
        )
        app.session_state["_agent_tool_version"] = (
            "organization-database-separation-v3-contact-phone"
        )
        return app.run(), agent

    def start_enrolment(
        self, app, prompt="I want to start the NIN registration form."
    ):
        app.chat_input[0].set_value(prompt).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state["nimc_enrollment_active"])

    def fill_form(self, app):
        app.text_input(key="nimc_demo_full_name").set_value("Sample Applicant")
        app.text_input(key="nimc_demo_email").set_value("sample@example.test")
        app.text_input(key="nimc_demo_phone").set_value("+234 800 000 0000")
        app.text_input(key="nimc_demo_state").set_value("Lagos")
        app.text_input(key="nimc_demo_local_government").set_value("Ikeja")

    def test_registration_saves_locally_and_returns_demo_only_reference(self):
        app, agent = self.create_app()
        self.start_enrolment(
            app,
            "Please open the NIN registration form; name Sample Applicant, "
            "email sample@example.test, phone 08012345678.",
        )
        self.fill_form(app)
        app.checkbox(key="nimc_demo_storage_consent").check()
        app.button(
            key="FormSubmitter:nimc_enrolment_form-Create demo application"
        ).click().run()

        self.assertFalse(app.exception)
        self.assertFalse(app.session_state["nimc_enrollment_active"])
        self.assertEqual(agent.calls, [])
        chat_content = "\n".join(
            message["content"] for message in app.session_state["messages"]
        )
        self.assertNotIn("sample@example.test", chat_content)
        self.assertNotIn("08012345678", chat_content)
        self.assertNotIn("Sample Applicant", chat_content)
        self.assertRegex(chat_content, r"NIMC-DEMO-[A-F0-9]{12}")
        self.assertIn("will not be accepted", chat_content)

        with civicresolve_agent._get_db_connection("nimc") as connection:
            row = connection.execute(
                """
                SELECT application_id, full_name, email, phone,
                       state_or_region, local_government, status
                FROM nimc_demo_enrolments
                """
            ).fetchone()
        self.assertRegex(row[0], r"^NIMC-DEMO-[A-F0-9]{12}$")
        self.assertEqual(
            row[1:],
            (
                "Sample Applicant",
                "sample@example.test",
                "+234 800 000 0000",
                "Lagos",
                "Ikeja",
                "DEMO_SUBMITTED",
            ),
        )

    def test_asking_for_nin_registration_steps_does_not_start_intake(self):
        app, _ = self.create_app()
        agent = RespondingAgent()
        app.session_state["_civic_agent"] = agent

        app.chat_input[0].set_value(
            "What are the steps for registering for a NIN?"
        ).run()

        self.assertFalse(app.exception)
        self.assertFalse(app.session_state["nimc_enrollment_active"])
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(
            app.session_state["messages"][-2]["content"],
            "What are the steps for registering for a NIN?",
        )
        self.assertEqual(
            app.session_state["messages"][-1]["content"],
            "Here are the steps.",
        )

    def test_followup_request_for_the_form_opens_local_intake(self):
        app, _ = self.create_app()
        agent = RespondingAgent()
        app.session_state["_civic_agent"] = agent

        app.chat_input[0].set_value(
            "What are the steps for registering for a NIN?"
        ).run()
        app.chat_input[0].set_value("Give me the form to fill.").run()

        self.assertFalse(app.exception)
        self.assertTrue(app.session_state["nimc_enrollment_active"])
        self.assertEqual(len(agent.calls), 1)
        self.assertTrue(any(
            widget.key == "nimc_demo_full_name" for widget in app.text_input
        ))

    def test_saying_the_user_lacks_a_nin_does_not_start_local_intake(self):
        app, _ = self.create_app()
        agent = RespondingAgent()
        app.session_state["_civic_agent"] = agent

        app.chat_input[0].set_value("I dont have a NIN. What should I do?").run()

        self.assertFalse(app.exception)
        self.assertFalse(app.session_state["nimc_enrollment_active"])
        self.assertEqual(len(agent.calls), 1)

    def test_active_intake_intercepts_chat_and_requires_storage_consent(self):
        app, agent = self.create_app()
        self.start_enrolment(app, "I want to start the NIN registration form.")
        self.assertTrue(app.chat_input[0].disabled)
        self.assertEqual(agent.calls, [])

        self.fill_form(app)
        app.button(
            key="FormSubmitter:nimc_enrolment_form-Create demo application"
        ).click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state["nimc_enrollment_active"])
        self.assertTrue(
            any("Confirm the local-storage" in error.value for error in app.error)
        )
        with civicresolve_agent._get_db_connection("nimc") as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM nimc_demo_enrolments"
            ).fetchone()[0]
        self.assertEqual(count, 0)
        self.assertEqual(agent.calls, [])

    def test_active_intake_can_be_cancelled_without_losing_chat(self):
        app, _ = self.create_app()
        agent = RespondingAgent()
        app.session_state["_civic_agent"] = agent
        self.start_enrolment(app)
        messages_before_cancel = list(app.session_state["messages"])

        app.button(key="cancel_nimc_enrolment").click().run()

        self.assertFalse(app.exception)
        self.assertFalse(app.session_state["nimc_enrollment_active"])
        self.assertEqual(app.session_state["messages"], messages_before_cancel)
        self.assertFalse(app.chat_input[0].disabled)

        app.chat_input[0].set_value("How do I renew a driver licence?").run()

        self.assertFalse(app.exception)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(
            app.session_state["messages"][-2]["content"],
            "How do I renew a driver licence?",
        )
        self.assertEqual(
            app.session_state["messages"][-1]["content"],
            "Here are the steps.",
        )

    def test_nimc_chat_redacts_prior_11_digit_values_before_model_call(self):
        app, agent = self.create_app()
        app.session_state["messages"] = [
            {"role": "user", "content": "My number is 12345-678901."}
        ]
        app.run()
        app.chat_input[0].set_value("I have a problem verifying my NIN.").run()

        self.assertFalse(app.exception)
        self.assertEqual(len(agent.calls), 1)
        submitted_messages = agent.calls[0]["messages"]
        self.assertNotIn(
            "12345-678901",
            "\n".join(message["content"] for message in submitted_messages),
        )
        self.assertIn(
            "[redacted 11-digit number]",
            "\n".join(message["content"] for message in submitted_messages),
        )


if __name__ == "__main__":
    unittest.main()
