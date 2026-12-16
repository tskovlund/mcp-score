// Writing whole passages (chords, rests, tab positions, staff text) and
// adding hammer-on/pull-off or slur spans.
//
// addNote rebuilds the cursor at the start of the current measure for every
// call, so it cannot place several notes in a row inside one measure.
// writePassage keeps one cursor for the whole passage instead.

.pragma library
.import "constants.js" as Constants
.import "score.js" as Score
.import "dynamics.js" as Dynamics

/// Write a passage starting at a measure, on the current (or given) staff.
/// Tuplets already in that range of the voice are replaced, not written into.
/// Params: {
///   measure: int (1-indexed),
///   staff?: int (0-indexed, defaults to the current staff),
///   voice?: int (0-3, default 0),
///   events: [{
///     duration: { numerator, denominator },
///     rest?: bool,
///     notes?: [{ pitch, string?, fret? }],   // string 0 = highest string
///     text?: string,                         // staff text on this event
///     tuplet?: { actual, normal, duration }  // starts a tuplet lasting duration
///   }, ...]
/// }
/// Returns the tick of every event, for use with addArticulationSpan.
function applyWritePassage(plugin, params) {
    var scoreErr = Score.requireScore(plugin);
    if (scoreErr) return scoreErr;
    if (!params.events || !Array.isArray(params.events) || params.events.length === 0) {
        return { error: "Missing required parameter: events (non-empty array)" };
    }
    var measure = Score.safeParseInt(params.measure);
    if (measure === null || measure < 1) {
        return { error: "Invalid measure: " + params.measure };
    }
    var staff = params.staff !== undefined ? Score.safeParseInt(params.staff) : plugin.cursorStaff;
    if (staff === null || staff < 0 || staff >= plugin.curScore.nstaves) {
        return { error: "Invalid staff: " + params.staff };
    }

    var voice = voiceParam(params);
    if (voice === null) return { error: "Invalid voice: " + params.voice };
    for (var e = 0; e < params.events.length; e++) {
        var duration = params.events[e].duration;
        if (!duration || !(duration.numerator > 0) || !(duration.denominator > 0)) {
            return { error: "Event " + e + ": missing duration {numerator, denominator}" };
        }
    }

    // Voice 0 has an element at every measure start, so position there and
    // then switch voice: positioning in an empty voice skips ahead.
    var cursor = plugin.curScore.newCursor();
    cursor.staffIdx = staff;
    cursor.voice = 0;
    Score.advanceCursorToMeasure(cursor, measure);
    var starts = measureStarts(plugin);
    var startTick = cursor.tick;
    var offsets = eventOffsets(params.events);
    removeTuplets(plugin, staff, voice, startTick, startTick + offsets[params.events.length]);
    cursor.rewindToTick(startTick);
    cursor.voice = voice;

    var drumVoices = drumVoicesOfStaff(plugin, staff);
    var ticks = [];
    var placeholders = [];
    var i, j, ev;
    for (i = 0; i < params.events.length; i++) {
        ev = params.events[i];
        // At the end of a measure MuseScore moves on to the next element of
        // the voice, which can be many measures away in voices 1-3.
        if (voice > 0 && i > 0 && starts.indexOf(startTick + offsets[i]) >= 0) {
            cursor.voice = 0;
            cursor.rewindToTick(startTick + offsets[i]);
            cursor.voice = voice;
        }
        if (!cursor.segment) {
            return { error: "Event " + i + ": ran past the end of the score" };
        }
        if (ev.tuplet && !startTuplet(plugin, cursor, ev.tuplet)) {
            return { error: "Event " + i + ": cannot start this tuplet here (it must fit in the measure)" };
        }
        ticks.push(cursor.tick);
        cursor.setDuration(ev.duration.numerator, ev.duration.denominator);
        if (ev.rest) {
            cursor.addRest();
        } else {
            if (!ev.notes || ev.notes.length === 0) {
                return { error: "Event " + i + ": needs rest: true or a non-empty notes array" };
            }
            var order = entryOrder(ev.notes, drumVoices);
            placeholders[i] = order.placeholder;
            for (j = 0; j < order.pitches.length; j++) {
                cursor.addNote(order.pitches[j], j > 0);
            }
        }
    }
    var endTick = cursor.tick;
    var clearedText = 0;
    if (params.clearText !== false) clearedText = clearStaffText(plugin, staff, ticks[0], endTick);

    // Second pass: drum placeholders, tab positions and staff text.
    var fixer = plugin.curScore.newCursor();
    fixer.staffIdx = staff;
    fixer.voice = voice;
    var warnings = [];
    for (i = 0; i < params.events.length; i++) {
        ev = params.events[i];
        if (!ev.notes && !ev.text) continue;
        fixer.rewindToTick(ticks[i]);
        var el = fixer.element;
        if (ev.notes && !ev.rest) {
            if (!el || el.type !== plugin.Element.CHORD) {
                warnings.push("Event " + i + ": no chord found at tick " + ticks[i]);
            } else {
                if (placeholders[i] !== null) removePitch(plugin, el, placeholders[i]);
                for (j = 0; j < ev.notes.length; j++) {
                    var want = ev.notes[j];
                    if (want.string === undefined || want.fret === undefined) continue;
                    var found = false;
                    for (var k = 0; k < el.notes.length; k++) {
                        var n = el.notes[k];
                        if (n.pitch === want.pitch) {
                            n.string = want.string;
                            n.fret = want.fret;
                            found = true;
                            break;
                        }
                    }
                    if (!found) warnings.push("Event " + i + ": pitch " + want.pitch + " not found");
                }
            }
        }
        if (ev.text) {
            var t = plugin.newElement(plugin.Element.STAFF_TEXT);
            t.text = ev.text;
            fixer.add(t);
        }
    }

    plugin.cursorStaff = staff;
    plugin.cursorMeasure = Score.measureNumberAtTick(plugin, endTick);
    return { result: { ticks: ticks, endTick: endTick, events: params.events.length, clearedText: clearedText, warnings: warnings } };
}

