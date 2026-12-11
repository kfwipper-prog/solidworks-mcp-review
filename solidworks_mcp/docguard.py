"""
Document guard: keep tools away from the user's own documents.
--------------------------------------------------------------

The user may have their own work open in the same SolidWorks session. The rule: this server never
closes, quits, saves in place, re-points through Save As, or overwrites a document unless it can
prove the document is its own. Ownership is *registered at the verified create/open sites*, not
guessed from snapshots:

* ``register_created(doc)``: the server made this document (NewDocument, an import into a new
  document). Kind "scratch". It may be closed, saved under a new name, and saved in place once it
  points at a file this server wrote.
* ``register_opened(doc)``: the server loaded a file that was *not already open* (verified before
  OpenDoc6 by listing the open documents and asking GetOpenDocumentByName, and after it by checking
  the returned instance is new). Kind "opened". It may be closed and saved under a new name, but
  never saved in place over the file it was loaded from: permission to close does not imply
  permission to overwrite.
* Everything else (the user's documents, a document OpenDoc6 handed back because it was already
  open, a document the user opened during a tool call, a model borrowed from the active window or a
  drawing's reference) has no record, and every mutation of it is refused.

Records are tied to the document *instance* (COM identity), not to its path or title, so a
different instance reopened under the same path or title never inherits an old record. Records of
documents that are no longer open are dropped whenever the server lists the open documents.

Cleanup after a failed call: ``begin_call()`` marks the start of each tool call, and
``made_this_call()`` lists the documents registered since then (newest first). When a tool fails
partway, the server closes exactly those, so an unfinished drawing or a part it opened only for
the call does not stay behind. Documents from earlier calls (scratch parts the user is still working
on) and every document the server does not own are never touched. A tool that deliberately leaves
its work open on a failed result (e.g. a drawing that was built but could not be saved) calls
``keep(doc)``.

There is no override flag: a caller cannot turn the guard off.
"""

import itertools
import os
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Optional, Set

NATIVE_EXTS = (".sldprt", ".sldasm", ".slddrw")

SCRATCH = "scratch"      # created by this server
OPENED = "opened"        # a file that was not open, opened by this server

ACTIONS = ("close", "save", "save_as")


def doc_key(path: Optional[str], title: Optional[str]) -> str:
    """Stable key for an open document: its path, or its title when it was never saved."""
    if path:
        return os.path.normcase(os.path.abspath(path)).lower()
    return "title:" + (title or "")


def same_instance(a: Any, b: Any) -> bool:
    """True when a and b are the same document object. pywin32 compares two COM wrappers by their
    IUnknown pointer, so two wrappers of one SolidWorks document compare equal; fakes compare by
    identity. Anything that cannot be compared is treated as different."""
    if a is None or b is None:
        return False
    if a is b:
        return True
    try:
        return bool(a == b)
    except Exception:
        return False


@dataclass
class DocRecord:
    instance: Any
    kind: str                         # SCRATCH or OPENED
    key: str                          # key when registered
    serial: int
    written: Set[str] = field(default_factory=set)   # files this server wrote by Save As / Save
    keep: bool = False                # left open on purpose even if the call fails

    def describe(self) -> str:
        return "created by this server" if self.kind == SCRATCH else "opened from disk by this server"


