"""`python -m swarm.comm`: the systemd exec line of swarm-comm."""

from swarm.comm.service import main

if __name__ == "__main__":
    raise SystemExit(main())