function writePassage(plugin, params) {
    return Score.withUndoStep(plugin, "writePassage", function() { return applyWritePassage(plugin, params); });
}

/// Select a tick range on one staff and run a MuseScore action on it,
/// e.g. hammer-on/pull-off or slur over the selected notes.
/// Params: { startTick, endTick (exclusive), staff?, kind?: "hammerOnPullOff" | "slur" }
/// Not wrapped in an undo step: the MuseScore action makes its own.
function addArticulationSpan(plugin, params) {
    var scoreErr = Score.requireScore(plugin);
    if (scoreErr) return scoreErr;
    var start = Score.safeParseInt(params.startTick);
    var end = Score.safeParseInt(params.endTick);
    if (start === null || end === null || end <= start) {
        return { error: "Invalid startTick/endTick" };
    }
    var staff = params.staff !== undefined ? Score.safeParseInt(params.staff) : plugin.cursorStaff;
    var kind = params.kind || "hammerOnPullOff";
    var action = actionCode(plugin, kind === "slur" ? "add-slur" : "hammer-on-pull-off");
    plugin.curScore.selection.selectRange(start, end, staff, staff + 1);
    plugin.cmd(action);
    // MuseScore 4.7 runs the action after this call returns; clearing the
    // selection here would make it act on nothing.
    return { result: { kind: kind, startTick: start, endTick: end, staff: staff } };
}

/// The `voice` parameter (0-3, default 0), or null if it is invalid.
function voiceParam(params) {
    if (params.voice === undefined) return 0;
    var voice = Score.safeParseInt(params.voice);
    return voice !== null && voice >= 0 && voice < Constants.voicesPerStaff ? voice : null;
}

