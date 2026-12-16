"""Tests for the sound tools and the saved-score audio settings they edit."""

from __future__ import annotations

import json
import zipfile
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from mcp_score.musescore.headless import RenderResult
from mcp_score.tools import ToolError
from mcp_score.tools.sounds import (
    PartSound,
    SoundSetting,
    get_score_sounds,
    set_score_sounds,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_SCORE_XML = """<museScore><Score>
  <Part id="1"><trackName>Lead</trackName><Instrument id="electric-guitar"/></Part>
  <Part id="2"><trackName>Bass</trackName><Instrument id="electric-bass"/></Part>
</Score></museScore>"""

_BASIC_RESOURCE = {
    "attributes": {"soundFontName": "MS Basic"},
    "id": "MS Basic",
    "type": "fluid_soundfont",
}


def _track(part_id: str, instrument_id: str) -> dict[str, Any]:
    return {
        "partId": part_id,
        "instrumentId": instrument_id,
        "in": {"resourceMeta": _BASIC_RESOURCE, "unitConfiguration": {}},
        "out": {
            "volumeDb": -2,
            # MuseScore writes single-precision floats.
            "auxSends": [
                {"active": True, "signalAmount": 0.30000001192092896},
                {"active": True, "signalAmount": 0.1},
            ],
        },
    }


def _write_score(path: Path, settings: dict[str, Any] | None) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("song.mscx", _SCORE_XML)
        archive.writestr("Thumbnails/thumbnail.png", b"\x89PNG")
        if settings is not None:
            archive.writestr("audiosettings.json", json.dumps(settings))
    return path


def _tracks(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    with zipfile.ZipFile(path) as archive:
        settings = json.loads(archive.read("audiosettings.json"))
    return {
        (track["partId"], track["instrumentId"]): track for track in settings["tracks"]
    }


@pytest.fixture
def score_file(tmp_path: Path) -> Path:
    """A score whose lead part also has a chord symbol track, as MuseScore saves it."""
    tracks = [
        _track("1", "chord_symbols"),
        _track("1", "electric-guitar"),
        _track("2", "electric-bass"),
    ]
    return _write_score(tmp_path / "song.mscz", {"master": {}, "tracks": tracks})


class TestGetScoreSounds:
    @pytest.mark.anyio()
    async def test_get_sounds_describes_each_part(self, score_file: Path) -> None:
        # Act
        result = await get_score_sounds(str(score_file))

        # Assert
        assert result.parts == [
            PartSound(
                part_id="1", part="Lead", sound="MS Basic", volume_db=-2, reverb=0.3
            ),
            PartSound(
                part_id="2", part="Bass", sound="MS Basic", volume_db=-2, reverb=0.3
            ),
        ]

    @pytest.mark.anyio()
    async def test_get_sounds_without_audio_settings_raises(
        self, tmp_path: Path
    ) -> None:
        # Arrange
        score = _write_score(tmp_path / "bare.mscz", None)

        # Act / Assert
        with pytest.raises(ToolError, match="open and save it in MuseScore"):
            await get_score_sounds(str(score))

    @pytest.mark.anyio()
    async def test_get_sounds_of_a_file_that_is_no_archive_raises(
        self, tmp_path: Path
    ) -> None:
        # Arrange
        score = tmp_path / "broken.mscz"
        score.write_text("not a zip archive")

        # Act / Assert
        with pytest.raises(ToolError, match=r"Not a MuseScore \.mscz file"):
            await get_score_sounds(str(score))


class TestSetScoreSounds:
    @pytest.mark.anyio()
    async def test_set_sound_changes_only_the_named_part(
        self, score_file: Path, tmp_path: Path
    ) -> None:
        # Arrange
        original = score_file.read_bytes()
        change = SoundSetting(part_id="1", sound="Electric SC - Clean")

        # Act
        result = await set_score_sounds(str(score_file), [change])

        # Assert: MuseScore finds a Muse Sound by its museUID.
        copy = tmp_path / "song (sounds).mscz"
        assert result.score_path == str(copy)
        before, after = _tracks(score_file), _tracks(copy)
        lead = after.pop(("1", "electric-guitar"))
        resource = lead["in"]["resourceMeta"]
        assert resource["type"] == "muse_sampler_sound_pack"
        assert resource["attributes"]["museUID"] == resource["id"] == "13017"
        assert lead["out"] == before.pop(("1", "electric-guitar"))["out"]
        assert after == before
        assert score_file.read_bytes() == original

    @pytest.mark.anyio()
    async def test_set_sound_copies_the_rest_of_the_score(
        self, score_file: Path, tmp_path: Path
    ) -> None:
        # Act
        await set_score_sounds(
            str(score_file), [SoundSetting(part_id="2", volume_db=1)]
        )

        # Assert
        with (
            zipfile.ZipFile(score_file) as source,
            zipfile.ZipFile(tmp_path / "song (sounds).mscz") as copy,
        ):
            assert copy.namelist() == source.namelist()
            for name in ("song.mscx", "Thumbnails/thumbnail.png"):
                assert copy.read(name) == source.read(name)

    @pytest.mark.anyio()
    async def test_set_levels_keeps_sound_and_other_send(
        self, score_file: Path, tmp_path: Path
    ) -> None:
        # Arrange
        change = SoundSetting(part_id="1", volume_db=4, reverb=0.55)

        # Act
        result = await set_score_sounds(str(score_file), [change])

        # Assert
        assert result.parts[0] == PartSound(
            part_id="1", part="Lead", sound="MS Basic", volume_db=4, reverb=0.55
        )
        sends = _tracks(tmp_path / "song (sounds).mscz")["1", "electric-guitar"]["out"][
            "auxSends"
        ]
        assert sends[1]["signalAmount"] == 0.1

    @pytest.mark.anyio()
    async def test_set_sound_of_a_part_without_a_track_adds_one(
        self, tmp_path: Path
    ) -> None:
        # Arrange: a score MuseScore exported without opening has no tracks.
        score = _write_score(tmp_path / "new.mscz", {"tracks": []})

        # Act
        result = await set_score_sounds(
            str(score), [SoundSetting(part_id="2", sound="Electric Bass")]
        )

        # Assert
        assert [part.sound for part in result.parts] == [None, "Electric Bass"]

    @pytest.mark.anyio()
    async def test_automatic_sound_is_the_one_musescore_reports(
        self, score_file: Path
    ) -> None:
        # Arrange
        reported = {
            "partId": "2",
            "instrumentId": "electric-bass",
            "type": "muse_sampler_sound_pack",
            "soundId": "777",
            "name": "Upright Bass",
            "category": "Some Library",
            "vendor": "Muse",
        }

        # Act
        with patch("mcp_score.musescore.sounds.render", _reporting([reported])):
            result = await set_score_sounds(
                str(score_file), [SoundSetting(part_id="2", sound="auto")]
            )

        # Assert
        assert result.parts[1].sound == "Upright Bass"

    @pytest.mark.anyio()
    async def test_automatic_sound_without_a_match_raises_and_writes_nothing(
        self, score_file: Path, tmp_path: Path
    ) -> None:
        # Arrange: MuseScore falls back to its soundfont.
        reported = {
            "partId": "2",
            "instrumentId": "electric-bass",
            "type": "fluid_soundfont",
            "name": "MS Basic",
        }

        # Act
        with (
            patch("mcp_score.musescore.sounds.render", _reporting([reported])),
            pytest.raises(ToolError, match="No installed Muse Sound fits Bass"),
        ):
            await set_score_sounds(
                str(score_file), [SoundSetting(part_id="2", sound="auto")]
            )

        # Assert
        assert list(tmp_path.iterdir()) == [score_file]

    @pytest.mark.anyio()
    @pytest.mark.parametrize(
        ("change", "message"),
        [
            pytest.param(
                SoundSetting(part_id="9", volume_db=0),
                r"No part '9'\. Parts: 1 \(Lead\), 2 \(Bass\)",
                id="part",
            ),
            pytest.param(
                SoundSetting(part_id="1", sound="Kazoo"),
                "Unknown sound 'Kazoo'",
                id="sound",
            ),
        ],
    )
    async def test_set_sound_with_unknown_name_raises(
        self, score_file: Path, change: SoundSetting, message: str
    ) -> None:
        with pytest.raises(ToolError, match=message):
            await set_score_sounds(str(score_file), [change])

    @pytest.mark.anyio()
    async def test_set_sound_refuses_to_overwrite_a_file(
        self, score_file: Path
    ) -> None:
        with pytest.raises(ToolError, match="already exists"):
            await set_score_sounds(
                str(score_file),
                [SoundSetting(part_id="1", volume_db=1)],
                str(score_file),
            )


def _reporting(tracks: list[dict[str, Any]]) -> Any:
    """A stand-in for ``render`` that writes MuseScore's track report."""

    async def render(
        input_path: Path, output_path: Path, options: Sequence[str] = ()
    ) -> RenderResult:
        report = output_path.parent / "tracks.json"
        assert str(report) in options
        report.write_text(json.dumps({"oldTracks": [], "newTracks": tracks}))
        return RenderResult((output_path,), None)

    return render
