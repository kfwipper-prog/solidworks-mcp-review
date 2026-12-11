"""Offline tests for solidworks_mcp/automation/specops.py (plan_part, verify_against_spec)."""

import json

import pytest

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation.specops import _load
from solidworks_mcp.constants import SwErrors

from fakesw import FakeApp


def _valid_spec(name="TestPlate"):
    return {
        "schema": "solidworks-mcp/part-spec@1",
        "name": name,
        "units": "mm",
        "material": {"name": "6061-T6"},
        "envelope": {"size": [100, 60, 10], "tol": 0.1},
        "features": [
            {"id": "F1", "type": "fillet", "radius": 2.0, "count": 4},
            {"id": "H1", "type": "hole", "diameter": 6.6, "count": 2, "depth": "thru", "axis": "z",
             "positions": [[20, 30], [80, 30]], "tol": 0.1},
            {"id": "P1", "type": "pocket", "length": 30, "width": 20, "depth": 4, "axis": "+z",
             "positions": [[50, 30]], "tol": 0.1},
        ],
    }


def _make_auto():
    app = FakeApp()
    auto = SolidWorksAutomation()
    auto._sw_app = app
    auto._connected = True
    return auto, app


def _good_obs():
    return {
        "analyze_part": {
            "success": True,
            "data": {
                "unit": "mm",
                "size": [100.0, 60.0, 10.0],
                "bbox_min": [0.0, 0.0, 0.0],
                "bbox_max": [100.0, 60.0, 10.0],
                "material": "6061-T6",
                "hole_groups": [
                    {"diameter": 6.6, "count": 2, "thru": True, "depth": 10.0,
                     "axis": [0, 0, 1], "centers": [[20.0, 30.0, 10.0], [80.0, 30.0, 10.0]]},
                ],
            },
        },
        "list_features": {"success": True, "data": {"features": [{"name": "Fillet1", "type": "Fillet"}]}},
        "get_mass_properties": {"success": True, "data": {"volume_mm3": 57000.0, "mass_kg": 0.15}},
        "recognize_holes": {"success": True, "data": {"holes": []}},
        "list_faces": {"success": True, "data": {"faces": []}},
    }


def test_load_formats_and_errors(tmp_path):
    spec = _valid_spec()
    p = tmp_path / "plate.json"
    p.write_text(json.dumps(spec), encoding="utf-8")

    assert _load(spec, None) == spec
    assert _load(json.dumps(spec), None) == spec
    assert _load(str(p), None) == spec
    assert _load(None, str(p)) == spec

    with pytest.raises(json.JSONDecodeError):
        _load("{not json", None)
    with pytest.raises(FileNotFoundError):
        _load(None, str(tmp_path / "missing.json"))


def test_plan_part_valid_orders_steps_and_stores_current(tmp_path):
    auto, _ = _make_auto()
    p = tmp_path / "spec.json"
    p.write_text(json.dumps(_valid_spec()), encoding="utf-8")

    res = auto.plan_part(spec_path=str(p))
    assert res["success"] is True
    steps = res["data"]["build_order"]
    step_nums = [s["step"] for s in steps]
    assert step_nums == sorted(step_nums)
    assert step_nums == [0, 2, 3, 5, 6]
    assert auto._spec_current["name"] == "TestPlate"
    assert "analyze_part" in res["data"]["observations"]


def test_plan_part_accepts_json_string_and_rejects_bad_spec(tmp_path):
    auto, _ = _make_auto()
    r_json = auto.plan_part(spec=json.dumps(_valid_spec("FromStr")))
    assert r_json["success"] is True
    assert r_json["data"]["spec"]["name"] == "FromStr"

    r_missing = auto.plan_part(spec_path=str(tmp_path / "nope.json"))
    assert r_missing["success"] is False
    assert r_missing["error_code"] == int(SwErrors.swInvalidInput)

    r_bad = auto.plan_part(spec={"schema": "part-spec@1"})
    assert r_bad["success"] is False
    assert r_bad["data"]["errors"]


def test_spec_observe_dispatches_and_isolates_exceptions(monkeypatch):
    auto, _ = _make_auto()
    monkeypatch.setattr(auto, "analyze_part", lambda unit=None: {"success": True, "data": {"unit": unit}})
    monkeypatch.setattr(auto, "list_features", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(auto, "get_mass_properties", lambda unit=None: {"success": True, "data": {}})

    obs = auto._spec_observe(["analyze_part", "list_features", "get_mass_properties", "unknown_tool"], "inch")
    assert obs["analyze_part"]["data"]["unit"] == "inch"
    assert obs["list_features"] == {"success": False, "message": "boom"}
    assert "get_mass_properties" in obs
    assert "unknown_tool" not in obs


def test_verify_against_spec_preconditions(tmp_path):
    auto, app = _make_auto()

    # No spec passed and no plan_part called yet
    r0 = auto.verify_against_spec()
    assert r0["success"] is False
    assert r0["error_code"] == int(SwErrors.swInvalidInput)

    # Unreadable spec path
    r_bad_path = auto.verify_against_spec(spec_path=str(tmp_path / "missing.json"))
    assert r_bad_path["success"] is False

    # Invalid spec
    r_invalid = auto.verify_against_spec(spec={"schema": "part-spec@1"})
    assert r_invalid["success"] is False and r_invalid["data"]["errors"]

    # No active document
    r_nodoc = auto.verify_against_spec(spec=_valid_spec())
    assert r_nodoc["success"] is False
    assert r_nodoc["error_code"] == int(SwErrors.swNoActiveDocument)

    # Non-part active documents rejected (assembly=2, drawing=3)
    for dtype in (2, 3):
        app.add(f"Doc{dtype}", dtype=dtype, activate=True)
        r_wrong = auto.verify_against_spec(spec=_valid_spec())
        assert r_wrong["success"] is False
        assert r_wrong["error_code"] == int(SwErrors.swInvalidInput)


def test_verify_against_spec_uses_planned_spec_and_tracks_diff(monkeypatch):
    auto, app = _make_auto()
    app.add("Plate1", dtype=1, activate=True)
    obs1 = _good_obs()
    obs2 = _good_obs()
    obs2["analyze_part"]["data"]["size"] = [105.0, 60.0, 10.0]
    obs2["analyze_part"]["data"]["bbox_max"] = [105.0, 60.0, 10.0]

    queue = [obs1, obs2]
    monkeypatch.setattr(auto, "_spec_observe", lambda need, unit: queue.pop(0))

    assert auto.plan_part(spec=_valid_spec())["success"] is True

    r1 = auto.verify_against_spec()
    assert r1["success"] is True
    assert "changes_since_last_verify" not in r1["data"]
    assert r1["data"]["met"] > 0

    r2 = auto.verify_against_spec()
    assert r2["success"] is True
    assert "changes_since_last_verify" in r2["data"]
    assert r2["data"]["changes_since_last_verify"]["changed"] is True
    assert r2["data"]["missed"] > 0
    assert "Missed:" in r2["message"]
