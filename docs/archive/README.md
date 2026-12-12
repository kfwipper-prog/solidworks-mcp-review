# Archive

Files from the original v1 server, kept for reference. Nothing in the server, the tests or the
scripts uses them, and they are not maintained.

- `v1/solidworks_com.py`, `v1/solidworks_simulation.py`: the first COM and Simulation wrappers.
  The server's code is in `solidworks_mcp/automation/` now.
- `v1/scripts/*.vbs`: VBScript prototypes from before the Python server.
- `DEVELOPMENT_ROADMAP.md`: the January 2026 roadmap for v2.3 to v3.0. Current plans are in the
  GitHub issues.

Moved here in the package 11 cleanup (issue #10, phase 1). `tests/offline/test_archive.py` checks
that nothing imports them.
