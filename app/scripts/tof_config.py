#!/usr/bin/env python3
"""Validate the swarm-tof configuration and print the effective values (task plan N4 §2).

    swarm-run tof_config.py                    # checks /etc/swarm/tof.yaml (or $TOF_CONFIG)
    swarm-run tof_config.py --file my.yaml     # checks another file (any machine: no hardware, no bus)
    swarm-run tof_config.py --quiet            # prints nothing when valid

Exit codes: 0 valid, 1 invalid (every problem is listed on stderr). It uses the same validator as the service, so
"valid here" means "swarm-tof will start with it". Read-only: safe while swarm-tof runs.
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm.tof.config import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
