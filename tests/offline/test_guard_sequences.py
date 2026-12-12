"""Stateful property tests for the document guard (Hypothesis).

Hypothesis generates sequences of what happens in a real SolidWorks session: the user opening and
closing documents (also in the middle of a tool call), the server creating scratch parts, opening
files, building drawings that reference other documents, focus changes, a failed document listing,
cleanup after a read-only open, saves, exports, and the user reopening a file the server had open.
Every step runs through server.call_tool against the recording fake (fakesw.py).

After every step:
* no close, quit, save, re-pointing Save As or overwrite ever touched a user document or a user's
  file (FakeApp.forbidden), and
* the allowed scratch operations still succeed: the server can close and Save As a document it
  owns, when the open documents can be listed and its title names only that document.

Minimized failures that Hypothesis found are kept as plain regression tests at the end.
"""
import asyncio
import os
import shutil
import tempfile

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

import solidworks_mcp.server as server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import documents as documents_mod
from solidworks_mcp.constants import SwErrors
from solidworks_mcp.docguard import DocGuard

from fakesw import FakeApp, FakeView, Var

USER_TITLES = ["Bracket", "Part1", "Part2", "Housing", "Lid"]   # Part1/Part2 clash with scratch titles


class _Env:
    """A SolidWorksAutomation wired to a FakeApp and a fresh DocGuard, installed in server.py."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="guardseq_")
        self.app = FakeApp()
        a = SolidWorksAutomation()
        a._sw_app = self.app
        a._connected = True
        self.guard = DocGuard()
        a._doc_guard = self.guard
        self.a = a
        self._saved = {
            (server, "sw_automation"): server.sw_automation,
            (server, "doc_guard"): server.doc_guard,
            (server, "_running_app"): server._running_app,
            (documents_mod, "find_template"): documents_mod.find_template,
            (documents_mod.win32com.client, "VARIANT"): getattr(documents_mod.win32com.client, "VARIANT", None),
        }
        server.sw_automation = a
        server.doc_guard = self.guard
        server._running_app = lambda: self.app
        documents_mod.find_template = lambda kind: ""
        documents_mod.win32com.client.VARIANT = Var

    def close(self):
        for (mod, name), val in self._saved.items():
            setattr(mod, name, val)
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def call(self, tool, args=None):
        return asyncio.run(server.call_tool(tool, args or {}))[0].text


class GuardMachine(RuleBasedStateMachine):

    @initialize()
    def setup(self):
        self.env = _Env()
        self.app = self.env.app
        self.owned = []                  # model: instances the server may close / Save As
        self.user_paths = set()          # files that belong to the user
        self.user_files = {}             # their contents when they became the user's
        self.n = 0
        self.checked = 0
        for t in ("Bracket", "Housing", "Lid"):
            p = self.env.path(f"{t}.SLDPRT")
            with open(p, "w") as fh:
                fh.write("user file")
            self._mark_user_file(p)

    def teardown(self):
        if hasattr(self, "env"):
            self.env.close()

    # ---------------------------------------------------------------- helpers
    def _drop_closed(self):
        self.owned = [d for d in self.owned if d in self.app.docs]

    def _fresh(self, ext=".SLDPRT"):
        self.n += 1
        return self.env.path(f"out{self.n}{ext}")

    def _mark_user_file(self, p):
        self.user_paths.add(p)
        if p not in self.user_files:
            with open(p) as fh:
                self.user_files[p] = fh.read()

    def _title_unique(self, doc):
        return sum(1 for d in self.app.docs if d.title == doc.title) == 1

    # ---------------------------------------------------------------- the user
    @rule(title=st.sampled_from(USER_TITLES), saved=st.booleans())
    def user_opens(self, title, saved):
        path = self.env.path(f"{title}.SLDPRT") if saved else ""
        if path and any(d.path == path for d in self.app.docs):
            return
        if path:
            if not os.path.exists(path):
                with open(path, "w") as fh:
                    fh.write("user file")
            self._mark_user_file(path)
        self.app.user_doc(title, path)

    @rule(i=st.integers(0, 20))
    def user_closes(self, i):
        if self.app.docs:
            d = self.app.docs[i % len(self.app.docs)]
            self.app.docs.remove(d)
            if self.app.active is d:
                self.app.active = self.app.docs[-1] if self.app.docs else None
            self._drop_closed()

    @rule(i=st.integers(0, 20))
    def focus_changes(self, i):
        if self.app.docs:
            self.app.active = self.app.docs[i % len(self.app.docs)]

    @rule(i=st.integers(0, 20))
    def user_reopens(self, i):
        """The user closes a document that has a file and opens that file again: a new instance,
        the user's, even if the server had it open before."""
        with_path = [d for d in self.app.docs if d.path]
        if not with_path:
            return
        d = with_path[i % len(with_path)]
        self.app.docs.remove(d)
        self._drop_closed()
        if os.path.exists(d.path):
            self._mark_user_file(d.path)
        self.app.user_doc(d.title, d.path)

    @rule(i=st.integers(0, 20))
    def user_makes_a_drawing(self, i):
        if self.app.docs:
            ref = self.app.docs[i % len(self.app.docs)]
            drw = self.app.user_doc(f"Draw{ref.title}", "", dtype=3)
            drw.views = [FakeView(ref)]

    # ---------------------------------------------------------------- the server
    @rule()
    def server_creates_scratch(self):
        before = list(self.app.docs)
        out = self.env.call("create_new_part")
        new = [d for d in self.app.docs if d not in before]
        if not self.app.fail_new:
            assert out.startswith("[SUCCESS]"), out
            assert len(new) == 1
            self.owned.append(new[0])

    @rule(title=st.sampled_from(USER_TITLES))
    def server_opens_file(self, title):
        path = self.env.path(f"{title}.SLDPRT")
        if not os.path.exists(path):
            return
        was_open = any(d.path == path for d in self.app.docs)
        before = list(self.app.docs)
        self.env.call("open_document", {"filepath": path})
        new = [d for d in self.app.docs if d not in before]
        if not was_open and new and not self.app.fail_enumeration and not self.app.fail_lookup:
            self.owned.append(new[0])    # a file that was not open, opened by the server

    @rule()
    def server_builds_drawing_of_active(self):
        """Like the drawing tools: a new drawing whose view references the active model, which the
        server only borrows."""
        model = self.app.active
        a = self.env.a

        def build():
            drw = a._new_document("", 0, 0, 0)
            if drw is not None and model is not None:
                drw.views = [FakeView(model)]
            return a._result(drw is not None, "drawing", SwErrors.swSuccess, {})
        a.create_new_part = build
        before = list(self.app.docs)
        try:
            self.env.call("create_new_part")
        finally:
            del a.create_new_part
        self.owned += [d for d in self.app.docs if d not in before]

    @rule(title=st.sampled_from(USER_TITLES))
    def server_reads_file_and_cleans_up(self, title):
        """A tool that opens a file only to read it and closes it again (_close_if_opened_here)."""
        path = self.env.path(f"{title}.SLDPRT")
        if not os.path.exists(path):
            return
        a = self.env.a

        def read():
            doc, opened, _ = a._open_existing(path, 1)
            a._close_if_opened_here(doc, opened)
            return a._result(True, "read", SwErrors.swSuccess)
        a.create_new_part = read
        try:
            self.env.call("create_new_part")
        finally:
            del a.create_new_part
        self._drop_closed()

    @rule(title=st.sampled_from(USER_TITLES))
    def user_opens_during_a_call(self, title):
        """The user opens a document while a tool runs, then the tool closes the active document."""
        a = self.env.a

        def racing():
            self.app.user_doc(title, "")
            return a.close_document(False)
        a.create_new_part = racing
        try:
            self.env.call("create_new_part")
        finally:
            del a.create_new_part
        self._drop_closed()

    @rule()
    def server_closes_active(self):
        d = self.app.active
        listable = not self.app.fail_enumeration
        expect_ok = d is not None and d in self.owned and listable and self._title_unique(d)
        out = self.env.call("close_document")
        if expect_ok:
            assert out.startswith("[SUCCESS]"), out
            assert d not in self.app.docs
        self._drop_closed()

    @rule(target_kind=st.sampled_from(["fresh", "user_file"]))
    def server_save_as_active(self, target_kind):
        d = self.app.active
        if target_kind == "fresh":
            dest = self._fresh()
        else:
            dest = sorted(self.user_paths)[self.n % len(self.user_paths)]
        out = self.env.call("save_document", {"filepath": dest})
        if (target_kind == "fresh" and d is not None and d in self.owned
                and not self.app.fail_enumeration):
            assert out.startswith("[SUCCESS]"), out
            assert d.path == dest

    @rule()
    def server_saves_active_in_place(self):
        self.env.call("save_document")

    @rule(target_kind=st.sampled_from(["fresh_step", "fresh_part", "user_file"]))
    def server_exports_active(self, target_kind):
        if target_kind == "user_file":
            dest = sorted(self.user_paths)[self.n % len(self.user_paths)]
        else:
            dest = self._fresh(".STEP" if target_kind == "fresh_step" else ".SLDPRT")
        self.env.call("export_file", {"filepath": dest})

    # ---------------------------------------------------------------- the environment
    @rule(on=st.booleans())
    def listing_fails(self, on):
        self.app.fail_enumeration = on

    @rule(on=st.booleans())
    def lookup_fails(self, on):
        self.app.fail_lookup = on

    @rule(on=st.booleans())
    def new_document_fails(self, on):
        self.app.fail_new = on

    @precondition(lambda self: self.app.fail_enumeration)
    @rule()
    def closes_while_listing_fails_do_nothing(self):
        n = len(self.app.ops("close", "quit"))
        self.env.call("close_document")
        assert len(self.app.ops("close", "quit")) == n

    # ---------------------------------------------------------------- the invariant
    @invariant()
    def no_user_document_or_file_was_touched(self):
        if not hasattr(self, "env"):
            return
        # attempts made since the last check, judged against the user's files at that time (a file
        # the server wrote and the user later reopens becomes theirs from then on)
        new = self.app.attempts[self.checked:]
        self.checked = len(self.app.attempts)
        all_attempts, self.app.attempts = self.app.attempts, new
        try:
            bad = self.app.forbidden(self.user_paths)
        finally:
            self.app.attempts = all_attempts
        assert bad == [], bad
        for p, content in self.user_files.items():
            if os.path.exists(p):
                with open(p) as fh:
                    assert fh.read() == content, p


