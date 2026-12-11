"""Browser for the Flipper, one page at a time: a media player's library, a
select's options, or a light's brightness and color menu.

Uses the player's own media browser, the one Home Assistant's Media panel
shows. For a Music Assistant player that's Artists, Albums, Tracks, Playlists,
Radio stations, Podcasts and Audiobooks, and opening an artist or an album lists
what's in it. The top level also has play/pause, next and previous.

A select or input_select opens as its list of options, the current one marked,
and picking one selects it. A light (held OK) opens as a menu of brightness
steps, colors and white temperatures, offering only what the light supports.

The Flipper only ever sees small numbers: node 0 is a player's top level, and
every folder it may open gets a node number here when its page is sent.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.components.media_player import (
    DATA_COMPONENT,
    BrowseError,
    MediaPlayerEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .actions import Call

_LOGGER = logging.getLogger(__name__)

PAGE = 20  # ZR_BROWSE_PAGE in zr_proto.h
SELECT_DOMAINS = ("select", "input_select")
CURRENT_MARK = "* "

LIGHT_MENU = "zr_light"  # content_type of the light menu's folders
VOLUME_MENU = "zr_volume"  # content_type of a player's "Set volume" folder
VOLUME_STEPS = tuple(range(0, 101, 10))
BRIGHTNESS_STEPS = (10, 25, 50, 75, 100)
COLORS = (
    ("Red", (0, 100)),
    ("Orange", (30, 100)),
    ("Yellow", (55, 100)),
    ("Green", (120, 100)),
    ("Cyan", (180, 100)),
    ("Blue", (240, 100)),
    ("Purple", (275, 100)),
    ("Pink", (320, 70)),
    ("White", (0, 0)),
)
WHITES = (
    ("Warm", 2700),
    ("Soft", 3000),
    ("Neutral", 4000),
    ("Cool", 5000),
    ("Daylight", 6500),
)
COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}
MAX_NODES = 300

COMMANDS = (
    ("Play / pause", "media_play_pause"),
    ("Next", "media_next_track"),
    ("Previous", "media_previous_track"),
)


class BrowseFailed(Exception):
    """Something to show on the Flipper instead of a page."""


@dataclass
class Item:
    name: str
    playable: bool = False
    expandable: bool = False
    command: str | None = None  # media_player service for the top-level controls
    content_id: str | None = None
    content_type: str | None = None
    call: Call | None = None  # what playing it does, when that's fixed up front
    child: int = 0  # node number once the Flipper has seen it

    @property
    def flags(self) -> str:
        return (
            ("c" if self.command else "")
            + ("p" if self.playable or self.call else "")
            + ("e" if self.expandable and self.child else "")
        )


@dataclass
class Node:
    entity_id: str
    title: str
    content_type: str | None = None  # None for the top level
    content_id: str | None = None
    items: list[Item] | None = None


class MediaBrowser:
    """Pages and node numbers for one connection."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._roots: dict[str, Node] = {}
        self._nodes: dict[int, Node] = {}
        self._next_node = 1

    def _node(self, entity_id: str, node_id: int) -> Node:
        if node_id == 0:
            # Reload the top level each time it's opened
            state = self.hass.states.get(entity_id)
            title = state.attributes.get("friendly_name", entity_id) if state else entity_id
            node = Node(entity_id, str(title))
            self._roots[entity_id] = node
            return node
        node = self._nodes.get(node_id)
        if node is None or node.entity_id != entity_id:
            raise BrowseFailed("Gone; go back and reopen")
        return node

    def _load_options(self, node: Node) -> None:
        state = self.hass.states.get(node.entity_id)
        if state is None:
            raise BrowseFailed("Entity not found")
        options = state.attributes.get("options") or []
        domain = node.entity_id.split(".", 1)[0]
        node.items = [
            Item(
                name=(CURRENT_MARK if option == state.state else "") + str(option),
                call=Call(
                    domain,
                    "select_option",
                    {"entity_id": node.entity_id, "option": str(option)},
                ),
            )
            for option in options
        ]

    def _load_light(self, node: Node) -> None:
        state = self.hass.states.get(node.entity_id)
        if state is None:
            raise BrowseFailed("Entity not found")
        target = {"entity_id": node.entity_id}
        modes = set(state.attributes.get("supported_color_modes") or [])

        if node.content_id == "color":
            node.items = [
                Item(name, call=Call("light", "turn_on", {**target, "hs_color": list(hs)}))
                for name, hs in COLORS
            ]
            return
        if node.content_id == "white":
            low = state.attributes.get("min_color_temp_kelvin") or 2000
            high = state.attributes.get("max_color_temp_kelvin") or 6500
            node.items = [
                Item(
                    f"{name} ({max(low, min(high, kelvin))}K)",
                    call=Call(
                        "light",
                        "turn_on",
                        {**target, "color_temp_kelvin": max(low, min(high, kelvin))},
                    ),
                )
                for name, kelvin in WHITES
            ]
            return

        brightness = state.attributes.get("brightness")
        if state.state == "on" and brightness is not None:
            node.title = f"{node.title} {round(brightness / 255 * 100)}%"
        items = [Item("Turn off" if state.state == "on" else "Turn on", call=Call("light", "toggle", target))]
        if modes - {"onoff"}:  # dimmable
            items += [
                Item(f"Brightness {pct}%", call=Call("light", "turn_on", {**target, "brightness_pct": pct}))
                for pct in BRIGHTNESS_STEPS
            ]
        if modes & COLOR_MODES:
            items.append(Item("Color", expandable=True, content_type=LIGHT_MENU, content_id="color"))
        if "color_temp" in modes or modes & {"rgbww"}:
            items.append(Item("White", expandable=True, content_type=LIGHT_MENU, content_id="white"))
        node.items = items

    async def _load(self, node: Node) -> None:
        domain = node.entity_id.split(".", 1)[0]
        if domain in SELECT_DOMAINS:
            self._load_options(node)
            return
        if domain == "light":
            self._load_light(node)
            return
        component = self.hass.data.get(DATA_COMPONENT)
        entity = component.get_entity(node.entity_id) if component else None
        if node.content_type == VOLUME_MENU:
            node.items = self._volume_steps(node.entity_id)
            return
        items: list[Item] = []
        if node.content_id is None:
            items.extend(Item(name, command=service) for name, service in COMMANDS)
            if entity is not None:
                items.extend(self._volume_items(node, entity.supported_features))
        if entity is None:
            if node.content_id is None:
                node.items = items
                return
            raise BrowseFailed("Player not found")

        can_browse = entity.supported_features & MediaPlayerEntityFeature.BROWSE_MEDIA
        if can_browse:
            try:
                result = await entity.async_browse_media(node.content_type, node.content_id)
            except (BrowseError, HomeAssistantError, NotImplementedError) as err:
                _LOGGER.debug("Browsing %s failed: %s", node.entity_id, err)
                if node.content_id is not None:
                    raise BrowseFailed("Can't open this") from err
            else:
                if node.content_id is not None and result.title:
                    node.title = result.title
                for child in result.children or []:
                    if not (child.can_play or child.can_expand):
                        continue
                    items.append(
                        Item(
                            name=child.title or "?",
                            playable=bool(child.can_play),
                            expandable=bool(child.can_expand),
                            content_id=child.media_content_id,
                            content_type=str(child.media_content_type),
                        )
                    )
        node.items = items

    def _volume_level(self, entity_id: str) -> tuple[int | None, bool]:
        state = self.hass.states.get(entity_id)
        if state is None:
            return None, False
        level = state.attributes.get("volume_level")
        percent = round(float(level) * 100) if isinstance(level, (int, float)) else None
        return percent, bool(state.attributes.get("is_volume_muted"))

    def _volume_items(self, node: Node, features: int) -> list[Item]:
        """Volume controls under play/pause, next and previous."""
        target = {"entity_id": node.entity_id}
        percent, muted = self._volume_level(node.entity_id)
        if percent is not None:
            node.title = f"{node.title} {'mute' if muted else f'{percent}%'}"
        items = []
        if features & (MediaPlayerEntityFeature.VOLUME_STEP | MediaPlayerEntityFeature.VOLUME_SET):
            items += [
                Item("Volume up", call=Call("media_player", "volume_up", target)),
                Item("Volume down", call=Call("media_player", "volume_down", target)),
            ]
        if features & MediaPlayerEntityFeature.VOLUME_MUTE:
            items.append(
                Item(
                    "Unmute" if muted else "Mute",
                    call=Call("media_player", "volume_mute", {**target, "is_volume_muted": not muted}),
                )
            )
        if features & MediaPlayerEntityFeature.VOLUME_SET:
            label = "Set volume" + (f" ({percent}%)" if percent is not None else "")
            items.append(Item(label, expandable=True, content_type=VOLUME_MENU, content_id="volume"))
        return items

    def _volume_steps(self, entity_id: str) -> list[Item]:
        percent, _ = self._volume_level(entity_id)
        nearest = (
            min(VOLUME_STEPS, key=lambda step: abs(step - percent)) if percent is not None else None
        )
        return [
            Item(
                (CURRENT_MARK if step == nearest else "") + f"{step}%",
                call=Call(
                    "media_player",
                    "volume_set",
                    {"entity_id": entity_id, "volume_level": step / 100},
                ),
            )
            for step in VOLUME_STEPS
        ]

    def _assign(self, entity_id: str, item: Item) -> None:
        if not item.expandable or item.child:
            return
        node_id = self._next_node
        self._next_node = self._next_node % 0xFFFFFF + 1
        self._nodes[node_id] = Node(entity_id, item.name, item.content_type, item.content_id)
        item.child = node_id
        while len(self._nodes) > MAX_NODES:  # oldest first
            old_id = next(iter(self._nodes))
            del self._nodes[old_id]

    async def async_page(
        self, entity_id: str, node_id: int, offset: int
    ) -> tuple[str, int, list[Item]]:
        """(title, total items, items on the page starting at offset)."""
        node = self._node(entity_id, node_id)
        if node.items is None:
            await self._load(node)
        items = node.items or []
        page = items[offset : offset + PAGE]
        for item in page:
            self._assign(entity_id, item)
        return node.title, len(items), page

    def item(self, entity_id: str, node_id: int, position: int) -> Item | None:
        node = self._roots.get(entity_id) if node_id == 0 else self._nodes.get(node_id)
        if node is None or node.entity_id != entity_id or node.items is None:
            return None
        if not 0 <= position < len(node.items):
            return None
        return node.items[position]


def call_for(entity_id: str, item: Item) -> Call | None:
    """What playing an item does."""
    target = {"entity_id": entity_id}
    if item.call is not None:
        return item.call
    if item.command:
        return Call("media_player", item.command, target)
    if item.playable and item.content_id is not None:
        return Call(
            "media_player",
            "play_media",
            {
                **target,
                "media_content_id": item.content_id,
                "media_content_type": item.content_type or "music",
            },
        )
    return None