/// Start tick of every measure.
function measureStarts(plugin) {
    var starts = [];
    var cursor = plugin.curScore.newCursor();
    cursor.rewind(0);
    while (cursor.measure) {
        starts.push(cursor.tick);
        cursor.nextMeasure();
    }
    return starts;
}

/// Tick of each event relative to the first, plus the total length at the end.
function eventOffsets(events) {
    var offsets = [0];
    var tick = 0;
    var tuplet = null;
    var tupletEnd = 0;
    for (var i = 0; i < events.length; i++) {
        if (events[i].tuplet) {
            tuplet = events[i].tuplet;
            tupletEnd = tick + ticksOf(tuplet.duration);
        }
        var ticks = ticksOf(events[i].duration);
        if (tuplet) ticks = ticks * tuplet.normal / tuplet.actual;
        tick += ticks;
        // Rounding absorbs ratios that do not divide a tick count evenly.
        if (tuplet && Math.round(tick) >= tupletEnd) {
            tick = tupletEnd;
            tuplet = null;
        }
        offsets.push(Math.round(tick));
    }
    return offsets;
}

function ticksOf(duration) {
    return Constants.ticksPerWholeNote * duration.numerator / duration.denominator;
}

/// Replace every tuplet of a voice that starts in [start, end) with a rest.
/// The cursor would otherwise keep writing inside them.
function removeTuplets(plugin, staff, voice, start, end) {
    var cursor = plugin.curScore.newCursor();
    cursor.staffIdx = staff;
    cursor.voice = voice;
    cursor.rewindToTick(start);
    while (cursor.segment && cursor.tick < end) {
        var tick = cursor.tick;
        if (cursor.element && cursor.element.tuplet) {
            plugin.removeElement(cursor.element.tuplet);
            cursor.rewindToTick(tick);
            if (cursor.element && cursor.element.tuplet) return;
        }
        if (!cursor.next()) return;
    }
}

/// Start a tuplet at the cursor, leaving the cursor on its first note.
/// Returns false if MuseScore did not create it: addTuplet only logs that.
function startTuplet(plugin, cursor, tuplet) {
    cursor.addTuplet(
        plugin.fraction(tuplet.actual, tuplet.normal),
        plugin.fraction(tuplet.duration.numerator, tuplet.duration.denominator));
    return Boolean(cursor.element && cursor.element.tuplet);
}

// ── Drum voices ───────────────────────────────────────────────────────

/// The voice (0-indexed) MuseScore gives each drum of a percussion staff, as
/// { voiceOf(pitch), placeholder }, or null when the staff is pitched.
/// `placeholder` is a drum that belongs to voice 0, or null if none does.
function drumVoicesOfStaff(plugin, staff) {
    var track = staff * Constants.voicesPerStaff;
    var parts = plugin.curScore.parts;
    var part = null;
    for (var i = 0; i < parts.length; i++) {
        if (track >= parts[i].startTrack && track < parts[i].endTrack) part = parts[i];
    }
    if (!part || !part.hasDrumStaff) return null;

    // Instrument.drumset is available from MuseScore 4.6.
    var drumset = part.instruments[0].drumset;
    if (!drumset) {
        return {
            voiceOf: function(pitch) { return Constants.secondVoiceDrums.indexOf(pitch) >= 0 ? 1 : 0; },
            placeholder: Constants.closedHiHatPitch
        };
    }
    var placeholder = null;
    for (var p = Constants.minMidiPitch; p <= Constants.maxMidiPitch && placeholder === null; p++) {
        if (drumset.isValid(p) && drumset.voice(p) === 0) placeholder = p;
    }
    return { voiceOf: function(pitch) { return drumset.voice(pitch); }, placeholder: placeholder };
}

