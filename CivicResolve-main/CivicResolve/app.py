import json
import re
from email.utils import parseaddr

import streamlit as st

from civicresolve_agent import (
    create_civicresolve_agent,
    create_nimc_demo_enrolment,
    deliver_followup_email,
)

AGENT_PROMPT_VERSION = "automatic-organization-routing-v12-nimc-local-enrolment"
AGENT_TOOL_VERSION = "organization-database-separation-v3-contact-phone"
NIMC_TOPIC_PATTERN = re.compile(
    r"\b(?:NIN|NIMC|national identity number|national identification number)\b",
    re.IGNORECASE,
)
NIN_LIKE_NUMBER_PATTERN = re.compile(r"(?<!\d)(?:\d[\s-]?){10}\d(?!\d)")

st.set_page_config(
    page_title="CivicResolve",
    page_icon="🛡️",
    layout="wide",
)

if "messages" not in st.session_state:
    st.session_state.messages = []
st.session_state.setdefault("pending_followup_draft", None)
st.session_state.setdefault("nimc_enrollment_active", False)
st.session_state.setdefault("nimc_context", False)
if st.session_state.get("_agent_prompt_version") != AGENT_PROMPT_VERSION:
    st.session_state.messages.clear()
    st.session_state.pop("organization_id", None)
    st.session_state.nimc_enrollment_active = False
    st.session_state.nimc_context = False
    st.session_state["_civic_agent"] = create_civicresolve_agent()
    st.session_state["_agent_tool_version"] = AGENT_TOOL_VERSION
    st.session_state["_agent_prompt_version"] = AGENT_PROMPT_VERSION
if st.session_state.get("_agent_tool_version") != AGENT_TOOL_VERSION:
    st.session_state["_civic_agent"] = create_civicresolve_agent()
    st.session_state["_agent_tool_version"] = AGENT_TOOL_VERSION

def redact_nin_like_numbers(text):
    return NIN_LIKE_NUMBER_PATTERN.sub("[redacted 11-digit number]", text)


if st.session_state.nimc_context:
    for existing_message in st.session_state.messages:
        if isinstance(existing_message.get("content"), str):
            existing_message["content"] = redact_nin_like_numbers(
                existing_message["content"]
            )


def get_agent_response(messages):
    if "_civic_agent" not in st.session_state:
        st.session_state["_civic_agent"] = create_civicresolve_agent()
    result = st.session_state["_civic_agent"].invoke({"messages": messages})
    for message in result["messages"]:
        if getattr(message, "name", None) != "prepare_followup_email":
            continue
        try:
            draft = json.loads(message.content)
        except (json.JSONDecodeError, TypeError):
            return "The follow-up draft could not be opened. No email was sent; please try again."
        if isinstance(draft, dict) and draft.get("type") == "followup_error":
            detail = draft.get("message")
            if isinstance(detail, str) and detail.strip():
                return f"Follow-up draft not created: {detail} No email was sent."
            return "Follow-up draft not created. No email was sent."
        if isinstance(draft, dict) and draft.get("type") == "followup_draft":
            st.session_state.pending_followup_draft = draft

    content = result["messages"][-1].content
    if isinstance(content, str):
        return content
    return "".join(
        block["text"]
        for block in content
        if isinstance(block, dict) and isinstance(block.get("text"), str)
    )


def add_sender_contact(message_body, sender_name, sender_email):
    name = " ".join(sender_name.split())
    email = sender_email.strip()
    if not name and not email:
        return message_body

    signature = "\n".join(value for value in (name, email) if value)
    if "[Your Name]" in message_body:
        return message_body.replace("[Your Name]", signature)
    return f"{message_body.rstrip()}\n\nSincerely,\n{signature}"


