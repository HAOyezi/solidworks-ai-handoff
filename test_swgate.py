"""Standard-library tests for the measure-then-claim gate."""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from swgate import Gate, GateError


def document():
    return {"process_id": 123, "process_started": 1700000000.25,
            "title": "Part1", "path": "", "type": 1}


def snapshot():
    return {"model_stamp": 1, "configuration": "Default", "volume_mm3": 100.0,
            "area_mm2": 50.0, "mass_kg": 0.001,
            "bbox_mm": {"dx": 10.0, "dy": 5.0, "dz": 2.0,
                        "min": [-5.0, -2.5, -1.0], "max": [5.0, 2.5, 1.0]},
            "solid_count": 1, "features": ["Boss-Extrude1"],
            "cylindrical_face_count": 1,
            "cylindrical_faces": [{"diameter_mm": 2.0, "axis": [0.0, 0.0, 1.0],
                                   "start_mm": [0.0, 0.0, 0.0],
                                   "end_mm": [0.0, 0.0, 2.0], "length_mm": 2.0,
                                   "full_circle": True, "surface_sense": False}],
            "rebuild_ok": True}


def contract(prop="volume_mm3", expected=100.0, **tolerances):
    requirement = {"id": "dimension", "property": prop, "expected": expected}
    requirement.update(tolerances)
    return {"requirements": [requirement]}


