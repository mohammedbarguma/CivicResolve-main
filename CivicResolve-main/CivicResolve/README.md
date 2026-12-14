# CivicResolve

CivicResolve is a local Streamlit demonstration of an AI-assisted public service
assistant. It routes natural-language requests to one of three demo profiles,
helps users prepare complaints, registers petitions with explicit confirmation,
and provides simple petition tracking.

The application is built for demonstration and testing, not as a replacement
for an official public-service or identity-management system.

## Important safety and identity notices

- **PIACB** (Public Integrity & Anti-Corruption Bureau) is fictional.
- **NRTA** (National Road Transport & Licensing Authority) is fictional.
- **NIMC** is a real organisation, but the NIMC profile in this project is a
  fictional, unaffiliated demo. It is not operated by, endorsed by, or connected
  to NIMC.
- CivicResolve cannot process a real licence, vehicle registration, number
  plate, NIN application, biometric enrolment, or other official transaction.
- Never enter a real NIN, identity-document number, biometric data, password,
  date of birth, or other sensitive identity information in chat or in the demo
  form.
- Chat uses Groq through LangChain. NIMC-related 11-digit values are redacted
  before existing conversation context is sent to the language model.
- Local SQLite files are unencrypted by default. Protect the project directory
  and delete demo records when they are no longer needed.

## Table of contents

