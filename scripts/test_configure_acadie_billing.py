import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "configure-acadie-billing.py"
FIREBASE_ENV = "ACADIE_BILLING_PREVIEW_FIREBASE_JSON"
APP_CHECK_ENV = "ACADIE_BILLING_PREVIEW_APP_CHECK_SITE_KEY"
PREVIEW = "https://preview.acadie.example"
FUNCTIONS = "https://us-central1-acadie-staging.cloudfunctions.net"
FAKE_API_KEY = "AIza" + "F" * 35
FIXTURE = {
    "apiKey": FAKE_API_KEY, "projectId": "acadie-staging", "authDomain": "acadie-staging.firebaseapp.com",
    "appId": "1:472413034582:web:3d7c66c93bf08e89f843f7", "messagingSenderId": "472413034582",
}


class ConfigureAcadieBillingTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.output = self.directory / "billing-config.js"
        (self.directory / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        shutil.copyfile(ROOT / "acadie" / "gift-config.js", self.directory / "gift-config.js")

    def generate(self, *, origin=None, settings=None, preview_gifts=False):
        command = [sys.executable, str(SCRIPT), "--output", str(self.output)]
        if origin is not None:
            command += ["--preview-origin", origin]
        if preview_gifts:
            command.append("--preview-gifts")
        return subprocess.run(command, env={"PATH": os.defpath, **(settings or {})},
                              capture_output=True, text=True, timeout=10, check=False)

    def preview(self, *, origin=PREVIEW, firebase=FIXTURE, app_check="R" * 40, gifts=False):
        return self.generate(origin=origin, settings={FIREBASE_ENV: json.dumps(firebase), APP_CHECK_ENV: app_check},
                             preview_gifts=gifts)

    def read_modules(self, origin):
        expression = """
const {billingConfig} = await import('./billing-config.js');
const {giftConfig} = await import('./gift-config.js');
console.log(JSON.stringify({billing: billingConfig.enabled, gifts: giftConfig.enabled,
  project: billingConfig.firebase?.projectId, auth: billingConfig.firebase?.authDomain,
  plus: billingConfig.apiBase, gift: giftConfig.apiURL, preview: billingConfig.preview, giftPreview: giftConfig.preview}));
"""
        result = subprocess.run(["node", "--input-type=module", "-e", "globalThis.location = {origin: process.argv[1]};" + expression, origin],
                                cwd=self.directory, capture_output=True, text=True, timeout=10, check=True)
        return json.loads(result.stdout)

    def test_default_generation_preserves_the_production_module_and_gift_flag(self):
        for state in ("true", "false"):
            with self.subTest(state=state):
                result = self.generate(settings={"ACADIE_FIREBASE_WEB_API_KEY": FAKE_API_KEY, "ACADIE_GIFT_WEBSITE_ENABLED": state})
                self.assertEqual(result.returncode, 0, result.stderr)
                previous = json.loads((ROOT / "scripts" / "acadie-billing-config.json").read_text(encoding="utf-8"))
                previous["firebase"]["apiKey"] = FAKE_API_KEY
                previous["giftEnabled"] = state == "true"
                self.assertEqual(self.output.read_text(encoding="utf-8"),
                                 f"export const billingConfig = Object.freeze({json.dumps(previous, indent=2)});\n")
                values = self.read_modules("https://mapletrailsoftware.com")
                self.assertEqual(values["project"], "acadie-19d53")
                self.assertEqual(values["gifts"], state == "true")
                if state == "true":
                    self.assertEqual(values["gift"], previous["apiBase"] + "/acadieGiftWebsite")

    def test_preview_defaults_to_plus_only_even_with_production_gifts_enabled(self):
        for extra in ({}, {"ACADIE_GIFT_WEBSITE_ENABLED": "true"}):
            with self.subTest(settings=extra):
                result = self.generate(origin=PREVIEW, settings={
                    FIREBASE_ENV: json.dumps(FIXTURE), APP_CHECK_ENV: "R" * 40, **extra,
                })
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.read_modules(PREVIEW), {
                    "billing": True, "gifts": False, "project": "acadie-staging", "preview": True,
                    "plus": FUNCTIONS, "auth": "acadie-staging.firebaseapp.com",
                })
                self.assertEqual(self.read_modules(PREVIEW + ":8443"), {"billing": False, "gifts": False})

    def test_preview_gifts_option_rejects_production_without_overwriting_output(self):
        self.output.write_text("unchanged", encoding="utf-8")
        result = self.generate(preview_gifts=True, settings={"ACADIE_FIREBASE_WEB_API_KEY": FAKE_API_KEY})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "unchanged")

    def test_preview_routes_plus_and_gift_only_on_its_exact_https_origin(self):
        result = self.preview(origin="https://Preview.Acadie.Example:443/", gifts=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_modules(PREVIEW), {
            "billing": True, "gifts": True, "project": "acadie-staging", "auth": "acadie-staging.firebaseapp.com",
            "plus": FUNCTIONS, "gift": FUNCTIONS + "/acadieGiftWebsite", "preview": True, "giftPreview": True,
        })
        for origin in ("https://mapletrailsoftware.com", PREVIEW + ":8443", PREVIEW + ".other.example", PREVIEW.replace("https", "http")):
            with self.subTest(origin=origin):
                self.assertEqual(self.read_modules(origin), {"billing": False, "gifts": False})

    def test_preview_inputs_do_not_fall_back_to_production(self):
        self.output.write_text("previous fixture module\n", encoding="utf-8")
        prod = {"ACADIE_FIREBASE_WEB_API_KEY": FAKE_API_KEY}
        attempts = [self.generate(settings={**prod, FIREBASE_ENV: json.dumps(FIXTURE)}),
                    self.generate(origin=PREVIEW, settings=prod),
                    self.generate(origin=PREVIEW, settings={FIREBASE_ENV: '{', APP_CHECK_ENV: 'R' * 40}),
                    self.preview(app_check="invalid")]
        for changed in ({"projectId": "acadie-19d53"}, {"appId": "1:503964179507:web:1234abcd"},
                        {"appId": "1:472413034582:android:1234abcd"}, {"appId": "1:472413034582:web:1234abcd"}, {"authDomain": "acadie-19d53.firebaseapp.com"},
                        {"messagingSenderId": "503964179507"}, {"apiKey": "invalid"}):
            attempts.append(self.preview(firebase={**FIXTURE, **changed}))
        self.assertTrue(all(result.returncode != 0 for result in attempts))
        self.assertTrue(all(FAKE_API_KEY not in result.stderr for result in attempts))
        self.assertEqual(self.output.read_text(encoding="utf-8"), "previous fixture module\n")

    def test_invalid_or_production_origins_are_rejected_before_writing(self):
        for origin in ("https://mapletrailsoftware.com", "https://WWW.mapletrailsoftware.com:443/",
                       "https://preview.mapletrailsoftware.com", "http://preview.acadie.example",
                       "https://preview.acadie.example/plus", "https://preview.acadie.example/?key=fixture", "https://localhost",
                       "https://127.0.0.1", "https://x.localhost", "https://user@preview.acadie.example"):
            with self.subTest(origin=origin):
                self.assertNotEqual(self.preview(origin=origin).returncode, 0)
                self.assertFalse(self.output.exists())

    def test_gift_rejects_a_mixed_origin_or_project(self):
        for preview, project, endpoint in ((True, "acadie-19d53", FUNCTIONS),
                                           (True, "acadie-staging", "https://us-central1-acadie-19d53.cloudfunctions.net"),
                                           (False, "acadie-staging", FUNCTIONS)):
            with self.subTest(preview=preview, project=project, endpoint=endpoint):
                config = {"enabled": True, "giftEnabled": True, "preview": preview, "firebase": {"projectId": project},
                          "apiBase": endpoint, "appCheckSiteKey": "synthetic-site-key"}
                self.output.write_text(f"export const billingConfig = {json.dumps(config)};\n", encoding="utf-8")
                self.assertEqual(self.read_modules(PREVIEW)["gifts"], False)


if __name__ == "__main__":
    unittest.main()
