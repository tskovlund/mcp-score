// Commands that change the score.
//
// Each command has an `apply*` function that validates its parameters
// and mutates the score without opening an undo step, and a plain
// function that runs it inside one undo step. processSequence runs
// several `apply*` calls inside a single step so the batch undoes
// together.
.pragma library
.import "constants.js" as Constants
.import "score.js" as Score

/// Add a note at the current cursor position.
/// Params: { pitch, duration?: { numerator, denominator }, advanceCursorAfterAction?: bool }
function applyAddNote(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.pitch === undefined) {
        return { error: "Missing required parameter: pitch" };
    }
    var pitch = Score.safeParseInt(params.pitch);
    if (pitch === null) {
        return { error: "Invalid value for pitch: " + params.pitch };
    }
    if (pitch < Constants.minMidiPitch || pitch > Constants.maxMidiPitch) {
        return { error: "pitch must be between " + Constants.minMidiPitch + " and "
            + Constants.maxMidiPitch + ", got: " + pitch };
    }

    var numerator = 1;
    var denominator = 4;
    if (params.duration) {
        if (params.duration.numerator !== undefined) {
            numerator = Score.safeParseInt(params.duration.numerator);
            if (numerator === null) return { error: "Invalid duration numerator" };
        }
        if (params.duration.denominator !== undefined) {
            denominator = Score.safeParseInt(params.duration.denominator);
            if (denominator === null) return { error: "Invalid duration denominator" };
        }
    }
    var advance = (params.advanceCursorAfterAction !== false);

    cursor.setDuration(numerator, denominator);
    cursor.addNote(pitch);

    if (advance) {
        plugin.cursorMeasure = Score.measureNumberAtTick(plugin, cursor.tick);
    }

    return {
        result: {
            pitch: pitch,
            duration: { numerator: numerator, denominator: denominator },
            measure: plugin.cursorMeasure,
            staff: plugin.cursorStaff
        }
    };
}

function addNote(plugin, params) {
    return Score.withUndoStep(plugin, "addNote", function() { return applyAddNote(plugin, params); });
}

/// Copy every key signature of the score onto the staves of a new part.
/// MuseScore's appendPart leaves them without one, in C major.
function copyKeySignatures(plugin, newPart) {
    // Percussion staves have no key signature.
    if (newPart.hasDrumStaff) return;
    var score = plugin.curScore;
    var sourceTrack = null;
    for (var i = 0; i < score.parts.length && sourceTrack === null; i++) {
        var part = score.parts[i];
        if (part.startTrack !== newPart.startTrack && !part.hasDrumStaff) sourceTrack = part.startTrack;
    }
    if (sourceTrack === null) return;

    // Collect first: adding elements while walking changes the segments.
    var sources = [];
    for (var segment = score.firstSegment(); segment; segment = segment.next) {
        var element = segment.elementAt(sourceTrack);
        // Generated ones are the repeats MuseScore draws on each new system.
        if (element && element.type === plugin.Element.KEYSIG && !element.generated) {
            sources.push({ tick: segment.tick, keySignature: element });
        }
    }
    for (var track = newPart.startTrack; track < newPart.endTrack; track += Constants.voicesPerStaff) {
        for (var j = 0; j < sources.length; j++) {
            var cursor = score.newCursor();
            cursor.track = track;
            cursor.rewindToTick(sources[j].tick);
            addKeySignatureCopy(plugin, cursor, sources[j].keySignature);
        }
    }
}

/// Add a copy of a key signature from another staff at the cursor, with the
/// written key this staff's instrument needs.
function addKeySignatureCopy(plugin, cursor, source) {
    var copy = source.clone();
    cursor.add(copy);
    // Before MuseScore 4.6 the API cannot read keys, so a transposing
    // instrument keeps the source staff's written key.
    if (source.concertKey === undefined) return;

    // MuseScore works out the written key when the concert key is set on an
    // element in the score, but only registers it with the staff when the
    // element is added. So add the corrected one again. Setting the value it
    // already has does nothing, hence the detour over another key.
    copy.concertKey = source.concertKey === 0 ? 1 : 0;
    copy.concertKey = source.concertKey;
    if (copy.actualKey === source.actualKey) {
        plugin.removeElement(copy);
        cursor.add(source.clone());
        return;
    }
    var transposed = copy.clone();
    plugin.removeElement(copy);
    cursor.add(transposed);
}

