"""Generate the Acadie+ browser configuration for the static-site build."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


PREVIEW_FIREBASE = "ACADIE_BILLING_PREVIEW_FIREBASE_JSON"
PREVIEW_APP_CHECK = "ACADIE_BILLING_PREVIEW_APP_CHECK_SITE_KEY"
STAGING_PROJECT = "acadie-staging"
STAGING_PROJECT_NUMBER = "472413034582"
STAGING_WEB_APP_ID = "1:472413034582:web:3d7c66c93bf08e89f843f7"
STAGING_AUTH_DOMAIN = f"{STAGING_PROJECT}.firebaseapp.com"
STAGING_FUNCTIONS = f"https://us-central1-{STAGING_PROJECT}.cloudfunctions.net"


def is_browser_key(value):
    return isinstance(value, str) and bool(re.fullmatch(r"AIza[A-Za-z0-9_-]{35}", value))


def preview_module(selected_origin, *, gifts=False):
    from check_security_headers import https_origin

    try:
        origin = urlsplit(https_origin(selected_origin))
    except ValueError as error:
        raise SystemExit(str(error)) from error
    hostname = origin.hostname
    if (hostname == "mapletrailsoftware.com" or hostname.endswith(".mapletrailsoftware.com")
            or hostname.endswith(".localhost") or not re.search(r"\.[a-z][a-z0-9-]*$", hostname)):
        raise SystemExit("Choose a dedicated HTTPS preview hostname.")
    preview_origin = f"https://{hostname}"
    if origin.port not in (None, 443):
        preview_origin += f":{origin.port}"

    try:
        firebase = json.loads(os.environ.get(PREVIEW_FIREBASE, ""))
    except json.JSONDecodeError as error:
        raise SystemExit(f"Set {PREVIEW_FIREBASE} to the staging Firebase browser configuration.") from error
    if (not isinstance(firebase, dict) or firebase.get("projectId") != STAGING_PROJECT
            or firebase.get("authDomain") != STAGING_AUTH_DOMAIN
            or firebase.get("messagingSenderId") != STAGING_PROJECT_NUMBER
            or firebase.get("appId") != STAGING_WEB_APP_ID
            or not is_browser_key(firebase.get("apiKey"))):
        raise SystemExit("Preview Firebase configuration must match the Acadie staging web app.")
    site_key = os.environ.get(PREVIEW_APP_CHECK, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", site_key):
        raise SystemExit(f"Set {PREVIEW_APP_CHECK} to the staging reCAPTCHA Enterprise site key.")

    config = {
        "enabled": True,
        "preview": True,
        "giftEnabled": gifts,
        "firebase": {field: firebase[field] for field in ("apiKey", "authDomain", "projectId", "appId", "messagingSenderId")},
        "appCheckSiteKey": site_key,
        "apiBase": STAGING_FUNCTIONS,
    }
    return (f"export const billingConfig = Object.freeze(globalThis.location?.origin === {json.dumps(preview_origin)}\n"
            f"  ? {json.dumps(config, indent=2)}\n  : {{enabled: false}});\n")


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", required=True, type=Path, help="Path to the generated JavaScript module.")
    parser.add_argument("--preview-origin", help="Approved staging website HTTPS origin.")
    parser.add_argument("--preview-gifts", action="store_true",
                        help="Enable gift flows only for a staging preview with gift service available.")
    args = parser.parse_args()

    if args.preview_origin is not None:
        args.output.write_text(preview_module(args.preview_origin, gifts=args.preview_gifts), encoding="utf-8")
        return
    if args.preview_gifts:
        parser.error("--preview-gifts requires --preview-origin")
    if PREVIEW_FIREBASE in os.environ or PREVIEW_APP_CHECK in os.environ:
        raise SystemExit("Supply --preview-origin when using Acadie billing preview inputs.")

    key = os.environ.get("ACADIE_FIREBASE_WEB_API_KEY", "")
    if not is_browser_key(key):
        raise SystemExit("Set ACADIE_FIREBASE_WEB_API_KEY to the Acadie Firebase browser key.")

    scripts = Path(__file__).resolve().parent
    config = json.loads((scripts / "acadie-billing-config.json").read_text(encoding="utf-8"))
    config["firebase"]["apiKey"] = key
    config["giftEnabled"] = os.environ.get("ACADIE_GIFT_WEBSITE_ENABLED") == "true"
    module = f"export const billingConfig = Object.freeze({json.dumps(config, indent=2)});\n"
    args.output.write_text(module, encoding="utf-8")


if __name__ == "__main__":
    main()
