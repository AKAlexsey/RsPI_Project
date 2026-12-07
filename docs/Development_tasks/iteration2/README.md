# Iteration 2: track context files (tracks D, E, F)

Iteration 2 tracks are D, E, F, G, so they're never confused with iteration 1's A, B, C.

Each file is self-contained. A new developer agent gets everything it needs from it:
- the worktree;
- what to read;
- the facts;
- the files it owns;
- its milestones;
- the safety rules;
- the finish flow.

| File | Track | Milestones |
|---|---|---|
| [Track_D_FC.md](Track_D_FC.md) | D: flight controller | N2, N3, N5, N9, N10 |
| [Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md) | E: ToF, ESP32 link, API | E0, N4, N8, N7, U5 |
| [Track_F_ESP32_mesh.md](Track_F_ESP32_mesh.md) | F: ESP32 firmware | N6 |
| [Track_G_UWB.md](Track_G_UWB.md) | G: UWB ranging (ESP32 + DW3000) | U1–U4, U6 |

- Binding plan: [../02_Iteration2_plan.md](../02_Iteration2_plan.md).
- Status and the milestone that's next: [../../STATUS_iteration2.md](../../STATUS_iteration2.md).
- Coordination rules (drone lock, board, merge flow): [../parallel/00_COORDINATION.md](../parallel/00_COORDINATION.md).

Start an agent: `cd <worktree> && claude --agent developer` (Track F: plain `claude`). Paste everything below the `---`
line of the track file, then name the milestone.
