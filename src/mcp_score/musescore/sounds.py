"""Playback sounds, levels and effects in a saved MuseScore file.

MuseScore's plugin API cannot reach the Mixer, but the Mixer's state is
saved in the score: a ``.mscz`` file is a zip archive whose
``audiosettings.json`` has one track per instrument, each naming the sound
it plays (``in.resourceMeta``) and its output levels and effects (``out``). This module
reads that state and writes a copy of the score with parts of it changed.
"""

from __future__ import annotations

import json
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple
from xml.etree import ElementTree

from mcp_score.musescore.effects import Effect, describe_chain, effect_chain
from mcp_score.musescore.headless import render

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "AUTOMATIC_SOUND",
    "BASIC_SOUND",
    "PartSound",
    "SoundChange",
    "SoundFileError",
    "known_sounds",
    "read_sounds",
    "write_sounds",
]

AUDIO_SETTINGS_ENTRY = "audiosettings.json"
SCORE_ENTRY_SUFFIX = ".mscx"

AUTOMATIC_SOUND = "auto"
"""Asks MuseScore which installed Muse Sound fits the part."""
BASIC_SOUND = "MS Basic"
"""The soundfont that comes with MuseScore."""

MUSE_SOUNDS_PROFILE = "MuseSounds"
MUSE_SOUND_TYPE = "muse_sampler_sound_pack"
MUSE_SOUND_VENDOR = "MuseSounds"
MUSE_LIBRARY_VENDOR = "Muse"

# Aux channel 1 of a MuseScore file is its reverb unless the user changed it.
REVERB_AUX_INDEX = 0
AUX_CHANNEL_COUNT = 2
DEFAULT_AUX_LEVEL = 0.3

_MUSE_GUITARS = "Muse Guitars Vol 1"
# Sound IDs are fixed by the library and only its own sampler can list them,
# so sounds MuseScore would not pick by itself have to be named here.
_MUSE_SOUND_IDS: dict[str, str] = {
    "Acoustic Nylon": "13010",
    "Acoustic Steel Picked": "13011",
    "Acoustic Steel Plucked": "13012",
    "Electric Bass": "13013",
    "Electric LP - Clean": "13014",
    "Electric LP - Heavy": "13015",
    "Electric LP - Lead": "13016",
    "Electric SC - Clean": "13017",
    "Electric SC - Heavy": "13018",
    "Electric SC - Lead": "13019",
}


class SoundFileError(RuntimeError):
    """The score's sounds could not be read or changed."""


class PartSound(NamedTuple):
    """What one part of a saved score plays with."""

    part_id: str
    part: str
    sound: str | None
    """``None`` when MuseScore will choose a sound on opening the score."""
    volume_db: float
    reverb: float | None
    """Level sent to the reverb, 0-1; ``None`` for MuseScore's default."""
    effects: list[str]
    """Active effects in the order the sound passes through them."""


class SoundChange(NamedTuple):
    """Changes to one part; ``None`` leaves a setting as it is."""

    part_id: str
    sound: str | None = None
    volume_db: float | None = None
    reverb: float | None = None
    effects: Sequence[Effect] | None = None
    """Replaces all the part's effects; empty removes them."""


class _Part(NamedTuple):
    part_id: str
    name: str
    instrument_id: str


def known_sounds() -> list[str]:
    """Sound names a :class:`SoundChange` accepts."""
    return [AUTOMATIC_SOUND, BASIC_SOUND, *_MUSE_SOUND_IDS]


def read_sounds(score_path: Path) -> list[PartSound]:
    """The sound and levels of every part, in score order.

    Raises:
        SoundFileError: If the file is not a MuseScore file with audio settings.
    """
    parts, settings = _read_score(score_path)
    return [_describe(part, _find_track(settings, part)) for part in parts]


