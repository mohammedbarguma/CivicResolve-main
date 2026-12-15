"""Metadata for CivicResolve's three simulated organization profiles.

The lowercase dictionary keys are stable routing/storage identifiers.
Reference prefixes are used to generate petition IDs, while names and contact
details are display-only demo values and must not be presented as official
agency contacts.
"""

# Keep these identifiers aligned with petition routing and database mappings.
ORGANIZATIONS = {
    "piacb": {
        "name": "Public Integrity & Anti-Corruption Bureau (PIACB)",
        "short_name": "PIACB",
        "reference_prefix": "PIACB",
        "contact_email": "piacb-demo@example.test",
        "contact_phone": "+23411223344",
        "fictional": True,
    },
    "nrta": {
        "name": "National Road Transport & Licensing Authority (NRTA)",
        "short_name": "NRTA",
        "reference_prefix": "NRTA",
        "contact_email": "nrta-demo@example.test",
        "contact_phone": "+23499887766",
        "fictional": True,
    },
    "nimc": {
        "name": "National Identity Management Commission (NIMC) Demo Profile",
        "short_name": "NIMC demo",
        "reference_prefix": "NIMC",
        "contact_email": "nimc-demo@example.test",
        "contact_phone": "Not available in this demo",
        "fictional": True,
    },
}


def get_organization(organization_id: str) -> dict:
    # Registration validates IDs first; retain the PIACB fallback for legacy callers.
    return ORGANIZATIONS.get(organization_id, ORGANIZATIONS["piacb"])
