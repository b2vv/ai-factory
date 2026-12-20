"""Tests for the model routing preset step."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import bootstrap_steps
import kit
import vendors

from bootstrap_steps import apply_routing, plan_routing

EXPECTED_ROLES = {
    "orchestrator", "author", "reviewer", "coder", "helper", "mechanical",
}


class RoutingPresetTests(unittest.TestCase):
    """apply_routing / plan_routing against the routing preset."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        (self.root / kit.STATE).mkdir(parents=True, mode=0o700)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _state_path(self):
        return Path(self.root) / kit.STATE / vendors.FILENAME

    def test_first_apply_configures_all_roles(self):
        result = apply_routing(kit, self.root)
        self.assertEqual(result["status"], "CREATED")
        self.assertEqual(set(result["roles"]), EXPECTED_ROLES)
        for role, status in result["roles"].items():
            self.assertEqual(status, "CONFIGURED", f"role {role!r}: {status}")
        # The written file is exactly the desired routing (one complete write).
        self.assertEqual(
            self._state_path().read_bytes(),
            vendors.encode_routing(bootstrap_steps.desired_routing()),
        )
        desired = bootstrap_steps.desired_routing()
        _, written = vendors.read_state(kit, self._state_path())
        for role in vendors.ROLES:
            self.assertEqual(
                vendors.show_role(role, written, None)["candidates"][0]["model"],
                vendors.show_role(role, desired, None)["candidates"][0]["model"],
                f"role {role!r} resolved to a different model",
            )

    def test_second_apply_is_noop_and_file_unchanged(self):
        apply_routing(kit, self.root)
        before = self._state_path().read_bytes()
        result = apply_routing(kit, self.root)
        self.assertEqual(result["status"], "NOOP")
        self.assertEqual(self._state_path().read_bytes(), before)

    def test_custom_file_raises_and_is_untouched(self):
        self.assertEqual(
            vendors.main(
                ["add", "--root", str(self.root),
                 "--name", "claude", "--from-example", "claude",
                 "--host", "claude-code", "--apply"],
                kit,
            ),
            0,
        )
        vendors.main(
            ["assign", "--root", str(self.root),
             "--role", "helper=claude:fast:low",
             "--fallback", "ask", "--apply"],
            kit,
        )
        before = self._state_path().read_bytes()
        listing_before = sorted(p.name for p in (self.root / kit.STATE).iterdir())
        with self.assertRaises(ValueError):
            apply_routing(kit, self.root)
        # The custom file is kept and reported, never rewritten.
        self.assertEqual(self._state_path().read_bytes(), before)
        self.assertEqual(
            sorted(p.name for p in (self.root / kit.STATE).iterdir()),
            listing_before,
        )

    def test_helper_fallback_difference_is_kept(self):
        data = bootstrap_steps.desired_routing()
        data["roles"]["helper"]["fallback"] = "next"
        self._state_path().write_bytes(vendors.encode_routing(data))
        os.chmod(self._state_path(), 0o600)
        plan = plan_routing(kit, self.root)
        self.assertEqual(plan["status"], "DIFFERENT")
        before = self._state_path().read_bytes()
        result = apply_routing(kit, self.root)
        self.assertEqual(result["status"], "KEPT")
        self.assertEqual(self._state_path().read_bytes(), before)


    def test_equivalent_compact_file_is_noop(self):
        import json
        data = bootstrap_steps.desired_routing()
        self._state_path().write_text(json.dumps(data, separators=(",", ":")))
        os.chmod(self._state_path(), 0o600)
        before = self._state_path().read_bytes()
        self.assertNotEqual(before, vendors.encode_routing(data))
        self.assertEqual(plan_routing(kit, self.root)["status"], "NOOP")
        self.assertEqual(apply_routing(kit, self.root)["status"], "NOOP")
        self.assertEqual(self._state_path().read_bytes(), before)

    def test_same_routing_keeps_number_and_bool_types_distinct(self):
        self.assertTrue(bootstrap_steps.same_routing({"a": 1, "b": [True]}, {"b": [True], "a": 1}))
        self.assertFalse(bootstrap_steps.same_routing({"a": 1}, {"a": 1.0}))
        self.assertFalse(bootstrap_steps.same_routing({"a": 1}, {"a": True}))

    def test_file_created_by_another_writer_after_plan_is_not_reported_created(self):
        for custom in (False, True):
            with self.subTest(custom=custom):
                if self._state_path().exists():
                    self._state_path().unlink()
                data = bootstrap_steps.desired_routing()
                if custom:
                    data["roles"]["helper"]["fallback"] = "next"
                written = vendors.encode_routing(data)
                original = bootstrap_steps.plan_routing
                def plan_then_other_writer(k, root, desired=None):
                    result = original(k, root, desired)
                    self._state_path().write_bytes(written)
                    os.chmod(self._state_path(), 0o600)
                    return result
                atomic = kit.atomic
                calls = []
                def counting_atomic(*args, **kwargs):
                    calls.append(args[0])
                    return atomic(*args, **kwargs)
                bootstrap_steps.plan_routing = plan_then_other_writer
                kit.atomic = counting_atomic
                try:
                    result = apply_routing(kit, self.root)
                finally:
                    bootstrap_steps.plan_routing = original
                    kit.atomic = atomic
                self.assertEqual(result["status"], "KEPT" if custom else "NOOP")
                self.assertEqual(calls, [])
                self.assertEqual(self._state_path().read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
