#!/usr/bin/env python3
"""Check the headers on the public site or a hosted preview."""

import argparse
from email.parser import Parser
from email.policy import HTTP
import re
import shutil
import subprocess
from urllib.parse import urlsplit


ROUTES = (
    "/",
    "/acadie/",
    "/acadie/fr-CA/",
    "/acadie/plus/",
    "/acadie/fr-CA/plus/",
    "/acadie/plus/gift/",
    "/acadie/fr-CA/plus/gift/",
)

BASE_CSP = {
    "default-src": ["'self'"],
    "base-uri": ["'none'"],
    "object-src": ["'none'"],
    "frame-ancestors": ["'none'"],
    "form-action": ["'self'"],
}

UNSAFE_SCRIPT_SOURCES = {"'unsafe-inline'", "'unsafe-eval'", "'wasm-unsafe-eval'"}


def verify_headers(headers, *, enforce=False):
    problems = []
    expected = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "X-Frame-Options": "DENY",
    }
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
    for name in ("camera", "microphone", "geolocation"):
        settings = [value.strip() for feature, separator, value in features if separator and feature.strip().lower() == name]
        if len(permissions) != 1 or settings != ["()"]:
            problems.append(f"Permissions-Policy must disable {name}")

    csp_name = "Content-Security-Policy" if enforce else "Content-Security-Policy-Report-Only"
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
    for name, sources in BASE_CSP.items():
        if directives.get(name) != sources:
            problems.append(f"{csp_name} must set {name} to {' '.join(sources)}")
    for name in ("script-src", "script-src-attr", "script-src-elem"):
        for source in directives.get(name, []):
            value = source.lower()
            if (value in UNSAFE_SCRIPT_SOURCES or "*" in value or re.fullmatch(r"[a-z][a-z0-9+.-]*:", value)
                    or value.startswith("http://")):
                problems.append(f"{csp_name} has an unsafe source in {name}")
                break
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="HTTPS origin of the public site or hosted preview")
    parser.add_argument("--enforce", action="store_true", help="Require enforcing CSP instead of report-only CSP")
    args = parser.parse_args()
    origin = urlsplit(args.origin)
    if (origin.scheme != "https" or not origin.hostname or origin.username is not None
            or origin.password is not None or origin.path not in ("", "/") or origin.query or origin.fragment):
        parser.error("Supply an HTTPS origin without a path, credentials, query, or fragment")

    curl = shutil.which("curl")
    if curl is None:
        parser.error("curl is required to read HTTPS response headers")

    failed = False
    for route in ROUTES:
        url = f"{origin.scheme}://{origin.netloc}{route}"
        try:
            result = subprocess.run(
                [curl, "--disable", "--head", "--silent", "--show-error", "--max-time", "15",
                 "--proto", "=https", "--suppress-connect-headers", "--write-out", "\n%{http_code}", url],
                capture_output=True, text=True, check=True, timeout=16,
            )
            problems = verify_headers(response_headers(result.stdout), enforce=args.enforce)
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
