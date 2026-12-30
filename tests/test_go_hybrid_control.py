import shutil
import unittest

from commitverdict.evaluation.go_hybrid_control import rehearse


@unittest.skipUnless(shutil.which("go"), "Go SDK required for calibration")
class GoHybridControlTests(unittest.TestCase):
    def test_paired_comparison_includes_rejected_local_attempt(self):
        r = rehearse()
        self.assertEqual(r["model_calls"], 0)
        self.assertFalse(r["reports"]["hybrid"]["model_used"])
        a = {item["case"]: item for item in r["reports"]["cloud"]["trials"]}
        b = {item["case"]: item for item in r["reports"]["hybrid"]["trials"]}
        for case in a:
            self.assertEqual(a[case]["verification_receipt"]["base_sha"],
                             b[case]["verification_receipt"]["base_sha"])
            self.assertEqual(a[case]["fixture_sha256"], b[case]["fixture_sha256"])
            self.assertIsNotNone(b[case]["verification_receipt"]["accepted_sha"])
            self.assertIsNone(b[case]["cost"])
        self.assertEqual(b["last-equal"]["executors"], ["local-fixture"])
        self.assertTrue(b["chunk-total"]["verified_local_fallback"])
        self.assertEqual(b["chunk-total"]["executors"], ["local-fixture", "cloud-fixture"])
        self.assertEqual((a["chunk-total"]["usage"]["total"], b["chunk-total"]["usage"]["total"]), (7, 14))
