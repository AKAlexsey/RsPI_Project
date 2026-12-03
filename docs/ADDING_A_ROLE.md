# Adding a role to swarm-pi

This checklist is for adding a new capability to the drone Pi, for example an SPI peripheral.
It puts spec §10 into practice. The binding spec is
[01_Ansible_automation.md](Development_tasks/01_Ansible_automation.md).

## 1. Create the role

```
roles/<name>/
├── defaults/main.yml   # required: every knob, named <name>_<knob>
├── tasks/main.yml      # required: idempotent; prefer modules over shell/command
├── tasks/verify.yml    # required: read-only checks (see §5 below)
├── handlers/main.yml   # optional
├── templates/          # optional
└── meta/main.yml       # galaxy_info; platforms Debian bookworm + trixie
```

- Don't hard-code values in tasks. Use your own `<name>_*` defaults, or the shared names from
  `inventory/group_vars/drones/main.yml` (spec §3.3).
- Use FQCN modules (`ansible.builtin.*`, `ansible.posix.*`, `community.general.*`).
- When `command`/`shell` can't be avoided, set `changed_when`, plus `creates` where it applies.
- Install extra apt packages in your own role's task. Don't edit `common`.
- Add extra Python dependencies to `app/requirements.txt`. Never pip-install into the system Python.
- Anything that handles a secret gets `no_log: true`. Secrets live in the vault (spec §3.4) as `vault_*` variables.

## 2. Feature flag

Add `features.<name>: false` to `inventory/group_vars/drones/main.yml`. Switch it to `true` only after
the role has been verified on hardware.

## 3. Hook it into `site.yml`

Place it at the right point in the order from spec §6. Roles that change boot files go **before** the first
`flush_handlers`.

```yaml
- name: Apply role <name>
  ansible.builtin.import_role:
    name: <name>
  when: features.<name> | default(false)
  tags: [<name>]
```

## 4. Boot files: only through `boot_config`

Never edit `/boot/firmware/config.txt` or `cmdline.txt` directly.

```yaml
# config.txt: one block per role, marker "# {mark} ANSIBLE MANAGED: <name>"
- name: Manage the <name> config.txt block
  ansible.builtin.include_role:
    name: boot_config
    tasks_from: block
  vars:
    boot_config_block_name: <name>
    boot_config_block_lines: "{{ <name>_config_lines }}"   # first line "[all]" so no model filter applies
    boot_config_block_state: present

# cmdline.txt: remove whole tokens by regex; the helper asserts the file stays a single line
- name: Remove <name> cmdline tokens
  ansible.builtin.include_role:
    name: boot_config
    tasks_from: cmdline
  vars:
    boot_config_cmdline_remove: ['console=(serial0|ttyAMA0|ttyS0),[0-9]+']
```

- Both helpers notify `reboot required`. The reboot runs once, at the `flush_handlers` before the
  post-boot roles.
- Never touch another role's block.
- **Flag off ⇒ block removed.** Add the matching `state: absent` call to `site.yml`, guarded by
  `when: not (features.<name> | default(false))` and tagged `[<name>]`.

## 5. `tasks/verify.yml`

- Keep it read-only: `changed_when: false`, and `check_mode: false` on probes.
- It must **never fail**: guard every filter against empty or missing probe output (e.g. `regex_search` returns `None`).
- It must not depend on **another role's** defaults: `playbooks/verify.yml` loads only the `verify` role and each
  role's own defaults (example: `fc_usb_config_txt` repeats `boot_config_config_txt`).
- Record each check by appending to `verify_results`:

```yaml
- name: Record <check>
  ansible.builtin.set_fact:  # noqa: var-naming[no-role-prefix]
    verify_results: "{{ verify_results | default([]) + [{'role': '<name>', 'check': '...', 'status': 'PASS', 'detail': '...'}] }}"
```

- `status` is `PASS`, `WARN` or `FAIL`. Use `WARN` for hardware that may legitimately be unplugged on the
  bench, and control it with a `<name>_require` knob (for example `i2c_require_devices`, `fc_require`).
- Register the role in `verify_roles` (`roles/verify/defaults/main.yml`), in its `site.yml` position, with its feature
  flag: `- { name: <name>, feature: <name> }` (no `feature` = always runs). The `verify` role then runs your
  `tasks/verify.yml` and puts your checks in the summary table. Until the file exists, the role is listed under the table
  as "not implemented yet". Any FAIL fails `make verify` and `make setup` (not `make check`).
- The `verify` role includes your file in a loop with `loop_var: verify_role`, so your own loops can use `item`.

## 6. Long-running processes

Add an item to `swarm_services` (spec §7.2). Don't write unit-file code. If the process owns a device
(serial, I2C, SPI…), list that device in `devices` so `esp32ctl` and the test scripts can find its owner.

## 7. GPIO

Reserve and document every pin in spec §1.2 **before** wiring. Keep these rules:
- The GPIO7–11 (SPI0), GPIO22 and GPIO25 pins are reserved for the future SPI device.
- Never use ESP32 strapping pins as control lines.
- Pi-side GPIO uses libgpiod v2 only (no RPi.GPIO or pigpio).

## 8. Done means verified

1. `make lint` is clean.
2. `make check HOST=drone1`.
3. `make setup HOST=drone1` twice: the second run must report **`changed=0`**.
4. `make verify HOST=drone1`: the new checks report PASS.
5. Paste the command output into the review. Then make one conventional commit per task. Don't push.

## Known future roles

- SPI device enablement (`dtparam=spi=on`, `spi` group).
- FC parameter deployment (versioned ArduPilot param file via pymavlink).
- Golden-image build.
