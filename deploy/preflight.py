"""Stop a deployment that cannot work, and say exactly what is missing.

Never prints a value, only names.
"""
import json
import os
import re
import sys

PLACEHOLDER = re.compile(r"change[-_ ]?me|^change|^<|your[-_]|^x{3,}$|^todo|example\.(com|org|local)", re.I)
REQUIRED = (
    "OKTA_CLIENT_ID OKTA_CLIENT_SECRET CIRCUIT_APPKEY "
    "GRAPH_TENANT_ID GRAPH_CLIENT_ID GRAPH_CLIENT_SECRET SHAREPOINT_SITE_ID"
).split()
WEBEX = ["WEBEX_BOT_TOKEN", "WEBEX_BOT_ID"]


def truthy(value):
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def file_ids(env):
    """SHAREPOINT_FILE_IDS as {workbook name: file id}. Raises ValueError when unusable."""
    raw = (env.get("SHAREPOINT_FILE_IDS") or "").strip()
    ids = json.loads(raw) if raw else {}
    # The id goes into SQL and into URLs, so only the characters Graph uses are accepted.
    if not isinstance(ids, dict) or not all(
        isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9!_-]{10,120}", v) for v in ids.values()
    ):
        raise ValueError("bad shape")
    return ids


def check(env):
    errors = []

    def need(name, hint=""):
        value = (env.get(name) or "").strip()
        if not value:
            errors.append(f"{name} is not set. {hint}".strip())
        elif PLACEHOLDER.search(value):
            errors.append(f"{name} still holds a placeholder value. {hint}".strip())
        return value

    url = need("PUBLIC_URL", "Use the full route, e.g. https://deployon.cisco.com/app/<app-name>")
    if url and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9._~-]+)*/?", url):
        errors.append("PUBLIC_URL must be https://host/path, with no query and no spaces.")
    if not env.get("ADMIN_BASIC_AUTH_PASS_HASH") and len(need("ADMIN_PASSWORD", "The portal login.")) < 12:
        errors.append("ADMIN_PASSWORD must have at least 12 characters.")
    for name in REQUIRED + (WEBEX if truthy(env.get("BOT_ENABLED")) else []):
        need(name)

    site = (env.get("SHAREPOINT_SITE_URL") or "").strip()
    if site and not re.fullmatch(r"https://[A-Za-z0-9.-]+/(sites|teams)/[A-Za-z0-9._~%-]+/?", site):
        errors.append("SHAREPOINT_SITE_URL must be https://host/sites/name, with nothing after the name.")
    try:
        ids = file_ids(env)
    except ValueError:
        ids = None
        errors.append('SHAREPOINT_FILE_IDS must be one line of JSON: {"Workbook.xlsx": "file id", ...}')
    if truthy(env.get("SEED_PILOT_DATA")) and ids == {}:
        errors.append("SHAREPOINT_FILE_IDS is not set. SEED_PILOT_DATA needs it.")
    return errors


def main():
    errors = check(os.environ)
    if errors:
        print("PREFLIGHT FAILED. Nothing was started. Fix these settings, do not change the code:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
