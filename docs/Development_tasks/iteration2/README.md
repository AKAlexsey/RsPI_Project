# Iteration 2: track context files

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
| [Track_A_FC.md](Track_A_FC.md) | A: flight controller | A6, N2, N3, N5, N9, N10 |
| [Track_B_ToF_Comm_API.md](Track_B_ToF_Comm_API.md) | B: ToF, ESP32 link, API | M7 finish, B0, N4, N8, N7 |
| [Track_C_ESP32_mesh.md](Track_C_ESP32_mesh.md) | C: ESP32 firmware | N6 |

- Binding plan: [../02_Iteration2_plan.md](../02_Iteration2_plan.md).
- Status and the milestone that's next: [../../STATUS_iteration2.md](../../STATUS_iteration2.md).
- Coordination rules (drone lock, board, merge flow): [../parallel/00_COORDINATION.md](../parallel/00_COORDINATION.md).

Start an agent: `cd <worktree> && claude --agent developer` (Track C: plain `claude`). Paste everything below the `---`
line of the track file, then name the milestone.