/// The order to enter a chord's pitches in so the chord lands in voice 0.
/// MuseScore puts a whole drum chord in the voice of its first drum, and bass
/// drums default to voice 1, so a voice 0 drum goes first. A chord without
/// one starts with a placeholder, which the caller removes afterwards.
function entryOrder(notes, drumVoices) {
    var pitches = notes.map(function(note) { return note.pitch; });
    if (!drumVoices) return { pitches: pitches, placeholder: null };
    for (var i = 0; i < pitches.length; i++) {
        if (drumVoices.voiceOf(pitches[i]) === 0) {
            var first = pitches.splice(i, 1);
            return { pitches: first.concat(pitches), placeholder: null };
        }
    }
    if (drumVoices.placeholder === null) return { pitches: pitches, placeholder: null };
    return { pitches: [drumVoices.placeholder].concat(pitches), placeholder: drumVoices.placeholder };
}

function removePitch(plugin, chord, pitch) {
    for (var i = 0; i < chord.notes.length; i++) {
        if (chord.notes[i].pitch === pitch) {
            plugin.removeElement(chord.notes[i]);
            return;
        }
    }
}

// ── Articulations ─────────────────────────────────────────────────────

/// SymId name of each articulation addArticulations can put on a chord.
var articulationSymbols = {
    "accent":   "articAccentAbove",
    "staccato": "articStaccatoAbove",
    "tenuto":   "articTenutoAbove",
    "marcato":  "articMarcatoAbove"
};

/// Add articulations to chords that are already in the score.
/// Params: { staff, voice?, marks: [{ tick, articulations: [name, ...] }, ...] }
/// A name is a key of articulationSymbols, or "letRing" to let every note of
/// the chord ring on. Marks a chord already has are left alone.
function applyAddArticulations(plugin, params) {
    var staff = Score.safeParseInt(params.staff);
    if (staff === null || staff < 0 || staff >= plugin.curScore.nstaves) {
        return { error: "Invalid staff: " + params.staff };
    }
    var voice = voiceParam(params);
    if (voice === null) return { error: "Invalid voice: " + params.voice };
    if (!Array.isArray(params.marks) || params.marks.length === 0) {
        return { error: "Missing required parameter: marks (non-empty array)" };
    }
    var added = 0;
    for (var i = 0; i < params.marks.length; i++) {
        var mark = params.marks[i];
        var cursor = plugin.curScore.newCursor();
        cursor.staffIdx = staff;
        cursor.voice = voice;
        cursor.rewindToTick(mark.tick);
        var chord = cursor.element;
        if (!chord || chord.type !== plugin.Element.CHORD || cursor.tick !== mark.tick) {
            return { error: "Mark " + i + ": no chord starts at tick " + mark.tick };
        }
        var present = articulationsOf(plugin, chord);
        for (var j = 0; j < mark.articulations.length; j++) {
            var name = mark.articulations[j];
            if (present.indexOf(name) >= 0) continue;
            if (name === "letRing") {
                // The element type is missing before MuseScore 4.5.
                if (plugin.Element.LAISSEZ_VIB === undefined) {
                    return { error: "This MuseScore version cannot add letRing" };
                }
                for (var k = 0; k < chord.notes.length; k++) {
                    chord.notes[k].add(plugin.newElement(plugin.Element.LAISSEZ_VIB));
                }
            } else if (articulationSymbols[name]) {
                var articulation = plugin.newElement(plugin.Element.ARTICULATION);
                articulation.symbol = plugin.SymId[articulationSymbols[name]];
                cursor.add(articulation);
            } else {
                return { error: "Unknown articulation: " + name };
            }
            added++;
        }
    }
    return { result: { staff: staff, added: added } };
}

function addArticulations(plugin, params) {
    return Score.withUndoStep(plugin, "addArticulations", function() { return applyAddArticulations(plugin, params); });
}

