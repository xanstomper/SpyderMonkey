"""Proof engine + identity matrix + lab bench — local fixtures only.

Every test runs against the in-repo lab app on localhost. No external
network, no real targets.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import identity_matrix as im  # noqa: E402
import lab_bench as lb  # noqa: E402
import proof_engine as pe  # noqa: E402


class LabCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lab = lb.Lab().__enter__()
        cls.base = cls.lab.base

    @classmethod
    def tearDownClass(cls):
        cls.lab.__exit__()


class ProofEngineTests(LabCase):
    def spec(self, spec_id):
        for spec, expected in lb.ground_truth_specs(self.base):
            if spec["id"] == spec_id:
                return spec, expected
        raise KeyError(spec_id)

    def test_every_oracle_confirms_vuln_and_disproves_twin(self):
        for spec, expected in lb.ground_truth_specs(self.base):
            with self.subTest(spec=spec["id"]):
                result = pe.run_spec(spec)
                self.assertEqual(result["verdict"], expected, result["reason"])
                self.assertEqual(len(result["replays"]), 2)

    def test_scope_refusal_sends_no_request(self):
        spec = {"id": "x", "class": "idor", "target": "https://example.com",
                "baseline": {"url": "https://example.com/api/users/1"},
                "attack": {"url": "https://example.com/api/users/2"},
                "oracle": {"expect_fields": ["a@b.c"]}}
        with tempfile.TemporaryDirectory() as td:
            os.environ["SPYDERMONKEY_HOME"] = td
            os.environ.pop("SPYDERMONKEY_SCOPE", None)
            try:
                result = pe.run_spec(spec)
            finally:
                os.environ.pop("SPYDERMONKEY_HOME", None)
        self.assertEqual(result["verdict"], "REFUSED")
        self.assertEqual(result["replays"], [])

    def test_unknown_class_inconclusive(self):
        result = pe.run_spec({"id": "x", "class": "nope", "target": self.base})
        self.assertEqual(result["verdict"], "INCONCLUSIVE")

    def test_bundle_verify_and_tamper(self):
        spec, _ = self.spec("lab-idor")
        bundle = pe.run_spec(spec)
        self.assertTrue(pe.verify_bundle(bundle)["ok"])
        bundle["replays"][0]["reason"] = "tampered"
        self.assertFalse(pe.verify_bundle(bundle)["ok"])

    def test_evidence_has_hashes_and_redacted_curl(self):
        spec, _ = self.spec("lab-idor")
        bundle = pe.run_spec(spec)
        ev = bundle["replays"][0]["attack"]
        self.assertEqual(len(ev["body_sha256"]), 64)
        self.assertIn("<redacted>", ev["request"]["curl"])
        self.assertNotIn("alice-token", json.dumps(bundle))


class IdentityMatrixTests(LabCase):
    def identities(self):
        idents = {}
        for name, rank in (("alice", 1), ("bob", 1), ("admin", 2)):
            ident = {"rank": rank, "headers": {},
                     "login": {"url": f"{self.base}/login",
                               "data": f"user={name}&pass={name}-pass"},
                     "whoami": {"url": f"{self.base}/whoami", "expect": name},
                     "markers": [name, f"{name}@lab.example"]}
            im.login_capture(ident)
            idents[name] = ident
        return idents

    def test_login_capture_and_health(self):
        idents = self.identities()
        for name, ident in idents.items():
            self.assertIn("Cookie", ident["headers"])
            self.assertTrue(im.check_identity(name, ident)["ok"])

    def test_bola_caught_patched_cleared(self):
        result = im.run_matrix(
            [{"method": "GET", "url": f"{self.base}/api/users/2", "headers": {}},
             {"method": "GET", "url": f"{self.base}/api/users-safe/2", "headers": {}}],
            self.identities())
        bola = [a for a in result["anomalies"] if a["actor"] == "alice"
                and a["url"].endswith("/api/users/2")]
        self.assertTrue(bola)
        self.assertFalse([a for a in result["anomalies"]
                          if "users-safe" in a["url"]])
        self.assertFalse([a for a in result["anomalies"]
                          if a["actor"] in ("bob", "admin")])

    def test_unauthenticated_exposure_flagged(self):
        result = im.run_matrix(
            [{"method": "GET", "url": f"{self.base}/debug", "headers": {}}],
            self.identities())
        self.assertTrue([a for a in result["anomalies"]
                         if a["type"] == "unauthenticated-data-exposure"])

    def test_scope_refusal(self):
        result = im.run_matrix(
            [{"method": "GET", "url": "https://example.com/api/users/2",
              "headers": {}}], self.identities())
        self.assertEqual(result["verdict"], "REFUSED")

    def test_har_import_strips_auth_and_statics(self):
        har = {"log": {"entries": [
            {"request": {"method": "GET", "url": f"{self.base}/api/users/2",
                         "headers": [{"name": "Cookie", "value": "session=x"},
                                     {"name": "Accept", "value": "application/json"}]}},
            {"request": {"method": "GET", "url": f"{self.base}/style.css",
                         "headers": []}},
            {"request": {"method": "GET", "url": f"{self.base}/api/users/2",
                         "headers": []}},
        ]}}
        reqs = im.parse_har(json.dumps(har))
        self.assertEqual(len(reqs), 1)
        self.assertNotIn("Cookie", reqs[0]["headers"])

    def test_store_chmod_600(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "identities.json"
            im.save_store({"identities": {}}, path)
            self.assertEqual(oct(path.stat().st_mode)[-3:], "600")


class LabBenchTests(unittest.TestCase):
    def test_bench_passes_ground_truth(self):
        card = lb.run_bench()
        self.assertEqual(card["verdict"], "PASS", card["failures"])
        self.assertEqual(card["scores"]["overall"]["precision"], 1.0)
        self.assertEqual(card["scores"]["overall"]["recall"], 1.0)
        self.assertTrue(card["identity"]["bola_caught"])
        self.assertEqual(card["identity"]["false_positives"], [])

    def test_score_math(self):
        results = [
            {"class": "idor", "expected": "CONFIRMED", "verdict": "CONFIRMED"},
            {"class": "idor", "expected": "DISPROVEN", "verdict": "CONFIRMED"},
            {"class": "xss", "expected": "CONFIRMED", "verdict": "DISPROVEN"},
            {"class": "xss", "expected": "DISPROVEN", "verdict": "DISPROVEN"},
        ]
        s = lb.score(results)
        self.assertEqual(s["overall"]["tp"], 1)
        self.assertEqual(s["overall"]["fp"], 1)
        self.assertEqual(s["overall"]["fn"], 1)
        self.assertEqual(s["overall"]["tn"], 1)
        self.assertEqual(s["overall"]["precision"], 0.5)
        self.assertEqual(s["overall"]["recall"], 0.5)

    def test_baseline_regression_fails(self):
        with tempfile.TemporaryDirectory() as td:
            bp = Path(td) / "baseline.json"
            card = lb.run_bench(str(bp), write_baseline=True)
            self.assertEqual(card["verdict"], "PASS")
            data = json.loads(bp.read_text())
            data["overall"]["precision"] = 1.1  # impossible bar = regression
            bp.write_text(json.dumps(data))
            card2 = lb.run_bench(str(bp))
            self.assertEqual(card2["verdict"], "FAIL")
            self.assertTrue(card2["baseline"]["regressed"])


if __name__ == "__main__":
    unittest.main()


class FossilCoverageHuntTests(LabCase):
    def test_fossil_hunter_finds_planted_and_clears_safe(self):
        import fossil_hunter as fh
        found = fh.hunt_base(self.base + "/fossil")
        types = {f["type"] for f in found["findings"]}
        self.assertIn("env-file", types)
        self.assertIn("phpmyadmin", types)
        self.assertIn("directory-listing", types)
        safe = fh.hunt_base(self.base + "/fossil-safe")
        self.assertEqual(safe["findings"], [])

    def test_takeover_classification(self):
        import fossil_hunter as fh
        hit = fh.classify_takeover(
            "old.example.github.io",
            "There isn't a GitHub Pages site here.")
        self.assertTrue(hit["candidate"])
        claimed = fh.classify_takeover("old.example.github.io", "<html>real site</html>")
        self.assertFalse(claimed["candidate"])
        self.assertIsNone(fh.classify_takeover("example.com", "anything"))

    def test_legacy_fingerprint(self):
        import fossil_hunter as fh
        hits = fh.fingerprint_legacy(
            {"server": "Apache/2.2.15", "x-powered-by": "PHP/5.4.16"}, "")
        self.assertEqual({h["tech"] for h in hits}, {"apache", "php"})

    def test_fossil_scope_refusal(self):
        import fossil_hunter as fh
        with tempfile.TemporaryDirectory() as td:
            os.environ["SPYDERMONKEY_HOME"] = td
            try:
                result = fh.hunt_domain("example.com")
            finally:
                os.environ.pop("SPYDERMONKEY_HOME", None)
        self.assertEqual(result["verdict"], "REFUSED")

    def test_coverage_and_report_confirmed_only(self):
        import coverage_report as cr
        state = {"target": self.base, "endpoints": [self.base + "/a"],
                 "identities": ["alice"],
                 "proof_bundles": [
                     {"id": "F1", "class": "idor", "verdict": "CONFIRMED",
                      "target": self.base, "reason": "foreign object",
                      "bundle_sha256": "b" * 64,
                      "spec": {"attack": {"url": self.base + "/a"}},
                      "replays": [{"attack": {"body_sha256": "a" * 64,
                                              "request": {"curl": "curl x"}}}]},
                     {"id": "F2", "class": "xss", "verdict": "INCONCLUSIVE",
                      "target": self.base, "reason": "maybe",
                      "spec": {"attack": {"url": self.base + "/b"}},
                      "replays": []}]}
        report = cr.build_report(state)
        self.assertEqual([f["id"] for f in report["findings"]], ["F1"])
        self.assertEqual(report["internal_appendix_unproven"][0]["id"], "F2")
        self.assertIn("sqli", report["coverage"]["classes_untested"])
        md = cr.report_markdown(report)
        self.assertIn("Coverage map", md)
        self.assertIn("Remediation", md)

    def test_hunt_pipeline_end_to_end_and_resume(self):
        import hunt_pipeline as hp
        with tempfile.TemporaryDirectory() as td:
            os.environ["SPYDERMONKEY_HOME"] = td
            try:
                store = {"identities": {}}
                for name, rank in (("alice", 1), ("bob", 1), ("admin", 2)):
                    ident = {"rank": rank, "headers": {},
                             "login": {"url": self.base + "/login",
                                       "data": f"user={name}&pass={name}-pass"},
                             "whoami": {"url": self.base + "/whoami",
                                        "expect": name},
                             "markers": [name, f"{name}@lab.example"]}
                    im.login_capture(ident)
                    store["identities"][name] = ident
                im.save_store(store)
                state = os.path.join(td, "hunt.json")
                seeds = [self.base + "/api/users/1",
                         self.base + "/search?q=hello"]
                result = hp.run_hunt(self.base, state, seeds=seeds,
                                     identity_name="alice")
                self.assertEqual(result["verdict"], "CONFIRMED")
                classes = {f["class"] for f in result["report"]["findings"]}
                self.assertIn("idor", classes)
                self.assertIn("xss", classes)
                again = hp.run_hunt(self.base, state, seeds=seeds,
                                    identity_name="alice")
                self.assertEqual(again["confirmed"], result["confirmed"])
            finally:
                os.environ.pop("SPYDERMONKEY_HOME", None)
