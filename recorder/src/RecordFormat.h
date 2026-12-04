#pragma once
#include <cstdint>

// The on-disk format for a recorded session.
//
// WHY THIS FILE EXISTS AT ALL: a replay loaded COLD from rFactor 2's replay
// browser hands a plugin exactly one scoring callback and then nothing --
// measured, repeatedly, over whole minutes of playback. The overlay's replay
// screen therefore has no data to draw during the one situation you most want
// to review a race in. The game clearly has the data (its own HUD shows live
// deltas throughout) but never passes a plugin a pointer to it, and the
// vehicle array it DOES pass is frozen during playback. That route is closed.
//
// So the data is captured while the race is actually running -- when the
// callbacks work perfectly -- and played back from disk afterwards.
//
// SHARED HEADER. This file is compiled into BOTH the recorder and the
// overlay that plays the recording back. Keep the two copies byte-identical:
// a silent divergence here reads old files as garbage rather than failing.
//
// FORMAT RULES, so a file written today still reads in a year:
//
//   * Everything is little-endian, packed, fixed-size. No pointers, no
//     std:: types, no compiler-dependent padding -- hence #pragma pack and
//     the explicit-width integer types throughout.
//   * The file is a HEADER followed by a stream of TAGGED RECORDS. Each
//     record says how many bytes of payload follow it, so a reader that
//     meets a record type it does not know can skip it rather than give up.
//     That is what makes it possible to add record types later without
//     breaking existing readers.
//   * Fields are only ever APPENDED to a struct, never reordered or
//     removed, and a reader works out FrameCar's stride from the record
//     itself -- (bytes - sizeof(FrameSession)) / numCars -- rather than from
//     its own sizeof. That is what lets the car struct GROW without
//     invalidating existing files: a reader sees whatever stride the file
//     uses, copies the min(fileStride, sizeof(FrameCar)) prefix it
//     understands, and steps over the rest. v1 -> v2 is the first exercise
//     of this, adding pathLateral.
//   * A struct that must change shape any other way gets a NEW record type,
//     and the old one keeps working.
//   * Reserved fields are written as zero and must be ignored on read.
//
// SIZE. A frame is one FrameSession plus one FrameCar per running car, so
// roughly 48 + 116*N bytes. At the usual 5Hz scoring rate a 30-minute race
// with 25 cars is about 24MB; a two-hour race with a full grid is around
// 115MB. Big but unremarkable, and MinIntervalSeconds in the INI thins the
// frames out if that ever matters.
namespace SkrRec
{
    // Bumped only for a change that an OLD reader could not survive. Adding
    // a record type does not qualify -- unknown types are skipped by design.
    const uint32_t kVersion = 3;

    // Not NUL-terminated, and deliberately 8 bytes so the header starts on a
    // tidy boundary. Compared with memcmp, never with strcmp.
    inline const char* Magic() { return "SKRREC\0\0"; }
    const uint32_t kMagicBytes = 8;

    enum RecordType : uint32_t
    {
        // A car's identity. Written the first time an ID is seen, and again
        // if the name ever changes under it. Separate from the frames
        // because names never change and would otherwise be re-written 5
        // times a second for the length of the race.
        RecRoster = 1,

        // One scoring tick: a FrameSession, then FrameSession::numCars
        // FrameCar structs. The bulk of the file.
        RecFrame = 2,

        // A car's tyre compound changed. Compound lives in telemetry rather
        // than scoring and only changes at a pit stop, so it is recorded as
        // an event instead of a per-frame field. The RAW compound strings
        // are stored, not a folded letter -- folding is presentation, and
        // the recording should not bake in this year's idea of it.
        RecTyre = 3,

        // Marks a clean end of session. Its absence means the file was cut
        // short (a crash, or the game killed), which a reader should treat
        // as "everything up to here is still good" rather than as corrupt.
        RecEnd = 4,

        // A car's damage changed (recorder 2026.12.01.2 on): telemetry's
        // dent severity at 8 points, flat and detached wheels, detached
        // parts, overheating. Changes a few times a race at most, so -- like
        // tyres -- an event, not a per-frame field.
        RecDamage = 5,

