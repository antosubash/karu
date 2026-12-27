"""Component, Prop, and Slot definitions and the per-app ComponentRegistry."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from karu.i18n import gettext as _
from markupsafe import Markup

type PropKind = Literal[
    "text",
    "textarea",
    "richtext",
    "url",
    "image",
    "select",
    "boolean",
    "number",
    "color",
    "items",
]

_IDENT = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_PROP_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_VALID_KINDS: frozenset[str] = frozenset(
    {
        "text",
        "textarea",
        "richtext",
        "url",
        "image",
        "select",
        "boolean",
        "number",
        "color",
        "items",
    }
)


@dataclass(frozen=True, slots=True)
class Prop:
    """One editable property of a page builder component."""

    name: str
    label: str
    kind: PropKind = "text"
    default: Any = ""
    placeholder: str = ""
    required: bool = False
    options: tuple[tuple[str, str], ...] = ()
    item_fields: tuple[Prop, ...] = ()
    min_value: float | None = None
    max_value: float | None = None
    max_length: int = 10_000
    translate: bool = True
    """Whether the default is translated, for new blocks and for what a block doesn't store.
    Set ``False`` for a key."""
    option_values: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not _PROP_NAME.fullmatch(self.name):
            raise ValueError(
                f"Component prop name {self.name!r} must be lowercase letters, digits, or '_'."
            )
        if self.kind not in _VALID_KINDS:
            raise ValueError(f"Unsupported prop kind {self.kind!r} on prop {self.name!r}.")
        if self.kind == "select" and not self.options:
            raise ValueError(f"Select prop {self.name!r} must declare at least one option.")
        if self.kind == "items":
            if not self.item_fields:
                raise ValueError(f"Items prop {self.name!r} must declare item_fields.")
            seen: set[str] = set()
            for sub in self.item_fields:
                if sub.kind == "items":
                    raise ValueError(
                        f"Nested 'items' prop {sub.name!r} inside {self.name!r} is not supported."
                    )
                if sub.name in seen:
                    raise ValueError(
                        f"Duplicate sub-field {sub.name!r} inside items prop {self.name!r}."
                    )
                seen.add(sub.name)
        object.__setattr__(
            self,
            "option_values",
            frozenset(opt_val for opt_val, _ in self.options),
        )

    def default_value(self, translation: Callable[[str], str] | None = None) -> Any:  # noqa: ANN401
        """Return a fresh copy of this prop's default value, with its texts translated."""
        if self.kind == "items":
            raw_items = self.default if isinstance(self.default, (list, tuple)) else ()
            return [
                {
                    sub.name: sub._translated(item[sub.name], translation)
                    if sub.name in item
                    else sub.default_value(translation)
                    for sub in self.item_fields
                }
                for item in raw_items
                if isinstance(item, Mapping)
            ]
        return self._translated(self.default, translation)

    def _translated(self, value: Any, translation: Callable[[str], str] | None) -> Any:  # noqa: ANN401
        texts = ("text", "textarea", "richtext")
        if translation is None or not self.translate or self.kind not in texts:
            return value
        # An empty text is never looked up: a catalog answers it with its own header.
        return translation(value) if isinstance(value, str) and value else value


@dataclass(frozen=True, slots=True)
class Slot:
    """A named drop-zone slot inside a container component (e.g. columns or section)."""

    name: str
    label: str

    def __post_init__(self) -> None:
        if not _PROP_NAME.fullmatch(self.name):
            raise ValueError(
                f"Component slot name {self.name!r} must be lowercase letters, digits, or '_'."
            )


@dataclass(frozen=True, slots=True)
class VendorAsset:
    """A vendor asset (CSS or JS) served from ``r.vendor_assets(namespace, ...)``."""

    namespace: str
    path: str

    def __post_init__(self) -> None:
        if not self.namespace.strip() or not self.path.strip().lstrip("/"):
            raise ValueError("VendorAsset requires a non-empty namespace and relative path.")


@dataclass(frozen=True, slots=True)
class BlockContext:
    """Sanitized data passed to a component's custom Python renderer or template."""

    block_id: str
    type: str
    props: Mapping[str, Any]
    slots: Mapping[str, Markup]
    editing: bool = False
    locale: str = ""
    """The language of the page being shown, such as ``"ar"``."""


type BlockRenderer = Callable[[BlockContext], str | Markup | Awaitable[str | Markup]]


