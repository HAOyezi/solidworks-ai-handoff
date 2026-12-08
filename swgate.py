"""Persistent, pure-Python measure-then-claim gate."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from fractions import Fraction


class GateError(RuntimeError):
    """The gate cannot safely accept an operation or a claim."""


_MISSING = object()
_PROPERTY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.(?:[A-Za-z_][A-Za-z0-9_]*|0|[1-9][0-9]*))*\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DOCUMENT_KEYS = {"process_id", "process_started", "title", "path", "type"}


def _number(value):
    return type(value) in (int, float)


def _check_json(value):
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise GateError("Non-finite numbers are forbidden")
        return
    if type(value) is list:
        for item in value:
            _check_json(item)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise GateError("JSON object keys must be strings")
            _check_json(item)
        return
    raise GateError("Unsupported JSON value type")


def _canonical(value):
    try:
        _check_json(value)
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise GateError("Invalid JSON data") from exc


def _copy(value):
    return json.loads(_canonical(value))


def _fingerprint(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _document(value):
    if type(value) is not dict or not _DOCUMENT_KEYS.issubset(value):
        raise GateError("Document must contain all five identity fields")
    return _copy(value)


def _spec(value):
    if type(value) is not dict or set(value) - {"requirements", "description"}:
        raise GateError("Unsupported contract fields")
    value = _copy(value)
    requirements = value.get("requirements")
    if type(requirements) is not list or not requirements:
        raise GateError("A contract requires a nonempty requirements list")
    if "description" in value and type(value["description"]) is not str:
        raise GateError("Description must be a string")
    normalized = []
    ids = set()
    for requirement in requirements:
        if type(requirement) is not dict:
            raise GateError("Each requirement must be an object")
        if (set(requirement) - {"id", "property", "expected", "abs_tol", "rel_tol"}
                or not {"id", "property", "expected"}.issubset(requirement)):
            raise GateError("Invalid requirement fields")
        identifier = requirement["id"]
        prop = requirement["property"]
        if type(identifier) is not str or not identifier.strip() or identifier in ids:
            raise GateError("Requirement IDs must be nonempty and unique")
        if type(prop) is not str or not _PROPERTY.fullmatch(prop):
            raise GateError("Property must be a dotted key/index path")
        ids.add(identifier)
        expected = requirement["expected"]
        if type(expected) is list:
            if not all(_number(item) or type(item) is bool for item in expected):
                raise GateError("Expected arrays must contain only numbers or booleans")
        elif not (_number(expected) or type(expected) in (str, bool)):
            raise GateError("Expected must be a scalar or a numeric/boolean array")
        entry = {"id": identifier, "property": prop, "expected": expected}
        if type(expected) is str:
            if "abs_tol" in requirement or "rel_tol" in requirement:
                raise GateError("String requirements cannot have tolerances")
        else:
            for key in ("abs_tol", "rel_tol"):
                tolerance = requirement.get(key, 0)
                if not _number(tolerance) or tolerance < 0:
                    raise GateError("Tolerances must be finite nonnegative numbers")
                entry[key] = tolerance
        normalized.append(entry)
    value["requirements"] = normalized
    return value


def _snapshot(value):
    if type(value) is not dict:
        raise GateError("Snapshot must be an object")
    value = _copy(value)
    if type(value.get("model_stamp")) is not int:
        raise GateError("Snapshot must include an integer model_stamp")
    return value


def _resolve(snapshot, prop):
    value = snapshot
    for token in prop.split("."):
        if type(value) is dict:
            value = value.get(token, _MISSING)
        elif type(value) is list and token.isascii() and token.isdigit():
            try:
                index = int(token)
            except ValueError:
                return _MISSING
            value = value[index] if index < len(value) else _MISSING
        else:
            return _MISSING
        if value is _MISSING:
            break
    return value


def _compare(actual, expected, abs_tol, rel_tol):
    if actual is _MISSING or actual is None or type(actual) is dict:
        return "UNVERIFIED"
    if type(expected) is list:
        if type(actual) is not list or len(actual) != len(expected):
            return "FAIL"
        statuses = [_compare(a, e, abs_tol, rel_tol) for a, e in zip(actual, expected)]
        if "FAIL" in statuses:
            return "FAIL"
        return "UNVERIFIED" if "UNVERIFIED" in statuses else "PASS"
    if type(expected) is bool:
        passed = type(actual) is bool and actual is expected
    elif type(expected) is str:
        passed = type(actual) is str and actual == expected
    elif _number(actual):
        difference = abs(Fraction(actual) - Fraction(expected))
        tolerance = max(Fraction(abs_tol), Fraction(rel_tol) * abs(Fraction(expected)))
        passed = difference <= tolerance
    else:
        passed = False
    return "PASS" if passed else "FAIL"


def _definitions(spec):
    definitions = _copy(spec["requirements"])
    identifiers = {entry["id"] for entry in definitions}
    for prop, expected in (("rebuild_ok", True), ("solid_count", "> 0 (integer)")):
        identifier = "__gate__." + prop
        while identifier in identifiers:
            identifier += "_"
        identifiers.add(identifier)
        definitions.append({"id": identifier, "property": prop,
                            "expected": expected, "system": True})
    return definitions


def _status(checks):
    if all(check["status"] == "PASS" for check in checks):
        return "VERIFIED"
    return "FAILED" if any(check["status"] == "FAIL" for check in checks) else "UNVERIFIED"


def _evaluate(spec, snapshot, contract_sha256):
    checks = []
    for definition in _definitions(spec):
        check = dict(definition)
        actual = _resolve(snapshot, check["property"])
        if check.get("system"):
            if actual is _MISSING or actual is None:
                status = "UNVERIFIED"
            elif check["property"] == "rebuild_ok":
                status = "PASS" if actual is True else "FAIL"
            else:
                status = "PASS" if type(actual) is int and actual > 0 else "FAIL"
        else:
            status = _compare(actual, check["expected"],
                              check.get("abs_tol", 0), check.get("rel_tol", 0))
        check.update(actual=None if actual is _MISSING else actual, status=status)
        checks.append(check)
    status = _status(checks)
    return {"ok": status == "VERIFIED", "completed": False, "status": status,
            "checks": checks, "contract_sha256": contract_sha256}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise GateError("Duplicate JSON object key in gate state")
        result[key] = value
    return result


def _reject_constant(value):
    raise GateError("Non-finite number in gate state: " + value)


class Gate:
    """Bind a fixed contract to a document and persist explicit verification."""

    def __init__(self, path):
        """Use path exclusively for the JSON gate state, not for a CAD file."""
        self.path = Path(path)

    def _read(self):
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                state = json.load(stream, object_pairs_hook=_unique_object,
                                  parse_constant=_reject_constant)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError) as exc:
            raise GateError("Cannot read gate state") from exc
        _canonical(state)
        if (type(state) is not dict
                or set(state) != {"version", "document", "spec", "contract_sha256", "verification"}
                or type(state["version"]) is not int or state["version"] != 1):
            raise GateError("Invalid gate state structure")
        _document(state["document"])
        normalized = _spec(state["spec"])
        if (_canonical(normalized) != _canonical(state["spec"])
                or _fingerprint(normalized) != state["contract_sha256"]):
            raise GateError("Contract integrity check failed")
        verification = state["verification"]
        if verification is not None:
            self._validate_verification(state, verification)
        return state

    def _validate_verification(self, state, verification):
        if (type(verification) is not dict
                or set(verification) != {"snapshot_sha256", "result"}
                or type(verification["snapshot_sha256"]) is not str
                or not _SHA256.fullmatch(verification["snapshot_sha256"])):
            raise GateError("Invalid persisted verification")
        result = verification["result"]
        if (type(result) is not dict
                or set(result) != {"ok", "completed", "status", "checks", "contract_sha256"}
                or type(result["ok"]) is not bool or result["completed"] is not False
                or result["contract_sha256"] != state["contract_sha256"]
                or type(result["checks"]) is not list):
            raise GateError("Invalid persisted verification result")
        definitions = _definitions(state["spec"])
        checks = result["checks"]
        if len(checks) != len(definitions):
            raise GateError("Persisted verification is missing checks")
        for definition, check in zip(definitions, checks):
            if (type(check) is not dict or set(check) != set(definition) | {"actual", "status"}
                    or check["status"] not in ("PASS", "FAIL", "UNVERIFIED")
                    or any(_canonical(check[key]) != _canonical(value)
                           for key, value in definition.items())):
                raise GateError("Persisted check does not match the fixed contract")
        status = _status(checks)
        if result["status"] != status or result["ok"] is not (status == "VERIFIED"):
            raise GateError("Inconsistent persisted verification status")

    def _write(self, state):
        payload = _canonical(state)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             prefix=self.path.name + ".", suffix=".tmp",
                                             dir=self.path.parent, delete=False) as stream:
                temporary = stream.name
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError as exc:
            raise GateError("Cannot atomically save gate state") from exc
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def _require(self):
        state = self._read()
        if state is None:
            raise GateError("No contract has been set")
        return state

    def _bind_check(self, state, document):
        if _canonical(_document(document)) != _canonical(state["document"]):
            raise GateError("Document identity does not match the contract")

    def set_contract(self, document: dict, spec: dict) -> dict:
        """Persist an independent normalized contract and discard old verification."""
        self._read()
        document = _document(document)
        spec = _spec(spec)
        digest = _fingerprint(spec)
        state = {"version": 1, "document": document, "spec": spec,
                 "contract_sha256": digest, "verification": None}
        self._write(state)
        return _copy({"document": document, "spec": spec, "contract_sha256": digest})

    def invalidate(self, document: dict) -> None:
        """Discard verification regardless of the supplied identity, retaining binding."""
        state = self._read()
        if state is not None and state["verification"] is not None:
            state["verification"] = None
            self._write(state)

    def rebind(self, previous_document: dict, document: dict) -> None:
        """Rebind only a matching saved identity and require fresh verification."""
        state = self._read()
        if state is None:
            return
        if _canonical(_document(previous_document)) != _canonical(state["document"]):
            return
        state["document"] = _document(document)
        state["verification"] = None
        self._write(state)

    def verify(self, document: dict, snapshot: dict) -> dict:
        """Evaluate every fixed requirement and persist this attempt, never completion."""
        state = self._require()
        if state["verification"] is not None:
            state["verification"] = None
            self._write(state)
        self._bind_check(state, document)
        snapshot = _snapshot(snapshot)
        result = _evaluate(state["spec"], snapshot, state["contract_sha256"])
        state["verification"] = {"snapshot_sha256": _fingerprint(snapshot), "result": result}
        self._write(state)
        return _copy(result)

    def complete(self, document: dict, snapshot: dict) -> dict:
        """Complete only a previously verified, identical snapshot after reevaluation."""
        state = self._require()
        try:
            self._bind_check(state, document)
            verification = state["verification"]
            if verification is None or verification["result"]["ok"] is not True:
                raise GateError("A fresh, fully passing verification is required")
            snapshot = _snapshot(snapshot)
            if _fingerprint(snapshot) != verification["snapshot_sha256"]:
                raise GateError("Snapshot changed after verification")
            result = _evaluate(state["spec"], snapshot, state["contract_sha256"])
            if not result["ok"]:
                raise GateError("Completion reevaluation failed")
            result.update(completed=True, status="COMPLETED")
            return _copy(result)
        except GateError:
            state["verification"] = None
            self._write(state)
            raise
