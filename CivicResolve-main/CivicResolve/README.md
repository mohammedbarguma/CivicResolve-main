# CivicResolve — Public Services Demo

This Streamlit application supports two fictional organisations (PIACB and
NRTA) and an unaffiliated NIMC demo profile. Users describe a service request or
complaint without selecting an organisation; CivicResolve infers the likely
organisation and category, asks follow-up questions as needed, and registers a
petition only after confirmation.

PIACB handles public-sector corruption and integrity complaints. NRTA covers
driver licensing, vehicle registration, number plates and related services.
Both are fictional test organisations and must not be presented as real agencies.
The assistant provides fictional demo contact phone numbers and email addresses
only when asked.
NIMC is a real agency; the NIMC profile here is a fictional simulation and is
not affiliated with, operated by, or endorsed by NIMC. CivicResolve can provide
high-level NIN-service guidance, register demo complaint petitions, and offer a
separate local demo enrolment form. With consent, that form stores name, email,
optional phone, state/region, and local government area in unencrypted
`nimc.db`; these fields are not sent to the language model or NIMC. It returns
an `NIMC-DEMO-...` receipt, not a NIN or official application reference, and
real enrolment centres will not accept or be able to look it up. Real biometric
enrolment must use NIMC's current official channels and an authorized centre.
The local form opens only when a user explicitly asks to start or complete demo
enrolment; questions about registration steps receive guidance in chat.
Never submit a real NIN, identity document, biometric data, password, or other
sensitive identity information in chat or the form. NIMC-related follow-up messages are
CivicResolve demo messages, not official NIMC communications.

Petitioners may optionally provide a phone number; it is stored with the
petition in that organisation's database and is not used for calls or SMS or
included in public tracking responses.

## Submitting a petition

Use the CivicResolve chat page to submit a complaint about either fictional
organisation, or a complaint about a service represented by the NIMC demo
profile. Describe what happened, the relevant service or agency, and the
date and location if known. Add a related application or petition reference and
optional supporting information or contact details. Review the complaint
summary and explicitly confirm registration; CivicResolve returns a petition
reference to keep for tracking.

The assistant gives numbered steps tailored to the user's request. For real
licence, vehicle-registration or plate services, it directs users to verify the
responsible authority and follow that authority's published requirements; this
fictional demo cannot process those transactions or provide a real service
portal or detailed application requirements.
The `.example` links shown in the FAQs are nonfunctional placeholders; they do
not accept submissions.

From this project folder:

1. Add `GROQ_API_KEY` to the local `.env` file.
2. Start the app:

   ```powershell
   uv run streamlit run app.py
   ```

The app stores PIACB, NRTA, and NIMC demo petitions in separate `piacb.db`,
`nrta.db`, and `nimc.db` files. The NIMC database also contains local demo
enrolment records. On startup, existing NRTA and NIMC demo petitions and their
updates, follow-up events, and audit entries are moved from
the legacy `piacb.db` into their respective databases in transactions. Startup
also creates the independent NRTA test tables
(`organisations`, `organisation_services`, `complaint_categories`,
`nrta_petitions`, status history, attachments, internal notes, email
notifications, staff, and audit logs) and registers the fictional NRTA
organisation. Existing CivicResolve submissions continue to use their current
petition tables. The local database files are excluded from version control.

If the PIACB database is missing, create and seed it with:

```powershell
uv run python setup_db.py
```

## SMTP acknowledgement email

After the user confirms registration and explicitly consents to an email at the
displayed address, CivicResolve sends a short receipt using SMTP. It includes
the reference and received status—not complaint details. PIACB receipts may
include its published initial-update target; NRTA and the NIMC demo do not
specify service timelines. Anonymous petitions do not receive email. Delivery
is logged; if SMTP is disabled or not configured, the acknowledgement stays in
dry-run mode.

Add these settings to the local `.env` file. Keep `.env` private; it is excluded
by `.gitignore`.

```dotenv
SMTP_ENABLED=true
SMTP_HOST=smtp.your-provider.example
SMTP_PORT=587
SMTP_USERNAME=your-smtp-username
SMTP_PASSWORD=your-smtp-password
SMTP_FROM=your-verified-sender@example.com
SMTP_USE_SSL=false
PIACB_FOLLOWUP_TO=your-piacb-demo-inbox@example.com
NRTA_FOLLOWUP_TO=your-nrta-demo-inbox@example.com
NIMC_FOLLOWUP_TO=your-nimc-demo-inbox@example.com
```

Port 587 uses STARTTLS. For implicit TLS, typically port 465, set
`SMTP_USE_SSL=true`. `SMTP_USERNAME` and `SMTP_PASSWORD` must either both be set
or both be empty. Keep `SMTP_ENABLED` unset or `false` to disable delivery.

Follow-ups use `NRTA_FOLLOWUP_TO` or `NIMC_FOLLOWUP_TO` for their respective
demo profiles when configured; otherwise they use the configured
`PIACB_FOLLOWUP_TO` shared demo inbox. PIACB follow-ups use
`PIACB_FOLLOWUP_TO`. After generating a draft, the app opens a dialog showing
the recipient, subject, and body with **Approve and send** and **Cancel** actions.
Use demo mailboxes, not real agency addresses.