/// Append an instrument part to the open score by MuseScore instrument ID,
/// in the key of the rest of the score.
/// Params: { instrumentId }
function applyAddPart(plugin, params) {
    if (typeof params.instrumentId !== "string" || params.instrumentId.length === 0) {
        return { error: "Missing required parameter: instrumentId" };
    }
    var score = plugin.curScore;
    var before = score.parts.length;
    score.appendPart(params.instrumentId);
    if (score.parts.length !== before + 1) {
        return { error: "MuseScore could not add instrument: " + params.instrumentId };
    }
    var part = score.parts[before];
    copyKeySignatures(plugin, part);
    return { result: {
        instrumentId: params.instrumentId,
        name: part.partName,
        startStaff: part.startTrack / Constants.voicesPerStaff,
        endStaff: part.endTrack / Constants.voicesPerStaff - 1
    } };
}

function addPart(plugin, params) {
    return Score.withUndoStep(plugin, "addPart", function() { return applyAddPart(plugin, params); });
}

/// The part a staff belongs to, or null.
function partOfStaff(plugin, staff) {
    var track = staff * Constants.voicesPerStaff;
    var parts = plugin.curScore.parts;
    for (var i = 0; i < parts.length; i++) {
        if (track >= parts[i].startTrack && track < parts[i].endTrack) return parts[i];
    }
    return null;
}

/// Add a tablature staff below a part, linked to one of its staves: edits to
/// either staff show in both, and the music plays once. MuseScore picks the
/// frets. Needs MuseScore 4.7.
/// Params: { staff }
function applyAddLinkedTablature(plugin, params) {
    var score = plugin.curScore;
    var staff = Score.safeParseInt(params.staff);
    var part = staff === null ? null : partOfStaff(plugin, staff);
    if (!part) return { error: "Invalid staff: " + params.staff };
    if (typeof score.appendLinkedStaff !== "function") {
        return { error: "Linked tablature needs MuseScore 4.7 or later" };
    }
    var stringData = part.instruments[0].stringData;
    var staffType = stringData ? Constants.tablatureStaffTypes[stringData.strings.length] : undefined;
    if (staffType === undefined) {
        return { error: part.partName + " has no tablature: it needs 4 to 7 strings" };
    }

    var before = score.nstaves;
    var source = part.staves[staff - part.startTrack / Constants.voicesPerStaff];
    var tablature = score.appendLinkedStaff(source, part);
    if (!tablature || score.nstaves !== before + 1) {
        return { error: "MuseScore could not add a linked staff to " + part.partName };
    }
    score.setStaffType(tablature, staffType);
    return { result: { name: part.partName, staff: part.endTrack / Constants.voicesPerStaff - 1 } };
}

function addLinkedTablature(plugin, params) {
    return Score.withUndoStep(plugin, "addLinkedTablature", function() { return applyAddLinkedTablature(plugin, params); });
}

/// Remove one staff of a part that has several. Needs MuseScore 4.7.
/// Params: { staff }
function applyRemoveStaff(plugin, params) {
    var score = plugin.curScore;
    var staff = Score.safeParseInt(params.staff);
    var part = staff === null ? null : partOfStaff(plugin, staff);
    if (!part) return { error: "Invalid staff: " + params.staff };
    if (typeof score.removeStaves !== "function") {
        return { error: "Removing a staff needs MuseScore 4.7 or later" };
    }
    if (part.staves.length < 2) {
        return { error: "Staff " + staff + " is the only staff of " + part.partName };
    }
    var before = score.nstaves;
    score.removeStaves([part.staves[staff - part.startTrack / Constants.voicesPerStaff]]);
    if (score.nstaves !== before - 1) {
        return { error: "MuseScore could not remove staff " + staff };
    }
    return { result: { staff: staff, name: part.partName, staffCount: score.nstaves } };
}

