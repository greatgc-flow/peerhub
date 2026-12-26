# `peerhub statusline`

Line 1 shows the Claude Code model, effort and context, running asks, CPU, free RAM, and GPU load and VRAM.
The command reads Claude Code's session JSON on stdin and uses the monitor's read-only store view.
It discovers the store from the session folder. An explicit `peerhub --db DB statusline` takes precedence.
`RUN 7 (mine 2)` means seven asks are running across the store and two are attributed to the session on
stdin. When the session is unknown, the line shows the store and per-peer counts.
Token counts use decimal `K`, `M`, `G` and `T`. RAM and VRAM use the same letters with binary units.

Quota rows use the monitor's pool order, names, LEFT and PACE. Positive pace means the pool is spending faster
than even burn. A fresh pool with low or exhausted reserve or a rest pace gets `!` and a bar with an even-burn tick.
Stale pools are dimmed and show their age. Once the window resets, its old LEFT and PACE are unavailable.

`--max-lines N` sets the maximum number of quota rows (default 2, minimum 1). Related pools wrap as a group.
The command reduces quota detail only after wrapping, and `+N` counts pools omitted to fit. The width is
`COLUMNS - 4`, or the detected terminal width minus four, with a 76-column fallback. Claude Code's custom
padding can reduce the actual space. On a tight first row, detail shrinks before CPU, RAM, RUN, GPU and
context are dropped in that order.

CPU and RAM are sampled directly. The status line uses the [monitor's NVIDIA GPU reader](monitor.md#system).
Its 0.5-second budget covers both the in-process NVML read and any `nvidia-smi` fallback. The draw leaves
out late or unavailable GPU readings. The draw targets 2.5 seconds including output. If collection runs
late, the draw gives the `peerhub` fallback up to 150 ms to write, even if the collection wait has overrun.
A closed or stalled output pipe ends the draw with exit 0.

Use `--color auto|always|never` to control ANSI color. `NO_COLOR` always disables it.
Use `--glyphs auto|unicode|ascii` to control the glyphs.

## Examples

Invented values at `COLUMNS=80` and `COLUMNS=120`.

```text
Fable 5.2  ctx 42%  RUN 7 (mine 2)  CPU 11%  RAM 11.1G  GPU0 22% 2.5/16G
E-7D 85% -20.00  E-5H 75% +1.00  D-7D 55% -5.00  ! B-7D ██▌░|░░░ 31% +30.00
! A-7D ███▍░░|░ 42% +40.00
```

```text
Fable 5.2/high  ctx ■■□□□ 42% 84K/200K  RUN 7 (mine 2) cx 1 ag 4 cc 2  CPU 11%  RAM 11.1G free  GPU0 22% 2.5/16G
E-7D 85% -20.00  E-5H 75% +1.00  D-7D 55% -5.00  ! B-7D ██▌░|░░░ 31% +30.00  ! A-7D ███▍░░|░ 42% +40.00
```

## Manage the Claude Code entry

```text
peerhub statusline install [--force] [--dry-run] [--max-lines N]
peerhub statusline status
peerhub statusline uninstall [--dry-run]
```

`install` writes the absolute launcher in the user-level `settings.json` under `CLAUDE_CONFIG_DIR`, or
`~/.claude` by default. `status` reports ownership, a missing launcher, and the project settings file that
takes precedence. `uninstall` removes only the PeerHub entry. Replacing a foreign entry requires
`install --force`.

Edits preserve the surrounding settings bytes, back up the old file and compare it again immediately
before the atomic replace. A concurrent change in the instant between comparison and replacement can
still race the edit. Invalid or unreadable settings are left untouched with exit 2.
