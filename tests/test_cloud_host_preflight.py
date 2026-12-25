import unittest
from scripts.cloud_host_preflight import evaluate, apply_kvm_probe


class CloudHostPreflightTests(unittest.TestCase):
    def test_all_checks_required(self):
        baseline = dict(linux=True, kvm_access=True, qemu=True, adb=True,
                        memory_mib=4096, disk_mib=20480)
        self.assertTrue(evaluate(**baseline)["ready_for_boot_test"])
        for key, value in baseline.items():
            with self.subTest(key=key):
                changed = dict(baseline)
                changed[key] = False if isinstance(value, bool) else value - 1
                self.assertFalse(evaluate(**changed)["ready_for_boot_test"])

    def test_functional_probe_gate(self):
        baseline = dict(linux=True, kvm_access=True, qemu=True, adb=True,
                        memory_mib=4096, disk_mib=20480)
        for probe in ({"ready": False}, {}, {"ready": "true"}):
            with self.subTest(probe=probe):
                result = apply_kvm_probe(evaluate(**baseline), probe)
                self.assertFalse(result["ready_for_boot_test"])
        self.assertTrue(apply_kvm_probe(evaluate(**baseline),
                                       {"ready": True})["ready_for_boot_test"])
        baseline["adb"] = False
        self.assertFalse(apply_kvm_probe(evaluate(**baseline),
                                        {"ready": True})["ready_for_boot_test"])

    def test_custom_budget(self):
        baseline = dict(linux=True, kvm_access=True, qemu=True, adb=True,
                        memory_mib=2048, disk_mib=20480)
        self.assertFalse(evaluate(**baseline)["ready_for_boot_test"])
        self.assertTrue(evaluate(**baseline, min_memory_mib=2048)["ready_for_boot_test"])
        self.assertFalse(evaluate(**baseline, min_memory_mib=2049)["ready_for_boot_test"])
        self.assertFalse(evaluate(**baseline, min_memory_mib=2048, min_disk_mib=20481)["ready_for_boot_test"])
        with self.assertRaises(ValueError):
            evaluate(**baseline, min_memory_mib=0)


if __name__ == "__main__":
    unittest.main()
