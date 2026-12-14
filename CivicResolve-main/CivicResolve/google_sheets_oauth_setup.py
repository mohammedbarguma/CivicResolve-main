import json
import os
from pathlib import Path

from dotenv import load_dotenv
from google_auth_oauthlib.flow import InstalledAppFlow


SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]

load_dotenv()


def main() -> None:
    project_dir = Path(__file__).resolve().parent
    secrets_path = Path(
        os.getenv("GOOGLE_OAUTH_CLIENT_SECRETS", project_dir / "oauth.json")
    )
    token_path = Path(
        os.getenv(
            "GOOGLE_OAUTH_TOKEN_PATH",
            project_dir / ".google-oauth-token.json",
        )
    )

    if not secrets_path.is_file():
        raise SystemExit(
            f"OAuth client JSON not found: {secrets_path}. "
            "Download it from Google Cloud as a Desktop application credential."
        )

    with secrets_path.open("r", encoding="utf-8") as secrets_file:
        secrets = json.load(secrets_file)
    if "installed" not in secrets:
        raise SystemExit(
            "The selected OAuth JSON is a Web credential, not a Desktop credential. "
            "In Google Cloud Console, create OAuth client type 'Desktop app', "
            "download its JSON, and save it as oauth.json."
        )

    flow = InstalledAppFlow.from_client_secrets_file(
        str(secrets_path),
        scopes=SCOPES,
    )
    credentials = flow.run_local_server(
        port=0,
        authorization_prompt_message=(
            "Open the authorization URL printed below to authorize CivicResolve:"
        ),
        open_browser=True,
    )

    token_data = {
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "refresh_token": credentials.refresh_token,
        "token": credentials.token,
        "token_uri": credentials.token_uri,
    }
    token_path.write_text(
        json.dumps(token_data, indent=2),
        encoding="utf-8",
    )

    print(f"OAuth authorized. Token saved to {token_path}")
    print(
        "Set GOOGLE_SHEET_ID and GOOGLE_OAUTH_TOKEN_PATH in .env "
        "before starting the app."
    )


if __name__ == "__main__":
    main()
