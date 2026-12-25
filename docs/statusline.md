# `peerhub statusline`

`peerhub statusline` prints a compact status line for Claude Code using the same store facts, ordering, formatters, and colours as `peerhub monitor`.

## What it shows

Line 1 (terminal session, active asks, and host load):

- **Model and effort**: `model.display_name` (falling back to `model.id`), followed by `/<effort.level>` when present.
- **Context**: `ctx [meter] PCT% TOKENS/WINDOW`. The percent comes from Claude Code's `context_window.used_percentage` and can differ from `total_input_tokens / context_window_size` when auto-compact is enabled. `total_input_tokens` is the current occupancy reported on stdin, not a session sum.
- **Running asks**: `RUN <total> <peer> <count> ...`, ordered like the monitor (`cx`, `ag`, `cc`, then any other peers).
- **Host load** (from cache): `CPU <pct>%`, `RAM <free>G free`, and `GPU<index> <util>% <used>/<total>G`. Sections with no data are omitted.

Line 2 (shared quota pools, in `peerhub monitor`'s `POOLS` order):

- Each entry is `[! ]NAME [BAR ]LEFT PACE[ ~AGE]`.
- `NAME` is the monitor's flat label: the account qualifier when multiple accounts share a peer and pool, `peer pool` when multiple peers share a pool name, otherwise `pool`.
- `LEFT` uses the monitor's remaining-quota formatter (including `!` when reserve is low).
- `PACE` uses the monitor's pace formatter (two decimals, in percentage points). Positive means less left than even burn (spending too fast); negative means more left than even burn.
- A stale reading appends `~AGE` (using the monitor's compact age format), is painted dim, and is never marked `!`.
- Missing values render as `—` (or `?` in ASCII mode).

If every section is empty or nothing fits the width budget, the output is `peerhub` (truncated with `fit_text` if even that is wider).

## Marks and colours

The marks and colours are shared with `peerhub monitor`:

- `!` before a pool name marks a non-stale pool that needs attention: reserve is `low` or `out`, or pace band is `rest`.
- `!` after `ctx <pct>%` marks context at or above `LEAD_CONTEXT_MARK_PCT` (painted with the monitor's `bad` role).
- `|` inside a quota bar is the even-burn tick; filled cells use the monitor's pace/reserve colour and empty track cells are dim (or `out` when exhausted).
- `+N` at the end of the pool list counts pools dropped to fit the terminal width.
- `--color auto|always|never` (default `auto`): `NO_COLOR` present always disables ANSI colour. `auto` enables colour when stdout is a TTY or stdin is not a TTY.
- `--glyphs auto|unicode|ascii` (default `auto`): `auto` uses Unicode when stdout's encoding starts with `utf`, else ASCII. `unicode` reconfigures stdout to UTF-8 when possible. `ascii` emits ASCII bytes only.

## Formats and width

- `--format two-line` (default): session, `RUN`, and host on line 1; pools on line 2 with 8-cell bars on marked pools.
- `--format bars`: same as `two-line`, with 8-cell bars on every pool initially.
- `--format compact`: everything on one line, with 5-cell bars on marked pools.

Available width budget is `COLUMNS - 4` (falling back to the detected terminal size, or `80` when missing or non-positive, giving a default budget of `76`). Fields are separated by two spaces and dropped whole until each line fits:

- **Line 1 order**: context meter, peers with `0` running, token counts, per-peer counts (total stays), keep only the first GPU, drop GPU, CPU and RAM, `RUN`, context percent, effort. Only a model name wider than the budget is truncated. With very large values at 80 columns, the GPU field is the first host field to go.
- **Line 2 order**: bars shrink from 8 to 5 cells, (`bars` only) unmarked pool bars, unmarked pace, unmarked pools from the end, marked pool bars, marked pace, marked pools from the start. Dropped pools are counted as `+N`.
- **`compact` order**: line 1 steps through CPU and RAM, then pool steps, then `RUN`, context percent, and effort.

## Host readings and deadline

- Host metrics live in `<config home>/cache/statusline-host.json` (`PEERHUB_CONFIG_HOME`, else `~/.peerhub/config`), updated atomically by a detached `peerhub statusline refresh-host` helper under a non-blocking OS file lock.
- A draw never samples CPU or GPU directly; the first draw on a host has no host fields.
- A reading is due after 5 seconds (`GPU_WATCH_CACHE_SECONDS`), or 30 seconds (`GPU_WATCH_RETRY_SECONDS`) after a failed GPU probe. The last good GPU sample is kept across failures.
- Cached samples older than 1 hour are dropped when projecting host data for a draw. Samples older than 30 seconds show an inline age mark such as `(age 2m)`.
- Each draw has a 1.5-second monotonic deadline covering setup, stdin (read as UTF-8 bytes from `sys.stdin.buffer`, capped at 1 MiB, skipped when a TTY), concurrent host-cache and store threads, and writing stdout. Any failing or stalled section is dropped without printing a traceback. The draw always exits `0` and never creates a missing store.

## Install, check, and remove

Only the user-level Claude Code settings file is managed (`$CLAUDE_CONFIG_DIR/settings.json`, else `~/.claude/settings.json`):

```text
peerhub statusline install [--format two-line|bars|compact] [--force] [--dry-run]
peerhub statusline status
peerhub statusline uninstall [--dry-run]
```

- `install` writes `"statusLine": {"type": "command", "command": "peerhub statusline --glyphs unicode"}` (plus `--format F` when given) with no machine-specific paths, warning if `peerhub` is not on `PATH`.
- Edits splice only the `statusLine` member bytes, preserving key order, indentation, line endings, and any UTF-8 BOM. Before the final re-read, the backup (`settings.json.bak-YYYYMMDDTHHMMSSffffff`, created exclusively with mode `0600` then set to the original mode) and temporary file are staged; if the file changed or appeared concurrently, nothing is written. A missing file is published complete via atomic rename on Windows (`os.link` elsewhere) so a concurrent creation is never clobbered. Limit: a program saving the settings file in the instant of the replace itself is not excluded, so do not edit settings during `install` or `uninstall`.
- Re-running `install` with the same entry prints `already installed` and writes no backup. Extra keys inside our entry (such as `padding`) are preserved by `install` and removed with the entry by `uninstall`.
- A foreign `statusLine` entry causes `install` (without `--force`) and `uninstall` to refuse with exit `2`, leaving the file untouched. `--dry-run` prints the path and old/new entry without writing.
- Invalid JSON, a non-object top level, a duplicate `statusLine` key, or an unreadable/unwritable file exits `2` without modifying the file.
- `status` reports `installed`, `not installed`, `foreign entry`, or `unreadable`, and reads (never writes) `./.claude/settings.json` and `./.claude/settings.local.json` to name any project-level override.
