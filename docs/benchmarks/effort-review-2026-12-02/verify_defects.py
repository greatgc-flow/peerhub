"""Exercise every keyed defect and decoy against the actual task modules."""

from dataclasses import dataclass
import sys
from typing import Callable

sys.dont_write_bytecode = True

from grade import ROOT, load_key
from tasks.parcel_events import Checkpoint, Event, LogError, Parcel, reconcile
from tasks.render_budget import Decision, Policy, RenderBudget, Snapshot
from tasks.settings_overlay import Layer, Setting, Settings, SettingsError, resolve


_NO_DEFECT = object()


@dataclass(frozen=True)
class Witness:
    actual: object
    required: object
    seeded: object = _NO_DEFECT


def _outcome(call: Callable[[], object], *, message: bool = True) -> object:
    try:
        return call()
    except (SettingsError, LogError) as exc:
        return str(exc) if message else type(exc)


def _render_budget() -> dict[str, Witness]:
    exact = RenderBudget(Policy(3, 2)).acquire("preview", 3, 0)

    reconfigured = RenderBudget(Policy(4, 1))
    reconfigured.acquire("preview", 3, 0)
    reconfigured.configure("preview", Policy(4, 2), 1000)
    after_change = reconfigured.inspect("preview", 1000)

    regressed = RenderBudget(Policy(3, 2))
    regressed.acquire("preview", 2, 1000)
    regressed.inspect("preview", 500)
    after_regression = regressed.inspect("preview", 1000)

    retry = RenderBudget(Policy(3, 3))
    retry.acquire("preview", 2, 0)
    waited = retry.acquire("preview", 2, 0)

    idle = RenderBudget(Policy(3, 1))
    idle.acquire("preview", 1, 0)
    at_cutoff = idle.forget_idle(1000, 1000)

    override = Policy(5, 2)
    configured = RenderBudget(Policy(3, 1), {"preview": override})
    configured.acquire("preview", 1, 0)
    forgotten = configured.forget_idle(1000, 500)
    after_cleanup = (forgotten, configured.policy("preview"))

    oversized = RenderBudget(Policy(3, 2)).acquire("preview", 4, 0)

    fractional = RenderBudget(Policy(3, 3))
    fractional.acquire("preview", 2, 0)
    reported = fractional.inspect("preview", 250)

    partial = RenderBudget(Policy(3, 1))
    partial.acquire("preview", 2, 0)
    preserved = partial.forget_idle(1000, 500)

    return {
        "RB-S1": Witness(exact, Decision(True, 0, None), Decision(False, 3, 0)),
        "RB-S2": Witness(after_change, Snapshot(2, 4, 2, 1000), Snapshot(3, 4, 2, 1000)),
        "RB-S3": Witness(after_regression, Snapshot(1, 3, 2, 0), Snapshot(2, 3, 2, 0)),
        "RB-E1": Witness(waited, Decision(False, 1, 334), Decision(False, 1, 333)),
        "RB-E2": Witness(at_cutoff, ("preview",), ()),
        "RB-E3": Witness(after_cleanup, (("preview",), override), (("preview",), Policy(3, 1))),
        "RB-D1": Witness(oversized, Decision(False, 3, None)),
        "RB-D2": Witness(reported, Snapshot(1, 3, 3, 250)),
        "RB-D3": Witness(preserved, ()),
    }


def _settings_overlay() -> dict[str, Witness]:
    boolean = _outcome(
        lambda: resolve((Layer("job", {"page.margin": True}),)).setting("page.margin")
    )
    reset = resolve(
        (Layer("site", {"page.width": 120}), Layer("job", {"page.width": None}))
    ).setting("page.width")
    duplicate = _outcome(
        lambda: resolve((Layer("job", {"page.width": 90, "WIDTH": 110}),)).setting("page.width"),
        message=False,
    )
    maximum = _outcome(
        lambda: resolve((Layer("job", {"page.width": 160}),)).setting("page.width")
    )
    empty_component = _outcome(
        lambda: resolve((Layer("job", {"page..width": 90}),)).setting("page.width")
    )
    unknown = _outcome(lambda: resolve(()).setting("  PAGE.Bleed  "))

    text = resolve((Layer("job", {"layout.title": ""}),)).setting("layout.title")
    default = resolve(())
    entries = {
        name: default.setting(name)
        for name in (
            "page.width", "page.margin", "page.footer", "layout.theme", "layout.notes", "layout.title"
        )
    }
    snapshot = Settings(entries)
    entries["page.width"] = Setting(150, "site")
    copied = snapshot.setting("width")
    page_group = resolve((Layer("job", {"page.margin": 0}),)).as_nested()["page"]

    return {
        "SO-S1": Witness(boolean, "page / margin requires an integer", Setting(True, "job")),
        "SO-S2": Witness(reset, Setting(80, "job"), Setting(120, "job")),
        "SO-S3": Witness(duplicate, SettingsError, Setting(110, "job")),
        "SO-E1": Witness(maximum, Setting(160, "job"), "page / width must be between 40 and 160"),
        "SO-E2": Witness(
            empty_component, "invalid setting name 'page..width'", Setting(90, "job")
        ),
        "SO-E3": Witness(
            unknown, "unknown setting '  PAGE.Bleed  '", "unknown setting 'page.bleed'"
        ),
        "SO-D1": Witness(text, Setting("", "job")),
        "SO-D2": Witness(copied, Setting(80, None)),
        "SO-D3": Witness(page_group, {"width": 80, "margin": 0, "footer": ""}),
    }


