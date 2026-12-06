#!/usr/bin/python3 -I
"""Exit 0 when this user's Maple host is paired with a controller.

keel-verify runs this as the execution user for the Maple pairing step. It
asks the running host through `maple-agent remote status`, which prints the
pairing grants, so only a one-line summary leaves this script.

Any Maple CLI command starts a host of its own when none is running, outside
the user service. The script therefore only asks once the service is active.
"""

import json
import os
from pathlib import Path
import subprocess
import sys

UNIT = "maple-agent.service"
MAPLE = Path.home() / ".local/bin/maple-agent"


def awaiting(reason):
    print(f"awaiting: {reason}")
    sys.exit(1)


def main():
    environment = dict(os.environ)
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")

    service = subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", UNIT],
        env=environment,
        check=False,
    )
    if service.returncode != 0:
        awaiting(f"{UNIT} is not running")

    status = subprocess.run(
        [MAPLE, "remote", "status"],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if status.returncode != 0:
        awaiting("Maple is not signed in or its host did not answer")

    try:
        remote = json.loads(status.stdout)
    except ValueError:
        awaiting("maple-agent remote status printed something other than JSON")
    if not remote.get("enabled"):
        awaiting("remote access is off")

    controllers = [
        peer for peer in remote.get("peers", {}).values()
        if peer.get("controls_this_computer")
    ]
    if not controllers:
        awaiting("no controller is paired")

    print(f"paired with {len(controllers)} controller(s)")


if __name__ == "__main__":
    main()
