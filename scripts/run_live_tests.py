"""Run the live SolidWorks tests in parts, restarting SolidWorks when it runs out of memory.

SolidWorks keeps 200-350 MB for every document it has opened, even after the document closes, so a
full run cannot finish in one SolidWorks session. This runs one test file at a time. When the
harness stops at the memory limit (SW_TEST_MAX_MEM_GB, exit code 3), SolidWorks is restarted and the
file is run again from the test that was stopped.

SolidWorks is restarted ONLY when it has no documents open at all. If any document is open (for
example the user's own work), the run stops and says so instead.

    python scripts/run_live_tests.py                  # every file in tests/live
    python scripts/run_live_tests.py test_batch8 ...  # just these files
    python scripts/run_live_tests.py --preflight      # check the machine first; opens and changes nothing
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests" / "live"
sys.path.insert(0, str(ROOT))
from solidworks_mcp import paths  # noqa: E402  (SOLIDWORKS_MCP_EXE / exe_path, else the install folder)

SW_EXE = paths.exe_path() or os.path.join(paths.install_dir(), "SLDWORKS.exe")
MEM_EXIT = 3


def _sw():
    import win32com.client
    return win32com.client.GetActiveObject("SldWorks.Application")


def _sw_running():
    import psutil
    return any((p.info["name"] or "").lower() == "sldworks.exe" for p in psutil.process_iter(["name"]))


def _sw_dialogs():
    """Visible message boxes / dialogs of SolidWorks: [(title, text)]."""
    import psutil
    import win32gui
    import win32process
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "sldworks.exe"}
    found = []

    def text_of(h):
        parts = []
        win32gui.EnumChildWindows(h, lambda c, _: parts.append(win32gui.GetWindowText(c)) or True, None)
        return " ".join(t for t in parts if t.strip())

    def cb(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h) == "#32770" and \
                win32process.GetWindowThreadProcessId(h)[1] in pids:
            found.append((win32gui.GetWindowText(h), text_of(h)))
        return True
    win32gui.EnumWindows(cb, None)
    return found


def restart_solidworks(timeout=300):
    """Close SolidWorks (only when no document is open) and start it again. Returns a message."""
    import pythoncom
    pythoncom.CoInitialize()
    sw = _sw()
    # library parts this repo's tests load (fastener library, test output) are closed first; anything
    # else open belongs to the user and stops the restart
    repo = str(Path(__file__).resolve().parents[1]).lower()
    d, mine = sw.GetFirstDocument, []
    while d is not None:
        p = (d.GetPathName or "").lower()
        if p.startswith(repo):
            mine.append(d.GetTitle)
        d = d.GetNext
    for t in mine:
        sw.CloseDoc(t)
    n = int(sw.GetDocumentCount)
    if n:
        names = []
        d = sw.GetFirstDocument
        while d is not None:
            names.append(d.GetTitle)
            d = d.GetNext
        raise RuntimeError(f"Not restarting SolidWorks: {n} document(s) open ({', '.join(names)}). "
                           "Close them or restart SolidWorks yourself.")
    sw.ExitApp()
    del sw
    t0 = time.time()
    while _sw_running():
        if time.time() - t0 > 120:
            raise RuntimeError("SolidWorks did not exit within 2 minutes")
        time.sleep(2)
    subprocess.Popen([SW_EXE], close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    t0 = time.time()
    seen = None
    while time.time() - t0 < timeout:
        dlg = _sw_dialogs()
        if dlg:
            seen = seen or time.time()
            if time.time() - seen > 30:      # a startup popup waits for a click: report it, never click it
                raise RuntimeError(f"SolidWorks is showing a dialog after the restart: {dlg}. "
                                   "Answer it, then rerun the tests.")
        else:
            seen = None
        try:
            sw = _sw()
            if sw.StartupProcessCompleted:
                sw.Visible = True
                time.sleep(5)
                return f"SolidWorks restarted in {time.time() - t0:.0f} s"
        except Exception:
            pass
        time.sleep(3)
    raise RuntimeError("SolidWorks did not finish starting within 5 minutes")


NIST_KEYS = ("ctc_01", "ctc_03", "ctc_04", "ctc_05", "ftc_06", "ftc_08", "ftc_09", "ftc_11")


def _probe_pywin32():
    import pythoncom  # noqa: F401
    import win32com.client  # noqa: F401
    return True


def _probe_documents():
    """Titles of the documents open in the running SolidWorks (raises if it can't be reached)."""
    import pythoncom
    pythoncom.CoInitialize()
    sw = _sw()
    out, d = [], sw.GetFirstDocument
    while d is not None:
        out.append(d.GetTitle)
        d = d.GetNext
    return str(sw.RevisionNumber), out


def _probe_memory_gb():
    import psutil
    gb = [p.memory_info().private / 2 ** 30 for p in psutil.process_iter(["name"])
          if (p.info["name"] or "").lower() == "sldworks.exe"]
    return max(gb) if gb else None


def preflight(env=None, probes=None):
    """Check the machine before a live run, without opening, closing or changing anything.
    Returns [(level, check, message)] with level "ok", "warn" or "fail"; a "fail" means the live
    tests cannot run as things are."""
    env = os.environ if env is None else env
    p = {"pywin32": _probe_pywin32, "running": _sw_running, "documents": _probe_documents,
         "memory": _probe_memory_gb, "dialogs": _sw_dialogs}
    p.update(probes or {})
    out = []

    def run(name):
        try:
            return True, p[name]()
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"

    ok, v = run("pywin32")
    out.append(("ok", "pywin32", "installed") if ok else
               ("fail", "pywin32", f"not importable ({v}); the live tests need Windows with pywin32"))
    if ok:
        ok, running = run("running")
        if not ok or not running:
            out.append(("fail", "SolidWorks", "not running; start it yourself, the tests never launch it"))
        else:
            ok, v = run("documents")
            if not ok:
                out.append(("fail", "SolidWorks", f"running but not reachable over COM ({v})"))
            else:
                rev, titles = v
                out.append(("ok", "SolidWorks", f"reachable, revision {rev}"))
                if titles:
                    out.append(("warn", "open documents",
                                f"{len(titles)} open ({', '.join(titles[:5])}{', ...' if len(titles) > 5 else ''}). "
                                "The tests never touch them, but run_live_tests.py can only restart SolidWorks "
                                "at the memory limit when nothing is open"))
                else:
                    out.append(("ok", "open documents", "none"))
            ok, dlg = run("dialogs")
            if ok and dlg:
                out.append(("warn", "dialogs", f"SolidWorks shows {len(dlg)} dialog(s): {dlg[:3]}; answer them first"))
            ok, gb = run("memory")
            try:
                limit = float(env.get("SW_TEST_MAX_MEM_GB", "10"))
            except ValueError:
                limit = None
                out.append(("fail", "memory limit", "SW_TEST_MAX_MEM_GB is not a number"))
            if ok and gb is not None and limit is not None:
                lvl = "warn" if gb > 0.8 * limit else "ok"
                out.append((lvl, "memory", f"SolidWorks uses {gb:.1f} GB of the {limit:g} GB limit"
                            + ("; restart it before a long run" if lvl == "warn" else "")))
    nist = Path(env.get("NIST_PARTS_DIR") or ROOT / "reference-parts" / "nist" / "solidworks_native")
    found = [k for k in NIST_KEYS if any(nist.glob(f"nist_{k}_*.SLDPRT"))] if nist.is_dir() else []
    if not found:
        out.append(("warn", "NIST parts", f"none found in {nist}; set NIST_PARTS_DIR or the NIST tests skip"))
    else:
        miss = [k for k in NIST_KEYS if k not in found]
        out.append(("ok" if not miss else "warn", "NIST parts",
                    f"{len(found)} of {len(NIST_KEYS)} found" + (f", missing {', '.join(miss)}" if miss else "")))
    try:
        d = ROOT / "test_output"
        d.mkdir(exist_ok=True)
        probe = d / ".preflight"
        probe.write_text("ok")
        probe.unlink()
        out.append(("ok", "test_output", "writable"))
    except OSError as e:
        out.append(("fail", "test_output", f"not writable ({e})"))
    return out


def main(argv):
    if argv[:1] == ["--preflight"]:
        rows = preflight()
        for lvl, name, msg in rows:
            print(f"[{lvl.upper():4}] {name}: {msg}")
        return 1 if any(r[0] == "fail" for r in rows) else 0
    files = [LIVE / (a if a.endswith(".py") else a + ".py") for a in argv] or \
        sorted(p for p in LIVE.glob("test_*.py") if not p.name.startswith("test_tmp"))
    py = sys.executable
    results = []
    for f in files:
        start = []
        for attempt in range(4):
            cmd = [py, "-m", "pytest", str(f), "-q", "-p", "no:cacheprovider"] + start
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
            out = r.stdout + r.stderr
            tail = [ln for ln in out.splitlines() if re.search(r"\d+ (passed|failed|error)", ln)]
            print(f"{f.name}: {tail[-1] if tail else 'no summary'}", flush=True)
            if r.returncode != MEM_EXIT:
                results.append((f.name, r.returncode, tail[-1] if tail else ""))
                if r.returncode not in (0, 5):
                    print("\n".join(ln for ln in out.splitlines() if ln.startswith(("FAILED", "ERROR"))))
                break
            m = re.search(r"rerun from (\S+?) !?$", out, re.M)
            print("  memory limit:", restart_solidworks(), flush=True)
            if m:
                # skip the tests that already ran in this file
                ran = m.group(1)
                names = subprocess.run([py, "-m", "pytest", str(f), "--collect-only", "-q", "-p",
                                        "no:cacheprovider"], cwd=ROOT, capture_output=True, text=True).stdout
                ids = [ln.strip() for ln in names.splitlines() if "::" in ln]
                key = ran.split("::", 1)[1]
                done = []
                for i in ids:
                    if i.endswith("::" + key):
                        break
                    done.append(i)
                start = sum((["--deselect", i] for i in done), [])
        else:
            results.append((f.name, MEM_EXIT, "stopped: memory limit kept being hit"))
    bad = [r for r in results if r[1] not in (0, 5)]
    print(f"\n{len(results) - len(bad)}/{len(results)} files passed")
    for name, code, summary in bad:
        print(f"  {name}: exit {code} {summary}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
