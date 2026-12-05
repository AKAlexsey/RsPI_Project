"""`python -m swarm.tof`: the systemd exec line of swarm-tof."""

from swarm.tof.service import main

if __name__ == "__main__":
    raise SystemExit(main())
