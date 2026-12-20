"""Windows desktop entry. Start within pythonw, never via a shell."""
import os
import sys
from pathlib import Path

if os.name == "nt":
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    os.environ.update(ComSpec=str(system / "cmd.exe"), PATHEXT=".COM;.EXE;.BAT;.CMD",
                      PATH=str(system) + os.pathsep + os.environ.get("PATH", ""))

from avs.studio import serve, stop

workspace = Path(__file__).resolve().parent / "outputs" / "studio"
if sys.argv[1:] == ["--stop"]:
    stop(workspace)
elif not sys.argv[1:]:
    serve(workspace)
else:
    raise SystemExit("Expected no arguments or --stop")
