# swarm-pi — project rules for Claude Code

Ansible project that provisions the Raspberry Pi Zero 2W companion computer on each drone of a
5-drone swarm, flashes the ESP32 through the Pi, deploys test scripts and runs the swarm software
as systemd services.

**Binding spec:** `docs/Development_tasks/01_Ansible_automation.md`. Read it before any task.

## Team
- **architect** (`.claude/agents/architect.md`, Opus): plans milestones, delegates, reviews, owns the spec and docs.
- **developer** (`.claude/agents/developer.md`, Sonnet): implements and tests on the real drone.

Default workflow per milestone (spec §12):
1. architect writes the task plan →
2. developer implements + runs on `drone1` + re-runs for idempotency →
3. architect reviews the diff and the evidence →
4. fixes → milestone done → next milestone.

## Environment
- Test drone: `drone1` (`drone1.local`), SSH as `akalexsey@drone1.local` (key auth). Ansible uses `ansible_user: "{{ swarm_user }}"` = `akalexsey`; manual commands: `ssh akalexsey@drone1.local …`.
- Entry points: `make deps | ping | setup | deploy | flash | services | verify | check | lint` with optional `HOST=droneN`.
- Target OS: Raspberry Pi OS Lite 64-bit (Debian 12 or 13); boot files under `/boot/firmware/`.

## Non-negotiable rules
- Idempotency: every playbook run twice → second run `changed=0`.
- A milestone is only done when verified on real hardware, with command output as evidence.
- Never make the drone unreachable over SSH. The Wi-Fi guard defaults to `off`.
- Propellers removed before any test that can arm the flight controller.
- Commit per completed task; never push without the user asking.
- Out of scope for iteration 1: UWB, building ESP32 firmware on the Pi, ArduPilot parameter management.
