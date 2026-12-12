"""
Small COM helpers that most automation modules need (issue #10, phase 1).

Each module used to define its own copy; they now import these under their old local names
(_nothing, _byref_int, _v / _val), so call sites and tests that patch the module's name are
unchanged.
"""

import win32com.client
import pythoncom


def nothing():
    """A null IDispatch, for COM arguments that take 'Nothing'."""
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def byref_int():
    """A ByRef int (VT_BYREF | VT_I4) for COM out-parameters such as error codes."""
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def com_val(obj, name, *args):
    """Read a COM member that may be a property or a method. SolidWorks 2026 exposes many members
    as properties; call the ones that are plain methods (a COM object itself is callable through
    its default member, so anything with _oleobj_ is returned as is)."""
    val = getattr(obj, name)
    return val(*args) if callable(val) and not hasattr(val, "_oleobj_") else val
