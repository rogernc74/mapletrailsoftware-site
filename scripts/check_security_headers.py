#!/usr/bin/env python3
"""Check the headers on the public site or a hosted preview."""

import argparse
import json
from email.parser import Parser
from email.policy import HTTP
import re
import shutil
import subprocess
from urllib.parse import urlsplit


STATIC_ROUTES = (
    "/",
    "/acadie/",
    "/acadie/account-deletion/",
    "/acadie/fr-CA/",
    "/acadie/fr-CA/account-deletion/",
    "/acadie/fr-CA/privacy/",
    "/acadie/fr-CA/release-notes/",
    "/acadie/fr-CA/terms/",
    "/acadie/privacy/",
    "/acadie/release-notes/",
    "/acadie/terms/",
    "/habitwallet/",
    "/habitwallet/privacy/",
    "/habitwallet/support/",
    "/momentsaway/",
    "/momentslater/",
    "/privacy/",
    "/support/",
)

PAYMENT_ROUTES = (
    "/acadie/plus/",
    "/acadie/fr-CA/plus/",
    "/acadie/plus/gift/",
    "/acadie/fr-CA/plus/gift/",
)

ROUTES = STATIC_ROUTES + PAYMENT_ROUTES

PRODUCTION_ORIGIN = "https://mapletrailsoftware.com"
PRODUCTION_AUTH_ORIGIN = "https://acadie-19d53.firebaseapp.com"
PRODUCTION_FUNCTIONS_ORIGIN = "https://us-central1-acadie-19d53.cloudfunctions.net"

COMMON_CSP = {
    "default-src": ("'self'",),
    "base-uri": ("'none'",),
    "object-src": ("'none'",),
    "frame-ancestors": ("'none'",),
    "form-action": ("'self'",),
    "style-src": ("'self'",),
    "img-src": ("'self'",),
    "font-src": ("'self'",),
}

PREVIEW_SECURITY_HEADERS = {
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
}
DENIED_PERMISSIONS = ("camera", "microphone", "geolocation")



def https_origin(value):
    if not re.fullmatch(r"https://[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?(?::[0-9]+)?/?", value):
        raise ValueError("Supply an HTTPS origin without a path, credentials, query, or fragment")
    origin = urlsplit(value)
    if origin.port == 0 or origin.hostname is None or not all(
        re.fullmatch(r"(?!-)[a-z0-9-]{1,63}(?<!-)", label) for label in origin.hostname.split(".")
    ):
        raise ValueError("Supply a valid HTTPS hostname and optional port")
    return f"https://{origin.netloc.lower()}"


def reviewed_csp(route, *, auth_origin=None, functions_origin=None):
    if route not in ROUTES:
        raise ValueError("Route is outside the reviewed website scope")
    if route not in PAYMENT_ROUTES:
        return {**COMMON_CSP, "script-src": ("'self'",), "connect-src": ("'self'",), "frame-src": ("'none'",)}
    if auth_origin is None or functions_origin is None:
        raise ValueError("Supply both approved Firebase Auth and Functions origins for payment routes")
    return {
        **COMMON_CSP,
        "script-src": ("'self'", "https://www.gstatic.com/firebasejs/", "https://apis.google.com",
                       "https://www.google.com/recaptcha/", "https://www.gstatic.com/recaptcha/"),
        "connect-src": ("'self'", "https://identitytoolkit.googleapis.com", "https://securetoken.googleapis.com",
                        "https://content-firebaseappcheck.googleapis.com/v1/projects/", "https://www.google.com/recaptcha/",
                        functions_origin),
        "frame-src": (auth_origin, "https://www.google.com/recaptcha/", "https://recaptcha.google.com/recaptcha/"),
    }


def render_preview_plan(origin, *, auth_origin, functions_origin):
    hostname = urlsplit(origin).hostname
    production_domain = urlsplit(PRODUCTION_ORIGIN).hostname
    if (hostname == production_domain or hostname.endswith("." + production_domain)
            or hostname.endswith(".localhost") or not re.search(r"\.[a-z][a-z0-9-]*$", hostname)):
        raise ValueError("Choose a dedicated HTTPS preview hostname")
    production_firebase = {
        urlsplit(PRODUCTION_AUTH_ORIGIN).hostname,
        urlsplit(PRODUCTION_FUNCTIONS_ORIGIN).hostname,
    }
    if production_firebase & {urlsplit(auth_origin).hostname, urlsplit(functions_origin).hostname}:
        raise ValueError("Supply the approved staging Firebase origins for the Render preview")

    permissions = ", ".join(f"{name}=()" for name in DENIED_PERMISSIONS)
    rules = []
    for route in ROUTES:
        profile = reviewed_csp(route, auth_origin=auth_origin, functions_origin=functions_origin)
        policy = "; ".join(f"{name} {' '.join(sources)}" for name, sources in profile.items())
        headers = {
            **PREVIEW_SECURITY_HEADERS,
            "Permissions-Policy": permissions,
            "Content-Security-Policy-Report-Only": policy,
        }
        rules.extend({"path": route, "name": name, "value": value} for name, value in headers.items())
    return {"previewOrigin": origin, "headers": rules}


