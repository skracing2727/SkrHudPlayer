#pragma once

// Global scope: the SDK declares these outside any namespace.
struct ScoringInfoV01;
struct TelemInfoV01;

// Writes a session to disk in the SkrRec format (see RecordFormat.h).
//
// EVERYTHING HERE RUNS ON THE GAME'S OWN CALLBACK THREADS. Scoring arrives at
// about 5Hz, which is nothing, but telemetry with the scope widened to all
// cars arrives around 3000 times a second -- so OnTelemetry must stay cheap
// in the common case. It does: an ID lookup and a string compare, with the
// write happening only when a compound actually changes, which is once a pit
// stop.
//
// FILE HANDLING. One file per session, opened lazily on the first frame that
// is worth keeping and closed on EndSession. Opening lazily matters because
// the game fires StartSession for things that are not sessions worth
// recording -- and a folder full of 3KB stubs from bouncing through menus
// makes the real recordings hard to find. A file whose session turned out to
// be shorter than MinSessionSeconds is DELETED on close for the same reason.
//
// The writer is buffered stdio with a periodic flush rather than a write per
// frame: a crash mid-race should cost seconds of recording, not the race, but
// touching the disk 5 times a second for hours is exactly the sort of thing
// that shows up as a Plugin CPU spike in a frametime capture.
namespace Recorder
{
    // Session boundaries. StartSession only resets state -- the file is not
    // created until the first frame arrives, so a session that delivers
    // nothing leaves nothing behind.
    void StartSession();
    void EndSession();

    // Scoring thread, ~5Hz. The frame writer, and where the file gets
    // created. Also emits roster records for IDs it has not seen before.
    void OnScoring(const ScoringInfoV01& info);

    // Telemetry thread, every car, very often. Cheap unless a compound
    // changed.
    void OnTelemetry(const TelemInfoV01& info);

    // Shutdown: closes any file still open so a recording survives the game
    // being quit straight out of a session.
    void Shutdown();

    // Whether a file is currently open, for the log line on EndSession.
    bool Recording();
}