function removeStaff(plugin, params) {
    return Score.withUndoStep(plugin, "removeStaff", function() { return applyRemoveStaff(plugin, params); });
}

/// Add a rehearsal mark at the current cursor position.
/// Params: { text }
function applyAddRehearsalMark(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.text === undefined || params.text === "") {
        return { error: "Missing required parameter: text" };
    }
    if (!cursor.segment) {
        return { error: "No valid segment at cursor position" };
    }

    var rehearsalMark = plugin.newElement(plugin.Element.REHEARSAL_MARK);
    rehearsalMark.text = params.text;
    cursor.add(rehearsalMark);

    return { result: { text: params.text, measure: plugin.cursorMeasure } };
}

function addRehearsalMark(plugin, params) {
    return Score.withUndoStep(plugin, "addRehearsalMark", function() { return applyAddRehearsalMark(plugin, params); });
}

/// Set the barline at the end of the measure at the cursor position.
/// Params: { type }
///
/// MuseScore 4 rejects bar lines inserted through Cursor.add (it
/// crashes), so this changes the measure's existing end bar line on
/// every staff instead. Repeats are measure flags in MuseScore, so
/// the repeat types set those.
function applySetBarline(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.type === undefined) {
        return { error: "Missing required parameter: type" };
    }
    var barlineType = Score.barlineTypeFromString(params.type);
    if (barlineType === null) {
        return { error: "Unknown barline type: " + params.type +
            ". Valid types: " + Object.keys(Constants.barlineTypes).join(", ") };
    }
    var measure = cursor.measure;
    if (!measure) {
        return { error: "No valid measure at cursor position" };
    }

    if (params.type === "startRepeat") {
        measure.repeatStart = true;
        return { result: { barlineType: params.type, measure: plugin.cursorMeasure } };
    }
    if (params.type === "endStartRepeat") {
        var next = measure.nextMeasure;
        if (!next) {
            return { error: "endStartRepeat needs a following measure to start the repeat in" };
        }
        measure.repeatEnd = true;
        next.repeatStart = true;
        return { result: { barlineType: params.type, measure: plugin.cursorMeasure } };
    }
    if (params.type === "endRepeat") {
        measure.repeatEnd = true;
        return { result: { barlineType: params.type, measure: plugin.cursorMeasure } };
    }

    var endSegment = measure.lastSegment;
    var changed = 0;
    for (var staff = 0; staff < plugin.curScore.nstaves; staff++) {
        var element = endSegment ? endSegment.elementAt(staff * Constants.voicesPerStaff) : null;
        if (element && element.type === plugin.Element.BAR_LINE) {
            element.barlineType = barlineType;
            changed++;
        }
    }
    if (changed === 0 && params.type !== "normal") {
        return { error: "No end bar line found for measure " + plugin.cursorMeasure };
    }

    // MuseScore may have no end barline element in a measure. Its repeat
    // flags still need to be cleared when the caller requests normal.
    if (params.type === "normal") measure.repeatStart = false;
    measure.repeatEnd = false;
    if (params.type === "normal" && (measure.repeatStart || measure.repeatEnd)) {
        return { error: "Could not clear repeat flags in measure " + plugin.cursorMeasure };
    }

    return { result: { barlineType: params.type, measure: plugin.cursorMeasure } };
}

function setBarline(plugin, params) {
    return Score.withUndoStep(plugin, "setBarline", function() { return applySetBarline(plugin, params); });
}

