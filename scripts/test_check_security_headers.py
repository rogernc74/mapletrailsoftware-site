from email.message import Message
import unittest

from check_security_headers import response_headers, verify_headers


POLICY = (
    "default-src 'self'; base-uri 'none'; object-src 'none'; "
    "frame-ancestors 'none'; form-action 'self'; script-src 'self' https://www.gstatic.com/firebasejs/"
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