async def write_sounds(
    score_path: Path, output_path: Path, changes: Sequence[SoundChange]
) -> list[PartSound]:
    """Write a copy of *score_path* to *output_path* with *changes* applied.

    Everything but the audio settings is copied byte for byte.

    Raises:
        SoundFileError: If the score cannot be read, a part or sound is
            unknown, or no Muse Sound fits a part that asks for one.
        EffectError: If an effect, preset or setting is unknown.
        MuseScoreNotFoundError, RenderError: If MuseScore cannot be asked
            for an automatic sound.
    """
    parts, settings = _read_score(score_path)
    parts_by_id = {part.part_id: part for part in parts}
    for change in changes:
        if change.part_id not in parts_by_id:
            listing = ", ".join(f"{part.part_id} ({part.name})" for part in parts)
            raise SoundFileError(f"No part {change.part_id!r}. Parts: {listing}.")
        if change.sound is not None and change.sound not in known_sounds():
            raise SoundFileError(
                f"Unknown sound {change.sound!r}. Known: {', '.join(known_sounds())}."
            )

    automatic: dict[tuple[str, str], dict[str, Any]] = {}
    if any(change.sound == AUTOMATIC_SOUND for change in changes):
        automatic = await _automatic_sounds(score_path)

    for change in changes:
        part = parts_by_id[change.part_id]
        track = _find_track(settings, part)
        if track is None:
            track = _new_track(part)
            settings.setdefault("tracks", []).append(track)
        _apply(change, part, track, automatic)

    _copy_with_settings(score_path, output_path, settings)
    return [_describe(part, _find_track(settings, part)) for part in parts]


# ── The score file ────────────────────────────────────────────────────


def _read_score(score_path: Path) -> tuple[list[_Part], dict[str, Any]]:
    try:
        with zipfile.ZipFile(score_path) as archive:
            score_entry = next(
                name for name in archive.namelist() if name.endswith(SCORE_ENTRY_SUFFIX)
            )
            score = ElementTree.fromstring(archive.read(score_entry))  # noqa: S314
            settings: dict[str, Any] = json.loads(archive.read(AUDIO_SETTINGS_ENTRY))
    except (zipfile.BadZipFile, StopIteration, ElementTree.ParseError) as exception:
        raise SoundFileError(f"Not a MuseScore .mscz file: {score_path}") from exception
    except (KeyError, json.JSONDecodeError) as exception:
        raise SoundFileError(
            f"{score_path} has no audio settings; open and save it in MuseScore first."
        ) from exception

    parts: list[_Part] = []
    for element in score.iterfind("Score/Part"):
        instrument = element.find("Instrument")
        instrument_id = instrument.get("id", "") if instrument is not None else ""
        part_id = element.get("id", "")
        name = element.findtext("trackName") or instrument_id
        parts.append(_Part(part_id, name, instrument_id))
    return parts, settings


