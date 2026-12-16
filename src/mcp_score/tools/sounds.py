"""Sound tools: choose what the instruments of a saved score play with."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from mcp_score.bridge.results import Result
from mcp_score.musescore import sounds
from mcp_score.musescore.executable import MuseScoreNotFoundError
from mcp_score.musescore.headless import RenderError
from mcp_score.tools import ToolError, score_tool

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

__all__ = ["register"]

SCORE_SUFFIX = ".mscz"
DEFAULT_OUTPUT_SUFFIX = " (sounds)"


class SoundSetting(BaseModel):
    """New settings for one part; leave out what should stay as it is."""

    part_id: str
    sound: str | None = None
    volume_db: float | None = Field(default=None, ge=-60, le=12)
    reverb: float | None = Field(default=None, ge=0, le=1)


class PartSound(Result):
    part_id: str
    part: str
    sound: str | None
    """Null when MuseScore will choose a sound on opening the score."""
    volume_db: float
    reverb: float | None
    """Level sent to the reverb, 0-1; null for MuseScore's default."""


class ScoreSounds(Result):
    score_path: str
    parts: list[PartSound]
    available_sounds: list[str]
    """Names set_score_sounds accepts. Muse Sounds must also be installed."""


def _score_file(score_path: str) -> Path:
    score_file = Path(score_path)
    if score_file.suffix.lower() != SCORE_SUFFIX:
        raise ToolError(f"Sounds are stored in {SCORE_SUFFIX} files only: {score_file}")
    if not score_file.is_file():
        raise ToolError(f"Score file not found: {score_file}")
    return score_file


def _score_sounds(score_file: Path, parts: list[sounds.PartSound]) -> ScoreSounds:
    return ScoreSounds(
        score_path=str(score_file),
        parts=[PartSound(**part._asdict()) for part in parts],
        available_sounds=sounds.known_sounds(),
    )


@score_tool
async def get_score_sounds(score_path: str) -> ScoreSounds:
    """List the playback sound, volume and reverb of every part in a saved score.

    Reads the .mscz file, so unsaved changes in MuseScore do not show. No
    connection is needed.

    Args:
        score_path: Path to the .mscz file.
    """
    score_file = _score_file(score_path)
    try:
        return _score_sounds(score_file, sounds.read_sounds(score_file))
    except sounds.SoundFileError as exception:
        raise ToolError(str(exception)) from None


@score_tool
async def set_score_sounds(
    score_path: str, changes: list[SoundSetting], output_path: str | None = None
) -> ScoreSounds:
    """Change playback sounds, volume or reverb, writing a new copy of a saved score.

    MuseScore's Mixer is out of reach of the live connection, so this works
    on a saved .mscz file: have the user save first, then open the copy. The
    original is never changed. A sound plays only if its library is installed
    in MuseScore; Muse Sounds come from the Muse Hub application.

    Muse Sounds are often quieter or louder than MS Basic, so the balance
    between parts may need adjusting with ``volume_db`` afterwards.

    Args:
        score_path: Path to the .mscz file.
        changes: One entry per part to change. ``part_id`` comes from
            get_score_sounds. ``sound`` is one of its available sounds:
            "auto" lets MuseScore pick the installed Muse Sound that fits the
            instrument, "MS Basic" is the built-in soundfont. ``volume_db``
            is the Mixer volume (0 = unchanged level, -60 to 12) and
            ``reverb`` the level sent to the reverb (0 to 1).
        output_path: Where to write the copy (.mscz, must not exist yet).
            Defaults to the score's name with " (sounds)" added.
    """
    score_file = _score_file(score_path)
    if not changes:
        raise ToolError("changes must not be empty.")
    output_file = (
        score_file.with_stem(score_file.stem + DEFAULT_OUTPUT_SUFFIX)
        if output_path is None
        else Path(output_path)
    )
    if output_file.suffix.lower() != SCORE_SUFFIX:
        raise ToolError(f"output_path must end with {SCORE_SUFFIX}: {output_file}")
    if not output_file.parent.is_dir():
        raise ToolError(f"Output directory does not exist: {output_file.parent}")
    if output_file.exists():
        raise ToolError(f"Output file already exists: {output_file}")
    try:
        parts = await sounds.write_sounds(
            score_file,
            output_file,
            [sounds.SoundChange(**change.model_dump()) for change in changes],
        )
    except (sounds.SoundFileError, MuseScoreNotFoundError, RenderError) as exception:
        raise ToolError(str(exception)) from None
    return _score_sounds(output_file, parts)


def register(server: MCPServer) -> None:
    server.tool()(get_score_sounds)
    server.tool()(set_score_sounds)
