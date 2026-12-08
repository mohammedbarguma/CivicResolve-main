import json
from email.utils import parseaddr

import streamlit as st

from civicresolve_agent import create_civicresolve_agent, deliver_followup_email

AGENT_PROMPT_VERSION = "automatic-organization-routing-v10-explicit-demo-links"
AGENT_TOOL_VERSION = "organization-database-separation-v3-contact-phone"

st.set_page_config(
    page_title="CivicResolve",
    page_icon="🛡️",
    layout="wide",
)

if "messages" not in st.session_state:
    st.session_state.messages = []
st.session_state.setdefault("pending_followup_draft", None)
if st.session_state.get("_agent_prompt_version") != AGENT_PROMPT_VERSION:
    st.session_state.messages.clear()
    st.session_state.pop("organization_id", None)
    st.session_state["_civic_agent"] = create_civicresolve_agent()
    st.session_state["_agent_tool_version"] = AGENT_TOOL_VERSION
    st.session_state["_agent_prompt_version"] = AGENT_PROMPT_VERSION
if st.session_state.get("_agent_tool_version") != AGENT_TOOL_VERSION:
    st.session_state["_civic_agent"] = create_civicresolve_agent()
    st.session_state["_agent_tool_version"] = AGENT_TOOL_VERSION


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
st.caption("Fictional PIACB and NRTA Public Complaints Assistant — Demo Only")

with st.sidebar:
    st.warning(
        "Demo only. PIACB and NRTA are fictional. Do not submit real personal, "
        "confidential or protected evidence."
    )

    st.subheader("Supported organisations")
    st.markdown(
        "- **PIACB:** public-sector corruption and integrity complaints\n"
        "- **NRTA:** driver licensing, vehicle registration, number plates and related services"
    )

    if st.session_state.messages and st.button("New conversation", width="stretch"):
        st.session_state.messages.clear()
        st.session_state.pending_followup_draft = None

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
            'plate but have not received it", or "A public officer demanded a bribe."'
        )

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

if prompt := st.chat_input(
    "Describe a service or problem, ask for steps, track a petition, or request a follow-up",
    submit_mode="disable",
):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        try:
            with st.spinner("Assessing with CivicResolve..."):
                messages = [
                    {"role": message["role"], "content": message["content"]}
                    for message in st.session_state.messages
                ]
                response = get_agent_response(messages)
            st.markdown(response)
            st.session_state.messages.append({"role": "assistant", "content": response})
        except Exception as exc:
            st.error(f"Request failed: {exc}", title="CivicResolve could not complete the request")

if st.session_state.pending_followup_draft is not None:
    review_followup_dialog()