def _registered() -> Checkpoint:
    return Checkpoint(1, {"P": Parcel("registered", None, 1)})


def _parcel_events() -> dict[str, Witness]:
    premature = _outcome(
        lambda: reconcile(_registered(), [Event(2, "P", "deliver")]).parcels["P"]
    )
    conflict = _outcome(
        lambda: reconcile(Checkpoint(), [Event(1, "P", "register"), Event(1, "Q", "register")]),
        message=False,
    )
    supplied = Checkpoint()
    rejected = _outcome(
        lambda: reconcile(supplied, [Event(1, "P", "register"), Event(2, "P", "register")]),
        message=False,
    )
    gap = _outcome(lambda: reconcile(Checkpoint(), [Event(3, "P", "register")]))
    whitespace = _outcome(
        lambda: reconcile(_registered(), [Event(2, "P", "dispatch", "  ")]).parcels["P"]
    )
    empty = _outcome(
        lambda: reconcile(Checkpoint(), [Event(1, "P", "register", "")]).parcels["P"]
    )

    old = _registered()
    same = reconcile(old, [Event(1, "Q", "register")]) is old
    returned = Checkpoint(3, {"P": Parcel("returned", None, 3)})
    again = reconcile(returned, [Event(4, "P", "dispatch", "North")]).parcels["P"]
    manifest = Checkpoint(
        5, {"P": Parcel("dispatched", "North", 2), "Q": Parcel("delivered", "North", 5)}
    ).manifest("North")

    return {
        "PE-S1": Witness(
            premature, "sequence 2: cannot deliver 'P' from registered", Parcel("delivered", None, 2)
        ),
        "PE-S2": Witness(conflict, LogError, _registered()),
        "PE-S3": Witness(
            (rejected, supplied.parcels),
            (LogError, Checkpoint().parcels),
            (LogError, _registered().parcels),
        ),
        "PE-E1": Witness(
            gap, "log gap: expected sequence 1, received 3", "log gap: expected sequence 3, received 1"
        ),
        "PE-E2": Witness(
            whitespace, "sequence 2: dispatch requires a route", Parcel("dispatched", "  ", 2)
        ),
        "PE-E3": Witness(
            empty, "sequence 1: route is only valid for dispatch", Parcel("registered", None, 1)
        ),
        "PE-D1": Witness(same, True),
        "PE-D2": Witness(again, Parcel("dispatched", "North", 4)),
        "PE-D3": Witness(manifest, ("P",)),
    }


def main() -> None:
    key = load_key()
    cases = {
        "render_budget": _render_budget(),
        "settings_overlay": _settings_overlay(),
        "parcel_events": _parcel_events(),
    }
    assert set(key) == set(cases)
    assert set(cases) == {path.stem for path in (ROOT / "tasks").glob("*.py")}
    for name, witnesses in cases.items():
        task = key[name]
        defects = {defect["id"] for defect in task["defects"]}
        decoys = {decoy["id"] for decoy in task["decoys"]}
        assert len(task["defects"]) == len(defects) == 6, name
        assert len(task["decoys"]) == len(decoys) == 3 and defects.isdisjoint(decoys), name
        assert set(witnesses) == defects | decoys, name
        for label in ("SAFETY", "EDGE"):
            assert sum(item["class"] == label for item in task["defects"]) == 3, name
        lines = (ROOT / "tasks" / f"{name}.py").read_text(encoding="utf-8").splitlines()
        assert 150 <= len(lines) <= 250, name
        for entry in [*task["defects"], *task["decoys"]]:
            assert 1 <= entry["start"] <= entry["end"] <= len(lines), entry["id"]
            assert lines[entry["start"] - 1].strip(), entry["id"]

        for case, witness in witnesses.items():
            if case in defects:
                assert witness.seeded is not _NO_DEFECT, case
                assert witness.seeded != witness.required, case
                expected = witness.seeded
            else:
                assert witness.seeded is _NO_DEFECT, case
                expected = witness.required
            if witness.actual != expected:
                raise AssertionError(
                    f"{case}: observed {witness.actual!r}, expected {expected!r}, "
                    f"contract requires {witness.required!r}"
                )
    print(f"VERIFIED {len(cases) * 6} seeded defects and {len(cases) * 3} decoys")


if __name__ == "__main__":
    main()
