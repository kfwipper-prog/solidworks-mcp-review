"""The execute_python sandbox: the switch that turns the tool on, the text check that refuses
calls which close the user's documents, the GuardedCom proxy, and the runner itself.

Moved out of server.py without changes; server.py re-exports these names, so server.GuardedCom,
server._execute_python_fixed and the rest still work. The guard stops mistakes, not deliberate
bypasses: execute_python runs arbitrary Python with the server's rights, which is why it is off
unless the user sets SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1.
"""

import io
import os
import sys
import json
import traceback
from typing import Dict

from .constants import SwErrors


def run(code: str, sw_automation) -> Dict:
    """Execute custom Python code with access to SolidWorks (the execute_python tool).

    Captures stdout, stderr and the 'result' variable. sw_automation is the server's
    SolidWorksAutomation; server._execute_python_fixed passes it in."""
    blocked = _execute_python_blocked(code)
    if blocked:
        return sw_automation._result(False, blocked, SwErrors.swInvalidInput)
    if not _execute_python_enabled():
        return sw_automation._result(False,
            "execute_python is off: arbitrary Python with raw COM access could close or save the user's "
            "documents, which the document guard cannot stop. Use the dedicated tools. The user can turn it on "
            "by starting the server with SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON=1.", SwErrors.swInvalidInput)
    try:
        if not sw_automation.is_connected:
            r = sw_automation.connect()
            if not r["success"]:
                return r
        
        import math
        import os as os_module
        
        # Prepare execution context. sw and doc are guarded proxies: close / save / Save As calls go
        # through the document guard. This stops mistakes, not deliberate bypasses (the code can import
        # win32com itself), which is why the tool is off unless the user turned it on.
        app = sw_automation.app
        exec_globals = {
            'sw': GuardedCom(app, sw_automation) if app is not None else None,
            'doc': GuardedCom(app.ActiveDoc, sw_automation) if app is not None and app.ActiveDoc is not None else None,
            
            # Standard libraries
            'math': math,
            'os': os_module,
            'json': json,
            
            # Result placeholder
            'result': None,
        }
        
        # Capture stdout and stderr
        old_stdout = sys.stdout
        old_stderr = sys.stderr
        captured_stdout = io.StringIO()
        captured_stderr = io.StringIO()
        
        try:
            sys.stdout = captured_stdout
            sys.stderr = captured_stderr
            
            # Execute the code
            exec(code, exec_globals)
            
        finally:
            # Always restore stdout/stderr
            sys.stdout = old_stdout
            sys.stderr = old_stderr
        
        # Get captured output
        stdout_text = captured_stdout.getvalue()
        stderr_text = captured_stderr.getvalue()
        result_val = exec_globals.get('result')
        
        # Build response message
        message_parts = []
        
        if stdout_text:
            message_parts.append(f"=== Output ===\n{stdout_text.rstrip()}")
        
        if stderr_text:
            message_parts.append(f"=== Stderr ===\n{stderr_text.rstrip()}")
        
        if result_val is not None:
            message_parts.append(f"=== Result ===\n{result_val}")
        
        if not message_parts:
            message_parts.append("Code executed successfully (no output)")
        
        return {
            "success": True,
            "message": "\n\n".join(message_parts),
            "error_code": 0,
            "error_name": "swSuccess",
            "data": {
                "stdout": stdout_text,
                "stderr": stderr_text,
                "result": str(result_val) if result_val is not None else None
            }
        }
        
    except SyntaxError as e:
        return {
            "success": False,
            "message": f"Syntax error: {e}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {"error_type": "SyntaxError", "details": str(e)}
        }
        
    except Exception as e:
        tb = traceback.format_exc()
        return {
            "success": False,
            "message": f"Execution error: {e}\n\nTraceback:\n{tb}",
            "error_code": 999,
            "error_name": "swUnknownError",
            "data": {
                "error_type": type(e).__name__,
                "error_message": str(e),
                "traceback": tb
            }
        }


# Calls that close documents or SolidWorks itself. The user may have their own work open, and
# these discard it without asking. close_document goes through the scratch-document guard instead.
_BLOCKED_CALLS = {
    "closealldocuments": "CloseAllDocuments closes every open document, including the user's",
    "exitapp": "ExitApp quits SolidWorks with the user's documents in it",
    "closedoc": "CloseDoc can close the user's documents; use the close_document tool (it only closes scratch documents)",
    "quitdoc": "QuitDoc can close the user's documents; use the close_document tool (it only closes scratch documents)",
}


