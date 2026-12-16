"""Audio effects in a saved MuseScore file.

An effect on a part is a VST3 plugin in the track's ``out.fxChain``. MuseScore
keeps the plugin's settings there as the opaque state the plugin itself wrote,
so each plugin whose settings can be chosen here needs its format known. The
formats were read off the plugins' own default states.

MuseScore never asks a plugin for stereo, so one that starts up in mono
processes the left channel and leaves the right one dry. Such a plugin is
followed here by :data:`CENTRE`, whose own input is the left channel and
whose output goes to both sides.
"""

from __future__ import annotations

import base64
import io
import struct
import tarfile
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

__all__ = ["Effect", "EffectError", "describe_chain", "effect_chain", "effect_options"]

VST_TYPE = "vst_plugin"
COMPONENT_STATE_KEY = "componentState"

PRESET = "preset"
AMOUNT = "amount"
DEFAULT_AMOUNT = 67.0
PERCENT = (0.0, 100.0)


class EffectError(ValueError):
    """An effect or one of its settings does not exist."""


class Effect(NamedTuple):
    """One effect of a part's chain, with the settings that differ from default."""

    name: str
    preset: str | None = None
    settings: Mapping[str, float] = {}


class _Plugin(NamedTuple):
    plugin_id: str
    vendor: str
    categories: str
    presets: tuple[str, ...]
    """Preset names in the plugin's own order: its state stores the index."""
    ranges: dict[str, tuple[float, float]]
    defaults: dict[str, float]
    state: Callable[[str, Mapping[str, float]], bytes]
    """Builds the plugin's state from its title and all its settings."""
    title: str
    mono: bool = False


def effect_chain(effects: Sequence[Effect]) -> dict[str, Any]:
    """The ``fxChain`` record that runs *effects* in order.

    Raises:
        EffectError: If an effect, preset or setting is unknown or out of range.
    """
    units: list[tuple[_Plugin, dict[str, float]]] = []
    for effect in effects:
        plugin = _plugin(effect.name)
        units.append((plugin, _settings(effect, plugin)))
        if plugin.mono:
            units.append((CENTRE, CENTRE.defaults))
    return {
        str(index): {
            "active": True,
            "chainOrder": index,
            "resourceMeta": {
                "attributes": {"categories": plugin.categories},
                "hasNativeEditorSupport": True,
                "id": plugin.plugin_id,
                "type": VST_TYPE,
                "vendor": plugin.vendor,
            },
            "unitConfiguration": {
                COMPONENT_STATE_KEY: base64.b64encode(
                    plugin.state(plugin.title, settings)
                ).decode()
            },
        }
        for index, (plugin, settings) in enumerate(units)
    }


def describe_chain(chain: Mapping[str, Any]) -> list[str]:
    """Names of the active effects of an ``fxChain``, in order.

    An effect not known here goes by its plugin ID.
    """
    units: list[dict[str, Any]] = sorted(
        (unit for unit in chain.values() if unit.get("active")),
        key=lambda unit: unit.get("chainOrder", 0),
    )
    names = {plugin.plugin_id: name for name, plugin in _PLUGINS.items()}
    ids: list[str] = [unit["resourceMeta"]["id"] for unit in units]
    return [names.get(plugin_id, plugin_id) for plugin_id in ids]


def effect_options() -> dict[str, str]:
    """What can be set on each effect, described for the caller."""
    options: dict[str, str] = {}
    for name, plugin in _PLUGINS.items():
        settings = ", ".join(
            f"{setting} {low:g}-{high:g} (default {plugin.defaults[setting]:g})"
            for setting, (low, high) in plugin.ranges.items()
        )
        presets = f"; presets: {', '.join(plugin.presets)}" if plugin.presets else ""
        options[name] = settings + presets
    return options


def _plugin(name: str) -> _Plugin:
    plugin = _PLUGINS.get(name)
    if plugin is None:
        raise EffectError(f"Unknown effect {name!r}. Known: {', '.join(_PLUGINS)}.")
    return plugin


def _settings(effect: Effect, plugin: _Plugin) -> dict[str, float]:
    settings = dict(plugin.defaults)
    for setting, value in effect.settings.items():
        if setting not in plugin.ranges:
            raise EffectError(
                f"{effect.name} has no setting {setting!r}. "
                f"Settings: {', '.join(plugin.ranges)}."
            )
        low, high = plugin.ranges[setting]
        if not low <= value <= high:
            raise EffectError(
                f"{effect.name} {setting} must be between {low:g} and {high:g}."
            )
        settings[setting] = value
    if effect.preset is not None:
        if effect.preset not in plugin.presets:
            raise EffectError(
                f"{effect.name} has no preset {effect.preset!r}. "
                f"Presets: {', '.join(plugin.presets) or 'none'}."
            )
        settings[PRESET] = plugin.presets.index(effect.preset)
    elif plugin.presets:
        raise EffectError(f"{effect.name} needs a preset: {', '.join(plugin.presets)}.")
    return settings


# ── Plugin states ─────────────────────────────────────────────────────


def _muse_fx_state(title: str, settings: Mapping[str, float]) -> bytes:
    """State of a MuseFX plugin: XML in the JUCE framework's binary wrapper."""
    parameters = "".join(
        f'<PARAM id="{name.capitalize()}" value="{value:.1f}"/>'
        for name, value in sorted(settings.items())
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?> '
        f'<MuseFX Plugin="{title}" Version="1.0.7">{parameters}</MuseFX>'
    ).encode()
    return b"VC2!" + struct.pack("<I", len(xml)) + xml + b"\0"


