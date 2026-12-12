"""The package imports without SolidWorks, and the automation mixins don't shadow each other by accident."""

import asyncio
import importlib
import pkgutil

import pytest

import solidworks_mcp
import solidworks_mcp.automation as automation
from solidworks_mcp.automation import SolidWorksAutomation

MODULES = sorted(m.name for m in pkgutil.walk_packages(solidworks_mcp.__path__, "solidworks_mcp.")
                 if ".backup_" not in m.name)

# Methods defined in more than one mixin on purpose ({name: class that wins}). The first class in the
# MRO wins. Empty since drawing.py's old create_detailed_drawing was removed.
KNOWN_SHADOWED = {}


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)


def test_server_lists_tools():
    from solidworks_mcp import server
    tools = asyncio.run(server.list_tools())
    assert len(tools) > 100


def test_every_mixin_module_is_combined():
    """Each *Operations class in the automation package is a base of SolidWorksAutomation."""
    mixins = set()
    for m in pkgutil.iter_modules(automation.__path__, "solidworks_mcp.automation."):
        mod = importlib.import_module(m.name)
        for obj in vars(mod).values():
            if isinstance(obj, type) and obj.__module__ == mod.__name__ and obj.__name__.endswith("Operations"):
                mixins.add(obj)
    missing = sorted(c.__name__ for c in mixins if c not in SolidWorksAutomation.__mro__)
    assert not missing, f"mixins not in SolidWorksAutomation: {missing}"


def test_no_accidental_method_shadowing():
    owners = {}
    for cls in SolidWorksAutomation.__mro__[1:]:
        for k, v in vars(cls).items():
            if callable(v) and not k.startswith("__"):
                owners.setdefault(k, []).append(cls.__name__)
    shadowed = {k: v for k, v in owners.items() if len(v) > 1}
    assert set(shadowed) == set(KNOWN_SHADOWED), shadowed
    for k, winner in KNOWN_SHADOWED.items():
        assert getattr(SolidWorksAutomation, k).__qualname__.split(".")[0] == winner
