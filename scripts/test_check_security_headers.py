from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from check_security_headers import (
    ROUTES, STATIC_ROUTES, fetch_headers, https_origin, main, response_headers, verify_headers,
)


BASE = (
    "default-src 'self'; base-uri 'none'; object-src 'none'; "
    "frame-ancestors 'none'; form-action 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
)
POLICY = BASE + "script-src 'self'; connect-src 'self'; frame-src 'none'"
PREVIEW_AUTH = "https://fixture-auth.example"
PREVIEW_FUNCTIONS = "https://fixture-functions.example"
EXCHANGE_PREFIX = "https://content-firebaseappcheck.googleapis.com/v1/projects/"
PAYMENT_POLICY = (
    BASE + "script-src 'self' https://www.gstatic.com/firebasejs/ https://apis.google.com "
    "https://www.google.com/recaptcha/ https://www.gstatic.com/recaptcha/; "
    "connect-src 'self' https://identitytoolkit.googleapis.com https://securetoken.googleapis.com "
    f"{EXCHANGE_PREFIX} https://www.google.com/recaptcha/ {PREVIEW_FUNCTIONS}; "
    f"frame-src {PREVIEW_AUTH} https://www.google.com/recaptcha/ https://recaptcha.google.com/recaptcha/"
)

def fixture(policy_name="Content-Security-Policy-Report-Only", policy=POLICY):
    headers = Message()
    headers["Strict-Transport-Security"] = "max-age=2592000"
    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    headers["X-Frame-Options"] = "DENY"
    headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    headers[policy_name] = policy
    return headers


