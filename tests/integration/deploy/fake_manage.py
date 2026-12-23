"""Stand-in for manage.py in the Docker lock test. Modes come from <CTL>/<command>.mode: ok, fail:N, block."""

import json
import os
import pathlib
import signal
import sys
import time

ctl = pathlib.Path(os.environ["CTL"])
command = sys.argv[1]
with (ctl / "calls.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
mode_file = ctl / f"{command}.mode"
mode = mode_file.read_text().strip() if mode_file.exists() else "ok"
if mode.startswith("fail:"):
    sys.exit(int(mode.split(":")[1]))
if mode == "block":
    (ctl / f"{command}.started").touch()
    deadline = time.monotonic() + 100
    while not (ctl / f"{command}.release").exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    sys.exit(0 if (ctl / f"{command}.release").exists() else 1)
sys.exit(0)
