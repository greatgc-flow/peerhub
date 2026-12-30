# `peerhub statusline`

Line 1 shows the Claude Code model, effort and context, running asks, CPU, free RAM, and GPU load and VRAM.
The command reads Claude Code's session JSON on stdin and uses the monitor's read-only store view.
To refresh stale Claude quota, run `peerhub observation refresh --peers cc`. Its `/usage` probe runs outside project
settings discovery. The status line reads the session's account from its runtime Claude configuration.
`PEERHUB_CLAUDE_CONFIG_DIR` can select a different login for refresh. Refresh using the displayed account
to update its quota.
It discovers the store from the session folder. An explicit `peerhub --db DB statusline` takes precedence.
`RUN 7 (mine 2)` means seven asks are running across the store and two are attributed to the session on
stdin. When the session is unknown, the line shows the store and per-peer counts.
Token counts use decimal `K`, `M`, `G` and `T`. RAM and VRAM use the same letters with binary units.

Quota rows follow the monitor's pool order and use compact labels. A trailing `-7D` is dropped, and other
window suffixes lose the hyphen, as in `G5H`. If shortening would create duplicate labels, the row uses
the monitor's qualified names.

In `X 83%+12`, LEFT is the whole percentage remaining and PACE is the signed difference from even burn in
whole percentage points. Positive pace means faster spending. LEFT rounds ties up and reserves `0%` and
`100%` for exact endpoints. Values that round to an endpoint show as `<1%` or `>99%` when in between.
PACE rounds ties away from zero, preserves the spend and rest thresholds, and displays zero as `+0`.
An unknown pace gives `X 83%?`. When both values are unavailable, including after a reset, the pool shows
one question mark, as in `G5H ?`.

A fresh pool with low or exhausted reserve or a rest pace gets a leading `!`. A warning bar includes the
even-burn tick when space permits. The oldest fresh reading's age appears once before the first displayed family,
even when the reading that set it was omitted to fit. Each stale entry shows its own age.
A stale reading for a verified account and current window keeps its last-known reserve, `*`, and any low or
exhausted warning until the reset, a newer reading, or invalidation of the scope or window. The stale bar shows
reserve only. Stale values and ages are dimmed in color mode. A stale reading with an unverified window shows
`?*` with its age. An elapsed reset shows `?`.

`--max-lines N` sets the maximum number of quota rows (default 2, minimum 1). Related pools wrap as a group.
The width is `COLUMNS - 4`, or the detected terminal width minus four, with a 76-column fallback. Claude Code's custom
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

Quota entries start with two spaces between pools. If the families cannot fit within the line limit, the
renderer tries one space, then removes healthy pools from the end followed by warning pools from the end.
It keeps the LEFT, PACE and displayed age of each surviving pool and counts omitted pools as `+N`.
Very narrow rows can show `+N` alone. If every entry fits, the renderer tries eight-cell warning bars,
then five-cell bars, within the same row count and spacing.

CPU and RAM are sampled directly. The status line uses the [monitor's NVIDIA GPU reader](monitor.md#system).
Its 0.5-second budget covers both the in-process NVML read and any `nvidia-smi` fallback. The draw leaves
out late or unavailable GPU readings. The draw targets 2.5 seconds including output. If collection runs
late, the draw gives the `peerhub: busy` cue up to 150 ms to write, even if the collection wait has overrun.
Narrow terminals show `busy` or a fitted truncation. The draw reads committed quota using the runtime account
selection. It does not write quota from stdin or replay a prior frame.
A closed or stalled output pipe ends the draw with exit 0.

Use `--color auto|always|never` to control ANSI color. `NO_COLOR` always disables it.
Use `--glyphs auto|unicode|ascii` to control the glyphs.

## Examples

Invented quota rows in ASCII mode with `--max-lines 1`:

```text
 60   ~2m X 83%+12 !C 6%+17 !F 3%+20 !G 16%+65 !3P 0%+45 +1
 80   ~2m  X 83%+12  !C 6%+17  !F 3%+20  !G 16%+65  G5H 80%-1  !3P 0%+45
120   ~2m  X 83%+12  !C :|...... 6%+17  !F :|...... 3%+20  !G #.....|. 16%+65  G5H 80%-1  !3P ...|.... 0%+45
160   ~2m  X 83%+12  !C :|...... 6%+17  !F :|...... 3%+20  !G #.....|. 16%+65  G5H 80%-1  !3P ...|.... 0%+45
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