        // The start lights changed (recorder 2026.12.04 on): rF2's start
        // light frame and how many red lights the track's sequence has.
        // Frame 0 is dark, 1..numRed that many reds lit, numRed + 1 green
        // (TinyPedal reads it the same way). A handful per race, so an
        // event. Older readers skip the type.
        RecLights = 6,
    };

#pragma pack(push, 1)

    struct FileHeader
    {
        char     magic[8];          // "SKRREC\0\0"
        uint32_t version;           // kVersion at the time of writing
        uint32_t headerBytes;       // sizeof(FileHeader), so readers can skip forward
        char     trackName[64];     // as reported by scoring, ASCII, NUL-padded
        char     sessionName[64];   // human label: "Race", "Practice 2", ...
        int32_t  session;           // rF2 session id: 0 test, 1-4 practice,
                                    // 5-8 qual, 9 warmup, 10-13 race
        int32_t  reserved0;
        double   startET;           // session elapsed time at the first frame
        int64_t  startUnixTime;     // wall clock, for sorting files by date
        char     recorderVersion[16];
        // --- added in format v3, out of the reserved block, so the header's
        // SIZE is unchanged and v1/v2 files still parse. Both are written
        // when the session CLOSES, by seeking back over the header -- they
        // cannot be known when it is opened. A file from before v3, or one
        // cut short by a crash, has zero in both, which readers must show as
        // "unknown" rather than as a zero-length recording.
        //
        // They exist so a recordings PICKER can list what is on disk without
        // reading every file end to end.
        uint32_t frameCount;
        float    durationSeconds;
        uint32_t reserved[14];
    };

    struct RecordHeader
    {
        uint32_t type;              // one of RecordType
        uint32_t bytes;             // payload bytes AFTER this header
    };

    struct Roster
    {
        int32_t  id;
        int32_t  startPlace;        // grid slot, 0 if the car joined late
        char     driverName[32];
        char     vehicleName[64];
        char     carClass[32];
    };

    struct Tyre
    {
        double   et;
        int32_t  id;
        int32_t  reserved0;
        char     front[20];         // raw mFrontTireCompoundName, NUL-padded
        char     rear[20];
    };

    struct Damage
    {
        double   et;
        int32_t  id;
        // mDentSeverity: 0 none, 1 some, 2 more, at 8 points around the car
        // (rF2 does not document the order; believed to start at the front
        // and go round).
        uint8_t  dent[8];
        uint8_t  wheelFlat;         // bit 0..3 = FL FR RL RR flat
        uint8_t  wheelOff;          // bit 0..3 = FL FR RL RR detached
        uint8_t  flags;             // bit 0 parts detached, bit 1 overheating
        uint8_t  reserved;
    };

    struct Lights
    {
        double   et;
        uint8_t  startLight;        // mStartLight
        uint8_t  numRedLights;      // mNumRedLights
        uint8_t  gamePhase;
        uint8_t  reserved[5];
    };

    // Mirrors RaceData::Session in the overlay, so playback is a field-for-
    // field fill rather than a translation. Keep them in step.
    struct FrameSession
    {
        double   currentET;
        double   endET;
        int32_t  maxLaps;
        int32_t  session;
        int32_t  numVehicles;       // as scoring reported it
        int32_t  numCars;           // FrameCar structs that actually follow
        double   trackLength;
        int32_t  leaderLaps;
        uint8_t  isRace;
        uint8_t  gamePhase;
        uint8_t  yellowFlagState;
        // Local yellows, one bit per sector: bit 0 = sector 1, bit 1 =
        // sector 2, bit 2 = sector 3 (mSectorFlag[i] == 1, [i] = sector
        // i+1, as CrewChief and the overlay read it). Was reserved and
        // always 0, so older files read as "no local yellows" and older
        // readers ignore it -- no version bump needed.
        uint8_t  sectorYellow;
    };

