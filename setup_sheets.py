"""
One-time Google Sheets setup script.
Run this ONCE before running the main pipeline to:
1. Verify credentials exist
2. Create the Google Spreadsheet
3. Save the Sheet ID to .env

Usage: python setup_sheets.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def check_credentials():
    creds_file = "config/google_credentials.json"
    if not os.path.exists(creds_file):
        print(f"""
ERROR: Google credentials file not found at {creds_file}

HOW TO GET IT:
1. Go to https://console.cloud.google.com/
2. Create a new project (or select existing)
3. Enable "Google Sheets API":
   - APIs & Services → Enable APIs → search "Google Sheets API" → Enable
4. Create OAuth credentials:
   - APIs & Services → Credentials → Create Credentials → OAuth Client ID
   - Application type: Desktop App
   - Name: GraphOne Pipeline
   - Click Create → Download JSON
5. Rename the downloaded file to: config/google_credentials.json
6. Run this script again: python setup_sheets.py
""")
        sys.exit(1)
    print(f"✓ Credentials file found: {creds_file}")


async def setup():
    check_credentials()

    print("\nAuthenticating with Google...")
    print("A browser window will open. Sign in and grant access.\n")

    from src.sheets.exporter import get_sheets_service, create_spreadsheet
    from datetime import datetime

    loop = asyncio.get_event_loop()

    service = await loop.run_in_executor(None, get_sheets_service)
    print("✓ Authentication successful")

    title = f"GraphOne Intelligence Pipeline — {datetime.now().strftime('%Y-%m-%d')}"
    sheet_id = await loop.run_in_executor(None, create_spreadsheet, service, title)

    sheet_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}"
    print(f"✓ Spreadsheet created: {sheet_url}")

    # Save to .env
    env_path = ".env"
    lines = []
    found = False

    if os.path.exists(env_path):
        with open(env_path) as f:
            lines = f.readlines()
        for i, line in enumerate(lines):
            if line.startswith("GOOGLE_SHEETS_ID="):
                lines[i] = f"GOOGLE_SHEETS_ID={sheet_id}\n"
                found = True
                break

    if not found:
        lines.append(f"\nGOOGLE_SHEETS_ID={sheet_id}\n")

    with open(env_path, "w") as f:
        f.writelines(lines)

    print(f"✓ Saved GOOGLE_SHEETS_ID to .env")
    print(f"\n{'='*50}")
    print(f"Setup complete!")
    print(f"Sheet URL: {sheet_url}")
    print(f"\nNext step: python main.py")
    print(f"{'='*50}\n")


if __name__ == "__main__":
    asyncio.run(setup())