- [Supported profiles](#supported-profiles)
- [Key features](#key-features)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Environment configuration](#environment-configuration)
- [Google Sheets storage](#google-sheets-storage)
- [Using the application](#using-the-application)
- [NIMC demo enrolment](#nimc-demo-enrolment)
- [Petition and tracking behaviour](#petition-and-tracking-behaviour)
- [Database layout](#database-layout)
- [Email acknowledgement and follow-ups](#email-acknowledgement-and-follow-ups)
- [Project structure](#project-structure)
- [Tests](#tests)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)

## Supported profiles

| Profile | Intended purpose | Scope |
| --- | --- | --- |
| **PIACB** | Public-sector corruption and integrity complaints | Fictional corruption-related complaints, including bribery, procurement fraud, public-fund diversion, ghost workers, contract inflation and internal oversight |
| **NRTA** | Road transport and licensing services | Fictional guidance for licences, vehicle registration, number plates and related transport complaints |
| **NIMC demo** | NIN-service guidance and demo complaints | Unofficial guidance and local demo intake only; no official NIN or identity service processing |

Users do not need to select a profile manually. CivicResolve uses the request
content and conversation context to infer the likely organisation and then
applies profile-specific instructions and tools.

The `.example` links presented in the knowledge base are placeholders. They do
not open or submit to real services.

## Key features

- Automatic routing across PIACB, NRTA and the NIMC demo profile
- Conversational service guidance with a Streamlit chat interface
- Profile-specific complaint categories and knowledge-base content
- Two-stage complaint registration:
  1. The assistant gathers and summarises relevant details.
  2. It registers the petition only after the user explicitly confirms.
- Separate SQLite databases for PIACB, NRTA and NIMC records
- Optional anonymous petitions
- Petition reference tracking and public status updates
- Consent-gated acknowledgement emails
- Review-and-approve follow-up email drafts
- A separate, consent-gated NIMC local demo intake form
- Startup migration of legacy NRTA and NIMC records from `piacb.db`
- Redaction of likely 11-digit NIN values in NIMC-related conversation context
- Unit and Streamlit application tests

## Requirements

- Windows, macOS or Linux
- Python 3.10 or later
- A Groq API key
- Internet access for Groq and optional SMTP delivery
- [uv](https://docs.astral.sh/uv/) is recommended on Windows

The Python dependencies are listed in `requirements.txt`:

- `streamlit`
- `langchain`
- `langchain_core`
- `langchain_groq`
- `python-dotenv`

## Quick start

Run all commands from the `CivicResolve` project directory.

### Option 1: Use uv

1. Create a local environment file:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Add `GROQ_API_KEY` to `.env`.

3. Start the app:

   ```powershell
   uv run --with-requirements requirements.txt streamlit run app.py
   ```

### Option 2: Use a Python virtual environment

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
streamlit run app.py
```

Open the local URL printed by Streamlit, normally
`http://localhost:8501`.

To initialize or reseed the fictional PIACB database:

```powershell
python setup_db.py
```

> `setup_db.py` recreates PIACB test petition data. It clears existing PIACB
> petition, update, follow-up and audit rows before inserting seed records.
> Do not run it against a database containing data you need to preserve.

## Environment configuration

Copy `.env.example` to `.env`, then set the required and optional values below.
`.env` is ignored by Git and must not be committed.

### Groq

```dotenv
GROQ_API_KEY=replace_with_your_groq_api_key
```

The application creates a `ChatGroq` agent on startup. Requests fail at runtime
when this key is missing or invalid.

### SMTP

```dotenv
SMTP_ENABLED=false
SMTP_HOST=smtp.your-provider.example
SMTP_PORT=587
SMTP_USERNAME=your-smtp-username
SMTP_PASSWORD=your-smtp-password
SMTP_FROM=your-verified-sender@example.com
SMTP_USE_SSL=false
```

SMTP settings are used only for:

- consented petition acknowledgement emails, and
- explicitly approved follow-up email drafts.

Keep `SMTP_ENABLED=false` for local demonstrations. When disabled or
incompletely configured, email actions remain in dry-run mode and no message is
delivered.

Port `587` uses STARTTLS. For implicit TLS, typically port `465`, set
`SMTP_USE_SSL=true`. `SMTP_USERNAME` and `SMTP_PASSWORD` must either both be
configured or both be empty.

### Follow-up recipients

```dotenv
PIACB_FOLLOWUP_TO=your-piacb-demo-inbox@example.com
NRTA_FOLLOWUP_TO=your-nrta-demo-inbox@example.com
NIMC_FOLLOWUP_TO=your-nimc-demo-inbox@example.com
```

- PIACB follow-ups use `PIACB_FOLLOWUP_TO`.
- NRTA follow-ups use `NRTA_FOLLOWUP_TO` when set; otherwise they fall back to
  `PIACB_FOLLOWUP_TO`.
- NIMC follow-ups use `NIMC_FOLLOWUP_TO` when set; otherwise they fall back to
  `PIACB_FOLLOWUP_TO`.

Use controlled demo mailboxes rather than real agency addresses.

## Google Sheets storage

CivicResolve can store petitions, updates, audit events, follow-up events and
NIMC demo enrolments in a Google Spreadsheet instead of local SQLite files.

Configure the spreadsheet and OAuth credentials in `.env`:

```dotenv
DATA_BACKEND=googlesheets
GOOGLE_SHEET_ID=YOUR_GOOGLE_SHEET_ID
GOOGLE_OAUTH_CLIENT_SECRETS=oauth.json
GOOGLE_OAUTH_TOKEN_PATH=.google-oauth-token.json
```

The repository includes `oauth.json` and Git ignores both OAuth credential and
token files. Share the target spreadsheet with the Google account used during
OAuth authorization. That account needs permission to view and edit it.

Complete authorization once:

```powershell
python google_sheets_oauth_setup.py
```

A browser opens for Google OAuth consent. The script saves a refresh token in
`.google-oauth-token.json`. Restart Streamlit after authorization.

Startup migration reads existing SQLite records and appends them to Google Sheets
without duplicating records already present under the same petition reference.
Keep `DATA_BACKEND=sqlite` while testing or when Google OAuth is not configured.

Sheets creates organization-specific worksheets for petitions, updates,
follow-ups and audit events, plus a separate NIMC demo enrolment worksheet:

- `PIACB`
- `NRTA`
- `NIMC`
- `PIACB_UPDATES`, `PIACB_FOLLOWUPS`, `PIACB_AUDIT`
- `NRTA_UPDATES`, `NRTA_FOLLOWUPS`, `NRTA_AUDIT`
- `NIMC_UPDATES`, `NIMC_FOLLOWUPS`, `NIMC_AUDIT`
- `NIMC_ENROLMENTS`

Existing shared `UPDATES` and `FOLLOWUPS` worksheets remain readable for
history, but new records are written to the responsible organisation's
worksheet.

Google Sheets is not a secure identity vault. Do not use real NINs, identity
documents, biometrics or passwords in either backend.

## Using the application

1. Open the chat page.
2. Describe the service or complaint in everyday language.
3. Add relevant details such as date, location, agency or application reference
   when known.
4. Review any numbered guidance or complaint summary.
5. For petitions, explicitly confirm registration.
6. Save the returned petition reference for tracking.
7. Use that reference in a later prompt to request its status or public updates.

Example prompts:

```text
A public officer demanded a bribe before processing a permit.
I paid for a number plate but have not received it.
How do I renew my fictional driver licence?
What are the steps for registering for a NIN?
Please track petition NRTA-2026-100001.
```

For real licence, vehicle, plate or identity services, CivicResolve should direct
users to verify an appropriate official authority and follow current official
requirements. The demo cannot process those transactions or provide reliable
service-specific legal or application advice.

Use **New conversation** in the sidebar to clear the in-memory chat and reset
the active enrolment state.

## NIMC demo enrolment

The local enrolment form opens only after the user explicitly requests demo
registration or asks to open/fill the form. Asking about registration steps
alone does not open it.

The form collects:

- full name
- email address
- optional phone number
- state or region
- local government area

Submission requires explicit local-storage consent. It creates an
`NIMC-DEMO-...` receipt and stores the form fields in the unencrypted
`nimc.db`. It does not:

- create a NIN,
- contact NIMC,
- send personal form fields to the language model,
- produce an official application reference,
- submit a real enrolment, or
- make the receipt usable at a real enrolment centre.

The form pauses chat while active. Use **Cancel enrolment and return to chat**
to close it.

## Petition and tracking behaviour

A petition is not proof of misconduct or a completed investigation. CivicResolve
records the complaint details supplied by the user and any available category,
priority, location, incident period, alleged entity and contact information.

The assistant can:

- search existing petitions,
- register a confirmed petition,
- track a petition by its reference,
- retrieve public update history,
- prepare a follow-up draft,
- retrieve follow-up event history, and
- add an authorized internal/public update through the application tools.

The app asks for explicit confirmation before calling the registration tool.
Petitioners may provide an optional phone number, but it is not used to place
calls or send SMS messages and is not included in public tracking responses.

PIACB and NRTA reference prefixes are profile-specific, for example
`PIACB-...` and `NRTA-...`. NIMC demo petitions use the same demo database and
also use the `NIMC-...` prefix; they are separate from `NIMC-DEMO-...` local
intake receipts.

## Database layout

SQLite database files are created beside `app.py` and excluded by `.gitignore`.
They are fallback storage when `DATA_BACKEND` is not set to `googlesheets`.

| File | Purpose |
| --- | --- |
| `piacb.db` | PIACB petitions and shared legacy petition tables |
| `nrta.db` | NRTA organisation, service, complaint and petition records |
| `nimc.db` | NIMC demo petitions and local demo enrolment records |
| `petition.db` | Present as a legacy/project database; current application initialization primarily uses `piacb.db`, `nrta.db` and `nimc.db` |

All database files are local and unencrypted. Do not use them for real identity,
biometric or other sensitive personal data.

At startup, `initialize_databases()`:

- migrates NRTA records and related rows from `piacb.db` to `nrta.db`,
- migrates NIMC records and related rows from `piacb.db` to `nimc.db`,
- creates the local NIMC demo enrolment table in `nimc.db`, and
- initializes profile-specific schemas as needed.

NRTA migrations are idempotent and run in transactions. Existing NRTA and NIMC
records are not duplicated by repeated startup.

## Email acknowledgement and follow-ups

After a petition is registered, an acknowledgement is sent only when all of the
following are true:

- SMTP delivery is enabled,
- SMTP is configured correctly,
- the petitioner has provided an address,
- the petitioner has opted in, and
- email consent is explicitly recorded.

Anonymous petitions do not receive email. The acknowledgement contains the
receipt/reference and received status, but not the full complaint details.
Delivery outcomes are logged in the local database.

Follow-up messages use a separate review flow:

1. The application prepares an unsent draft.
2. A dialog displays the exact recipient, subject and body.
3. The operator may optionally add a name and contact email.
4. The operator must choose **Approve and send** or **Cancel**.

No follow-up is sent until approval. Cancelled or failed drafts are reported in
chat and are not silently delivered.

## Project structure

```text
.
├── app.py                  Streamlit interface and session-state handling
├── civicresolve_agent.py   LangChain agent, tools, database routing and SMTP
├── organizations.py        Profile metadata and routing identifiers
├── petition_db.py          Shared petition schema, identifiers and migrations
├── nrta_db.py              Independent NRTA schema
├── piacb_agent.py          Additional PIACB-related implementation
├── setup_db.py             Creates and seeds PIACB demonstration data
├── knowledge_base/
│   ├── piacb/              PIACB mandate, services and guidance
│   ├── nrta/               NRTA organisation, categories and escalation rules
│   └── nimc/               NIMC demo profile and guidance
├── tests/                  unittest and Streamlit AppTest coverage
├── requirements.txt        Python dependencies
├── .env.example            Environment-variable template
└── README.md
```

The knowledge base is primarily Markdown and JSON so profile guidance can be
reviewed and updated separately from application code.

## Tests

Run the complete test suite with:

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

The suite covers areas including:

- acknowledgement email delivery and dry-run behaviour,
- follow-up draft approval and cancellation,
- NIMC demo intake validation and local storage,
- petition schema setup,
- NRTA and NIMC database migrations, and
- Streamlit UI behaviour.

For a focused test module:

```powershell
python -m unittest tests.test_nimc_enrolment
```

## Troubleshooting

### The app starts but Groq requests fail

- Confirm `.env` contains `GROQ_API_KEY`.
- Restart Streamlit after changing `.env`.
- Verify the key is active and the configured Groq model is available.
- Check the rendered error in the chat area.

### SMTP reports incomplete configuration

- Set `SMTP_HOST`.
- Set both `SMTP_USERNAME` and `SMTP_PASSWORD`, or leave both empty.
- Set `SMTP_FROM` to an address accepted by the provider.
- Use port `587` with `SMTP_USE_SSL=false` for STARTTLS.
- Use port `465` with `SMTP_USE_SSL=true` for implicit TLS.
- Keep `SMTP_ENABLED=false` for an intentionally dry-run setup.

### NRTA or NIMC records are missing

- Restart the app to run startup migrations.
- Check that `piacb.db`, `nrta.db` and `nimc.db` exist and are writable.
- Confirm the process has permission to create and update files in the project
  directory.
- Do not manually merge database files while the app is running.

### PIACB seed data is missing

Run:

```powershell
python setup_db.py
```

Review the warning above before running it, because the script clears existing
PIACB petition-related rows.

### A 11-digit number was redacted

This is deliberate for NIMC-related context. It prevents an apparent NIN-like
value from being sent to the language model. Use a real official NIMC channel
for real identity information or applications.

## Limitations

- This is a prototype, not a deployed public complaint-management system.
- Responses may be wrong or incomplete and must not be treated as legal,
  administrative or official identity-service advice.
- The Groq model requires internet access and can produce inconsistent output.
- SQLite is suitable for local testing, not for production-scale security or
  concurrent operations.
- Local database fields are not encrypted.
- The application does not perform identity verification or real authentication.
- Email delivery depends on external SMTP credentials and provider policies.
- The seed organisations, contacts, service charters and records are fictional
  unless explicitly identified otherwise.
- NIMC demo guidance and records are unaffiliated and cannot be used for real
  enrolment or NIN lookup.