def is_nimc_enrolment_request(prompt, nimc_context=False):
    normalized_prompt = prompt.lower().replace("’", "'")
    if not nimc_context and not NIMC_TOPIC_PATTERN.search(normalized_prompt):
        return False

    asks_for_procedure = re.search(
        r"\bhow\s+(?:do|can|to)\b|"
        r"\bwhat\s+(?:are|is)\s+(?:the\s+)?(?:steps|process|procedure)\b|"
        r"\b(?:steps|process|procedure)\s+(?:of|for|to)\b",
        normalized_prompt,
    )
    explicitly_requests_intake = re.search(
        r"\b(?:"
        r"(?:i\s+(?:want|would like|need|am ready)\s+to\s+)?"
        r"(?:start|begin|open|show(?:\s+me)?|fill(?:\s+out)?|complete|submit)\s+"
        r"(?:(?:the|a|my)\s+)?(?:(?:local|demo)\s+)?"
        r"(?:nimc\s+|nin\s+)?(?:registration|enrolment|enrollment|intake)"
        r"(?:\s+(?:form|intake|application|demo))?"
        r"|(?:i\s+(?:want|would like|need|am ready)\s+to\s+)?"
        r"(?:register|enrol|enroll)\s+me\s+(?:for|with)\b"
        r"|i\s+(?:want|would like|need|am ready)\s+to\s+"
        r"(?:register|enrol|enroll|apply\s+for)\b"
        r")",
        normalized_prompt,
    )
    explicitly_requests_form = re.search(
        r"\b(?:give|show|open|display|provide|bring up)\s+(?:me\s+)?"
        r"(?:(?:the|a|your)\s+)?(?:(?:local|demo|nimc|nin)\s+)?"
        r"(?:(?:registration|enrolment|enrollment)\s+)?form\b|"
        r"\bform\s+to\s+fill\b",
        normalized_prompt,
    )
    is_complaint = any(
        word in normalized_prompt
        for word in ("complaint", "delay", "delayed", "bribe", "problem", "issue")
    )
    return (
        (explicitly_requests_intake or explicitly_requests_form)
        and not asks_for_procedure
        and not is_complaint
    )


@st.dialog("Review follow-up email", width="large")
def review_followup_dialog():
    draft = st.session_state.get("pending_followup_draft")
    if not isinstance(draft, dict):
        st.error("This follow-up draft is no longer available.")
        return

    st.caption("Review the recipient and exact message. Approving sends it through SMTP.")
    if (
        draft.get("organization_id") == "nrta"
        and draft.get("recipient_source") == "PIACB_FOLLOWUP_TO"
    ):
        st.caption("Using the shared PIACB demo inbox because NRTA_FOLLOWUP_TO is not configured.")
    if (
        draft.get("organization_id") == "nimc"
        and draft.get("recipient_source") == "PIACB_FOLLOWUP_TO"
    ):
        st.caption("Using the shared PIACB demo inbox because NIMC_FOLLOWUP_TO is not configured.")
    st.text(f"To: {draft['recipient']}")
    st.text(f"Subject: {draft['subject']}")
    sender_name = st.text_input(
        "Your name (optional)",
        key="followup_sender_name",
        max_chars=120,
        placeholder="Leave blank to send without a name",
    )
    sender_email = st.text_input(
        "Your email (optional)",
        key="followup_sender_email",
        max_chars=254,
        placeholder="Leave blank to send without a contact email",
    )
    normalized_sender_email = sender_email.strip()
    try:
        parsed_sender_email = parseaddr(normalized_sender_email)[1]
    except ValueError:
        parsed_sender_email = ""
    valid_sender_email = not normalized_sender_email or (
        parsed_sender_email == normalized_sender_email
        and "@" in parsed_sender_email
        and not any(char in normalized_sender_email for char in "\r\n")
    )
    if not valid_sender_email:
        st.error("Enter a valid contact email address or leave the field blank.")

    message_body = add_sender_contact(
        draft["message_body"],
        sender_name,
        normalized_sender_email if valid_sender_email else "",
    )
    st.text_area(
        "Message body",
        value=message_body,
        height=180,
        disabled=True,
    )

    approve_col, cancel_col = st.columns(2)
    with approve_col:
        if st.button(
            "Approve and send",
            type="primary",
            width="stretch",
            key="approve_followup",
            disabled=not valid_sender_email,
        ):
            approved_draft = {**draft, "message_body": message_body}
            result = deliver_followup_email(approved_draft)
            st.session_state.messages.append({"role": "assistant", "content": result})
            st.session_state.pending_followup_draft = None
            st.rerun()
    with cancel_col:
        if st.button("Cancel", width="stretch", key="cancel_followup"):
            st.session_state.messages.append(
                {"role": "assistant", "content": "Follow-up cancelled. No email was sent."}
            )
            st.session_state.pending_followup_draft = None
            st.rerun()