/// Names of the articulations on a chord, as addArticulations takes them.
function articulationsOf(plugin, chord) {
    var names = [];
    for (var i = 0; i < chord.articulations.length; i++) {
        for (var name in articulationSymbols) {
            // MuseScore flips the symbol when the mark sits below the chord.
            var above = articulationSymbols[name];
            var below = above.replace("Above", "Below");
            var symbol = chord.articulations[i].symbol;
            if (symbol === plugin.SymId[above] || symbol === plugin.SymId[below]) names.push(name);
        }
    }
    var tie = chord.notes[0].tieForward;
    if (tie && plugin.Element.LAISSEZ_VIB !== undefined && tie.type === plugin.Element.LAISSEZ_VIB) names.push("letRing");
    return names;
}

// ── Chord symbols ─────────────────────────────────────────────────────

/// Add chord symbols to a staff, replacing any at the same positions.
/// Params: { staff, symbols: [{ tick, text }, ...], play?: bool (default false) }
/// `play` makes MuseScore sound the symbols as well as show them.
function applyAddChordSymbols(plugin, params) {
    var staff = Score.safeParseInt(params.staff);
    if (staff === null || staff < 0 || staff >= plugin.curScore.nstaves) {
        return { error: "Invalid staff: " + params.staff };
    }
    if (!Array.isArray(params.symbols) || params.symbols.length === 0) {
        return { error: "Missing required parameter: symbols (non-empty array)" };
    }
    for (var i = 0; i < params.symbols.length; i++) {
        var symbol = params.symbols[i];
        var cursor = plugin.curScore.newCursor();
        cursor.staffIdx = staff;
        cursor.voice = 0;
        cursor.rewindToTick(symbol.tick);
        if (!cursor.segment || cursor.tick !== symbol.tick) {
            return { error: "Symbol " + i + ": nothing starts at tick " + symbol.tick };
        }
        var old = [];
        var annotations = cursor.segment.annotations;
        for (var j = 0; j < annotations.length; j++) {
            if (annotations[j].type === plugin.Element.HARMONY
                && Math.floor(annotations[j].track / Constants.voicesPerStaff) === staff) old.push(annotations[j]);
        }
        for (var k = 0; k < old.length; k++) plugin.removeElement(old[k]);

        var harmony = plugin.newElement(plugin.Element.HARMONY);
        cursor.add(harmony);
        harmony.text = symbol.text;
        harmony.play = params.play === true;
    }
    return { result: { staff: staff, added: params.symbols.length } };
}

function addChordSymbols(plugin, params) {
    return Score.withUndoStep(plugin, "addChordSymbols", function() { return applyAddChordSymbols(plugin, params); });
}

// ── Helpers ───────────────────────────────────────────────────────────

/// MuseScore 4.7 registers actions as URIs; 4.4-4.6 use bare codes.
function actionCode(plugin, name) {
    var uri = plugin.mscoreMajorVersion > 4
        || (plugin.mscoreMajorVersion === 4 && plugin.mscoreMinorVersion >= 7);
    return uri ? "action://notation/" + name : name;
}

/// [startTick, endTick) of measures from..to (1-indexed, inclusive).
function measureTickRange(plugin, from, to) {
    var cursor = plugin.curScore.newCursor();
    cursor.rewind(0);
    var n = 1, start = null, end = null;
    while (cursor.measure) {
        if (n === from) start = cursor.tick;
        var ok = cursor.nextMeasure();
        if (n === to) { end = cursor.measure ? cursor.tick : plugin.curScore.lastSegment.tick + 1; break; }
        n++;
        if (!ok) break;
    }
    if (start === null || end === null) return null;
    return { start: start, end: end };
}

function textOf(el) {
    try { return el.text; } catch (e) { return ""; }
}

/// Remove staff text (not tempo or other annotations) on one staff in [start, end).
function clearStaffText(plugin, staff, start, end) {
    var removed = 0;
    var seg = plugin.curScore.firstSegment();
    var toRemove = [];
    while (seg) {
        if (seg.tick >= end) break;
        if (seg.tick >= start) {
            var ann = seg.annotations;
            for (var i = 0; i < ann.length; i++) {
                var a = ann[i];
                if (a.type === plugin.Element.STAFF_TEXT && Math.floor(a.track / 4) === staff) toRemove.push(a);
            }
        }
        seg = seg.next;
    }
    for (var j = 0; j < toRemove.length; j++) { plugin.removeElement(toRemove[j]); removed++; }
    return removed;
}