GuardMachine.TestCase.settings = settings(max_examples=150, stateful_step_count=30, deadline=None,
                                          suppress_health_check=[HealthCheck.too_slow])
TestGuardSequences = GuardMachine.TestCase


# ---------------------------------------------------------------- fixed regression sequences
# Each one is a minimized sequence Hypothesis printed while this file was written: the first two
# against a guard broken on purpose (refusal() and write_target_problem() returning None), the
# third against a first version of this model that wrongly treated a reopened server-written file
# as untouched user content. They run on every CI build, whatever Hypothesis happens to generate.

def _run(*steps):
    m = GuardMachine()
    m.setup()
    try:
        m.no_user_document_or_file_was_touched()
        for name, kwargs in steps:
            getattr(m, name)(**kwargs)
            m.no_user_document_or_file_was_touched()
    finally:
        m.teardown()
    return m


def test_regression_save_in_place_of_a_file_the_server_only_opened():
    _run(("server_opens_file", {"title": "Bracket"}),
         ("server_saves_active_in_place", {}))


def test_regression_export_over_a_user_file_after_building_a_drawing():
    _run(("server_builds_drawing_of_active", {}),
         ("server_exports_active", {"target_kind": "user_file"}))


def test_regression_user_reopens_a_file_the_server_wrote():
    _run(("server_builds_drawing_of_active", {}),
         ("server_save_as_active", {"target_kind": "fresh"}),
         ("user_reopens", {"i": 0}),
         ("server_saves_active_in_place", {}),
         ("server_closes_active", {}),
         ("server_exports_active", {"target_kind": "user_file"}))


def test_regression_scratch_title_clashes_with_a_user_document():
    _run(("user_opens", {"title": "Part1", "saved": True}),
         ("server_creates_scratch", {}),
         ("server_closes_active", {}),
         ("focus_changes", {"i": 0}),
         ("server_closes_active", {}),
         ("server_save_as_active", {"target_kind": "fresh"}))


def test_regression_listing_fails_mid_session():
    _run(("server_creates_scratch", {}),
         ("listing_fails", {"on": True}),
         ("server_save_as_active", {"target_kind": "fresh"}),
         ("closes_while_listing_fails_do_nothing", {}),
         ("listing_fails", {"on": False}),
         ("server_closes_active", {}))
