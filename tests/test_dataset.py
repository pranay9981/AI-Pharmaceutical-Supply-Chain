import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from control_tower.dataset_export import DEFAULT_CONFIG, generate_dataset


class DatasetExportTests(unittest.TestCase):
    def test_default_export_is_reproducible_and_protects_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first"
            second = Path(directory) / "second"
            generate_dataset(DEFAULT_CONFIG, first)
            generate_dataset(DEFAULT_CONFIG, second)

            manifest = (first / "manifest.json").read_bytes()
            self.assertEqual(manifest, (second / "manifest.json").read_bytes())
            contents = json.loads(manifest)
            self.assertEqual(contents["row_counts"]["demand_history"], 104 * 16)
            self.assertEqual(contents["row_counts"]["demand_forecast"], 0)
            for name, digest in contents["sha256"].items():
                with self.subTest(artifact=name):
                    self.assertEqual(digest, hashlib.sha256((first / name).read_bytes()).hexdigest())
                    self.assertEqual(digest, hashlib.sha256((second / name).read_bytes()).hexdigest())

            ground_truth = json.loads((first / "scenario_ground_truth.json").read_text(encoding="utf-8"))
            self.assertEqual(ground_truth["baseline_expected_receipt"], "2026-11-02")
            self.assertEqual(ground_truth["scenario_expected_receipt"], "2026-11-16")
            self.assertFalse(ground_truth["scenario_receipt_eligible_by_need"])
            with self.assertRaises(FileExistsError):
                generate_dataset(DEFAULT_CONFIG, first)
            self.assertEqual(manifest, (first / "manifest.json").read_bytes())

    def test_invalid_delay_target_leaves_no_partial_export(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
            config["api_delay"]["purchase_order_id"] = "PO-P02-SKU-10-MKT-01-MAT-04"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            output = Path(directory) / "invalid"
            with self.assertRaisesRegex(ValueError, "must be an open API order"):
                generate_dataset(config_path, output)
            self.assertFalse(output.exists())
