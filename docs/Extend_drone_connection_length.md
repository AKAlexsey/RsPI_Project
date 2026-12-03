# Extend the drone connection length (router group-key interval)

**Goal:** stop the hourly drone1 outages by making the router renew its Wi-Fi group key much less often.
Decided by the user on 2026-12-03 (option A).

> **Status 2026-12-03: not possible.** The router is a Deutsche Telekom Speedport with locked firmware; the setting
> can't be changed. The outages are accepted for now. Interim rules:
> - Don't start drone runs between :15 and :30 past each hour (the renewal is at about :23; see the note below about :18).
> - Ansible's SSH keep-alive (`ansible.cfg`, since `cf14899`) makes a play fail within about a minute instead of hanging.
> - If drone1 goes offline, a restart brings it back. Option B (the drone reconnects its Wi-Fi by itself) is deferred.
>
> The rest of this file applies if the drones later use a router or access point where the setting exists.

## Why

The Speedport router renews the Wi-Fi group key every hour (on drone1 at about :23:20 past each hour). Each renewal
on 2026-12-03 was followed by a loss of contact with drone1 (11:25, 12:23, 13:27). In each case, the drone kept running and
could still reach the router, but the laptop could not reach it and `drone1.local` stopped resolving. This
points to the Pi Zero 2W Wi-Fi chip handling the renewal badly.

**Open (2026-12-03 15:20):** 5 minutes before each renewal, at about :18:13 every hour, NetworkManager on the drone logs
`conflict detected for IP address <its address> with host 00:00:00:00:00:00`, and the 15:18 outage began at that event,
before the renewal. So the conflict event may be the trigger instead. A longer group key interval alone might not fix
the outages. Check:
`ssh akalexsey@drone1.local 'journalctl -u NetworkManager --no-pager | grep "conflict detected"'`.

The drone journal shows each renewal:

```bash
ssh akalexsey@drone1.local 'journalctl -t wpa_supplicant --since "-6h" --no-pager | grep "Group rekeying"'
```

## Change the router setting

1. On the laptop, open <http://192.168.2.1> (or <http://speedport.ip>) and log in with the device password from
   the label on the router.
2. Go to the Wi-Fi settings (**WLAN**), then the security or advanced part (**Sicherheit** / **Erweitert**).
3. Find the group key interval. Depending on the firmware it can be called **Gruppenschlüssel-Intervall**,
   **Group key interval**, **GTK rekey interval** or **Schlüsselintervall**.
4. Set it to **86400** seconds (24 h). If the field allows it, `0` (off) also works.
5. Save. The Wi-Fi may restart, so every device drops off for a few seconds. drone1 reconnects by itself.
   Check with `ping drone1.local` after about a minute.

**If there is no such setting:** some Speedport firmware does not offer it. Then tell the architect. The options are:

- a separate access point for the drones where the interval can be set (for example OpenWrt with `wpa_group_rekey=0`);
- option B: the drone detects the broken state and reconnects its Wi-Fi by itself (needs a new task).

**Trade-off:** a longer interval keeps the same group key for longer, which slightly lowers Wi-Fi security for
broadcast traffic. That is acceptable for the bench network.

## Check that it worked

1. Wait past the next :23 of the hour.
2. Run the journal command above. It should show **no** new `Group rekeying completed` line after the change.
3. drone1 should stay reachable from the laptop through that time:

   ```bash
   ping -i 5 drone1.local      # leave it running past :23, stop with Ctrl-C
   ```

## Undo

Set the interval back to its old value (usually 3600 s) in the same router page.