@dataclass(frozen=True, slots=True)
class Component:
    """A draggable building block that can be placed onto a page."""

    type: str
    label: str
    category: str = "Content"
    icon: str = "box"
    description: str = ""
    props: tuple[Prop, ...] = ()
    slots: tuple[Slot, ...] = ()
    template: str | None = None
    render: BlockRenderer | None = None
    scripts: tuple[VendorAsset, ...] = ()
    stylesheets: tuple[VendorAsset, ...] = ()
    cache: bool = True
    """Set to ``False`` for a block whose content changes by itself, such as a list of recent
    posts. A published page with such a block is rendered for every request."""

    def __post_init__(self) -> None:
        if not _IDENT.fullmatch(self.type):
            raise ValueError(
                f"Component type {self.type!r} must start with a lowercase letter and use "
                "only lowercase letters, digits, '-' or '_'."
            )
        if self.template is None and self.render is None:
            raise ValueError(f"Component {self.type!r} must define either 'template' or 'render'.")
        if self.template is not None and self.render is not None:
            raise ValueError(f"Component {self.type!r} cannot define both 'template' and 'render'.")
        seen_props: set[str] = set()
        for prop in self.props:
            if prop.name in seen_props:
                raise ValueError(f"Duplicate prop {prop.name!r} on component {self.type!r}.")
            seen_props.add(prop.name)
        seen_slots: set[str] = set()
        for slot in self.slots:
            if slot.name in seen_slots:
                raise ValueError(f"Duplicate slot {slot.name!r} on component {self.type!r}.")
            seen_slots.add(slot.name)

    def default_props(self, translation: Callable[[str], str] | None = None) -> dict[str, Any]:
        """Return a fresh copy of this component's default prop values."""
        return {prop.name: prop.default_value(translation) for prop in self.props}

    def default_slots(self) -> dict[str, list[dict[str, Any]]]:
        """Return empty block lists for every declared slot."""
        return {slot.name: [] for slot in self.slots}


class ComponentRegistry:
    """Immutable, per-app collection of registered page builder components."""

    __slots__ = ("_by_type", "_ordered")

    def __init__(self, components: Iterable[Component]) -> None:
        by_type: dict[str, Component] = {}
        order: list[str] = []
        for component in components:
            if component.type not in by_type:
                order.append(component.type)
            by_type[component.type] = component
        self._by_type = by_type
        self._ordered = tuple(by_type[key] for key in order)

    def all(self) -> tuple[Component, ...]:
        """Return all registered components in display order."""
        return self._ordered

    def get(self, component_type: str) -> Component | None:
        """Return the component matching ``component_type``, or ``None``."""
        return self._by_type.get(component_type)

    def has(self, component_type: str) -> bool:
        """Return whether ``component_type`` is registered."""
        return component_type in self._by_type

    def cacheable(self, component_type: str) -> bool:
        """Return whether a page with this component can be kept in a cache."""
        component = self._by_type.get(component_type)
        return component is None or component.cache

    def schema_payload(self) -> list[dict[str, Any]]:
        """Serialize registered components with translated labels for the visual editor."""
        return [_serialize_component(component) for component in self._ordered]

    def defaults_payload(self, translation: Callable[[str], str]) -> dict[str, dict[str, Any]]:
        """Return the default texts of new blocks and list items, put through ``translation``."""
        return {
            component.type: {
                "props": component.default_props(translation),
                "items": {
                    prop.name: {
                        sub.name: sub.default_value(translation) for sub in prop.item_fields
                    }
                    for prop in component.props
                    if prop.kind == "items"
                },
            }
            for component in self._ordered
        }


def _serialize_prop(prop: Prop) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": prop.name,
        "label": _(prop.label),
        "kind": prop.kind,
        "default": prop.default_value(),
        "placeholder": _(prop.placeholder) if prop.placeholder else "",
        "required": prop.required,
        "max_length": prop.max_length,
    }
    if prop.options:
        payload["options"] = [{"value": val, "label": _(label)} for val, label in prop.options]
    if prop.item_fields:
        payload["item_fields"] = [_serialize_prop(sub) for sub in prop.item_fields]
    if prop.min_value is not None:
        payload["min_value"] = prop.min_value
    if prop.max_value is not None:
        payload["max_value"] = prop.max_value
    return payload


def _serialize_component(component: Component) -> dict[str, Any]:
    return {
        "type": component.type,
        "label": _(component.label),
        "category": _(component.category),
        "icon": component.icon,
        "description": _(component.description) if component.description else "",
        "props": [_serialize_prop(prop) for prop in component.props],
        "slots": [{"name": slot.name, "label": _(slot.label)} for slot in component.slots],
        "defaults": component.default_props(),
    }


def build_registry(
    custom: Iterable[Component],
    *,
    defaults: Iterable[Component],
    include_defaults: bool = True,
) -> ComponentRegistry:
    """Build a registry from optional built-in defaults plus app-registered components.

    Custom components with the same ``type`` as a built-in replace it; duplicates among
    the app's own ``custom`` list raise ``ValueError`` at startup.
    """
    seen_custom: set[str] = set()
    custom_list: list[Component] = []
    for component in custom:
        if component.type in seen_custom:
            raise ValueError(f"Duplicate custom component type {component.type!r}.")
        seen_custom.add(component.type)
        custom_list.append(component)

    combined: list[Component] = list(defaults) if include_defaults else []
    combined.extend(custom_list)
    if not combined:
        raise ValueError("PagesPackage needs at least one registered component.")
    return ComponentRegistry(combined)