st.title("CivicResolve")
st.caption("PIACB and NRTA are fictional; NIMC support is an unaffiliated demo profile.")

with st.sidebar:
    st.warning(
        "PIACB and NRTA are fictional. NIMC is a real agency, but this is an "
        "unaffiliated demo profile. Never share a real NIN, identity document, "
        "biometric data, or other sensitive identity details."
    )

    st.subheader("Supported organisations")
    st.markdown(
        "- **PIACB:** public-sector corruption and integrity complaints\n"
        "- **NRTA:** driver licensing, vehicle registration, number plates and related services\n"
        "- **NIMC demo:** NIN service guidance and complaints; not an official NIMC channel"
    )

    if st.session_state.messages and st.button("New conversation", width="stretch"):
        st.session_state.messages.clear()
        st.session_state.pending_followup_draft = None
        st.session_state.nimc_enrollment_active = False
        st.session_state.nimc_context = False

    st.divider()
    st.caption(
        "Acknowledgements require petitioner consent. Follow-ups are sent to the configured "
        "demo inbox only after approval in a dialog and when SMTP is enabled."
    )

st.subheader("How can we help?")
if not st.session_state.messages:
    with st.container(border=True):
        st.markdown(
            "Describe the service or problem and what you want to do. CivicResolve "
            "will identify the likely organisation and give relevant next steps. "
            "For complaints, it can collect details and register a petition after "
            "you review and confirm."
        )
        st.caption(
            'Examples: "How do I renew my driver licence?", "I paid for a number '
            'plate but have not received it", "How do I register for a NIN?", or '
            '"A public officer demanded a bribe." Do not include real NIN or identity details.'
        )

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

if st.session_state.nimc_enrollment_active:
    st.info(
        "Chat is paused while the local NIMC demo form is active. "
        "Cancel enrolment to return to the conversation."
    )
    if st.button(
        "Cancel enrolment and return to chat",
        key="cancel_nimc_enrolment",
    ):
        st.session_state.nimc_enrollment_active = False
        st.rerun()

