"""CLI provider specifications and executable lookup."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from peerhub.extensions.adapters import ag, cc, common, cx
CC_SPEC = cc.CcSpec()
CX_SPEC = cx.CxSpec()
AG_SPEC = ag.AgSpec()
SPECS: dict[str, common.ProviderSpec] = {s.kind: s for s in (CC_SPEC, CX_SPEC, AG_SPEC)}
# #997: what a peer without `read_dir_support` is told; named here, beside the specs, so shared code names no peer.
READ_DIR_UNSUPPORTED = "only cc on Windows can take --read-dir"


def resolve_binary(spec: common.ProviderSpec) -> list[str] | None:
    names = list(spec.win_names) if sys.platform == "win32" else [spec.binary]
    for n in names:
        p = shutil.which(n)
        if p:
            if Path(p).suffix.lower() in (".cmd", ".bat"):
                from peerhub.extensions.binary_resolution import resolve_direct_binary
                direct = resolve_direct_binary(Path(p))
                if direct:
                    return direct
            return [p]
    return None