class DocGuard:
    """Which open document instances this server may close or save, and how."""

    def __init__(self):
        self.records: List[DocRecord] = []
        self._serial = itertools.count(1)
        self._last_serial = 0
        self._call_floor: Optional[int] = None    # first serial of the current tool call

    # ---------------------------------------------------------------- registration
    def register_created(self, doc, key: str = "") -> Optional[DocRecord]:
        return self._register(doc, SCRATCH, key)

    def register_opened(self, doc, key: str = "") -> Optional[DocRecord]:
        return self._register(doc, OPENED, key)

    def _register(self, doc, kind, key) -> Optional[DocRecord]:
        if doc is None:
            return None
        rec = self.record_for(doc)
        if rec is not None:
            # never upgrade: a document first seen as opened stays opened
            return rec
        self._last_serial = next(self._serial)
        rec = DocRecord(instance=doc, kind=kind, key=key or "", serial=self._last_serial)
        self.records.append(rec)
        return rec

    def record_for(self, doc) -> Optional[DocRecord]:
        for r in self.records:
            if same_instance(r.instance, doc):
                return r
        return None

    def note_written(self, doc, key: str) -> None:
        """The server wrote `key` from this document (Save As that re-points it, or a Save)."""
        rec = self.record_for(doc)
        if rec is not None and key and not key.startswith("title:"):
            rec.written.add(key)

    def keep(self, doc) -> None:
        """Leave this document open even if the current call fails (its result says it is open)."""
        rec = self.record_for(doc)
        if rec is not None:
            rec.keep = True

    # ---------------------------------------------------------------- per-call bookkeeping
    def begin_call(self) -> None:
        """A tool call starts: documents registered from now on belong to this call."""
        self._call_floor = self._last_serial + 1

    def end_call(self) -> None:
        self._call_floor = None

    def made_this_call(self) -> List[DocRecord]:
        """Records registered since begin_call(), newest first (a drawing before the model it shows),
        without those marked keep. Outside a call: none, so nothing can be cleaned up by mistake."""
        if self._call_floor is None:
            return []
        recs = [r for r in self.records if r.serial >= self._call_floor and not r.keep]
        return sorted(recs, key=lambda r: -r.serial)

    def forget(self, doc) -> None:
        self.records = [r for r in self.records if not same_instance(r.instance, doc)]

    def prune(self, open_instances: Optional[Iterable[Any]]) -> None:
        """Drop records of documents that are no longer open. None (the list could not be read)
        changes nothing."""
        if open_instances is None:
            return
        inst = list(open_instances)
        self.records = [r for r in self.records if any(same_instance(r.instance, d) for d in inst)]

    # The server calls these around every tool call. They only prune: a document appearing during
    # a call is never assumed to be the server's.
    def before_call(self, open_instances: Optional[Iterable[Any]]) -> None:
        self.prune(open_instances)

    def after_call(self, open_instances: Optional[Iterable[Any]], tool: str = "") -> None:
        self.prune(open_instances)

    # ---------------------------------------------------------------- questions
    def refusal(self, doc, key: str, action: str) -> Optional[str]:
        """None when `action` ('close', 'save' in place, 'save_as' that re-points the document) is
        allowed on this document instance, else the reason it is not."""
        if action not in ACTIONS:
            return f"unknown action {action!r}"
        rec = self.record_for(doc)
        if rec is None:
            return ("it was not created or opened by this server in this session, so it is treated as "
                    "the user's document")
        if action in ("close", "save_as"):
            return None
        # save in place
        if key.startswith("title:"):
            return None if rec.kind == SCRATCH else "it has no file of its own yet"
        if key in rec.written:
            return None
        if rec.kind == OPENED:
            return ("it was opened from a file this server did not write; saving in place would "
                    "overwrite that file")
        return "its file was not written by this server; saving in place would overwrite it"

    def can_close(self, doc, key: str = "") -> bool:
        return self.refusal(doc, key, "close") is None

    def can_save_in_place(self, doc, key: str) -> bool:
        return self.refusal(doc, key, "save") is None

    def describe(self, doc) -> str:
        rec = self.record_for(doc)
        return rec.describe() if rec else "the user's document (not created or opened by this server)"


def write_target_problem(target: str, own_path: Optional[str] = None,
                         open_paths: Optional[Iterable[str]] = (), overwrite: bool = False) -> Optional[str]:
    """Why writing a file to `target` (a SolidWorks file or an export) is unsafe, or None when it is fine.

    * open_paths=None means the open documents could not be listed: the destination cannot be
      verified, so nothing may be written.
    * Never write over a file that another open document is using.
    * Never replace any existing file: a native SolidWorks file (.sldprt/.sldasm/.slddrw) or an
      export (PDF, STEP, DXF, image, ...), unless it is the document's own file or overwrite=True was
      given. An export someone already has may be the one they sent out or marked up.
    """
    if open_paths is None:
        return (f"could not list the open documents, so it is not possible to check that {target} is "
                f"not open in SolidWorks; nothing was written")
    t = os.path.normcase(os.path.abspath(target))
    own = os.path.normcase(os.path.abspath(own_path)) if own_path else None
    for p in open_paths:
        if not p:
            continue
        other = os.path.normcase(os.path.abspath(p))
        if t == own == other:
            continue
        try:
            # Resolve existing aliases (including hard links) before honoring overwrite.
            if t == other or os.path.samefile(t, other):
                return f"{target} is open in SolidWorks; pick a different file name"
        except FileNotFoundError:
            continue
        except OSError as ex:
            return f"Could not verify whether {target} is already open: {ex}"
    if t == own:
        return None
    if os.path.exists(target) and not overwrite:
        verb = "Save" if target.lower().endswith(NATIVE_EXTS) else "Export"
        return (f"{target} already exists and would be replaced. {verb} under a new name, or pass "
                f"overwrite=true only if the user said this file may be replaced.")
    return None


def existing_targets(paths: Iterable[str]) -> List[str]:
    """The files among `paths` that already exist (checked before a multi-file export writes anything)."""
    return [p for p in paths if p and os.path.exists(p)]


def unique_path(path: str) -> str:
    """`path` if it does not exist yet, else the first free 'name (2).ext', 'name (3).ext', ..."""
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{stem} ({n}){ext}"):
        n += 1
    return f"{stem} ({n}){ext}"