class GateTests(unittest.TestCase):
    """Exercise binding, fixed requirements, persistence, and fail-closed behavior."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "gate.json"
        self.gate = Gate(self.path)
        self.document = document()
        self.snapshot = snapshot()

    def install(self, spec=None):
        return self.gate.set_contract(self.document, contract() if spec is None else spec)

    def check(self, spec, measured=None):
        self.install(spec)
        result = self.gate.verify(self.document, self.snapshot if measured is None else measured)
        return result, result["checks"][0]

    def read_state(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def write_state(self, state):
        self.path.write_text(json.dumps(state, allow_nan=False), encoding="utf-8")

    def test_gate_error_is_runtime_error(self):
        self.assertTrue(issubclass(GateError, RuntimeError))

    def test_no_contract_cannot_verify_or_complete(self):
        with self.assertRaises(GateError):
            self.gate.complete(self.document, self.snapshot)
        with self.assertRaises(GateError):
            self.gate.verify(self.document, self.snapshot)
        self.assertFalse(self.path.exists())

    def test_no_verification_cannot_complete(self):
        self.install()
        with self.assertRaises(GateError):
            self.gate.complete(self.document, self.snapshot)
        self.assertIsNone(self.read_state()["verification"])

    def test_empty_and_invalid_specs(self):
        invalid = [None, [], {}, {"requirements": []}, {"requirements": {}},
                   {"requirements": [None]}, {"requirements": [{}]},
                   {**contract(), "extra": True},
                   {**contract(), "description": 2}]
        for key, value in (("id", ""), ("id", "  "), ("id", 1),
                           ("property", ""), ("property", " "), ("property", None),
                           ("property", "bbox_mm..dx"), ("property", "features[-1]"),
                           ("property", "features.-1"), ("property", "features.01"),
                           ("property", "__import__('os')"), ("property", "volume_mm3()"),
                           ("extra", 1), ("expected", None), ("expected", {}),
                           ("expected", ["text"]), ("expected", [[1]]),
                           ("expected", [None]), ("expected", (1, 2)),
                           ("expected", {1, 2}), ("expected", 1j),
                           ("abs_tol", -1), ("rel_tol", -0.1),
                           ("abs_tol", True), ("rel_tol", "0"), ("abs_tol", None)):
            value_spec = contract()
            value_spec["requirements"][0][key] = value
            invalid.append(value_spec)
        for key in ("id", "property", "expected"):
            value_spec = contract()
            del value_spec["requirements"][0][key]
            invalid.append(value_spec)
        duplicate = contract()
        duplicate["requirements"] *= 2
        invalid.append(duplicate)
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(GateError):
                self.gate.set_contract(self.document, spec)
        self.assertFalse(self.path.exists())

    def test_nonfinite_spec_values_and_tolerances_are_rejected(self):
        for invalid in (float("nan"), float("inf"), -float("inf")):
            for key in ("expected", "abs_tol", "rel_tol"):
                spec = contract()
                spec["requirements"][0][key] = invalid
                with self.subTest(key=key, invalid=invalid), self.assertRaises(GateError):
                    self.install(spec)
            with self.assertRaises(GateError):
                self.install(contract("bbox_mm.min", [0, invalid, 1]))

    def test_missing_or_unresolvable_measurement_is_unverified(self):
        cases = ["missing", "bbox_mm.missing", "cylindrical_faces.9.diameter_mm",
                 "features.missing", "volume_mm3.real", "bbox_mm"]
        for prop in cases:
            with self.subTest(prop=prop):
                result, check = self.check(contract(prop, 0))
                self.assertFalse(result["ok"])
                self.assertFalse(result["completed"])
                self.assertEqual(result["status"], "UNVERIFIED")
                self.assertEqual(check["status"], "UNVERIFIED")
                with self.assertRaises(GateError):
                    self.gate.complete(self.document, self.snapshot)
        del self.snapshot["volume_mm3"]
        result, check = self.check(contract())
        self.assertIsNone(check["actual"])
        self.assertEqual(result["status"], "UNVERIFIED")

    def test_null_actual_is_not_zero(self):
        self.snapshot["volume_mm3"] = None
        result, check = self.check(contract(expected=0))
        self.assertFalse(result["ok"])
        self.assertEqual(check["status"], "UNVERIFIED")

    def test_booleans_and_numbers_are_distinct(self):
        for expected, actual in ((False, 0), (0, False), (True, 1), (1, True)):
            with self.subTest(expected=expected, actual=actual):
                self.snapshot["cylindrical_faces"][0]["surface_sense"] = actual
                result, check = self.check(contract("cylindrical_faces.0.surface_sense", expected))
                self.assertFalse(result["ok"])
                self.assertEqual(check["status"], "FAIL")
        self.snapshot["cylindrical_faces"][0]["surface_sense"] = False
        result, check = self.check(contract("cylindrical_faces.0.surface_sense", False))
        self.assertTrue(result["ok"])
        self.assertEqual(check["status"], "PASS")

    def test_float_tolerance_without_rounding(self):
        cases = [(100.0000001, 100.0, {}, False),
                 (100.0000001, 100.0, {"abs_tol": 0.000001}, True),
                 (100.000002, 100.0, {"abs_tol": 0.000001}, False),
                 (1.25, 1, {"abs_tol": 0.25}, True),
                 (102.0, 100.0, {"rel_tol": 0.02}, True),
                 (102.001, 100.0, {"rel_tol": 0.02}, False),
                 (102.5, 100.0, {"abs_tol": 1, "rel_tol": 0.02}, False),
                 (-10.5, -10.0, {"rel_tol": 0.05}, True),
                 (0.001, 0.0, {"rel_tol": 1}, False)]
        for actual, expected, tolerance, passed in cases:
            with self.subTest(actual=actual, expected=expected, tolerance=tolerance):
                self.snapshot["volume_mm3"] = actual
                result, check = self.check(contract(expected=expected, **tolerance))
                self.assertEqual(result["ok"], passed)
                self.assertEqual(check["actual"], actual)

    def test_extreme_finite_values_do_not_overflow_into_a_pass(self):
        self.snapshot["volume_mm3"] = -1e308
        result, check = self.check(contract(expected=1e308, rel_tol=1.5))
        self.assertFalse(result["ok"])
        self.assertEqual(check["status"], "FAIL")
        self.snapshot["volume_mm3"] = 10 ** 400 + 1
        result, _ = self.check(contract(expected=10 ** 400))
        self.assertFalse(result["ok"])

    def test_array_length_element_types_and_tolerances(self):
        cases = [([0, 0, 1], [0.0, 0.0, 1.0], {}, "PASS"),
                 ([0, 0], [0.0, 0.0, 1.0], {}, "FAIL"),
                 ([0, 0, 1, 2], [0.0, 0.0, 1.0], {}, "FAIL"),
                 ([0, 0, 1], [False, 0, 1], {}, "FAIL"),
                 ([False, 0, 1], [0, 0, 1], {}, "FAIL"),
                 ([False, 0, 1], [False, 0, 1], {}, "PASS"),
                 ([0, 0, 1], [0, None, 1], {}, "UNVERIFIED"),
                 ([0, 0, 1], [0, 0.001, 1], {"abs_tol": 0.002}, "PASS"),
                 ([0, 0, 1], [0, 0.003, 1], {"abs_tol": 0.002}, "FAIL"),
                 ([], [], {}, "PASS")]
        for expected, actual, tolerance, status in cases:
            with self.subTest(expected=expected, actual=actual):
                self.snapshot["cylindrical_faces"][0]["axis"] = actual
                result, check = self.check(contract("cylindrical_faces.0.axis", expected, **tolerance))
                self.assertEqual(check["status"], status)
                self.assertEqual(result["ok"], status == "PASS")

    def test_string_comparison_is_exact_and_forbids_tolerance(self):
        for expected, passed in (("Default", True), ("default", False), ("Default ", False)):
            result, _ = self.check(contract("configuration", expected))
            self.assertEqual(result["ok"], passed)
        for key, tolerance in (("abs_tol", 0), ("rel_tol", 0), ("abs_tol", 1)):
            with self.subTest(key=key), self.assertRaises(GateError):
                self.install(contract("configuration", "Default", **{key: tolerance}))

    def test_all_requirements_and_nested_paths_are_evaluated(self):
        properties = [("volume_mm3", 100), ("bbox_mm.dx", 10),
                      ("bbox_mm.min.0", -5), ("cylindrical_faces.0.diameter_mm", 2),
                      ("cylindrical_faces.0.axis.2", 1), ("features.0", "Boss-Extrude1")]
        spec = {"requirements": [{"id": str(i), "property": prop, "expected": expected}
                                 for i, (prop, expected) in enumerate(properties)]}
        self.install(spec)
        result = self.gate.verify(self.document, self.snapshot)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["checks"]), len(properties) + 2)
        self.snapshot["volume_mm3"] = 101
        del self.snapshot["bbox_mm"]["dx"]
        result = self.gate.verify(self.document, self.snapshot)
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual([check["status"] for check in result["checks"][:3]],
                         ["FAIL", "UNVERIFIED", "PASS"])
        self.assertEqual(len(result["checks"]), len(properties) + 2)

    def test_rebuild_and_positive_solid_count_are_mandatory(self):
        for prop, bad_values in (("rebuild_ok", (False, 1, "true", None)),
                                 ("solid_count", (0, -1, True, 1.0, "1", None))):
            for invalid in bad_values:
                with self.subTest(prop=prop, invalid=invalid):
                    measured = snapshot()
                    measured[prop] = invalid
                    result, _ = self.check(contract(), measured)
                    self.assertFalse(result["ok"])
                    with self.assertRaises(GateError):
                        self.gate.complete(self.document, measured)
            measured = snapshot()
            del measured[prop]
            result, _ = self.check(contract(), measured)
            self.assertEqual(result["status"], "UNVERIFIED")

    def test_system_check_ids_do_not_collide_with_requirements(self):
        spec = contract()
        spec["requirements"][0]["id"] = "__gate__.rebuild_ok"
        self.install(spec)
        checks = self.gate.verify(self.document, self.snapshot)["checks"]
        self.assertEqual(len({check["id"] for check in checks}), len(checks))

    def test_verify_then_complete_persists_across_gate_instances(self):
        installed = self.install()
        verified = Gate(self.path).verify(self.document, self.snapshot)
        self.assertEqual(set(verified), {"ok", "completed", "status", "checks", "contract_sha256"})
        self.assertTrue(verified["ok"])
        self.assertFalse(verified["completed"])
        self.assertEqual(verified["status"], "VERIFIED")
        for check in verified["checks"]:
            self.assertTrue({"id", "property", "expected", "actual", "status"}.issubset(check))
            self.assertEqual(check["status"], "PASS")
        completed = Gate(str(self.path)).complete(self.document, self.snapshot)
        self.assertTrue(completed["completed"])
        self.assertEqual(completed["checks"], verified["checks"])
        self.assertEqual(completed["contract_sha256"], installed["contract_sha256"])
        self.assertFalse(self.read_state()["verification"]["result"]["completed"])

    def test_model_stamp_change_blocks_same_volume(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        changed = copy.deepcopy(self.snapshot)
        changed["model_stamp"] += 1
        self.assertEqual(changed["volume_mm3"], self.snapshot["volume_mm3"])
        with self.assertRaises(GateError):
            self.gate.complete(self.document, changed)

    def test_rejected_completion_revokes_previous_proof(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        changed = dict(self.snapshot, model_stamp=2)
        with self.assertRaises(GateError):
            self.gate.complete(self.document, changed)
        with self.assertRaises(GateError):
            self.gate.complete(self.document, self.snapshot)
        self.assertIsNone(self.read_state()["verification"])

    def test_every_snapshot_change_blocks_completion(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        changes = [("configuration", "Other"), ("area_mm2", 51), ("features", ["NewFeature"]),
                   ("cylindrical_face_count", 2), ("unrequested_metadata", "changed")]
        for key, value in changes:
            with self.subTest(key=key):
                self.gate.verify(self.document, self.snapshot)
                changed = copy.deepcopy(self.snapshot)
                changed[key] = value
                with self.assertRaises(GateError):
                    self.gate.complete(self.document, changed)
        changed = copy.deepcopy(self.snapshot)
        changed["cylindrical_faces"][0]["surface_sense"] = True
        with self.assertRaises(GateError):
            self.gate.complete(self.document, changed)
        changed = copy.deepcopy(self.snapshot)
        del changed["mass_kg"]
        with self.assertRaises(GateError):
            self.gate.complete(self.document, changed)

    def test_json_object_key_order_is_not_a_snapshot_change(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        reordered = dict(reversed(list(self.snapshot.items())))
        reordered["bbox_mm"] = dict(reversed(list(reordered["bbox_mm"].items())))
        self.assertTrue(self.gate.complete(self.document, reordered)["completed"])

    def test_each_document_identity_field_is_bound(self):
        self.install()
        for key, value in (("process_id", 124), ("process_started", 1700000001.25),
                           ("title", "Part2"), ("path", "C:/other.sldprt"), ("type", 2)):
            self.gate.verify(self.document, self.snapshot)
            changed = dict(self.document, **{key: value})
            with self.subTest(key=key):
                with self.assertRaises(GateError):
                    self.gate.complete(changed, self.snapshot)
                with self.assertRaises(GateError):
                    self.gate.verify(changed, self.snapshot)
                self.assertEqual(self.read_state()["document"], self.document)
                with self.assertRaises(GateError):
                    self.gate.complete(self.document, self.snapshot)

    def test_invalidate_is_noop_without_state(self):
        self.assertIsNone(self.gate.invalidate(self.document))
        self.assertFalse(self.path.exists())

    def test_invalidate_clears_verification_without_rebinding(self):
        installed = self.install()
        for supplied_document in (self.document, dict(self.document, title="Other")):
            self.gate.verify(self.document, self.snapshot)
            self.assertIsNone(self.gate.invalidate(supplied_document))
            with self.assertRaises(GateError):
                self.gate.complete(self.document, self.snapshot)
            state = self.read_state()
            self.assertEqual(state["document"], self.document)
            self.assertEqual(state["spec"], installed["spec"])
            self.assertEqual(state["contract_sha256"], installed["contract_sha256"])
            self.assertIsNone(state["verification"])

    def test_save_as_rebind_preserves_contract_but_requires_verify(self):
        installed = self.install()
        self.gate.verify(self.document, self.snapshot)
        saved_document = dict(self.document, title="Saved", path="C:/Saved.sldprt")
        self.assertIsNone(self.gate.rebind(self.document, saved_document))
        state = self.read_state()
        self.assertEqual(state["document"], saved_document)
        self.assertEqual(state["spec"], installed["spec"])
        self.assertEqual(state["contract_sha256"], installed["contract_sha256"])
        self.assertIsNone(state["verification"])
        with self.assertRaises(GateError):
            self.gate.complete(saved_document, self.snapshot)
        with self.assertRaises(GateError):
            self.gate.verify(self.document, self.snapshot)
        self.assertTrue(self.gate.verify(saved_document, self.snapshot)["ok"])
        self.assertTrue(self.gate.complete(saved_document, self.snapshot)["completed"])

    def test_nonmatching_rebind_does_not_change_state(self):
        self.assertIsNone(self.gate.rebind(self.document, dict(self.document, title="Saved")))
        self.assertFalse(self.path.exists())
        self.install()
        self.gate.verify(self.document, self.snapshot)
        before = self.path.read_bytes()
        self.gate.rebind(dict(self.document, title="Unrelated"), dict(self.document, title="Saved"))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.gate.complete(self.document, self.snapshot)["completed"])

    def test_failed_verify_overwrites_previous_success(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        failed_snapshot = copy.deepcopy(self.snapshot)
        failed_snapshot["volume_mm3"] = 99
        result = self.gate.verify(self.document, failed_snapshot)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(self.read_state()["verification"]["result"], result)
        for measured in (self.snapshot, failed_snapshot):
            with self.assertRaises(GateError):
                Gate(self.path).complete(self.document, measured)

    def test_unverified_attempt_overwrites_previous_success(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        missing = copy.deepcopy(self.snapshot)
        del missing["volume_mm3"]
        self.assertEqual(self.gate.verify(self.document, missing)["status"], "UNVERIFIED")
        with self.assertRaises(GateError):
            self.gate.complete(self.document, self.snapshot)

    def test_replacing_contract_discards_previous_verification(self):
        installed = self.install()
        self.gate.verify(self.document, self.snapshot)
        replaced = self.install()
        self.assertEqual(replaced["contract_sha256"], installed["contract_sha256"])
        with self.assertRaises(GateError):
            self.gate.complete(self.document, self.snapshot)
        new_spec = contract("bbox_mm.dx", 10)
        self.assertNotEqual(self.install(new_spec)["contract_sha256"], installed["contract_sha256"])

    def test_nonfinite_measurements_fail_closed_even_when_not_requested(self):
        self.install()
        for invalid in (float("nan"), float("inf"), -float("inf")):
            for location in ("volume_mm3", "nested", "unrequested"):
                with self.subTest(invalid=invalid, location=location):
                    self.gate.verify(self.document, self.snapshot)
                    measured = copy.deepcopy(self.snapshot)
                    if location == "nested":
                        measured["cylindrical_faces"][0]["axis"][0] = invalid
                    else:
                        measured[location] = invalid
                    with self.assertRaises(GateError):
                        self.gate.complete(self.document, measured)
                    with self.assertRaises(GateError):
                        self.gate.verify(self.document, measured)
                    with self.assertRaises(GateError):
                        self.gate.complete(self.document, self.snapshot)
                    self.assertIsNone(self.read_state()["verification"])

    def test_snapshot_must_be_json_and_have_integer_stamp(self):
        self.install()
        invalid_snapshots = [None, [], dict(self.snapshot, model_stamp=True),
                             dict(self.snapshot, model_stamp=1.0),
                             dict(self.snapshot, volume_mm3=complex(1, 2)),
                             dict(self.snapshot, extra=(1, 2))]
        missing_stamp = copy.deepcopy(self.snapshot)
        del missing_stamp["model_stamp"]
        invalid_snapshots.append(missing_stamp)
        for measured in invalid_snapshots:
            self.gate.verify(self.document, self.snapshot)
            with self.subTest(measured=measured), self.assertRaises(GateError):
                self.gate.verify(self.document, measured)
            with self.assertRaises(GateError):
                self.gate.complete(self.document, self.snapshot)

    def test_invalid_identity_is_rejected(self):
        for invalid in ({}, None, dict(self.document, process_started=float("nan")),
                        dict(self.document, process_id=float("inf"))):
            with self.subTest(document=invalid), self.assertRaises(GateError):
                self.gate.set_contract(invalid, contract())

    def test_corrupted_json_is_never_treated_as_unset(self):
        operations = [lambda: self.gate.complete(self.document, self.snapshot),
                      lambda: self.gate.verify(self.document, self.snapshot),
                      lambda: self.gate.invalidate(self.document),
                      lambda: self.gate.rebind(self.document, self.document),
                      lambda: self.install()]
        for corrupted in ("", "{", "null", "[]", "{}", '{"x": NaN}',
                          '{"x": Infinity}', '{"x": 1e309}', '{"x": 1, "x": 2}'):
            self.path.write_text(corrupted, encoding="utf-8")
            for operation in operations:
                with self.subTest(corrupted=corrupted), self.assertRaises(GateError):
                    operation()
            self.assertEqual(self.path.read_text(encoding="utf-8"), corrupted)
        self.path.write_bytes(b"\xff\xfe\xff")
        with self.assertRaises(GateError):
            self.gate.invalidate(self.document)

    def test_structurally_corrupt_state_and_contract_hash_are_rejected(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        original = self.read_state()
        damaged_states = []
        for key, value in (("version", True), ("document", {}), ("contract_sha256", "0" * 64),
                           ("verification", {}), ("spec", {})):
            damaged = copy.deepcopy(original)
            damaged[key] = value
            damaged_states.append(damaged)
        damaged = copy.deepcopy(original)
        damaged["spec"]["requirements"][0]["expected"] = 99
        damaged_states.append(damaged)
        damaged = copy.deepcopy(original)
        damaged["verification"]["result"]["checks"].pop()
        damaged_states.append(damaged)
        damaged = copy.deepcopy(original)
        damaged["verification"]["result"]["ok"] = False
        damaged_states.append(damaged)
        for damaged in damaged_states:
            self.write_state(damaged)
            with self.assertRaises(GateError):
                self.gate.complete(self.document, self.snapshot)

    def test_complete_reevaluates_instead_of_trusting_snapshot_checksum(self):
        self.install()
        self.gate.verify(self.document, self.snapshot)
        state = self.read_state()
        changed = copy.deepcopy(self.snapshot)
        changed["volume_mm3"] = 101
        payload = json.dumps(changed, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        state["verification"]["snapshot_sha256"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        self.write_state(state)
        with self.assertRaises(GateError):
            self.gate.complete(self.document, changed)
        self.assertIsNone(self.read_state()["verification"])

    def test_mutating_inputs_or_returns_cannot_modify_saved_contract(self):
        expected = [0, 0, 1]
        spec = contract("cylindrical_faces.0.axis", expected)
        spec["description"] = "Fixed axis"
        doc = copy.deepcopy(self.document)
        installed = self.gate.set_contract(doc, spec)
        state_before = self.path.read_bytes()
        expected[0] = 99
        spec["requirements"].clear()
        spec["description"] = "Changed"
        doc["title"] = "Changed"
        installed["spec"]["requirements"][0]["expected"][1] = 99
        installed["document"]["title"] = "Changed"
        self.assertEqual(self.path.read_bytes(), state_before)
        result = self.gate.verify(self.document, self.snapshot)
        self.assertTrue(result["ok"])
        result["checks"][0]["actual"][0] = 77
        result["checks"][0]["expected"][0] = 88
        result["ok"] = False
        self.assertTrue(Gate(self.path).complete(self.document, self.snapshot)["completed"])

    def test_normalized_contract_hash_is_stable_and_defaults_are_fixed(self):
        spec = contract()
        original = copy.deepcopy(spec)
        installed = self.install(spec)
        self.assertEqual(spec, original)
        normalized = installed["spec"]
        self.assertEqual(normalized["requirements"][0]["abs_tol"], 0)
        self.assertEqual(normalized["requirements"][0]["rel_tol"], 0)
        payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        self.assertEqual(installed["contract_sha256"], hashlib.sha256(payload.encode("utf-8")).hexdigest())
        self.assertEqual(self.install(contract(abs_tol=0, rel_tol=0))["contract_sha256"],
                         installed["contract_sha256"])

    def test_atomic_replace_failure_preserves_original_state_and_cleans_temp(self):
        self.install()
        before = self.path.read_bytes()
        with mock.patch("swgate.os.replace", side_effect=OSError("simulated failure")):
            with self.assertRaises(GateError):
                self.install(contract(expected=200))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_cyclic_and_nonstring_key_json_is_rejected(self):
        cyclic = {}
        cyclic["self"] = cyclic
        for spec in (contract(expected=cyclic), contract(expected={1: 2})):
            with self.assertRaises(GateError):
                self.install(spec)


if __name__ == "__main__":
    unittest.main()
