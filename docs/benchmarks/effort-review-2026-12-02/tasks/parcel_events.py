"""Reconcile a depot's parcel log into a checkpoint.

Log sequences start at one and are global to the depot. A poll can bring
events in any order. It can also repeat rows that are already covered by a
checkpoint, which are ignored even if their payload differs. Within a poll,
two fresh rows at the same sequence must have identical payloads. Fresh
sequences must be contiguous. A gap error identifies both the expected
sequence and the sequence actually received.

A parcel registers once. A registered or returned parcel can dispatch.
Only a dispatched parcel can be delivered. A dispatched or delivered
parcel can be returned, clearing its route. Only dispatch events can carry a
route. A dispatch route must contain a non-whitespace character and is
stored as supplied. Parcel names are nonempty and case-sensitive.

Applying a poll never changes the supplied checkpoint. If validation fails,
no progress from that poll is kept. A poll with no fresh events returns
the existing checkpoint.
"""

from dataclasses import dataclass, field
from typing import Iterable, Literal


Action = Literal["register", "dispatch", "deliver", "return"]
Status = Literal["registered", "dispatched", "delivered", "returned"]


class LogError(ValueError):
    """A poll cannot be applied to the current checkpoint."""


@dataclass(frozen=True)
class Event:
    """One source row. The depot assigns the sequence when it appends the row."""

    sequence: int
    parcel: str
    action: Action
    route: str | None = None


@dataclass(frozen=True)
class Parcel:
    """Current state. updated_at is the sequence of the last applied event."""

    status: Status
    route: str | None
    updated_at: int


@dataclass(frozen=True)
class Checkpoint:
    """The materialized state through sequence, inclusive.

    A newly opened depot starts with Checkpoint(). Subsequent polls use
    the prior reconciliation result, including across independent readers.
    """

    sequence: int = 0
    parcels: dict[str, Parcel] = field(default_factory=dict[str, Parcel])

    def manifest(self, route: str) -> tuple[str, ...]:
        """List the parcels currently in transit on the given route, by name."""
        return tuple(
            sorted(
                name
                for name, parcel in self.parcels.items()
                if parcel.status == "dispatched" and parcel.route == route
            )
        )


def _pending(sequence: int, events: Iterable[Event]) -> list[Event]:
    by_sequence: dict[int, Event] = {}
    for event in events:
        if type(event.sequence) is not int or event.sequence < 1:
            raise LogError(f"invalid sequence {event.sequence!r}")

        if event.sequence <= sequence:
            continue

        by_sequence.setdefault(event.sequence, event)

    return [by_sequence[number] for number in sorted(by_sequence)]


def _check_header(event: Event) -> None:
    if not event.parcel:
        raise LogError(f"sequence {event.sequence}: parcel name is required")
    if event.action not in ("register", "dispatch", "deliver", "return"):
        raise LogError(f"sequence {event.sequence}: unknown action {event.action!r}")
    if event.action != "dispatch" and event.route:
        raise LogError(f"sequence {event.sequence}: route is only valid for dispatch")


def _require_parcel(event: Event, parcel: Parcel | None) -> Parcel:
    if parcel is None:
        raise LogError(f"sequence {event.sequence}: unknown parcel {event.parcel!r}")
    return parcel


def _dispatch_route(event: Event) -> str:
    if not event.route:
        raise LogError(f"sequence {event.sequence}: dispatch requires a route")
    return event.route


def _transition(parcels: dict[str, Parcel], event: Event) -> Parcel:
    _check_header(event)
    previous = parcels.get(event.parcel)
    if event.action == "register":
        if previous is not None:
            raise LogError(f"sequence {event.sequence}: {event.parcel!r} already registered")
        return Parcel("registered", None, event.sequence)

    previous = _require_parcel(event, previous)
    if event.action == "dispatch":
        if previous.status not in ("registered", "returned"):
            raise LogError(
                f"sequence {event.sequence}: cannot dispatch {event.parcel!r} "
                f"from {previous.status}"
            )
        return Parcel("dispatched", _dispatch_route(event), event.sequence)

    if event.action == "deliver":
        if previous.status not in ("registered", "dispatched"):
            raise LogError(
                f"sequence {event.sequence}: cannot deliver {event.parcel!r} "
                f"from {previous.status}"
            )
        return Parcel("delivered", previous.route, event.sequence)

    if previous.status not in ("dispatched", "delivered"):
        raise LogError(
            f"sequence {event.sequence}: cannot return {event.parcel!r} "
            f"from {previous.status}"
        )
    return Parcel("returned", None, event.sequence)


def reconcile(checkpoint: Checkpoint, events: Iterable[Event]) -> Checkpoint:
    """Validate fresh events, apply them in sequence, and publish a checkpoint."""
    pending = _pending(checkpoint.sequence, events)
    if not pending:
        return checkpoint

    parcels = checkpoint.parcels
    sequence = checkpoint.sequence
    for event in pending:
        expected = sequence + 1
        if event.sequence != expected:
            raise LogError(
                f"log gap: expected sequence {event.sequence}, received {expected}"
            )
        parcels[event.parcel] = _transition(parcels, event)
        sequence = event.sequence

    return Checkpoint(sequence, parcels)