class SecurityHeadersTest(unittest.TestCase):
    def test_reviewed_static_routes_cover_the_published_sitemap(self):
        site = Path(__file__).resolve().parent.parent
        sitemap = ET.parse(site / "sitemap.xml")
        locations = sitemap.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")
        published = {urlsplit(location.text).path for location in locations}
        in_scope = {route for route in published if not route.startswith("/ifneeded/")}
        self.assertEqual(set(STATIC_ROUTES), in_scope)
        self.assertEqual(len(ROUTES), len(set(ROUTES)))
        for route in ROUTES:
            with self.subTest(route=route):
                self.assertTrue((site / route.lstrip("/") / "index.html").is_file())

    def test_distinguishes_report_only_from_enforcement(self):
        self.assertEqual(verify_headers(fixture()), [])
        self.assertEqual(verify_headers(fixture("Content-Security-Policy"), enforce=True), [])
        self.assertIn("Expected one Content-Security-Policy policy", verify_headers(fixture(), enforce=True))
        both = fixture()
        both["Content-Security-Policy"] = POLICY
        self.assertIn("Report-only verification requires no enforcing CSP header", verify_headers(both))
        self.assertEqual(verify_headers(both, enforce=True), [])

    def test_detects_missing_protection(self):
        headers = Message()
        headers["Strict-Transport-Security"] = "max-age=3600"
        self.assertEqual(len(verify_headers(headers)), 8)

    def test_rejects_permissive_directives_and_script_sources(self):
        policy = POLICY.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
        policy += "; script-src-elem 'unsafe-inline'; script-src-attr *"
        errors = verify_headers(fixture(policy=policy))
        self.assertTrue(any("frame-ancestors" in error for error in errors))
        self.assertTrue(any("script-src-elem" in error for error in errors))
        self.assertTrue(any("script-src-attr" in error for error in errors))
        for directive, source in [("script-src", "https://other.example/"),
                                  ("connect-src", "https:"),
                                  ("frame-src", "https://other.example"),
                                  ("img-src", "data:")]:
            with self.subTest(directive=directive):
                weak = POLICY.replace(f"{directive} 'self'", f"{directive} 'self' {source}")
                if directive == "frame-src":
                    weak = POLICY.replace("frame-src 'none'", f"frame-src {source}")
                self.assertTrue(any(f"must set {directive}" in error for error in verify_headers(fixture(policy=weak))))

    def test_billing_and_gift_use_the_selected_environment_and_static_routes_remain_narrow(self):
        options = {"auth_origin": PREVIEW_AUTH, "functions_origin": PREVIEW_FUNCTIONS}
        for route in ("/acadie/plus/", "/acadie/fr-CA/plus/", "/acadie/plus/gift/", "/acadie/fr-CA/plus/gift/"):
            with self.subTest(route=route):
                self.assertEqual(verify_headers(fixture(policy=PAYMENT_POLICY), route=route, **options), [])
                wrong = PAYMENT_POLICY.replace(PREVIEW_FUNCTIONS, "https://different-functions.example")
                self.assertTrue(any("connect-src" in error for error in verify_headers(fixture(policy=wrong), route=route, **options)))
                wrong = PAYMENT_POLICY.replace(PREVIEW_AUTH, "https://different-auth.example")
                self.assertTrue(any("frame-src" in error for error in verify_headers(fixture(policy=wrong), route=route, **options)))
                self.assertTrue(any("script-src" in error for error in verify_headers(fixture(), route=route, **options)))
        for route in STATIC_ROUTES:
            self.assertEqual(verify_headers(fixture(), route=route, **options), [])
            self.assertTrue(any("connect-src" in error for error in verify_headers(fixture(policy=PAYMENT_POLICY), route=route, **options)))

    def test_app_check_exchange_requires_the_reviewed_sdk_path(self):
        for replacement in ("", "https://firebaseappcheck.googleapis.com", "https://*.googleapis.com",
                            "https://content-firebaseappcheck.googleapis.com"):
            with self.subTest(replacement=replacement):
                policy = PAYMENT_POLICY.replace(EXCHANGE_PREFIX, replacement)
                errors = verify_headers(fixture(policy=policy), route="/acadie/plus/",
                                        auth_origin=PREVIEW_AUTH, functions_origin=PREVIEW_FUNCTIONS)
                self.assertTrue(any("connect-src" in error for error in errors))

    def test_origin_rejects_ambiguous_or_sensitive_parts(self):
        self.assertEqual(https_origin("https://Preview.example:8443/"), "https://preview.example:8443")
        for origin in ("http://example.com", "https://good.example/path", "https://user:pw@example.com",
                       "https://example.com?token=x", "https://example.com#fragment", "https://bad..example/",
                       "https://example.com:0", "https://example.com:65536", "https://example.com\n"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                https_origin(origin)

    def test_fetch_uses_get_and_discards_the_body_without_following_redirects(self):
        with patch("check_security_headers.subprocess.run") as run:
            run.return_value.stdout = "HTTP/2 200 \n" + fixture().as_string() + "\n200"
            self.assertEqual(verify_headers(fetch_headers("curl", "https://fixture.example/")), [])
        arguments = run.call_args.args[0]
        self.assertEqual(arguments[:2], ["curl", "--disable"])
        self.assertEqual(arguments[arguments.index("--output") + 1], "/dev/null")
        self.assertNotIn("--head", arguments)
        self.assertNotIn("--location", arguments)

    def test_parses_a_response_and_rejects_redirects(self):
        output = "HTTP/2 200 \n" + fixture().as_string() + "\n200"
        self.assertEqual(verify_headers(response_headers(output)), [])
        with self.assertRaisesRegex(ValueError, "HTTP 301"):
            response_headers("HTTP/2 301\nLocation: https://other.example/\n\n301")

    def test_rejects_duplicate_policies_and_directives(self):
        headers = fixture()
        headers["Content-Security-Policy-Report-Only"] = POLICY
        headers["X-Frame-Options"] = "SAMEORIGIN"
        errors = verify_headers(headers)
        self.assertIn("Expected one Content-Security-Policy-Report-Only policy", errors)
        self.assertIn("X-Frame-Options must be DENY", errors)
        headers.replace_header("Permissions-Policy", "camera=*, camera=(), microphone=(), geolocation=()")
        self.assertIn("Permissions-Policy must disable camera", verify_headers(headers))
        errors = verify_headers(fixture(policy=POLICY + "; script-src https:"))
        self.assertTrue(any("duplicate script-src" in error for error in errors))


class RenderPreviewPlanTest(unittest.TestCase):
    def run_plan(self, origin="https://preview.example", auth=PREVIEW_AUTH,
                 functions=PREVIEW_FUNCTIONS, extra=()):
        argv = ["check_security_headers.py", origin, "--render-preview-plan", *extra]
        if auth is not None:
            argv.extend(("--firebase-auth-origin", auth))
        if functions is not None:
            argv.extend(("--firebase-functions-origin", functions))
        output, errors = StringIO(), StringIO()
        with (patch("sys.argv", argv), redirect_stdout(output), redirect_stderr(errors),
              patch("check_security_headers.shutil.which", side_effect=AssertionError("plan must be offline"))):
            try:
                status = main()
            except SystemExit as error:
                status = error.code
        return status, output.getvalue(), errors.getvalue()

    def test_exact_render_rules_round_trip_through_the_header_verifier(self):
        status, output, errors = self.run_plan(origin="https://Preview.example:8443/")
        self.assertEqual((status, errors), (0, ""))
        plan = json.loads(output)
        self.assertEqual(set(plan), {"previewOrigin", "headers"})
        self.assertEqual(plan["previewOrigin"], "https://preview.example:8443")
        self.assertEqual({entry["path"] for entry in plan["headers"]}, set(ROUTES))
        for route in ROUTES:
            entries = [entry for entry in plan["headers"] if entry["path"] == route]
            self.assertEqual(len(entries), 4)
            self.assertEqual({entry["name"] for entry in entries}, {
                "Content-Security-Policy-Report-Only", "Permissions-Policy", "Referrer-Policy", "X-Frame-Options",
            })
            headers = Message()
            headers["Strict-Transport-Security"] = "max-age=2592000"
            headers["X-Content-Type-Options"] = "nosniff"
            for entry in entries:
                self.assertEqual(set(entry), {"name", "path", "value"})
                headers[entry["name"]] = entry["value"]
            expected = PAYMENT_POLICY if "/plus/" in route else POLICY
            self.assertEqual(headers["Content-Security-Policy-Report-Only"], expected)
            self.assertEqual(verify_headers(headers, route=route, auth_origin=PREVIEW_AUTH,
                                            functions_origin=PREVIEW_FUNCTIONS), [])

    def test_preview_plan_rejects_production_hosts_enforcement_and_implicit_origins(self):
        cases = (
            ({"origin": "https://mapletrailsoftware.com"}, "dedicated HTTPS preview hostname"),
            ({"origin": "https://preview.mapletrailsoftware.com"}, "dedicated HTTPS preview hostname"),
            ({"origin": "https://127.0.0.1"}, "dedicated HTTPS preview hostname"),
            ({"auth": "https://acadie-19d53.firebaseapp.com:443"}, "staging Firebase origins"),
            ({"functions": "https://us-central1-acadie-19d53.cloudfunctions.net"}, "staging Firebase origins"),
            ({"extra": ("--enforce",)}, "uses report-only CSP"),
            ({"auth": None, "functions": None}, "Supply both approved Firebase"),
        )
        for inputs, message in cases:
            with self.subTest(inputs=inputs):
                status, output, errors = self.run_plan(**inputs)
                self.assertEqual((status, output), (2, ""))
                self.assertIn(message, errors)


if __name__ == "__main__":
    unittest.main()
