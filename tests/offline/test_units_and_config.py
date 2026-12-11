"""Offline tests for solidworks_mcp/utils/units.py and solidworks_mcp/config.py."""

import json
import logging

import pytest

from solidworks_mcp.config import SolidWorksConfig, get_config, reload_config, save_config
from solidworks_mcp.utils.units import (
    Unit,
    UnitConverter,
    cm,
    ft,
    get_converter,
    inch,
    mm,
    set_default_unit,
    to_inch,
    to_mm,
)


# ---------------------------------------------------------------------------- units.py
@pytest.mark.parametrize("alias,val,expected_m", [
    ("mm", 250.0, 0.25),
    ("millimeter", 10.0, 0.01),
    ("cm", 5.0, 0.05),
    ("m", 1.5, 1.5),
    ("inch", 2.0, 0.0508),
    ("in", 1.0, 0.0254),
    ('"', 0.5, 0.0127),
    ("ft", 1.0, 0.3048),
    ("'", 2.0, 0.6096),
    (Unit.INCH, 1.0, 0.0254),
])
def test_unit_converter_to_and_from_meters(alias, val, expected_m):
    uc = UnitConverter("mm")
    assert uc.to_meters(val, alias) == pytest.approx(expected_m)
    assert uc.from_meters(expected_m, alias) == pytest.approx(val)


def test_unit_converter_default_convert_and_format():
    uc = UnitConverter("inch")
    assert uc.default_unit is Unit.INCH
    assert uc.to_meters(1.0) == pytest.approx(0.0254)
    assert uc.from_meters(0.0254) == pytest.approx(1.0)
    assert uc.convert(25.4, "mm", "inch") == pytest.approx(1.0)
    assert uc.convert(1.0, "ft", "in") == pytest.approx(12.0)
    assert uc.format_dimension(0.0508, precision=2) == "2.00inch"
    assert uc.format_dimension(0.05, "mm", precision=1) == "50.0mm"

    uc.default_unit = "cm"
    assert uc.default_unit is Unit.CENTIMETER


@pytest.mark.parametrize("bad", ["", "mils", "in.", "um", 123])
def test_unit_converter_rejects_unknown_units(bad):
    uc = UnitConverter()
    with pytest.raises(ValueError, match="Unknown unit"):
        uc.to_meters(1.0, bad)
    with pytest.raises(ValueError, match="Unknown unit"):
        uc.default_unit = bad
    with pytest.raises(ValueError, match="Unknown unit"):
        uc.default_unit = None


def test_unit_convenience_functions_and_global_default():
    assert mm(100) == pytest.approx(0.1)
    assert cm(10) == pytest.approx(0.1)
    assert inch(2) == pytest.approx(0.0508)
    assert ft(1) == pytest.approx(0.3048)
    assert to_mm(0.025) == pytest.approx(25.0)
    assert to_inch(0.0254) == pytest.approx(1.0)

    prev = get_converter().default_unit
    try:
        set_default_unit("inch")
        assert get_converter().default_unit is Unit.INCH
        with pytest.raises(ValueError):
            set_default_unit("furlongs")
    finally:
        set_default_unit(prev)


# ---------------------------------------------------------------------------- config.py
def test_config_defaults_and_post_init_validation():
    cfg = SolidWorksConfig()
    assert cfg.exe_path == "auto"
    assert cfg.default_unit == "mm"
    assert cfg.log_level == "INFO"
    assert cfg.audit_log is True

    bad = SolidWorksConfig(default_unit="yards", log_level="TRACE")
    assert bad.default_unit == "mm"
    assert bad.log_level == "INFO"


def test_config_save_load_roundtrip_and_fallbacks(tmp_path):
    path = tmp_path / "sub" / "cfg.json"
    cfg = SolidWorksConfig(default_unit="inch", log_level="debug", audit_log_keep_days=7)
    assert cfg.save(str(path)) is True
    loaded = SolidWorksConfig.load(str(path))
    assert loaded.default_unit == "inch"
    assert loaded.audit_log_keep_days == 7
    assert loaded.to_dict()["default_unit"] == "inch"

    # Missing file -> defaults
    assert SolidWorksConfig.load(str(tmp_path / "missing.json")) == SolidWorksConfig()

    # Invalid JSON -> defaults
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert SolidWorksConfig.load(str(bad_json)) == SolidWorksConfig()

    # Unknown structure -> TypeError caught, returns defaults
    bad_keys = tmp_path / "unknown.json"
    bad_keys.write_text(json.dumps({"unknown_field": 1}), encoding="utf-8")
    assert SolidWorksConfig.load(str(bad_keys)) == SolidWorksConfig()


def test_config_update_log_level_and_reload(tmp_path, monkeypatch):
    cfg = SolidWorksConfig()
    cfg.update(default_unit="cm", nonexistent_key=99)
    assert cfg.default_unit == "cm"
    assert not hasattr(cfg, "nonexistent_key")

    for name, level in [
        ("debug", logging.DEBUG),
        ("INFO", logging.INFO),
        ("Warning", logging.WARNING),
        ("ERROR", logging.ERROR),
        ("CRITICAL", logging.CRITICAL),
    ]:
        cfg.log_level = name
        assert cfg.get_log_level_int() == level

    p = tmp_path / "global_cfg.json"
    p.write_text(json.dumps({"default_unit": "ft"}), encoding="utf-8")
    orig = get_config()
    try:
        reloaded = reload_config(str(p))
        assert reloaded.default_unit == "ft"
        assert get_config().default_unit == "ft"
        out = tmp_path / "saved_global.json"
        assert save_config(str(out)) is True
        assert json.loads(out.read_text(encoding="utf-8"))["default_unit"] == "ft"
    finally:
        monkeypatch.setattr("solidworks_mcp.config.config", orig)
