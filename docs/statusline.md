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
The command reduces quota detail only after wrapping. The width is
`COLUMNS - 4`, or the detected terminal width minus four, with a 76-column fallback. Claude Code's custom
padding can reduce the actual space.

## Narrow terminals

Line 1 fields are ordered by importance from the top left: model and effort, context, running asks, CPU, RAM, GPU.
Pools are drawn in the monitor's order, which is not an order of importance; a warning (`!`) outranks it.

Line 1 is shortened only as far as the width needs, in this order:

1. The fields right of context lose detail: GPUs after the first, the word `free`, peers with 0 running,
   per-peer counts, the session's own count.
2. They are removed from the right: GPU, RAM, CPU, `RUN`.
3. Context loses its meter, then its token counts.
4. The model name shrinks cell by cell, down to its first character and a mark (`M…/high  ctx 42%`).

Model, effort and context are never removed. When even their shortest form is wider than the terminal, the
line is cut at the right end and ends with `…` (`~` with ASCII glyphs), so context and then effort are cut off.

On the pool rows, bars and PACE are shortened first. Then healthy pools are removed from the end, and only
after all of them the `!` pools, from the end. The drawn order stays; `+N` counts the removed pools.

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
Fable 5.2/high  ctx ■■□□□ 42% 84K/200K  RUN 7  CPU 11%  RAM 11.1G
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