// ── Reading ───────────────────────────────────────────────────────────

/// Read back measures: notes (pitch, tpc, string, fret, spanners), rests,
/// durations, articulations, chord symbols, dynamics, hairpins, staff text,
/// tempo and key signatures.
/// Params: { from, to?, staff?, voice? }
function readMeasures(plugin, params) {
    var scoreErr = Score.requireScore(plugin);
    if (scoreErr) return scoreErr;
    var from = Score.safeParseInt(params.from || 1);
    var to = Score.safeParseInt(params.to || from);
    var staff = params.staff !== undefined ? Score.safeParseInt(params.staff) : 0;
    var range = measureTickRange(plugin, from, to);
    if (!range) return { error: "Measures out of range" };
    var voice = voiceParam(params);
    if (voice === null) return { error: "Invalid voice: " + params.voice };
    var starts = measureStarts(plugin);
    var measures = [];
    var cur = null;
    var cursor = plugin.curScore.newCursor();
    cursor.staffIdx = staff;
    cursor.voice = voice;
    cursor.rewindToTick(range.start);
    var lastMeasureTick = -1;
    while (cursor.segment && cursor.tick < range.end) {
        var mTick = cursor.measure.firstSegment.tick;
        var mnum = starts.indexOf(mTick) + 1;
        if (mTick !== lastMeasureTick) {
            lastMeasureTick = mTick;
            cur = { measure: mnum, events: [] };
            measures.push(cur);
        }
        var seg = cursor.segment;
        var ann = seg.annotations;
        for (var i = 0; i < ann.length; i++) {
            var a = ann[i];
            if (a.type === plugin.Element.TEMPO_TEXT) {
                cur.events.push({ tempo: Math.round(a.tempo * 60), text: textOf(a), followText: a.followText });
            } else if (a.type === plugin.Element.STAFF_TEXT && Math.floor(a.track / 4) === staff) {
                cur.events.push({ text: textOf(a) });
            } else if (a.type === plugin.Element.HARMONY && Math.floor(a.track / 4) === staff) {
                cur.events.push({ chordSymbol: textOf(a) });
            } else if (a.type === plugin.Element.DYNAMIC && Math.floor(a.track / 4) === staff) {
                cur.events.push({ dynamic: textOf(a), plays: Dynamics.playedDynamic(plugin, a) });
            }
        }
        var el = cursor.element;
        if (el) {
            var d = el.duration ? (el.duration.numerator + "/" + el.duration.denominator) : null;
            if (el.type === plugin.Element.REST) {
                cur.events.push({ tick: cursor.tick, rest: d });
            } else if (el.type === plugin.Element.CHORD) {
                var notes = [];
                for (var k = 0; k < el.notes.length; k++) {
                    var n = el.notes[k];
                    var sp = 0;
                    try { sp = n.spannerForward.length + n.spannerBack.length; } catch (e) {}
                    notes.push({ pitch: n.pitch, tpc: n.tpc, string: n.string, fret: n.fret, spanners: sp });
                }
                cur.events.push({ tick: cursor.tick, dur: d, notes: notes, articulations: articulationsOf(plugin, el) });
            }
        }
        if (!cursor.next()) break;
    }
    // Key signature at the first measure, per staff.
    var keys = [];
    for (var s = 0; s < plugin.curScore.nstaves; s++) {
        var c = plugin.curScore.newCursor();
        c.staffIdx = s;
        c.rewindToTick(range.start);
        keys.push(c.keySignature);
    }
    return { result: {
        measures: measures,
        keySignatureByStaff: keys,
        hairpins: Dynamics.describeHairpins(plugin, staff, range.start, range.end)
    } };
}

// ── Fixed editing commands ────────────────────────────────────────────

