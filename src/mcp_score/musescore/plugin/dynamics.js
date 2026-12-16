// Dynamic markings and hairpins (crescendo and diminuendo wedges).
.pragma library
.import "constants.js" as Constants
.import "score.js" as Score

/// Add a dynamic marking at the current cursor position, replacing one
/// already there on the same staff.
/// Params: { type }
function applyAddDynamic(plugin, params) {
    var req = Score.requireCursor(plugin);
    if (req.error) return req.error;
    var cursor = req.cursor;

    if (params.type === undefined || params.type === "") {
        return { error: "Missing required parameter: type" };
    }
    if (!cursor.segment) {
        return { error: "No valid segment at cursor position" };
    }

    var old = dynamicsOnStaff(plugin, cursor.segment, plugin.cursorStaff);
    for (var i = 0; i < old.length; i++) plugin.removeElement(old[i]);

    var dynamic = plugin.newElement(plugin.Element.DYNAMIC);
    dynamic.text = params.type;
    var velocity = Constants.dynamicVelocities[params.type];
    if (velocity !== undefined) {
        dynamic.velocity = velocity;
        // Playback goes by the type and ignores a dynamic that only has text.
        // The type can be set from MuseScore 4.6.
        if (plugin.DynamicType !== undefined) {
            dynamic.text = dynamicSymbols(params.type);
            dynamic.dynamicType = plugin.DynamicType[params.type.toUpperCase()];
        }
    }
    cursor.add(dynamic);

    return { result: { dynamic: params.type, measure: plugin.cursorMeasure } };
}

function addDynamic(plugin, params) {
    return Score.withUndoStep(plugin, "addDynamic", function() { return applyAddDynamic(plugin, params); });
}

/// Add a hairpin from a beat of one measure to the end of another, replacing
/// any hairpin it overlaps on the same staff.
/// Params: { type: "crescendo" | "diminuendo", startMeasure, endMeasure,
///           staff?, startBeat? (1-indexed, default 1) }
function applyAddHairpin(plugin, params) {
    var hairpinType = Constants.hairpinTypes[params.type];
    if (hairpinType === undefined) {
        return { error: "Unknown hairpin type: " + params.type };
    }
    var staff = params.staff !== undefined ? Score.safeParseInt(params.staff) : plugin.cursorStaff;
    if (staff === null || staff < 0 || staff >= plugin.curScore.nstaves) {
        return { error: "Invalid staff: " + params.staff };
    }
    var startMeasure = Score.safeParseInt(params.startMeasure);
    var endMeasure = Score.safeParseInt(params.endMeasure);
    var totalMeasures = Score.countMeasures(plugin);
    if (startMeasure === null || endMeasure === null || startMeasure < 1
        || endMeasure < startMeasure || endMeasure > totalMeasures) {
        return { error: "Invalid measure range: " + params.startMeasure + "-" + params.endMeasure +
            " (score has " + totalMeasures + " measures)" };
    }

    var cursor = plugin.curScore.newCursor();
    cursor.staffIdx = staff;
    cursor.voice = 0;
    Score.advanceCursorToMeasure(cursor, startMeasure);
    // timesigActual is the measure's length, which an imported score may hold
    // reduced (1/1 for 4/4), so the beat comes from the written signature.
    var beatTicks = Constants.ticksPerWholeNote / cursor.measure.timesigNominal.denominator;
    var beats = Math.ceil(cursor.measure.timesigActual.ticks / beatTicks);
    var beat = params.startBeat !== undefined ? Score.safeParseInt(params.startBeat) : 1;
    if (beat === null || beat < 1 || beat > beats) {
        return { error: "Invalid startBeat: " + params.startBeat +
            " (measure " + startMeasure + " has " + beats + " beats)" };
    }
    var startTick = cursor.tick + (beat - 1) * beatTicks;
    var endTick = plugin.curScore.lastSegment.tick;
    if (endMeasure < totalMeasures) {
        var endCursor = plugin.curScore.newCursor();
        Score.advanceCursorToMeasure(endCursor, endMeasure + 1);
        endTick = endCursor.tick;
    }

    var overlapped = hairpinsOnStaff(plugin, staff).filter(function(hairpin) {
        var start = hairpin.spannerTick.ticks;
        return start < endTick && start + hairpin.spannerTicks.ticks > startTick;
    });
    for (var i = 0; i < overlapped.length; i++) plugin.removeElement(overlapped[i]);

    // The cursor only supplies the staff; the hairpin's own ticks place it.
    var added = plugin.newElement(plugin.Element.HAIRPIN);
    added.hairpinType = hairpinType;
    added.spannerTick = plugin.fraction(startTick, Constants.ticksPerWholeNote);
    added.spannerTicks = plugin.fraction(endTick - startTick, Constants.ticksPerWholeNote);
    cursor.add(added);

    return { result: {
        type: params.type, staff: staff, startMeasure: startMeasure, endMeasure: endMeasure,
        startTick: startTick, endTick: endTick, replaced: overlapped.length
    } };
}

function addHairpin(plugin, params) {
    return Score.withUndoStep(plugin, "addHairpin", function() { return applyAddHairpin(plugin, params); });
}

/// The hairpins of a staff overlapping [start, end), as
/// { type, startTick, endTick }.
function describeHairpins(plugin, staff, start, end) {
    var described = [];
    var hairpins = hairpinsOnStaff(plugin, staff);
    for (var i = 0; i < hairpins.length; i++) {
        var from = hairpins[i].spannerTick.ticks;
        var to = from + hairpins[i].spannerTicks.ticks;
        if (from >= end || to <= start) continue;
        var type = null;
        for (var name in Constants.hairpinTypes) {
            if (Constants.hairpinTypes[name] === hairpins[i].hairpinType) type = name;
        }
        described.push({ type: type, startTick: from, endTick: to });
    }
    return described;
}

/// What playback makes of a dynamic: "mf" and so on, or null if it has no
/// effect. Undefined where the plugin API cannot tell (before MuseScore 4.6).
function playedDynamic(plugin, dynamic) {
    if (plugin.DynamicType === undefined) return undefined;
    for (var name in Constants.dynamicVelocities) {
        if (plugin.DynamicType[name.toUpperCase()] === dynamic.dynamicType) return name;
    }
    return null;
}

function dynamicsOnStaff(plugin, segment, staff) {
    var found = [];
    var annotations = segment.annotations;
    for (var i = 0; i < annotations.length; i++) {
        if (annotations[i].type === plugin.Element.DYNAMIC
            && Math.floor(annotations[i].track / Constants.voicesPerStaff) === staff) found.push(annotations[i]);
    }
    return found;
}

function hairpinsOnStaff(plugin, staff) {
    var found = [];
    // Score.spanners is available from MuseScore 4.7.
    var spanners = plugin.curScore.spanners || [];
    for (var i = 0; i < spanners.length; i++) {
        if (spanners[i].type === plugin.Element.HAIRPIN
            && Math.floor(spanners[i].track / Constants.voicesPerStaff) === staff) found.push(spanners[i]);
    }
    return found;
}

/// A dynamic's letters as the music symbols MuseScore engraves it with.
function dynamicSymbols(type) {
    return type.split("").map(function(letter) {
        return "<sym>" + Constants.dynamicLetterSymbols[letter] + "</sym>";
    }).join("");
}
