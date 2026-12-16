"""Integration tests: the WebSocket bridge against a live MuseScore plugin.

Requires ``MCP_SCORE_INTEGRATION=1`` and a running MuseScore Studio with
``tests/integration/fixtures/fixture.musicxml`` open and the bridge plugin
started (``uv run scripts/musescore_harness.py start <fixture>``).

Every mutating test undoes its change and checks that the score is back
to what it found, so the tests do not depend on their order. The
read-only checks of the untouched fixture still run first. A command the
plugin refuses raises ``BridgeError``, and a reply that does not fit its
result model fails validation, so a step that must succeed needs no
assertion on its reply.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest

from mcp_score.bridge import BridgeError
from mcp_score.bridge.inputs import PassageEvent, PassageNote, Tuplet
from mcp_score.bridge.musescore import MuseScoreBridge
from mcp_score.bridge.results import BarlineSet, Duration, Note

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

pytestmark = pytest.mark.integration

# What the committed fixture score contains: four quarter notes C4 D4 E4 F4.
_FIXTURE_TITLE = "Fixture"
_FIXTURE_PART_COUNT = 1
_FIXTURE_MEASURE_COUNT = 1
_FIXTURE_FIRST_PITCH = 60
_FIXTURE_FIRST_TPC = 14  # C natural

_QUARTER_NOTE = Duration(numerator=1, denominator=4)
_EIGHTH_NOTE = Duration(numerator=1, denominator=8)
_MIDDLE_C = 60
_LOW_C = 48
_TEMPO_BPM = 96
_CHORD_SYMBOL = "Cmaj7"
_MINOR_THIRD_DOWN = -3
_A_NATURAL_TPC = 17
_DOUBLE_BARLINE_TYPE = 2
_FIRST_STAFF = 0
_KICK = 36
_SNARE = 38
_CLOSED_HI_HAT = 42
_ONE_FLAT = -1
_ONE_SHARP = 1


@asynccontextmanager
async def _connected_bridge() -> AsyncGenerator[MuseScoreBridge]:
    """A bridge that auto-connects on first use and always disconnects."""
    bridge = MuseScoreBridge()
    try:
        yield bridge
    finally:
        await bridge.disconnect()


async def _measure_count(bridge: MuseScoreBridge) -> int:
    score = await bridge.get_score()
    return score.measure_count


async def _first_note(bridge: MuseScoreBridge) -> Note:
    """Pitch and spelling of the first note of the chord at the cursor."""
    cursor = await bridge.get_cursor_info()
    assert cursor.element is not None
    assert cursor.element.notes is not None
    return cursor.element.notes[0]


async def _read_first_measure(bridge: MuseScoreBridge, staff: int) -> dict[str, Any]:
    reply = await bridge.send_command("readMeasures", {"from": 1, "staff": staff})
    assert "result" in reply, reply
    return reply["result"]


async def _first_voice_pitches(bridge: MuseScoreBridge, staff: int) -> list[list[int]]:
    """Pitches of each beat in voice 1 of the first measure; a rest is empty."""
    content = await _read_first_measure(bridge, staff)
    return [
        sorted(note["pitch"] for note in event.get("notes", []))
        for event in content["measures"][0]["events"]
        if "tick" in event
    ]


def _articulations(content: dict[str, Any]) -> list[list[str]]:
    """Articulation names of each chord in the first measure."""
    events = content["measures"][0]["events"]
    return [sorted(event["articulations"]) for event in events if "notes" in event]


async def _staff_keys(bridge: MuseScoreBridge) -> list[int]:
    """The written key of every staff at the first measure, in fifths."""
    content = await _read_first_measure(bridge, _FIRST_STAFF)
    return content["keySignatureByStaff"]


class TestMuseScoreBridgeReadsFixture:
    """Read-only checks; run first because later tests modify the score."""

    @pytest.mark.anyio()
    async def test_ping_returns_true(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            # Act
            alive = await bridge.ping()

        # Assert
        assert alive is True

    @pytest.mark.anyio()
    async def test_get_score_returns_fixture_metadata(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            # Act
            score = await bridge.get_score()

        # Assert
        assert score.title == _FIXTURE_TITLE
        assert score.part_count == _FIXTURE_PART_COUNT
        assert len(score.parts) == _FIXTURE_PART_COUNT
        assert score.measure_count == _FIXTURE_MEASURE_COUNT

    @pytest.mark.anyio()
    async def test_read_measures_returns_all_fixture_notes(self) -> None:
        async with _connected_bridge() as bridge:
            reading = await bridge.read_measures(1, 1, _FIRST_STAFF)

        notes = [
            note["pitch"]
            for event in reading.measures[0].events
            for note in event.get("notes", [])
        ]
        assert notes == [60, 62, 64, 65]
        assert reading.measures[0].measure == 1

    @pytest.mark.anyio()
    async def test_go_to_measure_out_of_range_raises(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            count = await _measure_count(bridge)

            # Act / Assert
            with pytest.raises(BridgeError, match="out of range"):
                await bridge.go_to_measure(count + 1)


class TestMuseScoreBridgeModifiesScore:
    @pytest.mark.anyio()
    async def test_delete_empty_measure_reports_change_or_focus_error(self) -> None:
        async with _connected_bridge() as bridge:
            original = await _measure_count(bridge)
            first_measure = await bridge.read_measures(1, 1, _FIRST_STAFF)
            await bridge.append_measures(2)
            try:
                try:
                    deleted = await bridge.delete_measures(original + 1, original + 1)
                except BridgeError as error:
                    assert "Click the score page" in str(error)
                    assert await _measure_count(bridge) == original + 2
                else:
                    assert deleted.deleted == (original + 1, original + 1)
                    assert deleted.measure_count == original + 1
                    assert await _measure_count(bridge) == original + 1
                    await bridge.undo()  # deletion
            finally:
                await bridge.undo()  # appended measures
            restored = await bridge.read_measures(1, 1, _FIRST_STAFF)
            final = await _measure_count(bridge)

        assert final == original
        assert restored == first_measure

    @pytest.mark.anyio()
    async def test_append_measures_then_undo_restores_count(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            count_before = await _measure_count(bridge)

            # Act
            appended = await bridge.append_measures(2)
            count_after = await _measure_count(bridge)
            position = await bridge.undo()
            count_restored = await _measure_count(bridge)

        # Assert
        assert appended.total_measures == count_before + 2
        assert count_after == count_before + 2
        assert count_restored == count_before
        assert position.measure <= count_before

    @pytest.mark.anyio()
    async def test_add_note_in_appended_measure_moves_cursor_there(self) -> None:
        # Arrange: add an empty measure to write into.
        async with _connected_bridge() as bridge:
            count_before = await _measure_count(bridge)
            await bridge.append_measures(1)
            new_measure = count_before + 1

            # Act
            moved = await bridge.go_to_measure(new_measure)
            await bridge.add_note(_MIDDLE_C, _QUARTER_NOTE)
            cursor = await bridge.get_cursor_info()
            await bridge.undo()  # the note
            await bridge.undo()  # the measure
            count_restored = await _measure_count(bridge)

        # Assert
        assert moved.measure == new_measure
        assert cursor.measure == new_measure
        assert count_restored == count_before

    @pytest.mark.anyio()
    async def test_add_part_and_write_passage_then_undo_restores_score(self) -> None:
        async with _connected_bridge() as bridge:
            before = await bridge.get_score()

            added = await bridge.add_part("electric-bass")
            after_add = await bridge.get_score()
            written = await bridge.write_passage(
                1,
                added.start_staff,
                [
                    PassageEvent(
                        duration=_QUARTER_NOTE,
                        notes=[PassageNote(pitch=38)],
                    )
                ],
            )
            await bridge.go_to_staff(added.start_staff)
            note_after = await _first_note(bridge)
            await bridge.undo()  # passage
            await bridge.undo()  # part
            restored = await bridge.get_score()

        assert after_add.part_count == before.part_count + 1
        assert added.start_staff == before.parts[-1].end_staff + 1
        assert after_add.parts[-1].name == added.name
        assert written.events == 1
        assert note_after.pitch == 38
        assert restored.part_count == before.part_count

    @pytest.mark.anyio()
    async def test_add_linked_tablature_then_undo_restores_staves(self) -> None:
        async with _connected_bridge() as bridge:
            before = await bridge.get_score()
            guitar = await bridge.add_part("electric-guitar")
            try:
                try:
                    tab = await bridge.add_linked_tablature(guitar.start_staff)
                except BridgeError as error:
                    if "needs MuseScore 4.7" in str(error):
                        pytest.skip(str(error))
                    raise
                after_add = await bridge.get_score()
                await bridge.undo()  # linked staff
                after_undo = await bridge.get_score()
                assert tab.staff == guitar.end_staff + 1
                assert after_add.parts[-1].end_staff == tab.staff
                assert after_undo.parts[-1].end_staff == guitar.end_staff
            finally:
                await bridge.undo()  # guitar part
            restored = await bridge.get_score()

        assert restored.part_count == before.part_count

    @pytest.mark.anyio()
    @pytest.mark.parametrize(
        "pitches",
        [
            pytest.param([_KICK, _CLOSED_HI_HAT], id="kick-listed-first"),
            pytest.param([_CLOSED_HI_HAT, _KICK], id="kick-listed-last"),
            pytest.param([_KICK], id="kick-alone"),
        ],
    )
    async def test_write_passage_keeps_kick_in_first_voice(
        self, pitches: list[int]
    ) -> None:
        # Arrange
        notes = [PassageNote(pitch=pitch) for pitch in pitches]
        async with _connected_bridge() as bridge:
            drums = await bridge.add_part("drumset")

            # Act: a kick between two snares, so a lost beat would shift them.
            written = await bridge.write_passage(
                1,
                drums.start_staff,
                [
                    PassageEvent(
                        duration=_QUARTER_NOTE, notes=[PassageNote(pitch=_SNARE)]
                    ),
                    PassageEvent(duration=_QUARTER_NOTE, notes=notes),
                    PassageEvent(
                        duration=_QUARTER_NOTE, notes=[PassageNote(pitch=_SNARE)]
                    ),
                ],
            )
            content = await _first_voice_pitches(bridge, drums.start_staff)
            await bridge.undo()  # passage
            await bridge.undo()  # part

        # Assert
        assert written.warnings == []
        assert content[:3] == [[_SNARE], sorted(pitches), [_SNARE]]

    @pytest.mark.anyio()
    async def test_write_passage_places_triplet_between_quarters(self) -> None:
        # Arrange
        note = [PassageNote(pitch=_MIDDLE_C)]
        quarter = PassageEvent(duration=_QUARTER_NOTE, notes=note)
        eighth = PassageEvent(duration=_EIGHTH_NOTE, notes=note)
        triplet = Tuplet(actual=3, normal=2, duration=_QUARTER_NOTE)
        first_of_triplet = eighth.model_copy(update={"tuplet": triplet})
        async with _connected_bridge() as bridge:
            part = await bridge.add_part("electric-bass")

            # Act
            written = await bridge.write_passage(
                1,
                part.start_staff,
                [quarter, first_of_triplet, eighth, eighth, quarter],
            )
            content = await _first_voice_pitches(bridge, part.start_staff)
            await bridge.undo()  # passage
            await bridge.undo()  # part

        # Assert: a quarter is 480 ticks, so a triplet eighth is 160.
        assert written.ticks == [0, 480, 640, 800, 960]
        assert content[:5] == [[_MIDDLE_C]] * 5

    @pytest.mark.anyio()
    async def test_linked_tablature_follows_its_source_staff(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            bass = await bridge.add_part("electric-bass")
            source = {"staff": bass.start_staff}

            # Act
            try:
                reply = await bridge.send_command("addLinkedTablature", source)
            except BridgeError as error:
                await bridge.undo()  # part
                if "needs MuseScore 4.7" not in str(error):
                    raise
                pytest.skip("the plugin API cannot link staves before MuseScore 4.7")
            await bridge.write_passage(
                1,
                bass.start_staff,
                [PassageEvent(duration=_QUARTER_NOTE, notes=[PassageNote(pitch=38)])],
            )
            tablature_staff = reply["result"]["staff"]
            content = await _first_voice_pitches(bridge, tablature_staff)
            for _ in range(3):  # passage, tablature, part
                await bridge.undo()
            restored = await bridge.get_score()

        # Assert
        assert tablature_staff == bass.start_staff + 1
        assert content[0] == [38]
        assert restored.part_count == _FIXTURE_PART_COUNT

    @pytest.mark.anyio()
    async def test_add_articulations_marks_only_the_named_chord(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            mark = {"tick": 480, "articulations": ["accent", "staccato"]}
            params = {"staff": _FIRST_STAFF, "marks": [mark]}

            # Act: the second call must not add the same marks twice.
            first = await bridge.send_command("addArticulations", params)
            again = await bridge.send_command("addArticulations", params)
            content = await _read_first_measure(bridge, _FIRST_STAFF)
            await bridge.undo()
            restored = await _read_first_measure(bridge, _FIRST_STAFF)

        # Assert
        assert first["result"]["added"] == 2
        assert again["result"]["added"] == 0
        assert _articulations(content) == [[], ["accent", "staccato"], [], []]
        assert _articulations(restored) == [[], [], [], []]

    @pytest.mark.anyio()
    async def test_add_articulations_lets_notes_ring(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            mark = {"tick": 0, "articulations": ["letRing"]}

            # Act
            try:
                await bridge.send_command(
                    "addArticulations", {"staff": _FIRST_STAFF, "marks": [mark]}
                )
            except BridgeError as error:
                if "cannot add letRing" not in str(error):
                    raise
                pytest.skip("laissez vibrer ties need a newer MuseScore")
            content = await _read_first_measure(bridge, _FIRST_STAFF)
            await bridge.undo()

        # Assert
        assert _articulations(content) == [["letRing"], [], [], []]

    @pytest.mark.anyio()
    async def test_second_voice_sounds_under_the_first(self) -> None:
        # Arrange
        half = Duration(numerator=1, denominator=2)
        held = PassageEvent(duration=half, notes=[PassageNote(pitch=_LOW_C)])
        async with _connected_bridge() as bridge:
            # Act
            await bridge.write_passage(1, _FIRST_STAFF, [held, held], voice=2)
            first = await _first_voice_pitches(bridge, _FIRST_STAFF)
            reply = await bridge.send_command(
                "readMeasures", {"from": 1, "staff": _FIRST_STAFF, "voice": 1}
            )
            await bridge.undo()

        # Assert: voice 1 still holds the fixture's four quarter notes.
        second = reply["result"]["measures"][0]["events"]
        assert first == [[60], [62], [64], [65]]
        assert [
            (event["tick"], event["notes"][0]["pitch"])
            for event in second
            if "notes" in event
        ] == [(0, _LOW_C), (960, _LOW_C)]

    @pytest.mark.anyio()
    async def test_write_passage_replaces_an_earlier_triplet(self) -> None:
        # Arrange
        note = [PassageNote(pitch=_MIDDLE_C)]
        eighth = PassageEvent(duration=_EIGHTH_NOTE, notes=note)
        triplet = Tuplet(actual=3, normal=2, duration=_QUARTER_NOTE)
        first_of_triplet = eighth.model_copy(update={"tuplet": triplet})
        async with _connected_bridge() as bridge:
            await bridge.write_passage(
                1, _FIRST_STAFF, [first_of_triplet, eighth, eighth]
            )

            # Act
            written = await bridge.write_passage(
                1, _FIRST_STAFF, [eighth, eighth, eighth, eighth]
            )
            await bridge.undo()
            await bridge.undo()

        # Assert: plain eighths, 240 ticks apart rather than 160.
        assert written.ticks == [0, 240, 480, 720]

    @pytest.mark.anyio()
    async def test_chord_symbols_go_on_any_beat_and_replace_old_ones(self) -> None:
        # Arrange
        def symbols(text: str) -> dict[str, Any]:
            return {"staff": _FIRST_STAFF, "symbols": [{"tick": 960, "text": text}]}

        async with _connected_bridge() as bridge:
            # Act
            await bridge.send_command("addChordSymbols", symbols("Gm"))
            await bridge.send_command("addChordSymbols", symbols("Am"))
            content = await _read_first_measure(bridge, _FIRST_STAFF)
            await bridge.undo()
            await bridge.undo()

        # Assert
        found = [
            event["chordSymbol"]
            for event in content["measures"][0]["events"]
            if "chordSymbol" in event
        ]
        assert found == ["Am"]

    @pytest.mark.anyio()
    async def test_write_passage_rejects_tuplet_across_barline(self) -> None:
        # Arrange: a half-note tuplet on the last beat does not fit.
        dotted_half = Duration(numerator=3, denominator=4)
        too_long = Tuplet(
            actual=3, normal=2, duration=Duration(numerator=1, denominator=2)
        )
        async with _connected_bridge() as bridge:
            # Act / Assert
            with pytest.raises(BridgeError, match="must fit in the measure"):
                await bridge.write_passage(
                    1,
                    _FIRST_STAFF,
                    [
                        PassageEvent(duration=dotted_half, rest=True),
                        PassageEvent(
                            duration=_QUARTER_NOTE, rest=True, tuplet=too_long
                        ),
                    ],
                )
            note = await _first_note(bridge)

        # Assert: the whole passage was rolled back.
        assert note.pitch == _FIXTURE_FIRST_PITCH

    @pytest.mark.anyio()
    @pytest.mark.parametrize(
        ("instrument_id", "written_key"),
        [
            pytest.param("electric-bass", _ONE_FLAT, id="concert-pitch"),
            pytest.param("bb-trumpet", _ONE_SHARP, id="transposing"),
        ],
    )
    async def test_add_part_copies_key_signature(
        self, instrument_id: str, written_key: int
    ) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.send_command(
                "setKeySignatureAll", {"fifths": _ONE_FLAT, "measure": 1}
            )
            key_is_settable = (await _staff_keys(bridge))[0] == _ONE_FLAT

            # Act
            added = await bridge.add_part(instrument_id)
            keys = await _staff_keys(bridge)
            await bridge.undo()  # part
            await bridge.undo()  # key signature

        # Assert
        if not key_is_settable:
            pytest.skip("the plugin API cannot set a key before MuseScore 4.6")
        assert keys[added.start_staff] == written_key

    @pytest.mark.anyio()
    async def test_set_tempo_returns_bpm(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)

            # Act
            tempo = await bridge.set_tempo(_TEMPO_BPM)
            await bridge.undo()

        # Assert
        assert tempo.bpm == _TEMPO_BPM
        assert tempo.measure == 1

    @pytest.mark.anyio()
    async def test_add_chord_symbol_returns_text(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)

            # Act
            chord = await bridge.add_chord_symbol(_CHORD_SYMBOL)
            await bridge.undo()
            still_alive = await bridge.ping()

        # Assert
        assert chord.text == _CHORD_SYMBOL
        assert still_alive is True

    @pytest.mark.anyio()
    async def test_dynamic_affects_playback_and_replaces_the_one_before(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)

            # Act
            await bridge.add_dynamic("p")
            await bridge.add_dynamic("ff")
            content = await _read_first_measure(bridge, _FIRST_STAFF)
            for _ in range(2):
                await bridge.undo()

        # Assert: versions that cannot report what a dynamic plays leave it out.
        events = content["measures"][0]["events"]
        dynamics = [event for event in events if "dynamic" in event]
        assert len(dynamics) == 1
        assert dynamics[0].get("plays", "ff") == "ff"

    @pytest.mark.anyio()
    async def test_hairpin_spans_from_beat_to_end_of_measure_and_undoes(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            # Act
            added = await bridge.add_hairpin("diminuendo", 1, 1, _FIRST_STAFF, 3)
            content = await _read_first_measure(bridge, _FIRST_STAFF)
            await bridge.undo()
            restored = await _read_first_measure(bridge, _FIRST_STAFF)

        # Assert
        assert (added.start_tick, added.end_tick) == (960, 1920)
        # MuseScore lists the hairpins of a score from 4.7 on.
        if content["hairpins"]:
            assert content["hairpins"] == [
                {"type": "diminuendo", "startTick": 960, "endTick": 1920}
            ]
        assert restored["hairpins"] == []

    @pytest.mark.anyio()
    async def test_hairpin_past_the_end_is_refused(self) -> None:
        async with _connected_bridge() as bridge:
            with pytest.raises(BridgeError, match="Invalid measure range"):
                await bridge.add_hairpin("crescendo", 1, 99, _FIRST_STAFF)

    @pytest.mark.anyio()
    async def test_set_barline_changes_end_barline_and_undoes(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)

            # Act
            changed = await bridge.set_barline("double")
            await bridge.undo()
            still_alive = await bridge.ping()

        # Assert
        assert changed == BarlineSet(barline_type="double", measure=1)
        assert still_alive is True

    @pytest.mark.anyio()
    async def test_set_barline_rejects_unknown_type(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)

            # Act / Assert
            with pytest.raises(BridgeError, match="Unknown barline type"):
                await bridge.set_barline("wavy")

    @pytest.mark.anyio()
    async def test_normal_barline_clears_start_and_end_repeats(self) -> None:
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)

            await bridge.set_barline("startRepeat")
            assert (await bridge.get_cursor_info()).repeat_start is True
            await bridge.set_barline("normal")
            assert (await bridge.get_cursor_info()).repeat_start is False

            await bridge.set_barline("endRepeat")
            assert (await bridge.get_cursor_info()).repeat_end is True
            await bridge.set_barline("normal")
            cursor = await bridge.get_cursor_info()
            assert cursor.repeat_start is False
            assert cursor.repeat_end is False

            for _ in range(4):
                await bridge.undo()

    @pytest.mark.anyio()
    async def test_transpose_shifts_pitch_and_spelling_then_undo_restores(
        self,
    ) -> None:
        # Arrange: select the fixture measure on its only staff.
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)
            await bridge.select_range(1, 1, _FIRST_STAFF, _FIRST_STAFF)

            # Act
            transposed = await bridge.transpose(_MINOR_THIRD_DOWN)
            note_after = await _first_note(bridge)
            await bridge.undo()
            note_restored = await _first_note(bridge)

        # Assert: C4 down a minor third is A3, spelled A (not Bbb).
        assert transposed.semitones == _MINOR_THIRD_DOWN
        assert note_after.pitch == _FIXTURE_FIRST_PITCH + _MINOR_THIRD_DOWN
        assert note_after.tpc == _A_NATURAL_TPC
        assert note_restored.pitch == _FIXTURE_FIRST_PITCH
        assert note_restored.tpc == _FIXTURE_FIRST_TPC


class TestMuseScoreBridgeSequences:
    @pytest.mark.anyio()
    async def test_failed_sequence_rolls_back_score_and_cursor(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            await bridge.go_to_measure(1)
            count_before = await _measure_count(bridge)

            # Act: the last step fails, so the appended measure must vanish.
            with pytest.raises(BridgeError) as exc_info:
                await bridge.process_sequence(
                    [
                        {"action": "appendMeasures", "params": {"count": 1}},
                        {
                            "action": "goToMeasure",
                            "params": {"measure": count_before + 1},
                        },
                        {"action": "goToMeasure", "params": {"measure": 999}},
                    ]
                )
            count_after = await _measure_count(bridge)
            cursor = await bridge.get_cursor_info()

        # Assert
        assert exc_info.value.details["failedIndex"] == 2
        assert exc_info.value.details["failedAction"] == "goToMeasure"
        assert count_after == count_before
        assert cursor.measure == 1

    @pytest.mark.anyio()
    async def test_sequence_commits_as_one_undo_step(self) -> None:
        # Arrange
        async with _connected_bridge() as bridge:
            count_before = await _measure_count(bridge)

            # Act
            response = await bridge.process_sequence(
                [
                    {"action": "appendMeasures", "params": {"count": 1}},
                    {"action": "goToMeasure", "params": {"measure": count_before + 1}},
                    {"action": "addNote", "params": {"pitch": _MIDDLE_C}},
                    {"action": "addChordSymbol", "params": {"text": _CHORD_SYMBOL}},
                ]
            )
            count_after = await _measure_count(bridge)
            await bridge.undo()
            count_restored = await _measure_count(bridge)

        # Assert
        assert response["result"]["count"] == 4
        assert count_after == count_before + 1
        assert count_restored == count_before
