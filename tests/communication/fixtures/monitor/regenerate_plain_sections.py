"""Refresh the POOLS blocks in the plain monitor goldens; `--all` refreshes every block (a deliberate view change)."""
from __future__ import annotations

import json
import os
import sys

from pytest import MonkeyPatch

from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.cli.monitor_view import render_grouped_frame
from tests.communication.diag import test_monitor_expand_rich as expanded
from tests.communication.diag import test_monitor_frame_golden as frames
from tests.communication.diag import test_monitor_plain_golden as compact


def main() -> None:
    os.environ["PEERHUB_GUIDE_URL"] = compact.GOLDEN_GUIDE_URL  # as the golden tests set it
    pools = FRAME_SECTIONS["pools"]
    for module, cases in ((compact, compact.golden_cases()), (expanded, expanded.plain_cases())):
        source = module.GOLDEN.read_bytes()
        fixtures = json.loads(source)
        changed = 0
        for name, payload, options in cases:
            wide = module is expanded
            expected = compact.blocks(fixtures[name], expanded=wide)
            actual = compact.blocks(render_grouped_frame(payload, **options), expanded=wide)
            if "--all" in sys.argv[1:]:
                if actual == expected:
                    continue
                fixtures[name] = "\n".join(line for block in actual.values() for line in block) + "\n"
                changed += 1
                continue
            new_pool = actual.get(pools)
            if new_pool == expected.get(pools):
                continue
            if new_pool is None:
                del expected[pools]
            elif pools in expected:
                expected[pools] = new_pool
            else:
                # A newly retained POOLS block starts the body. Keep the stored order of the other blocks.
                expected = {"top": expected.pop("top"), pools: new_pool, **expected}
            fixtures[name] = "\n".join(line for block in expected.values() for line in block) + "\n"
            changed += 1
        if changed:
            newline = "\r\n" if b"\r\n" in source else "\n"
            output = json.dumps(fixtures, indent=1, ensure_ascii=False) + "\n"
            module.GOLDEN.write_bytes(output.replace("\n", newline).encode("utf-8"))
        print(f"{module.GOLDEN.name}: {changed} POOLS blocks changed")

    if "--all" in sys.argv[1:]:
        with MonkeyPatch.context() as patch:
            snapshots = {f"{output}-{detail}": frames.snapshot(patch, output, detail)
                         for output, (_, tty) in frames.OUTPUTS.items()
                         for detail in (("default", "compact", "expand") if tty else ("compact", "expand"))}
            snapshots["full-dashboard"] = frames.snapshot(patch, "pipe", "expand", dashboard=True)
            snapshots["compact-dashboard"] = frames.snapshot(patch, "pipe", "compact", dashboard=True)
        frames.GOLDEN.write_bytes((json.dumps(snapshots, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))
        print(f"{frames.GOLDEN.name}: refreshed {len(snapshots)} CLI snapshots")


if __name__ == "__main__":
    main()