if prompt := st.chat_input(
    "Describe a service or problem, ask for steps, track a petition, or request a follow-up",
    submit_mode="disable",
    disabled=st.session_state.nimc_enrollment_active,
):
    enrollment_active = st.session_state.nimc_enrollment_active
    enrollment_request = (
        not enrollment_active
        and is_nimc_enrolment_request(prompt, st.session_state.nimc_context)
    )
    nimc_related = bool(NIMC_TOPIC_PATTERN.search(prompt))
    safe_prompt = (
        redact_nin_like_numbers(prompt)
        if st.session_state.nimc_context or nimc_related
        else prompt
    )
    with st.chat_message("user"):
        if enrollment_active:
            st.markdown("[Message not saved or sent; use the local enrolment form below.]")
        elif enrollment_request:
            st.markdown("I want to start a NIN registration demo.")
        else:
            st.markdown(safe_prompt)
    with st.chat_message("assistant"):
        if enrollment_active:
            st.warning(
                "For privacy, enter enrolment details only in the local form below. "
                "This chat message was not saved or sent to the assistant."
            )
        elif enrollment_request:
            st.session_state.nimc_context = True
            user_message = "I want to start a NIN registration demo."
            response = (
                "I can start a local NIMC demo intake. This is not an official NIMC "
                "application and does not create a NIN. The form below saves your "
                "details in Google Sheets when Sheets storage is enabled, or locally "
                "in `nimc.db` as a fallback; they are not sent to the language model "
                "or to NIMC. Its demo ID exists only in CivicResolve "
                "and cannot be looked up or used at a real enrolment centre. For real "
                "biometrics, use NIMC's official channels to find an authorized centre "
                "and follow its current instructions."
            )
            st.session_state.messages.append({"role": "user", "content": user_message})
            st.session_state.messages.append({"role": "assistant", "content": response})
            st.markdown(response)
            st.session_state.nimc_enrollment_active = True
            st.rerun()
        else:
            st.session_state.nimc_context = (
                st.session_state.nimc_context or nimc_related
            )
            if st.session_state.nimc_context:
                for existing_message in st.session_state.messages:
                    if isinstance(existing_message.get("content"), str):
                        existing_message["content"] = redact_nin_like_numbers(
                            existing_message["content"]
                        )
            st.session_state.messages.append({"role": "user", "content": safe_prompt})
            st.markdown(safe_prompt)
            if NIN_LIKE_NUMBER_PATTERN.search(prompt) and st.session_state.nimc_context:
                st.caption("An 11-digit number was redacted before the assistant received it.")
            try:
                with st.spinner("Assessing with CivicResolve..."):
                    messages = [
                        {
                            "role": message["role"],
                            "content": message["content"],
                        }
                        for message in st.session_state.messages
                    ]
                    response = get_agent_response(messages)
                if st.session_state.nimc_context:
                    response = redact_nin_like_numbers(response)
                st.markdown(response)
                st.session_state.messages.append(
                    {"role": "assistant", "content": response}
                )
            except Exception as exc:
                st.error(
                    f"Request failed: {exc}",
                    title="CivicResolve could not complete the request",
                )

if st.session_state.nimc_enrollment_active:
    st.subheader("NIMC demo enrolment")
    st.info(
        "This local form collects only your name, email, optional phone, state/region, "
        "and local government area. Do not enter a NIN, date of birth, identity-document "
        "number, password, or biometric data. Submitted details are stored in Google "
        "Sheets when Sheets storage is enabled, or locally in `nimc.db` as a fallback. "
        "They are not sent to the language model or NIMC.",
        title="Demo only",
    )
    with st.form("nimc_enrolment_form"):
        full_name = st.text_input(
            "Full name",
            max_chars=160,
            key="nimc_demo_full_name",
        )
        email = st.text_input(
            "Email address",
            max_chars=254,
            key="nimc_demo_email",
        )
        phone = st.text_input(
            "Phone number (optional)",
            max_chars=40,
            key="nimc_demo_phone",
        )
        state_or_region = st.text_input(
            "State or region",
            max_chars=100,
            key="nimc_demo_state",
        )
        local_government = st.text_input(
            "Local government area",
            max_chars=100,
            key="nimc_demo_local_government",
        )
        consent = st.checkbox(
            "I agree to store these details locally and understand this demo ID is "
            "not a NIN or valid NIMC application reference.",
            key="nimc_demo_storage_consent",
        )
        submitted = st.form_submit_button(
            "Create demo application",
            type="primary",
        )

    if submitted:
        if not consent:
            st.error("Confirm the local-storage and demo-only notice to continue.")
        else:
            try:
                application_id = create_nimc_demo_enrolment(
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    state_or_region=state_or_region,
                    local_government=local_government,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                response = (
                    f"Your NIMC demo record was saved. Local demo reference: "
                    f"`{application_id}`. This is not a NIN and will not be accepted "
                    "or found in NIMC systems; do not give it to an NIMC enrolment "
                    "centre as an official reference. For real biometrics, use NIMC's "
                    "official channels to find an authorized centre and follow its "
                    "current process."
                )
                st.session_state.messages.append(
                    {"role": "assistant", "content": response}
                )
                st.session_state.nimc_enrollment_active = False
                st.rerun()

if st.session_state.pending_followup_draft is not None:
    review_followup_dialog()