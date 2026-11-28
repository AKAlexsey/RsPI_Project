# M1 — Skeleton, `common`, `boot_config` (task plan)

Spec: `docs/Development_tasks/01_Ansible_automation.md` §2, §3, §4 (preamble), §4.1, §4.2, §6, §11, §12 M1.
Acceptance (§12): `make ping` OK; `make setup HOST=drone1` idempotent (2nd run `changed=0`); `/etc/swarm/drone.env` correct.

Repo root = this repository (spec's `swarm-pi/` is the repo root). Legacy files (`Archive/`, `test_scripts/`,
`find_config.sh`, root `requirements.txt`, `.opencode/`) stay untouched in M1; `test_scripts/` gets ported in M3.

## Cross-cutting conventions (binding for M1–M8)

C1. **Play structure.** `site.yml` is one play on `drones`, `become: true`, `tasks:` made of
    `ansible.builtin.import_role` entries (static, so `when`/`tags` propagate), each with
    `when: features.<name> | default(false)` and `tags: [<name>]`. `common` and `boot_config` are always on
    (no flag) and tagged `common` / `boot_config`, plus tag `always` for the `boot_config` import, so the reboot
    handler exists in every tag-limited run. After `servo_bench_pwm`: `ansible.builtin.meta: flush_handlers`
    (tags: `always`). Final entry `verify` (M8) is preceded by another `flush_handlers`.
    In M1 add the full ordered list of §6 as **commented placeholders** for roles that don't exist yet.

C2. **Boot-file helper.** `roles/boot_config/tasks/block.yml` (called via `include_role: name: boot_config,
    tasks_from: block`) takes `boot_config_block_name`, `boot_config_block_lines` (list), `boot_config_block_state`
    (`present|absent`), writes `blockinfile` to `{{ boot_config_config_txt }}` with marker
    `# {mark} ANSIBLE MANAGED: {{ boot_config_block_name }}`, notifies `reboot required`.
    `roles/boot_config/tasks/cmdline.yml` takes `boot_config_cmdline_remove` (list of regexes) and removes them
    with `ansible.builtin.replace` on `{{ boot_config_cmdline_txt }}`, then **asserts the file is still exactly one
    non-empty line** (fail hard otherwise). Roles never call `blockinfile` on boot files directly.
    When a feature flag is false, the role is skipped by `when`, so the "remove block when flag false" rule (§4.2)
    is implemented in `site.yml` as a second, untagged-by-flag call: for each boot-touching role, an
    `include_role boot_config tasks_from=block` with `state: absent` `when: not features.<name>`. Put the list
    of boot-touching roles + their lines in each role's defaults; for M1 just build and test the helper.

C3. **Reboot handler.** `roles/boot_config/handlers/main.yml`: one handler `name: reboot required` that
    sets fact `swarm_reboot_required: true` and, if `boot_config_reboot_allowed` (default true), runs
    `ansible.builtin.reboot` with `reboot_timeout: {{ boot_config_reboot_timeout }}` (default 600, ≥300 per spec)
    and `post_reboot_delay: 10`. If not allowed: print a clear warning "reboot pending".
    `boot_config/tasks/main.yml`: assert config.txt + cmdline.txt exist, and make a one-time backup of both
    into `{{ swarm_state }}/boot-backup/` (`copy remote_src: true, force: false`) — our recovery path.

C4. **Verify convention** (consumed by the `verify` role in M8). Every `roles/<r>/tasks/verify.yml` is
    read-only (`changed_when: false`, `check_mode: false` where needed) and records each check by appending to a
    list fact:
    ```yaml
    - ansible.builtin.set_fact:
        verify_results: "{{ verify_results | default([]) + [{'role': 'common', 'check': 'drone.env present',
                            'status': 'PASS'|'WARN'|'FAIL', 'detail': '...'}] }}"
    ```
    Verify files must never `fail` themselves. In M1, `playbooks/verify.yml` includes `common` and
    `boot_config` verify files and prints `verify_results` with `ansible.builtin.debug` (pretty table = M8).

C5. **Identity rendering is reusable.** `roles/common/tasks/identity.yml` renders `drone.env` and
    `drone.yaml`; the `esp32` role (M4) re-includes it via `include_role: name: common, tasks_from: identity`
    after recording the MAC, so both files have a single writer and stay idempotent.
    Collected facts: `identity.yml` first loads `{{ inventory_dir }}/collected/{{ inventory_hostname }}.yml`
    with `include_vars` **if it exists** (check with `ansible.builtin.stat` delegated to localhost,
    `become: false`). Missing file → `esp32_mac` stays undefined → written as `null` in drone.yaml.

C6. Variable naming: shared values keep the spec §3.3 names verbatim (binding). Role-internal knobs are
    `<role>_<knob>` in `defaults/main.yml`. Package list: `common_packages` (defaults) + `common_packages_extra: []`.

## Tasks