def _copy_with_settings(
    score_path: Path, output_path: Path, settings: dict[str, Any]
) -> None:
    with (
        zipfile.ZipFile(score_path) as source,
        zipfile.ZipFile(output_path, "x", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            content = source.read(entry)
            if entry.filename == AUDIO_SETTINGS_ENTRY:
                content = json.dumps(settings, indent=4).encode()
            target.writestr(entry, content)


# ── Tracks ────────────────────────────────────────────────────────────


def _find_track(settings: dict[str, Any], part: _Part) -> dict[str, Any] | None:
    """The part's own track.

    A part can have other tracks too: its chord symbols, and instruments it
    no longer uses.
    """
    tracks: list[dict[str, Any]] = settings.get("tracks", [])
    for track in tracks:
        if (track.get("partId"), track.get("instrumentId")) == (
            part.part_id,
            part.instrument_id,
        ):
            return track
    return None


def _new_track(part: _Part) -> dict[str, Any]:
    return {
        "partId": part.part_id,
        "instrumentId": part.instrument_id,
        "in": {},
        "out": {"balance": 0, "volumeDb": 0, "fxChain": {}, "auxSends": _aux_sends()},
        "soloMuteState": {"mute": False, "solo": False},
    }


def _aux_sends() -> list[dict[str, Any]]:
    return [
        {"active": True, "signalAmount": DEFAULT_AUX_LEVEL}
        for _ in range(AUX_CHANNEL_COUNT)
    ]


def _describe(part: _Part, track: dict[str, Any] | None) -> PartSound:
    if track is None:
        return PartSound(part.part_id, part.name, None, 0.0, None, [])
    resource: dict[str, Any] = track.get("in", {}).get("resourceMeta", {})
    sound = resource.get("attributes", {}).get("museName") or resource.get("id")
    output: dict[str, Any] = track.get("out", {})
    sends: list[dict[str, Any]] = output.get("auxSends", [])
    reverb = None
    if sends:
        send = sends[REVERB_AUX_INDEX]
        # MuseScore stores single-precision floats (0.3 reads 0.30000001192).
        reverb = round(send["signalAmount"], 3) if send["active"] else 0.0
    volume_db = round(output.get("volumeDb", 0.0), 2)
    effects = describe_chain(output.get("fxChain", {}))
    return PartSound(part.part_id, part.name, sound or None, volume_db, reverb, effects)


def _apply(
    change: SoundChange,
    part: _Part,
    track: dict[str, Any],
    automatic: dict[tuple[str, str], dict[str, Any]],
) -> None:
    if change.sound is not None:
        track["in"] = {
            "resourceMeta": _resource(change.sound, part, automatic),
            "unitConfiguration": {},
        }
    output: dict[str, Any] = track.setdefault("out", {})
    if change.volume_db is not None:
        output["volumeDb"] = change.volume_db
    if change.reverb is not None:
        if not output.get("auxSends"):
            output["auxSends"] = _aux_sends()
        output["auxSends"][REVERB_AUX_INDEX] = {
            "active": True,
            "signalAmount": change.reverb,
        }
    if change.effects is not None:
        output["fxChain"] = effect_chain(change.effects)


# ── Sounds ────────────────────────────────────────────────────────────


def _resource(
    sound: str, part: _Part, automatic: dict[tuple[str, str], dict[str, Any]]
) -> dict[str, Any]:
    """The ``resourceMeta`` record that makes a track play *sound*."""
    if sound == BASIC_SOUND:
        return {
            "attributes": {
                "playbackSetupData": "last.last.last",
                "soundFontName": BASIC_SOUND,
            },
            "hasNativeEditorSupport": False,
            "id": BASIC_SOUND,
            "type": "fluid_soundfont",
            "vendor": "Fluid",
        }
    if sound != AUTOMATIC_SOUND:
        return _muse_resource(
            _MUSE_SOUND_IDS[sound], sound, _MUSE_GUITARS, MUSE_LIBRARY_VENDOR
        )
    chosen = automatic.get((part.part_id, part.instrument_id))
    if chosen is None or chosen.get("type") != MUSE_SOUND_TYPE:
        raise SoundFileError(f"No installed Muse Sound fits {part.name}.")
    return _muse_resource(
        chosen["soundId"], chosen["name"], chosen["category"], chosen["vendor"]
    )


def _muse_resource(
    sound_id: str, name: str, library: str, vendor: str
) -> dict[str, Any]:
    return {
        "attributes": {
            "museCategory": library,
            "museName": name,
            "musePack": library,
            "museUID": sound_id,
            "museVendorName": vendor,
        },
        "hasNativeEditorSupport": False,
        "id": sound_id,
        "type": MUSE_SOUND_TYPE,
        "vendor": MUSE_SOUND_VENDOR,
    }


async def _automatic_sounds(
    score_path: Path,
) -> dict[tuple[str, str], dict[str, Any]]:
    """The sound MuseScore's Muse Sounds profile picks for every track.

    MuseScore only reports its choice while exporting audio, so this renders
    the score to a throwaway file.
    """
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "tracks.json"
        await render(
            score_path,
            Path(directory) / "audio.mp3",
            ["--sound-profile", MUSE_SOUNDS_PROFILE, "--tracks-diff", str(report)],
        )
        if not report.is_file():
            raise SoundFileError(
                "This MuseScore version does not report the sounds it picks."
            )
        tracks: list[dict[str, Any]] = json.loads(report.read_text())["newTracks"]
    return {(track["partId"], track["instrumentId"]): track for track in tracks}