/// Set the key signature on every staff at the current measure.
/// The stock command only set Pid::KEY, leaving the concert key invalid
/// (-8) in MuseScore 4.7, and only touched one staff.
function applySetKeySignatureAll(plugin, params) {
    var fifths = Score.safeParseInt(params.fifths);
    if (fifths === null || fifths < -7 || fifths > 7) return { error: "fifths must be -7..7" };
    var measure = params.measure !== undefined ? Score.safeParseInt(params.measure) : plugin.cursorMeasure;
    for (var s = 0; s < plugin.curScore.nstaves; s++) {
        var cursor = plugin.curScore.newCursor();
        cursor.staffIdx = s;
        Score.advanceCursorToMeasure(cursor, measure);
        var ks = plugin.newElement(plugin.Element.KEYSIG);
        try { ks.concertKey = fifths; } catch (e1) {}
        try { ks.key = fifths; } catch (e2) {}
        cursor.add(ks);
    }
    return { result: { fifths: fifths, measure: measure } };
}
function setKeySignatureAll(plugin, params) {
    return Score.withUndoStep(plugin, "setKeySignatureAll", function() { return applySetKeySignatureAll(plugin, params); });
}

/// Set the tempo at a measure, replacing a tempo marking already there,
/// with playback following the text.
function applySetTempoFixed(plugin, params) {
    var bpm = Score.safeParseInt(params.bpm);
    if (bpm === null || bpm <= 0) return { error: "Invalid bpm" };
    var measure = params.measure !== undefined ? Score.safeParseInt(params.measure) : plugin.cursorMeasure;
    var cursor = plugin.curScore.newCursor();
    cursor.staffIdx = 0;
    Score.advanceCursorToMeasure(cursor, measure);
    var text = "<sym>metNoteQuarterUp</sym> = " + bpm;
    var ann = cursor.segment.annotations;
    for (var i = 0; i < ann.length; i++) {
        if (ann[i].type === plugin.Element.TEMPO_TEXT) {
            ann[i].text = text;
            ann[i].tempo = bpm / 60.0;
            ann[i].followText = true;
            return { result: { bpm: bpm, measure: measure, replaced: true } };
        }
    }
    var t = plugin.newElement(plugin.Element.TEMPO_TEXT);
    t.text = text;
    t.tempo = bpm / 60.0;
    t.followText = true;
    cursor.add(t);
    return { result: { bpm: bpm, measure: measure, replaced: false } };
}
function setTempoFixed(plugin, params) {
    return Score.withUndoStep(plugin, "setTempo", function() { return applySetTempoFixed(plugin, params); });
}

/// Delete whole measures from..to (inclusive), all staves.
function deleteMeasures(plugin, params) {
    var scoreErr = Score.requireScore(plugin);
    if (scoreErr) return scoreErr;
    var from = Score.safeParseInt(params.from), to = Score.safeParseInt(params.to);
    var range = (from && to && to >= from) ? measureTickRange(plugin, from, to) : null;
    if (!range) return { error: "Invalid measure range" };
    var before = Score.countMeasures(plugin);
    plugin.curScore.selection.clear();
    var selected = plugin.curScore.selection.selectRange(
        range.start, range.end, 0, plugin.curScore.nstaves);
    if (!selected || !plugin.curScore.selection.isRange) {
        return { error: "MuseScore could not select measures " + from + "-" + to
            + " (ticks " + range.start + "-" + range.end
            + "). Click the score page to focus MuseScore's notation canvas, then retry." };
    }
    plugin.cmd("time-delete");
    var after = Score.countMeasures(plugin);
    if (after !== before - (to - from + 1)) {
        return { error: "Delete measures did not change the measure count as expected (before: "
            + before + ", after: " + after + ", ticks: " + range.start + "-" + range.end
            + "). Click the score page to focus MuseScore's notation canvas, then retry." };
    }
    return { result: { deleted: [from, to], measureCount: after } };
}