# The plugin ignores a state that does not say which build wrote it.
_CLACK_INFO: dict[str, bytes] = {
    "edition": b"mh",
    "format": b"vst3",
    "id": b"clack-amp-squeezer-overdrive",
    "platform": b"macos",
    "sample_rate": struct.pack("<f", 44100.0),
    "version_build": struct.pack("<I", 1),
    "version_major": struct.pack("<I", 1),
    "version_minor": struct.pack("<I", 2),
    "version_revision": struct.pack("<I", 2),
}


def _clack_state(title: str, settings: Mapping[str, float]) -> bytes:
    """State of a Clack plugin: a tar archive inside a tar archive."""
    parameters = {"bypass": 0.0, **settings}
    files = {
        "info.map": _clack_map(_CLACK_INFO),
        "parameters.map": _clack_map(
            {
                name: struct.pack("<f", value)
                for name, value in sorted(parameters.items())
            }
        ),
        "version": b"1.0",
    }
    return _tar({"dsp.tar": _tar(files)})


def _clack_map(entries: Mapping[str, bytes]) -> bytes:
    return b"".join(
        struct.pack("<II", len(name), len(value)) + name.encode() + value
        for name, value in entries.items()
    )


def _tar(files: Mapping[str, bytes]) -> bytes:
    """A tar archive without Python's padding, which the plugin does not write."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
        end = archive.offset
    return buffer.getvalue()[:end] + b"\0" * 2 * tarfile.BLOCKSIZE


# ── Known plugins ─────────────────────────────────────────────────────


def _muse_fx(
    plugin_id: str, categories: str, title: str, presets: tuple[str, ...]
) -> _Plugin:
    return _Plugin(
        plugin_id=plugin_id,
        vendor="MuseFX",
        categories=categories,
        presets=presets,
        ranges={AMOUNT: PERCENT},
        defaults={AMOUNT: DEFAULT_AMOUNT},
        state=_muse_fx_state,
        title=title,
    )


CENTRE = _Plugin(
    plugin_id="PitchFix",
    vendor="MuseFX",
    categories="Fx|Pitch Shift",
    presets=(),
    ranges={},
    defaults={AMOUNT: 0, PRESET: 1, "quality": 0, "scale": 0},
    state=_muse_fx_state,
    title="Pitch Fix",
)
"""Pitch correction turned all the way down: only its channel routing is wanted."""

_PLUGINS: dict[str, _Plugin] = {
    "Amp Squeezer": _Plugin(
        plugin_id="clack-amp-squeezer-overdrive",
        vendor="Clack.DIGITAL",
        categories="Fx|Distortion",
        presets=(),
        ranges={
            "drive": PERCENT,
            "tone": PERCENT,
            "heat": PERCENT,
            "mix": PERCENT,
            "volume": (0.0, 200.0),
        },
        defaults={"drive": 50, "tone": 50, "heat": 50, "mix": 100, "volume": 100},
        state=_clack_state,
        title="Amp Squeezer Overdrive",
        mono=True,
    ),
    "Chorus": _muse_fx(
        "Chorus",
        "Fx|Modulation",
        "Chorus",
        (
            "80s Choir",
            "Ethereal Choir",
            "Lead Vox Phaser",
            "Sci-Fi",
            "Vibrato Guitar",
            "Vocals Thickener",
            "Wide Synth Pad",
        ),
    ),
    "Compress": _muse_fx(
        "Compress",
        "Fx|Dynamics",
        "Compress",
        (
            "Acoustic Guitar",
            "Bass Guitar",
            "Drums Bus",
            "Kick Drum",
            "Mix Bus Aggro",
            "Mix Bus Gentle",
            "Opto Compress",
            "Pop Vocals",
            "Pumping Master",
            "Snappy Snare",
            "Squasher",
            "Vocal Ride",
        ),
    ),
    "Delay": _muse_fx(
        "Delay",
        "Fx|Delay",
        "Delay",
        (
            "Acoustic Air",
            "Analog Slapback",
            "Bumble Beat",
            "Guitar Solo",
            "Mix Exciter",
            "Spacey Vocals",
            "Stereo Arpeggio",
            "Triplet Delay",
            "Vintage Doubler",
        ),
    ),
    "Reverb": _muse_fx(
        "Reverb",
        "Fx|Reverb",
        "Reverb",
        (
            "Bright Hall",
            "Dark Hall",
            "Ethereal",
            "Medium Room",
            "Plate Reverb",
            "Small Room",
            "Spring Reverb",
            "StaffPad Hall",
            "Vocal Booth",
        ),
    ),
    "Rotary": _muse_fx(
        "Rotary",
        "Fx|Modulation",
        "Rotary",
        (
            "Leslie 1",
            "Leslie 2",
            "Parallel Fast",
            "Parallel Mid",
            "Parallel Slow",
            "Rotary 1",
            "Rotary 2",
        ),
    ),
    "Simple EQ": _muse_fx(
        "SimpleEQ",
        "Fx|EQ",
        "Simple EQ",
        (
            "Air",
            "Backing Vocals",
            "Bass Body",
            "Boost Vocals 1",
            "Boost Vocals 2",
            "Clarity",
            "Low Thump",
            "Mix Low End",
            "Mud Reduction",
            "Presence",
            "Reduce Sizzle",
            "Scoop",
            "Strings Lustre",
            "Sub Bass",
            "Tame Rumble",
            "Tight Attack",
            "Vintage Vibe",
        ),
    ),
}
