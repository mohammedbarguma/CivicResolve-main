ORGANIZATIONS = {
    "piacb": {
        "name": "Public Integrity & Anti-Corruption Bureau (PIACB)",
        "short_name": "PIACB",
        "reference_prefix": "PIACB",
        "contact_email": "mbargumajajere126@gmail.com",
        "contact_phone": "+23411223344",
        "fictional": True,
    },
    "nrta": {
        "name": "National Road Transport & Licensing Authority (NRTA)",
        "short_name": "NRTA",
        "reference_prefix": "NRTA",
        "contact_email": "aishasaidujajere88@gmail.com",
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
    return ORGANIZATIONS.get(organization_id, ORGANIZATIONS["piacb"])
