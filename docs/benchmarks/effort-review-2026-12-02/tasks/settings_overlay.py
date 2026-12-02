"""Layered settings for a report exporter.

Layers arrive in ascending priority, for example site, template, then job.
Each explicit value, including zero or an empty string, takes precedence over
lower layers. A null restores the built-in value. The resolved source is
the label of the last layer that mentioned the setting, including a reset.
Built-in values with no mention have no source.

Setting names use dot-separated ASCII identifiers. Outer whitespace and
letter case are ignored. Empty components are invalid. An alias represents
the same setting as its canonical name, and a layer can mention a setting
only once. All entries are validated even when a later layer would replace
them. Unknown-setting errors quote the original key as submitted.

Value types are exact. Numeric bounds include both endpoints. Text values
are preserved verbatim, and enumerated values are case-sensitive.
"""

from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Mapping


Value = int | bool | str
_COMPONENT = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


class SettingsError(ValueError):
    """A layer or lookup contains an invalid setting."""


@dataclass(frozen=True)
class Layer:
    label: str
    entries: Mapping[str, Value | None]


@dataclass(frozen=True)
class Setting:
    value: Value
    source: str | None


@dataclass(frozen=True)
class _Rule:
    name: str
    default: Value
    aliases: tuple[str, ...] = ()
    bounds: tuple[int, int] | None = None
    choices: tuple[str, ...] = ()

    def label(self) -> str:
        return self.name.replace(".", " / ")


_RULES = (
    _Rule("page.width", 80, aliases=("width",), bounds=(40, 160)),
    _Rule("page.margin", 4, bounds=(0, 12)),
    _Rule("page.footer", ""),
    _Rule("layout.theme", "light", aliases=("theme",), choices=("light", "dark", "plain")),
    _Rule("layout.notes", True, aliases=("include_notes",)),
    _Rule("layout.title", "Report"),
)
_NAMES = {name: rule for rule in _RULES for name in (rule.name, *rule.aliases)}


def _spelling(name: str) -> str:
    parts = tuple(part for part in name.strip().split(".") if part)
    if not parts or any(_COMPONENT.fullmatch(part) is None for part in parts):
        raise SettingsError(f"invalid setting name {name!r}")
    return ".".join(parts).lower()


def _check_bounds(rule: _Rule, value: int) -> None:
    if rule.bounds is None:
        return
    low, high = rule.bounds
    if value < low or value >= high:
        raise SettingsError(f"{rule.label()} must be between {low} and {high}")


def _validate(rule: _Rule, value: Value) -> Value:
    if type(rule.default) is bool:
        if type(value) is not bool:
            raise SettingsError(f"{rule.label()} requires a boolean")
        return value

    if type(rule.default) is int:
        if not isinstance(value, int):
            raise SettingsError(f"{rule.label()} requires an integer")
        _check_bounds(rule, value)
        return value

    if type(value) is not str:
        raise SettingsError(f"{rule.label()} requires text")

    if rule.choices and value not in rule.choices:
        choices = ", ".join(rule.choices)
        raise SettingsError(f"{rule.label()} must be one of {choices}")
    return value


class Settings:
    """The immutable result of resolve(), with every setting and its source."""

    def __init__(self, entries: Mapping[str, Setting]) -> None:
        self._entries = MappingProxyType(dict(entries))

    def setting(self, name: str) -> Setting:
        """Find a setting by its canonical name or an alias."""
        spelling = _spelling(name)
        rule = _NAMES.get(spelling)
        if rule is None:
            raise SettingsError(f"unknown setting {spelling!r}")
        return self._entries[rule.name]

    def as_nested(self) -> dict[str, dict[str, Value]]:
        """Build a fresh two-level dictionary for the exporter."""
        groups: dict[str, dict[str, Value]] = {}
        for name, setting in self._entries.items():
            section, option = name.split(".")
            groups.setdefault(section, {})[option] = setting.value
        return groups


def _apply_layer(current: dict[str, Setting], layer: Layer) -> None:
    staged: dict[str, Setting] = {}
    seen: set[str] = set()
    for name, raw_value in layer.entries.items():
        spelling = _spelling(name)
        rule = _NAMES.get(spelling)
        if rule is None:
            raise SettingsError(f"{layer.label}: unknown setting {name!r}")

        if spelling in seen:
            raise SettingsError(f"{layer.label}: duplicate setting {rule.name!r}")
        seen.add(spelling)

        if raw_value is None:
            value = current[rule.name].value
        else:
            value = _validate(rule, raw_value)
        staged[rule.name] = Setting(value, layer.label)
    current.update(staged)


def resolve(layers: tuple[Layer, ...]) -> Settings:
    """Validate and apply the layers in order, then freeze the result."""
    current = {rule.name: Setting(rule.default, None) for rule in _RULES}
    for layer in layers:
        _apply_layer(current, layer)
    return Settings(current)
