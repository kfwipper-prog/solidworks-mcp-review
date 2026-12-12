"""
SolidWorks Automation Base
--------------------------
Core automation class with connection management and utility methods.
"""

import os
import time
import logging
import datetime
import traceback
from typing import Optional, Dict, Any, List, Tuple

# COM imports
import win32com.client
import pythoncom

from ..constants import SwErrors, SwPlanes, SwDocumentTypes, SwViews
from ..config import get_config
from ..utils import UnitConverter, find_solidworks, find_template

logger = logging.getLogger(__name__)


class SolidWorksAutomation:
    """
    Core SolidWorks automation class
    
    Handles connection management, document operations, and provides
    utility methods for all automation tasks.
    """
    
    def __init__(self):
        """Initialize automation instance"""
        self._sw_app = None
        self._connected = False
        self._config = get_config()
        self._units = UnitConverter(self._config.default_unit)
        self._sw_exe_path = None
        # Which documents this server created or opened (solidworks_mcp.docguard.DocGuard). The MCP
        # server shares one guard with this object; a bare instance gets its own on first use, so
        # the guard is never off.
        self._doc_guard = None
        
        logger.info("SolidWorksAutomation initialized")
    
    # ========================================================================
    # Properties
    # ========================================================================
    
    @property
    def is_connected(self) -> bool:
        """Check if connected to SolidWorks"""
        if not self._connected or self._sw_app is None:
            return False
        
        try:
            # Test connection by accessing a property
            _ = self._sw_app.RevisionNumber
            return True
        except:
            try:
                # Some versions use method instead of property
                _ = self._sw_app.RevisionNumber()
                return True
            except:
                self._connected = False
                self._sw_app = None
                return False
    
    @property
    def units(self) -> UnitConverter:
        """Get unit converter"""
        return self._units
    
    @property
    def app(self):
        """Get SolidWorks application object"""
        return self._sw_app
    
    # ========================================================================
    # Result Helper
    # ========================================================================
    
    def _result(self, success: bool, message: str,
                error_code: SwErrors = SwErrors.swSuccess,
                data: Optional[Dict] = None) -> Dict:
        """
        Create standardized result dictionary
        
        Args:
            success: Operation success status
            message: Human-readable message
            error_code: Error code enum
            data: Optional additional data
        
        Returns:
            Standardized result dictionary
        """
        result = {
            "success": success,
            "message": message,
            "error_code": int(error_code),
            "error_name": error_code.name,
            "timestamp": datetime.datetime.now().isoformat()
        }
        if data:
            result["data"] = data
        return result
    
    # ========================================================================
    # Connection Methods
    # ========================================================================
    
    def _try_connect_com(self) -> bool:
        """
        Try multiple COM connection methods
        
        Returns:
            True if connection successful
        """
        methods = [
            # Method 1: GetObject (running instance)
            lambda: win32com.client.GetObject(Class="SldWorks.Application"),
            # Method 2: Dispatch (creates or gets existing)
            lambda: win32com.client.Dispatch("SldWorks.Application"),
            # Method 3: Dynamic Dispatch
            lambda: win32com.client.dynamic.Dispatch("SldWorks.Application"),
            # Method 4: GetActiveObject
            lambda: win32com.client.GetActiveObject("SldWorks.Application"),
        ]
        
        for i, method in enumerate(methods):
            try:
                logger.debug(f"Trying connection method {i+1}...")
                pythoncom.CoInitialize()
                self._sw_app = method()
                
                if self._sw_app is not None:
                    self._sw_app.Visible = True
                    
                    # Get version (property or method)
                    try:
                        version = self._sw_app.RevisionNumber
                    except:
                        version = self._sw_app.RevisionNumber()
                    
                    logger.info(f"Connected via method {i+1}: {version}")
                    self._connected = True
                    return True
                    
            except Exception as e:
                logger.debug(f"Method {i+1} failed: {e}")
                continue
        
        return False
    
    def fast_com(self):
        """Context manager: tell SolidWorks an external command is running (ISldWorks.CommandInProgress)
        for the length of a tool call. Out-of-process API calls run 20-30x faster with it on a big part
        (list_faces on NIST CTC 1: 26 s -> 1 s). Nested uses keep it on; the outermost one restores it."""
        import contextlib

        @contextlib.contextmanager
        def _cm():
            app = self._sw_app
            depth = self.__dict__.get("_cip_depth", 0)
            if app is None or os.environ.get("SWMCP_NO_FAST_COM"):
                yield
                return
            if depth == 0:
                try:
                    app.CommandInProgress = True
                except Exception:
                    pass
            self._cip_depth = depth + 1
            try:
                yield
            finally:
                self._cip_depth -= 1
                if self._cip_depth == 0:
                    try:
                        app.CommandInProgress = False
                    except Exception:
                        pass
        return _cm()

    def connect(self) -> Dict:
        """
        Connect to SolidWorks - launches if not running
        
        Returns:
            Result dictionary with connection status
        """
        try:
            logger.info("=== Connecting to SolidWorks ===")
            
            # Step 1: Try connecting to running instance
            if self._try_connect_com():
                try:
                    version = self._sw_app.RevisionNumber
                except:
                    version = self._sw_app.RevisionNumber()
                
                return self._result(True, f"Connected to SolidWorks {version}",
                                  SwErrors.swSuccess,
                                  {"version": str(version), "launched": False})
            
            # Step 2: Find SolidWorks executable
            if self._sw_exe_path is None:
                from .. import paths
                # SOLIDWORKS_MCP_EXE or config exe_path (paths.py), else auto-detect
                self._sw_exe_path = paths.exe_path() or find_solidworks()
            
            if not self._sw_exe_path or not os.path.exists(self._sw_exe_path):
                return self._result(False,
                    "SolidWorks not found. Set SOLIDWORKS_MCP_EXE or exe_path in config.json "
                    "(or SOLIDWORKS_MCP_INSTALL_DIR / install_dir), or install SolidWorks.",
                    SwErrors.swSolidWorksNotFound)
            if not str(self._sw_exe_path).lower().endswith(".exe"):
                # os.startfile would open any other file type with its default program
                return self._result(False,
                    f"exe_path must point to SLDWORKS.exe, not {self._sw_exe_path}",
                    SwErrors.swSolidWorksNotFound)
            
            # Step 3: Launch SolidWorks
            logger.info(f"Launching SolidWorks: {self._sw_exe_path}")
            os.startfile(self._sw_exe_path)
            
            # Step 4: Wait for SolidWorks to start
            logger.info("Waiting for SolidWorks startup...")
            max_wait = self._config.startup_timeout
            retry_interval = self._config.connection_retry_interval
            start_time = time.time()
            
            while time.time() - start_time < max_wait:
                time.sleep(retry_interval)
                elapsed = int(time.time() - start_time)
                logger.debug(f"Connection attempt at {elapsed}s...")
                
                if self._try_connect_com():
                    try:
                        version = self._sw_app.RevisionNumber
                    except:
                        version = self._sw_app.RevisionNumber()
                    
                    logger.info(f"Connected after {elapsed}s")
                    return self._result(True,
                        f"Launched and connected to SolidWorks {version} (took {elapsed}s)",
                        SwErrors.swSuccess,
                        {"version": str(version), "launched": True, "startup_time": elapsed})
            
            return self._result(False,
                f"Timeout after {max_wait}s. Close any dialogs and try again.",
                SwErrors.swConnectionError)
            
        except Exception as e:
            logger.error(f"Connection error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Connection error: {e}",
                              SwErrors.swConnectionError)
    
    def disconnect(self) -> Dict:
        """
        Disconnect from SolidWorks (does not close SolidWorks)
        
        Returns:
            Result dictionary
        """
        self._sw_app = None
        self._connected = False
        logger.info("Disconnected from SolidWorks")
        return self._result(True, "Disconnected from SolidWorks")
    
    # ========================================================================
    # Document Methods
    # ========================================================================
    
    def get_active_doc(self) -> Tuple[Any, Optional[Dict]]:
        """
        Get active document with auto-connect
        
        Returns:
            Tuple of (document, error_result)
            - If successful: (document, None)
            - If failed: (None, error_dict)
        """
        if not self.is_connected:
            result = self.connect()
            if not result["success"]:
                return None, result
        
        doc = self._sw_app.ActiveDoc
        if doc is None:
            return None, self._result(False,
                "No document open. Use create_new_part first.",
                SwErrors.swNoActiveDocument)
        
        return doc, None
    
    def _get_doc_title(self, doc) -> str:
        """Get document title (handles property/method difference)"""
        try:
            title = doc.GetTitle
            if callable(title):
                return title()
            return title
        except:
            return "Unknown"
    
    # ========================================================================
    # Document guard: the only place that closes, saves or Save-As's a document
    # (see solidworks_mcp/docguard.py). tests/offline/test_doc_guard.py fails if
    # any other module calls CloseDoc / QuitDoc / Save3 / SaveAs directly.
    # ========================================================================

    @property
    def doc_guard(self):
        from ..docguard import DocGuard
        if self._doc_guard is None:
            self._doc_guard = DocGuard()
        return self._doc_guard

    def _open_docs(self, app=None):
        """Every open document (including hidden ones), or [] when not connected.
        Raises when the list cannot be read (use _open_docs_or_none to get None instead)."""
        app = app if app is not None else self._sw_app
        out = []
        if app is None:
            return out
        d = app.GetFirstDocument
        guard = 0
        while d is not None and guard < 2000:
            out.append(d)
            d = d.GetNext
            guard += 1
        if d is not None:
            raise RuntimeError("Open-document enumeration did not finish")
        return out

    def _open_docs_or_none(self, app=None):
        try:
            return self._open_docs(app)
        except Exception as e:
            logger.debug(f"could not list open documents: {e}")
            return None

    def _open_paths_or_none(self, exclude=None):
        """Paths of every open document, or None when they could not be listed (an unverifiable
        destination: callers must then refuse to write)."""
        docs = self._open_docs_or_none()
        if docs is None:
            return None
        try:
            from ..docguard import same_instance
            paths = []
            for doc in docs:
                if exclude is not None and same_instance(doc, exclude):
                    continue
                value = doc.GetPathName
                path = value() if callable(value) else value
                if not isinstance(path, str):
                    return None
                paths.append(path)  # the empty string is a valid unsaved document
            return paths
        except Exception:
            return None

    def _doc_key(self, doc) -> str:
        from ..docguard import doc_key
        return doc_key(self._get_doc_path(doc), self._get_doc_title(doc))

    def _open_doc_keys(self, app=None):
        """Keys of every open document, or None if they could not be read."""
        docs = self._open_docs_or_none(app)
        if docs is None:
            return None
        return {self._doc_key(d) for d in docs}

    # ---------------------------------------------------------------- verified create / open
    def _new_document(self, template, paper=0, width=0, height=0):
        """NewDocument, registered as this server's scratch document. None when it failed."""
        doc = self._sw_app.NewDocument(template, paper, width, height)
        if doc is not None:
            self.doc_guard.register_created(doc, self._doc_key(doc))
        return doc

    def _register_created(self, doc):
        """For documents this server made by other calls (LoadFile4 import into a new part)."""
        if doc is not None:
            self.doc_guard.register_created(doc, self._doc_key(doc))
        return doc

    def _open_existing(self, path: str, doc_type: int, options: int = 1):
        """Open a file. Returns (doc, opened_here, error_code).

        opened_here is True only when the file was verifiably not open before: the open-document list
        could be read and did not hold it, GetOpenDocumentByName did not know it, and OpenDoc6 handed
        back a new instance. Only then is the document registered as opened by this server (it may be
        closed, never saved in place). Otherwise it is borrowed and nothing may close or save it."""
        before = self._open_docs_or_none()
        try:
            already = self._sw_app.GetOpenDocumentByName(path)
            known = True
        except Exception:
            already, known = None, False
        e = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        doc = self._sw_app.OpenDoc6(path, int(doc_type), options, "", e, w)
        code = getattr(e, "value", 0) or 0
        if doc is None:
            return None, False, code
        from ..docguard import same_instance
        fresh = (before is not None and known and already is None
                 and not any(same_instance(doc, d) for d in before))
        if fresh:
            self.doc_guard.register_opened(doc, self._doc_key(doc))
        return doc, fresh, code

    # ---------------------------------------------------------------- permission
    def _guard_refusal(self, doc, action: str) -> Optional[Dict]:
        """None when `action` ('close', 'save' in place, or 'save_as' that re-points the document)
        is allowed on this document instance, else an error result. There is no override."""
        g = self.doc_guard
        why = g.refusal(doc, self._doc_key(doc), action)
        if why is None:
            return None
        title = self._get_doc_title(doc)
        verb = {"close": "close", "save": "save", "save_as": "Save As"}.get(action, action)
        return self._result(False,
            f"Refusing to {verb} '{title}': {why}. Only documents this server created or opened may be "
            f"closed or saved under a new name, and only files this server wrote may be saved in place. "
            f"To work on the user's document, export_file a copy to a new .SLDPRT/.SLDASM name and open that.",
            SwErrors.swInvalidInput, {"document": title, "guard": g.describe(doc)})

    # ---------------------------------------------------------------- the mutation boundary
    def _close_doc(self, doc, quit: bool = False) -> Optional[Dict]:
        """Close a document this server owns (quit=True: QuitDoc, discarding changes). Returns None
        when closed, else an error result. CloseDoc/QuitDoc work by title, so the title must name
        exactly this instance."""
        refusal = self._guard_refusal(doc, "close")
        if refusal is not None:
            return refusal
        docs = self._open_docs_or_none()
        if docs is None:
            return self._result(False, "Not closing: the open documents could not be listed",
                                SwErrors.swUnknownError)
        from ..docguard import same_instance
        try:
            titles = []
            for item in docs:
                value = item.GetTitle
                name = value() if callable(value) else value
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("missing document title")
                titles.append((item, name))
            title = next(name for item, name in titles if same_instance(item, doc))
        except Exception:
            return self._result(False, "Not closing: could not verify the open document titles",
                                SwErrors.swUnknownError)
        named = [item for item, name in titles if name.casefold() == title.casefold()]
        if len(named) != 1 or not same_instance(named[0], doc):
            return self._result(False, f"Not closing '{title}': that title does not name exactly this "
                                f"document", SwErrors.swUnknownError)
        if quit:
            self._sw_app.QuitDoc(title)
        else:
            self._sw_app.CloseDoc(title)
        self.doc_guard.forget(doc)
        return None

    def _close_if_opened_here(self, doc, opened_here: bool) -> None:
        """Cleanup after a tool that opened a file only to read it. Never raises."""
        if not opened_here or doc is None:
            return
        try:
            self._close_doc(doc)
        except Exception as e:
            logger.debug(f"cleanup close failed: {e}")

    def _cleanup_failed_call(self) -> List[str]:
        """After a tool failed partway: close the documents this server created or opened during
        this call (newest first), discarding their unsaved changes. Documents from earlier calls and
        the user's documents are never touched; every close still goes through the guard. Returns
        the titles closed. Never raises."""
        closed = []
        try:
            recs = self.doc_guard.made_this_call()
        except Exception as e:
            logger.debug(f"cleanup: could not read the guard: {e}")
            return closed
        from ..docguard import SCRATCH
        for rec in recs:
            try:
                title = self._get_doc_title(rec.instance)
                if self._close_doc(rec.instance, quit=rec.kind == SCRATCH) is None:
                    closed.append(title)
            except Exception as e:
                logger.debug(f"cleanup close failed: {e}")
        return closed

    def _save_in_place(self, doc) -> Optional[Dict]:
        """Save3 a document whose file this server wrote. None on success, else an error result."""
        refusal = self._guard_refusal(doc, "save")
        if refusal is not None:
            return refusal
        path = self._get_doc_path(doc)
        if not path:
            return self._result(False, "Document has never been saved. Provide a filepath.",
                                SwErrors.swFileSaveError)
        from ..docguard import write_target_problem
        problem = write_target_problem(path, open_paths=self._open_paths_or_none(exclude=doc), overwrite=True)
        if problem:
            return self._result(False, problem, SwErrors.swFileSaveError)
        errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        warns = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        ok = doc.Save3(1, errs, warns)          # 1 = silent; byref args required
        if not ok or getattr(errs, "value", 0) != 0:
            return self._result(False, f"Save failed (error {getattr(errs, 'value', '?')})",
                                SwErrors.swFileSaveError)
        return None

    def _save_as(self, doc, path: str, overwrite: bool = False, copy: bool = False,
                 options: int = 1) -> Tuple[bool, int, Optional[Dict]]:
        """Write `doc` to `path` through Extension.SaveAs. Returns (ok, error_code, refusal).

        copy=True writes a copy (exports, images): the open document is untouched, so any document
        may be exported, but the destination must still be verifiable. copy=False re-points the
        document at the new file: only this server's documents, and the server then counts the new
        file as one it wrote."""
        from ..docguard import doc_key, write_target_problem
        if not copy:
            refusal = self._guard_refusal(doc, "save_as")
            if refusal is not None:
                return False, 0, refusal
        own = None if copy else self._get_doc_path(doc)
        if own and os.path.normcase(os.path.abspath(own)) == os.path.normcase(os.path.abspath(path)):
            return False, 0, self._result(False, "That is the document's own file: use save_document "
                                          "without a filepath", SwErrors.swInvalidInput)
        problem = write_target_problem(path, None, self._open_paths_or_none(), overwrite)
        if problem:
            return False, 0, self._result(False, problem, SwErrors.swFileSaveError)
        e = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        nothing = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
        ok = bool(doc.Extension.SaveAs(path, 0, options | (2 if copy else 0), nothing, e, w))
        code = getattr(e, "value", 0) or 0
        ok = ok and code == 0
        if ok and not copy:
            self.doc_guard.note_written(doc, doc_key(path, None))
        return ok, code, None

    def _get_doc_path(self, doc) -> str:
        """Get document path (handles property/method difference)"""
        try:
            path = doc.GetPathName
            if callable(path):
                return path()
            return path
        except:
            return ""
