"""Dev check: import the server and list its tools (writes test_output/import_check.txt)."""
import sys
import asyncio
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
(ROOT / "test_output").mkdir(exist_ok=True)
with open(ROOT / "test_output" / "import_check.txt", "w") as out:
    try:
        import solidworks_mcp.server as s
        tools = asyncio.run(s.list_tools())
        out.write(f"{len(tools)} tools OK\n")
        out.write(", ".join(t.name for t in tools) + "\n")
        print(f"{len(tools)} tools OK")
    except Exception:
        out.write(traceback.format_exc())
        print(traceback.format_exc())
        failed = True
    else:
        failed = False
sys.exit(1 if failed else 0)   # the installer reads the exit code: a failed import must not say "Done."
