from email.message import Message
import unittest
from unittest.mock import patch

from check_security_headers import fetch_headers, https_origin, response_headers, verify_headers


BASE = (
    "default-src 'self'; base-uri 'none'; object-src 'none'; "
    "frame-ancestors 'none'; form-action 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
)
POLICY = BASE + "script-src 'self'; connect-src 'self'; frame-src 'none'"
PREVIEW_AUTH = "https://fixture-auth.example"
PREVIEW_FUNCTIONS = "https://fixture-functions.example"
PAYMENT_POLICY = (
    BASE + "script-src 'self' https://www.gstatic.com/firebasejs/ https://apis.google.com "
    "https://www.google.com/recaptcha/ https://www.gstatic.com/recaptcha/; "
    "connect-src 'self' https://identitytoolkit.googleapis.com https://securetoken.googleapis.com "
    f"https://firebaseappcheck.googleapis.com https://www.google.com/recaptcha/ {PREVIEW_FUNCTIONS}; "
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
        for route in ("/", "/acadie/", "/acadie/fr-CA/"):
            self.assertEqual(verify_headers(fixture(), route=route, **options), [])
            self.assertTrue(any("connect-src" in error for error in verify_headers(fixture(policy=PAYMENT_POLICY), route=route, **options)))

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


if __name__ == "__main__":
    unittest.main()