    // Mirrors RaceData::Car. Doubles rather than floats throughout: these
    // are lap times and gaps that get subtracted from each other, and the
    // overlay already carries them as doubles, so narrowing here would cost
    // precision for a saving that does not matter at this file size.
    struct FrameCar
    {
        int32_t  id;
        int16_t  place;
        int16_t  startPlace;
        int16_t  totalLaps;
        int16_t  numPitstops;
        int16_t  numPenalties;
        uint8_t  inPits;
        uint8_t  isPlayer;
        int8_t   finishStatus;      // 0 none, 1 finished, 2 dnf, 3 dq
        uint8_t  pitState;
        uint16_t reserved0;
        double   lapDist;
        double   bestLap;
        double   lastLap;
        double   bestSector1;
        double   bestSector2;
        double   curSector1;
        double   curSector2;
        double   lapStartET;
        double   timeBehindNext;
        double   timeBehindLeader;
        int32_t  lapsBehindNext;
        int32_t  lapsBehindLeader;
        // --- added in format v2 ---
        // Lateral offset from the track's centre path. The track map places
        // its dots from lapDist AND this, so without it every car on a
        // played-back map would sit on the centreline in a single file.
        double   pathLateral;
        // --- added in recorder 26.11.30.3 (stride 124) ---
        // World position, x and z (the ground plane), in metres. A
        // recording draws its own track map from these: every car's
        // (lapDist, x, z) over the race traces the circuit, so no replay
        // file is needed -- a live race has none yet.
        float    posX;
        float    posZ;
        // --- added in recorder 26.11.30.4 (stride 132) ---
        // rF2's own track edge: the distance from the centre path to the
        // edge on the car's side (mTrackEdge), so off track is simply
        // |pathLateral| beyond it -- no guessing the edges from the field.
        float    trackEdge;
        // The surface under each wheel (FL, FR, RL, RR), from telemetry:
        // 0 dry, 1 wet, 2 grass, 3 dirt, 4 gravel, 5 kerb, 6 special;
        // 255 = no telemetry for this car yet.
        uint8_t  surface[4];
        // --- added in recorder 2026.12.01.1 (stride 140) ---
        // rF2's last impact for this car, from telemetry (mLastImpactET,
        // mLastImpactMagnitude): a new impactET means a new hit. Which car
        // (if any) it hit is not given -- the player pairs it with the
        // cars next to it. 0/0 = no impact yet, or no telemetry.
        float    impactET;
        float    impactMag;
        // --- strides 144 and 152 (recorder 2026.12.01.3 and .5) ---
        // Not used in this version: always four bytes of 255, then two
        // floats of 0. Kept so the size, and anything added after,
        // stay where readers expect them.
        uint8_t  unused1[4];
        float    unused2[2];
        // --- added in recorder 2026.12.04.3 (stride 156) ---
        // The car's heading on the ground plane, radians: atan2 of the x and
        // z of scoring's mOri[2] (the car's own z axis). Where the car
        // POINTS, not where it moves -- they differ in a slide or a spin.
        // The player's touch test uses it for each car's box.
        float    yaw;
    };

#pragma pack(pop)

    // Caught at compile time rather than discovered as a garbled file: a
    // struct that silently changes size is exactly the failure this format
    // is arranged to avoid. Update the number ONLY together with kVersion,
    // or by adding a new record type instead.
    // Unchanged across v1..v3 on purpose: v3 took its two new fields out
    // of the reserved block rather than appending to the struct.
    static_assert(sizeof(FileHeader) == 248, "FileHeader size changed");
    static_assert(sizeof(RecordHeader) == 8, "RecordHeader size changed");
    static_assert(sizeof(Roster) == 136, "Roster size changed");
    static_assert(sizeof(Tyre) == 56, "Tyre size changed");
    static_assert(sizeof(Damage) == 24, "Damage size changed");
    static_assert(sizeof(Lights) == 16, "Lights size changed");
    static_assert(sizeof(FrameSession) == 48, "FrameSession size changed");
    // 108 in format v1, 116 from v2. A READER must take the stride from
    // the file rather than from this -- see the format rules above.
    // 124 from recorder 26.11.30.3 (world x/z).
    // 132 from recorder 26.11.30.4 (track edge, wheel surfaces).
    // 140 from recorder 2026.12.01.1 (last impact time and magnitude).
    // 144 and 152 from recorder 2026.12.01.3 and .5 (blank here).
    // 156 from recorder 2026.12.04.3 (heading).
    static_assert(sizeof(FrameCar) == 156, "FrameCar size changed");
}
