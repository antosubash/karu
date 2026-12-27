"""Built-in client-rendered interactive Map component."""

from __future__ import annotations

from karu.i18n import gettext_noop

from karu_pages.components import Component, Prop, VendorAsset


def map_component() -> Component:
    """Return the built-in interactive slippy-tile Map component."""
    return Component(
        type="map",
        label=gettext_noop("Map"),
        category=gettext_noop("Media"),
        icon="map",
        description=gettext_noop(
            "Interactive slippy-tile map with pan, zoom, and clickable markers."
        ),
        template="pages::blocks/map",
        scripts=(VendorAsset("pages", "map.js"),),
        stylesheets=(VendorAsset("pages", "map.css"),),
        props=(
            Prop(name="heading", label=gettext_noop("Heading"), kind="text", default=""),
            Prop(
                name="latitude",
                label=gettext_noop("Latitude"),
                kind="number",
                default=48.2082,
                min_value=-85,
                max_value=85,
            ),
            Prop(
                name="longitude",
                label=gettext_noop("Longitude"),
                kind="number",
                default=16.3738,
                min_value=-180,
                max_value=180,
            ),
            Prop(
                name="zoom",
                label=gettext_noop("Zoom"),
                kind="number",
                default=13,
                min_value=1,
                max_value=18,
            ),
            Prop(
                name="style",
                label=gettext_noop("Map style"),
                kind="select",
                default="osm",
                options=(
                    ("osm", gettext_noop("OpenStreetMap")),
                    ("humanitarian", gettext_noop("Humanitarian")),
                    ("topo", gettext_noop("Topographic")),
                    ("grid", gettext_noop("Offline grid")),
                ),
            ),
            Prop(
                name="height",
                label=gettext_noop("Height (px)"),
                kind="number",
                default=420,
                min_value=200,
                max_value=900,
            ),
            Prop(
                name="markers",
                label=gettext_noop("Markers"),
                kind="items",
                default=(
                    {
                        "title": "Vienna Office",
                        "description": "Stephansplatz 1, 1010 Wien",
                        "lat": 48.2082,
                        "lng": 16.3738,
                    },
                ),
                item_fields=(
                    Prop(
                        name="title",
                        label=gettext_noop("Title"),
                        kind="text",
                        default=gettext_noop("Pin"),
                    ),
                    Prop(
                        name="description",
                        label=gettext_noop("Description"),
                        kind="textarea",
                        default="",
                    ),
                    Prop(
                        name="lat",
                        label=gettext_noop("Latitude"),
                        kind="number",
                        default=48.2082,
                        min_value=-85,
                        max_value=85,
                    ),
                    Prop(
                        name="lng",
                        label=gettext_noop("Longitude"),
                        kind="number",
                        default=16.3738,
                        min_value=-180,
                        max_value=180,
                    ),
                ),
            ),
            Prop(
                name="open_popup",
                label=gettext_noop("Open first marker popup"),
                kind="boolean",
                default=True,
            ),
            Prop(
                name="rounded",
                label=gettext_noop("Rounded corners"),
                kind="boolean",
                default=True,
            ),
            Prop(
                name="tile_url",
                label=gettext_noop("Custom tile URL"),
                kind="url",
                default="",
                placeholder=gettext_noop("https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
            ),
            Prop(name="caption", label=gettext_noop("Caption"), kind="text", default=""),
        ),
    )