### T1 — Tooling & skeleton
Files: `ansible.cfg`, `requirements.yml`, `requirements-dev.txt`, `Makefile`, `.yamllint`, `.ansible-lint`,
`.gitignore` (append), `inventory/hosts.yml`, `inventory/group_vars/drones.yml`, `inventory/host_vars/drone1.yml`,
`inventory/host_vars/drone2.yml`, `inventory/collected/.gitkeep`, `firmware/esp32/.gitkeep`.
- `requirements-dev.txt` (laptop tooling, pinned): `ansible-core`, `ansible-lint`, `yamllint`. Python is 3.14 on
  the laptop — pick versions that support it and note them.
- `make deps` = pip install `requirements-dev.txt` into `./.venv` + `ansible-galaxy collection install -r requirements.yml`
  (collections pinned to versions). All Make targets use `./.venv/bin/` tools. `HOST` → `-l $(HOST)`;
  `FORCE=1` → `-e esp32_force_flash=true`; `WIFI_GUARD=x` → `-e wifi_guard_mode=x`. Targets for playbooks that
  don't exist yet must print "not implemented yet (Mx)" and exit 1, not crash obscurely.
- `ansible.cfg`: inventory `inventory/hosts.yml`, `roles_path = roles`, `interpreter_python = auto_silent`,
  `pipelining = True`, `forks = 5`, `stdout_callback`/`result_format = yaml`, `ssh_args` with ControlMaster/Persist,
  `StrictHostKeyChecking=accept-new`.
- `group_vars/drones.yml`: full §3.3 shape incl. the §7.2 `swarm_services` list verbatim,
  `ansible_user: "{{ swarm_user }}"`, `i2c_require_devices: false`, `fc_require: false`, `restart_on_deploy: true`.
  Quote `wifi_guard_mode: "off"` (unquoted `off` is a YAML 1.1 boolean — this matters).
- `.gitignore`: `inventory/collected/*` (keep `.gitkeep`), `firmware/esp32/*.bin`, `.ansible/`.
- Lint config excludes `.venv/`, `Archive/`, `.opencode/`, `.claude/`, `test_scripts/`.

### T2 — `boot_config` role
Files: `roles/boot_config/{defaults/main.yml,tasks/main.yml,tasks/block.yml,tasks/cmdline.yml,tasks/verify.yml,handlers/main.yml}`.
Per C2/C3. Defaults: `boot_config_dir: /boot/firmware`, `boot_config_config_txt`, `boot_config_cmdline_txt`,
`boot_config_reboot_allowed: true`, `boot_config_reboot_timeout: 600`.
Verify: config.txt/cmdline.txt present; cmdline.txt single line; backup exists.
**M1 itself must not change any boot file** (no blocks yet) → no reboot on M1.

### T3 — `common` role
Files: `roles/common/{defaults/main.yml,tasks/main.yml,tasks/identity.yml,tasks/verify.yml,templates/drone.env.j2,
templates/drone.yaml.j2,templates/journald-swarm.conf.j2,handlers/main.yml}`.
Per §4.1:
- Asserts: `ansible_architecture == 'aarch64'`, Debian major in [12, 13], config.txt exists, `swarm_user` exists
  (`getent passwd`), `drone_id` defined.
- `apt` with `update_cache: true, cache_valid_time: 3600`; package list from §4.1 in `common_packages`; verify names on
  both bookworm and trixie (report any per-release differences; make the list release-aware via a dict keyed by
  `ansible_distribution_release` only if needed).
- Directories `{{ swarm_root }} {{ swarm_etc }} {{ swarm_state }} /var/log/swarm`, owner `swarm_user`, mode 0755.
- `drone.env`: `DRONE_ID`, `SWARM_ROOT`, `FC_UDP_PORT` (the `mavlink_router_endpoints` item named `swarm`),
  `ESP32_PORT` (`esp32_uart_device`). Mode 0644. `drone.yaml`: same data + `esp32_mac` (per C5), `hostname`.
  No timestamps or anything else that changes between runs.
- journald drop-in `/etc/systemd/journald.conf.d/50-swarm.conf`: `Storage=persistent`, `SystemMaxUse=200M`
  (values from `common_journald_*` defaults); handler `Restart journald`; ensure `/var/log/journal` exists.
- `ansible.builtin.user` `append: true`, groups `dialout,i2c,gpio` — assert those groups exist first
  (`getent group`), don't create them silently.
- Helpers (§9) are **M3**, not M1. Leave a `# helpers: M3` placeholder.

### T4 — `site.yml` + `playbooks/verify.yml`
Per C1/C4. Only `common` and `boot_config` active.

## Checks the developer must run and report (output pasted)
1. `make deps`, `make lint` → clean.
2. `ansible-inventory --graph`, `ansible-playbook site.yml --syntax-check`.
3. Hardware (needs `drone1` online): `make ping HOST=drone1`; `make check HOST=drone1`;
   `make setup HOST=drone1` (1st run); `make setup HOST=drone1` again → **`changed=0`**;
   `ssh akalexsey@drone1.local cat /etc/swarm/drone.env /etc/swarm/drone.yaml`; `ssh akalexsey@drone1.local id`;
   `ssh akalexsey@drone1.local 'sudo cmp /boot/firmware/cmdline.txt /var/lib/swarm/boot-backup/cmdline.txt'` (unchanged);
   `make verify HOST=drone1`.
If `drone1` is unreachable: finish 1–2, stop, report — do **not** commit (milestone isn't hardware-verified).