/// Set the key signature at the current cursor position.
/// Params: { fifths } (-7 to 7 on the circle of fifths)
function applySetKeySignature(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.fifths === undefined) {
        return { error: "Missing required parameter: fifths" };
    }
    var fifths = Score.safeParseInt(params.fifths);
    if (fifths === null) {
        return { error: "Invalid value for fifths: " + params.fifths };
    }
    if (fifths < Constants.minFifths || fifths > Constants.maxFifths) {
        return { error: "fifths must be between " + Constants.minFifths + " and "
            + Constants.maxFifths + ", got: " + fifths };
    }
    if (!cursor.segment) {
        return { error: "No valid segment at cursor position" };
    }

    var keySig = plugin.newElement(plugin.Element.KEYSIG);
    keySig.key = fifths;
    cursor.add(keySig);

    return { result: { fifths: fifths, measure: plugin.cursorMeasure } };
}

function setKeySignature(plugin, params) {
    return Score.withUndoStep(plugin, "setKeySignature", function() { return applySetKeySignature(plugin, params); });
}

/// Set the time signature at the current cursor position.
/// Params: { numerator, denominator }
function applySetTimeSignature(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.numerator === undefined || params.denominator === undefined) {
        return { error: "Missing required parameters: numerator and denominator" };
    }
    var numerator = Score.safeParseInt(params.numerator);
    var denominator = Score.safeParseInt(params.denominator);
    if (numerator === null || denominator === null) {
        return { error: "Invalid time signature values" };
    }
    if (!cursor.segment) {
        return { error: "No valid segment at cursor position" };
    }

    var timeSig = plugin.newElement(plugin.Element.TIMESIG);
    timeSig.timesig = plugin.fraction(numerator, denominator);
    cursor.add(timeSig);

    return { result: { numerator: numerator, denominator: denominator, measure: plugin.cursorMeasure } };
}

function setTimeSignature(plugin, params) {
    return Score.withUndoStep(plugin, "setTimeSignature", function() { return applySetTimeSignature(plugin, params); });
}

/// Set a tempo marking at the current cursor position.
/// Params: { bpm, text? }
function applySetTempo(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.bpm === undefined) {
        return { error: "Missing required parameter: bpm" };
    }
    var bpm = Score.safeParseInt(params.bpm);
    if (bpm === null) {
        return { error: "Invalid value for bpm: " + params.bpm };
    }
    var displayText = params.text || ("♩ = " + bpm);
    if (!cursor.segment) {
        return { error: "No valid segment at cursor position" };
    }

    var tempo = plugin.newElement(plugin.Element.TEMPO_TEXT);
    tempo.text = displayText;
    tempo.tempo = bpm / Constants.secondsPerMinute;
    tempo.followText = false;
    cursor.add(tempo);

    return { result: { bpm: bpm, text: displayText, measure: plugin.cursorMeasure } };
}

function setTempo(plugin, params) {
    return Score.withUndoStep(plugin, "setTempo", function() { return applySetTempo(plugin, params); });
}

/// Add a chord symbol at the current cursor position.
/// Params: { text }
///
/// The text is set after the element is in the score: MuseScore 4
/// crashes when a chord symbol is parsed before it has a parent.
function applyAddChordSymbol(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.text === undefined || params.text === "") {
        return { error: "Missing required parameter: text" };
    }
    if (!cursor.segment) {
        return { error: "No valid segment at cursor position" };
    }

    var harmony = plugin.newElement(plugin.Element.HARMONY);
    cursor.add(harmony);
    harmony.text = params.text;

    return { result: { text: params.text, measure: plugin.cursorMeasure } };
}

function addChordSymbol(plugin, params) {
    return Score.withUndoStep(plugin, "addChordSymbol", function() { return applyAddChordSymbol(plugin, params); });
}

/// Append empty measures to the end of the score.
/// Params: { count }
function applyAppendMeasures(plugin, params) {
    if (params.count === undefined) {
        return { error: "Missing required parameter: count" };
    }
    var count = Score.safeParseInt(params.count);
    if (count === null || count < 1) {
        return { error: "count must be at least 1, got: " + count };
    }

    plugin.curScore.appendMeasures(count);

    return { result: { count: count, totalMeasures: Score.countMeasures(plugin) } };
}

function appendMeasures(plugin, params) {
    return Score.withUndoStep(plugin, "appendMeasures", function() { return applyAppendMeasures(plugin, params); });
}
