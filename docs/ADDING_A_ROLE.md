# Adding a role (extensibility contract)

Binding source: spec §10 in `docs/Development_tasks/01_Ansible_automation.md`; conventions C1–C6 in
`docs/plans/M1_skeleton.md`. Example used below: an SPI peripheral role `spi_device`.

## Checklist

1. **Scaffold** `roles/spi_device/`:
   - `defaults/main.yml`: every knob, prefixed `spi_device_` (no hard-coded values in tasks).
   - `tasks/main.yml`: idempotent, FQCN modules; `command`/`shell` only with `changed_when`/`creates`.
   - `tasks/verify.yml`: read-only checks that append to `verify_results` (see below). Never `fail`.
   - Optional: `templates/` (start with `# {{ ansible_managed }}`), `handlers/`.
2. **Feature flag**: add `spi_device: false` under `features:` in `inventory/group_vars/drones.yml`.
3. **Wire into `site.yml`** at the right position (spec §6). Roles that change boot files go **before** the
   first `flush_handlers`:
   ```yaml
   - name: SPI device
     ansible.builtin.import_role:
       name: spi_device
     when: features.spi_device | default(false)
     tags: [spi_device]
   ```
   Add the role's verify file to the `verify` role list.
4. **Boot files** — only through `boot_config`, own block, never another role's block:
   ```yaml
   - name: Enable SPI in config.txt
     ansible.builtin.include_role:
       name: boot_config
       tasks_from: block
     vars:
       boot_config_block_name: spi_device
       boot_config_block_lines: "{{ spi_device_config_lines }}"   # e.g. ["dtparam=spi=on"]
       boot_config_block_state: present
   ```
   Also add the matching `state: absent` entry, so turning the flag off removes the block (spec §4.2).
   cmdline.txt: `tasks_from: cmdline` only (it keeps the file to a single line). The `reboot required`
   handler reboots at most once per run.
5. **Packages**: extra apt packages are installed by the role's own task (`spi_device_packages`), not by editing
   `common`. Extra Python deps go in `app/requirements.txt` (the `python_env` role re-installs when its hash changes).
6. **Long-running process**: add an item to `swarm_services` (spec §7.2). Don't write unit-file code.
   If it owns a device, list it in `devices` (e.g. `[spi0]`) so tools and scripts can find the owner.
7. **GPIO**: reserve and document any pin in spec §1.2 first (architect approves). Check it against the
   strapping and reserved-SPI notes. GPIO access: libgpiod v2 only.
8. **Done when**: `make lint` clean; `make setup HOST=drone1` runs, and a second run gives `changed=0`;
   `make verify HOST=drone1` shows the new checks; flag false → block/unit removed on the next run.

## Verify result format

```yaml
- name: Record SPI device check
  ansible.builtin.set_fact:
    verify_results: "{{ verify_results | default([]) + [{
      'role': 'spi_device', 'check': '/dev/spidev0.0 present',
      'status': ('PASS' if spi_dev.stat.exists else 'FAIL'), 'detail': '' }] }}"
```
`status` ∈ `PASS | WARN | FAIL`. Use `WARN` for hardware that may legitimately be unplugged on the bench
(the pattern is the `*_require: false` vars).