def verify_headers(headers, *, route="/", auth_origin=None, functions_origin=None, enforce=False):
    problems = []
    expected = {"X-Content-Type-Options": "nosniff", **PREVIEW_SECURITY_HEADERS}
    for name, value in expected.items():
        values = headers.get_all(name, [])
        if len(values) != 1 or values[0].strip().lower() != value.lower():
            problems.append(f"{name} must be {value}")

    hsts = headers.get_all("Strict-Transport-Security", [])
    max_ages = [
        re.fullmatch(r"max-age\s*=\s*(\d+)", part.strip(), re.IGNORECASE)
        for header in hsts for part in header.split(";")
        if part.strip().lower().startswith("max-age")
    ]
    if len(hsts) != 1 or len(max_ages) != 1 or not max_ages[0] or int(max_ages[0][1]) < 2_592_000:
        problems.append("Strict-Transport-Security must retain at least 30 days")

    permissions = headers.get_all("Permissions-Policy", [])
    features = [part.strip().partition("=") for header in permissions for part in header.split(",")]
    for name in DENIED_PERMISSIONS:
        settings = [value.strip() for feature, separator, value in features if separator and feature.strip().lower() == name]
        if len(permissions) != 1 or settings != ["()"]:
            problems.append(f"Permissions-Policy must disable {name}")

    csp_name = "Content-Security-Policy" if enforce else "Content-Security-Policy-Report-Only"
    if not enforce and headers.get_all("Content-Security-Policy", []):
        problems.append("Report-only verification requires no enforcing CSP header")
    policies = headers.get_all(csp_name, [])
    if len(policies) != 1 or not policies[0].strip() or "," in policies[0]:
        return [*problems, f"Expected one {csp_name} policy"]

    directives = {}
    for directive in policies[0].split(";"):
        fields = directive.split()
        if fields:
            name, *sources = fields
            name = name.lower()
            if name in directives:
                problems.append(f"{csp_name} has a duplicate {name} directive")
            else:
                directives[name] = sources
    profile = reviewed_csp(route, auth_origin=auth_origin, functions_origin=functions_origin)
    for name, sources in profile.items():
        if set(directives.get(name, [])) != set(sources):
            problems.append(f"{csp_name} must set {name} to {' '.join(sources)}")
    for name in sorted(directives.keys() - profile.keys()):
        problems.append(f"{csp_name} has an unreviewed {name} directive")
    return problems

def response_headers(output):
    head, _, status = output.rstrip().rpartition("\n")
    if status != "200":
        detail = f"HTTP {status}" if re.fullmatch(r"[1-5][0-9]{2}", status) else "an invalid response"
        raise ValueError(f"Expected HTTP 200, got {detail}")
    final_block = head.rstrip().split("\n\n")[-1]
    status_line, _, header_lines = final_block.partition("\n")
    if not re.fullmatch(r"HTTP/[^ ]+ 200(?: .*)?", status_line):
        raise ValueError("Missing HTTP 200 header block")
    return Parser(policy=HTTP).parsestr(header_lines)


def fetch_headers(curl, url):
    result = subprocess.run(
        [curl, "--disable", "--silent", "--show-error", "--max-time", "15", "--max-filesize", "2097152",
         "--proto", "=https", "--suppress-connect-headers", "--dump-header", "-", "--output", "/dev/null",
         "--write-out", "\n%{http_code}", url],
        capture_output=True, text=True, check=True, timeout=16,
    )
    return response_headers(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="HTTPS origin of the public site or hosted preview")
    parser.add_argument("--firebase-auth-origin", help="Approved Firebase Auth origin for the environment")
    parser.add_argument("--firebase-functions-origin", help="Approved Firebase Functions origin for the environment")
    parser.add_argument("--enforce", action="store_true", help="Require enforcing CSP instead of report-only CSP")
    parser.add_argument("--render-preview-plan", action="store_true",
                        help="Print a report-only Render preview header plan as JSON without network access")
    args = parser.parse_args()
    try:
        origin = https_origin(args.origin)
        if args.firebase_auth_origin is not None and args.firebase_functions_origin is not None:
            auth_origin = https_origin(args.firebase_auth_origin)
            functions_origin = https_origin(args.firebase_functions_origin)
        elif args.firebase_auth_origin is None and args.firebase_functions_origin is None and origin == PRODUCTION_ORIGIN:
            auth_origin = PRODUCTION_AUTH_ORIGIN
            functions_origin = PRODUCTION_FUNCTIONS_ORIGIN
        else:
            raise ValueError("Supply both approved Firebase Auth and Functions origins for a preview")
        if args.render_preview_plan:
            if args.enforce:
                raise ValueError("The Render preview plan uses report-only CSP")
            plan = render_preview_plan(origin, auth_origin=auth_origin, functions_origin=functions_origin)
            print(json.dumps(plan, indent=2))
            return 0
    except ValueError as error:
        parser.error(str(error))

    curl = shutil.which("curl")
    if curl is None:
        parser.error("curl is required to read HTTPS response headers")

    failed = False
    for route in ROUTES:
        try:
            headers = fetch_headers(curl, origin + route)
            problems = verify_headers(headers, route=route, auth_origin=auth_origin,
                                      functions_origin=functions_origin, enforce=args.enforce)
        except ValueError as error:
            problems = [str(error)]
        except subprocess.CalledProcessError as error:
            problems = [f"HTTPS request failed (curl status {error.returncode})"]
        except (OSError, subprocess.TimeoutExpired) as error:
            problems = [f"HTTPS request failed ({type(error).__name__})"]

        if problems:
            failed = True
            print(f"{route} — " + ". ".join(problems))
        else:
            print(f"{route} — passed")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