def _execute_python_enabled() -> bool:
    """execute_python is outside the document guard, so only the user can turn it on: an environment
    variable read when the tool runs, never a tool argument."""
    return os.environ.get("SOLIDWORKS_MCP_ALLOW_EXECUTE_PYTHON", "").strip().lower() in ("1", "true", "yes")


# Methods that close, save or re-point documents, by name (lower case). On the guarded proxies they go
# through the same checks as the close_document / save_document tools. Any other method whose name starts
# with one of _GUARDED_PREFIXES (SaveSilent, SaveAsCopy2, CloseAndReopen2, ...) is refused outright.
_GUARDED_METHODS = {"closedoc", "quitdoc", "closealldocuments", "exitapp", "save", "save2", "save3", "saveas",
                    "saveas2", "saveas3", "saveas4", "savetofile3", "savebmp"}
_GUARDED_PREFIXES = ("save", "close", "quit")


def _is_guarded(low: str) -> bool:
    return low in _GUARDED_METHODS or low.startswith(_GUARDED_PREFIXES)


class GuardedCom:
    """A thin proxy over a SolidWorks COM object for execute_python. Reads and ordinary calls pass
    through (returned objects, including the items of returned tuples and lists, are wrapped again;
    wrapped arguments are unwrapped); close / save methods are refused unless the document guard allows
    them. Names starting with "_" (the raw object, pywin32's _oleobj_) are not handed out, so the raw
    COM object is not one attribute away. This stops mistakes, not deliberate bypasses."""

    __slots__ = ("_GuardedCom__obj", "_GuardedCom__auto")

    def __init__(self, obj, automation):
        object.__setattr__(self, "_GuardedCom__obj", obj)
        object.__setattr__(self, "_GuardedCom__auto", automation)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(f"{name} is not available on a guarded SolidWorks object")
        low = name.lower()
        auto = self.__auto
        if _is_guarded(low):
            return lambda *a, **k: _guarded_call(auto, name, low, a, k)
        val = getattr(self.__obj, name)
        if callable(val):
            return lambda *a, **k: _wrap(val(*[_unwrap(x) for x in a],
                                             **{kk: _unwrap(v) for kk, v in k.items()}), auto)
        return _wrap(val, auto)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            raise AttributeError(f"{name} cannot be set on a guarded SolidWorks object")
        setattr(self.__obj, name, _unwrap(value))

    def __eq__(self, other):
        return self.__obj == _unwrap(other)

    __hash__ = None


def _unwrap(x):
    if isinstance(x, GuardedCom):
        return object.__getattribute__(x, "_GuardedCom__obj")
    if isinstance(x, (tuple, list)):
        return type(x)(_unwrap(v) for v in x)
    return x


def _wrap(val, auto):
    if val is None or isinstance(val, (str, bytes, int, float, bool)):
        return val
    if isinstance(val, (tuple, list)):
        return type(val)(_wrap(v, auto) for v in val)
    if isinstance(val, dict):
        return {k: _wrap(v, auto) for k, v in val.items()}
    return GuardedCom(val, auto)


def _guarded_call(auto, name, low, args, kwargs):
    if low in ("closealldocuments", "exitapp"):
        raise PermissionError(f"{name} refused: it closes the user's documents")
    if low in ("closedoc", "quitdoc"):
        title = args[0] if args else kwargs.get("Name")
        named = [d for d in auto._open_docs() if auto._get_doc_title(d) == title]
        if len(named) != 1:
            raise PermissionError(f"{name} refused: no single open document is titled {title!r}")
        refusal = auto._close_doc(named[0], quit=(low == "quitdoc"))
        if refusal is not None:
            raise PermissionError(refusal["message"])
        return True
    raise PermissionError(f"{name} refused in execute_python: use save_document or export_file, which go "
                          f"through the document guard")


def _execute_python_blocked(code: str):
    """Reason the code is refused, or None. A plain text check: it stops mistakes, not attackers
    (execute_python runs arbitrary Python with the server's rights by design)."""
    import re
    low = code.lower()
    for word, why in _BLOCKED_CALLS.items():
        if re.search(r"\b" + word + r"\b", low):
            return f"execute_python refused: {why}."
    return None
