#include <share.h>
#include "Recorder.h"
#include "RecordFormat.h"
#include "InternalsPlugin.hpp"
#include "Config.h"
#include "Log.h"
#include "Version.h"
#include <Windows.h>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <cstddef>
#include <cmath>

namespace
{
    // Cars the SDK can report in one tick. VehicleScoringInfoV01 is a flat
    // array sized by the game for the maximum grid, so this only bounds what
    // is COPIED, and a field larger than this is truncated rather than
    // overrunning anything.
    const int kMaxCars = 128;

    FILE* g_file = nullptr;
    char g_path[MAX_PATH] = {};

    // Roster and tyre state, both keyed by slot ID. Flat arrays with a
    // linear search: the field is at most a few dozen cars and the search
    // runs once per car per scoring tick, which is nothing. A map would cost
    // an allocation on a game callback thread for no measurable gain.
    struct Known
    {
        long id = -1;
        char driverName[32] = {};
        char front[20] = {};
        char rear[20] = {};
        bool rosterWritten = false;
        // The latest wheel surfaces from telemetry (255: none yet).
        uint8_t surf[4] = {255, 255, 255, 255};
        // The latest impact from telemetry.
        float impactET = 0.0f, impactMag = 0.0f;
        // The damage last written (see RecDamage); written again on change.
        uint8_t dmg[11] = {};
    };
    Known g_known[kMaxCars];
    int g_knownCount = 0;

    // Guards g_known and the file handle. Scoring and telemetry arrive on
    // different threads and both write records, so the file would otherwise
    // interleave two half-written structs -- which is not a corruption you
    // would notice until months later, reading an old race back.
    CRITICAL_SECTION g_lock;
    bool g_lockReady = false;

    double g_startET = -1.0;
    // The start lights last written (see RecLights); -1: none yet.
    int g_lightFrame = -1, g_lightReds = -1;
    // rF2 has said EndSession, but the session is not over for us: it keeps
    // sending scoring (the last cars crossing the line, the cool-down) and
    // writes the .Vcr only when it leaves the session. So the file stays
    // open, still recording, until the next StartSession or Shutdown --
    // where it is closed once and paired with the replay, by then on disk.
    // And no new file is opened in between (that was the stub that took the
    // replay's name while the real race kept a dated one, cut short).
    bool g_afterEnd = false;
    ULONGLONG g_sessionStartFileTime = 0;
    double g_lastFrameET = -1.0;
    double g_lastET = 0.0;
    long g_frames = 0;
    long g_scoringTicks = 0;
    LARGE_INTEGER g_lastFlush = {};
    LARGE_INTEGER g_qpcFreq = {};

    Known* Find(long id)
    {
        for (int i = 0; i < g_knownCount; ++i)
            if (g_known[i].id == id)
                return &g_known[i];
        return nullptr;
    }

    Known* FindOrAdd(long id)
    {
        Known* k = Find(id);
        if (k)
            return k;
        if (g_knownCount >= kMaxCars)
            return nullptr;
        k = &g_known[g_knownCount++];
        *k = Known();
        k->id = id;
        return k;
    }

    // Copies at most destSize-1 bytes and always NUL-terminates, then zeroes
    // the tail. The tail matters: these structs go straight to disk, so
    // uninitialised padding would put stack contents into the file.
    void CopyFixed(char* dest, size_t destSize, const char* src)
    {
        memset(dest, 0, destSize);
        if (!src)
            return;
        size_t n = 0;
        while (n < destSize - 1 && src[n])
        {
            dest[n] = src[n];
            ++n;
        }
    }

    // Caller holds the lock.
    bool WriteRecord(SkrRec::RecordType type, const void* payload, size_t bytes)
    {
        if (!g_file)
            return false;
        SkrRec::RecordHeader h;
        h.type = static_cast<uint32_t>(type);
        h.bytes = static_cast<uint32_t>(bytes);
        if (fwrite(&h, sizeof(h), 1, g_file) != 1)
            return false;
        if (bytes && fwrite(payload, 1, bytes, g_file) != bytes)
            return false;
        return true;
    }

    // Builds "<track>_<session>_<YYYYMMDD-HHMMSS>.skrrec" under the
    // configured folder, with anything that is not a safe filename character
    // replaced. Track names come from mod content and cannot be trusted to
    // be path-safe.
    void BuildPath(const ScoringInfoV01& info, char* out, size_t outSize)
    {
        char track[64];
        CopyFixed(track, sizeof(track), info.mTrackName);
        for (char* p = track; *p; ++p)
        {
            const char c = *p;
            const bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                            (c >= '0' && c <= '9') || c == '-' || c == '_';
            if (!ok)
                *p = '_';
        }
        if (!track[0])
            strcpy_s(track, "UnknownTrack");

        const char* kind = "Session";
        if (info.mSession == 0) kind = "TestDay";
        else if (info.mSession >= 1 && info.mSession <= 4) kind = "Practice";
        else if (info.mSession >= 5 && info.mSession <= 8) kind = "Qualifying";
        else if (info.mSession == 9) kind = "Warmup";
        else if (info.mSession >= 10 && info.mSession <= 13) kind = "Race";

        SYSTEMTIME st;
        GetLocalTime(&st);
        sprintf_s(out, outSize, "%s%s_%s_%04d%02d%02d-%02d%02d%02d.skrrec",
                  g_recorderConfig.outputFolder, track, kind,
                  st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);
    }

    // Creates every missing directory along the path. rF2 does not create
    // folders for plugins, and a recorder that silently records nothing
    // because its folder is absent is the worst possible failure mode here.
    void EnsureFolder(const char* folder)
    {
        char buf[MAX_PATH];
        strcpy_s(buf, folder);
        for (char* p = buf + 3; *p; ++p)   // +3 skips past "C:\"
        {
            if (*p != '\\' && *p != '/')
                continue;
            const char saved = *p;
            *p = '\0';
            CreateDirectoryA(buf, nullptr);
            *p = saved;
        }
        CreateDirectoryA(buf, nullptr);
    }

    // rFactor 2's own replay folder, derived from this DLL's path the same
    // way the output folder is:  <rF2>/Bin64/Plugins  ->  <rF2>/UserData/Replays
    void ReplaysFolder(char* out, size_t outSize)
    {
        HMODULE self = nullptr;
        GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                           GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           reinterpret_cast<LPCSTR>(&ReplaysFolder), &self);
        char dll[MAX_PATH] = {};
        GetModuleFileNameA(self, dll, MAX_PATH);
        for (int i = 0; i < 3; ++i)   // filename, then Plugins, then Bin64
        {
            char* s = strrchr(dll, '\\');
            if (!s)
                break;
            *s = '\0';
        }
        sprintf_s(out, outSize, "%s\\UserData\\Replays\\", dll);
    }

    ULONGLONG AsU64(const FILETIME& ft)
    {
        ULARGE_INTEGER u;
        u.LowPart = ft.dwLowDateTime;
        u.HighPart = ft.dwHighDateTime;
        return u.QuadPart;
    }

    // The newest .Vcr written at or after 'sinceUnitsOrZero' (a FILETIME as
    // a uint64; 0 means "no lower bound"). Writes its BASE name -- no folder,
    // no extension -- into 'outBase'. Returns false when there is none.
    //
    // WHY NEWEST-SINCE rather than a name match: rFactor 2 names replays
    // "<Track> <SessionCode><n>.Vcr" with a counter it owns, so the name
    // cannot be predicted when the session starts. What CAN be relied on is
    // that the replay for the session just finished is the most recent one,
    // and that it is written at essentially the same moment the session ends
    // -- measured on this install, to the same minute.
    bool NewestReplayBase(ULONGLONG notBefore, char* outBase, size_t outSize)
    {
        char folder[MAX_PATH];
        ReplaysFolder(folder, sizeof(folder));
        char pattern[MAX_PATH];
        sprintf_s(pattern, "%s*.Vcr", folder);

        WIN32_FIND_DATAA fd;
        HANDLE h = FindFirstFileA(pattern, &fd);
        if (h == INVALID_HANDLE_VALUE)
            return false;

        bool found = false;
        ULONGLONG best = 0;
        char bestName[MAX_PATH] = {};
        do
        {
            if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
                continue;
            const ULONGLONG when = AsU64(fd.ftLastWriteTime);
            if (notBefore && when < notBefore)
                continue;
            if (!found || when > best)
            {
                best = when;
                strcpy_s(bestName, fd.cFileName);
                found = true;
            }
        } while (FindNextFileA(h, &fd));
        FindClose(h);

        if (!found)
            return false;

        char* dot = strrchr(bestName, '.');
        if (dot)
            *dot = '\0';
        strncpy_s(outBase, outSize, bestName, _TRUNCATE);
        return outBase[0] != '\0';
    }

    // Renames the just-closed recording to share the replay's name, so the
    // two sit together in any listing and pair by eye without a lookup.
    // Best effort throughout: a recording that keeps its timestamp name is
    // perfectly usable, and the picker matches by time as a fallback.
    void PairWithReplay(ULONGLONG sessionStartFileTime)
    {
        char base[MAX_PATH] = {};
        if (!NewestReplayBase(sessionStartFileTime, base, sizeof(base)))
        {
            Log::Write("Recorder: no replay file found for this session -- the recording "
                       "keeps its own name");
            return;
        }

        char folder[MAX_PATH];
        strcpy_s(folder, g_path);
        char* slash = strrchr(folder, '\\');
        if (!slash)
            return;
        *(slash + 1) = '\0';

        // A counter only if something is genuinely in the way. Two recordings
        // legitimately claiming one replay name would otherwise silently
        // destroy the first.
        char target[MAX_PATH];
        sprintf_s(target, "%s%s.skrrec", folder, base);
        for (int n = 2; n < 100 && GetFileAttributesA(target) != INVALID_FILE_ATTRIBUTES; ++n)
        {
            if (_stricmp(target, g_path) == 0)
                return;                       // already named correctly
            sprintf_s(target, "%s%s (%d).skrrec", folder, base, n);
        }

        if (MoveFileA(g_path, target))
        {
            Log::Write("Recorder: paired with replay '%s.Vcr' -- recording renamed to '%s'",
                       base, target);
            strcpy_s(g_path, target);
        }
        else
        {
            Log::Write("Recorder: could not rename to '%s' (error %lu) -- the recording is "
                       "still good under its own name", target, GetLastError());
        }
    }

    // Caller holds the lock.
    bool OpenFile(const ScoringInfoV01& info)
    {
        EnsureFolder(g_recorderConfig.outputFolder);
        BuildPath(info, g_path, sizeof(g_path));

        // Shared for READING (not writing): SkrHudPlayer's live mode reads
        // the file while the race is still being recorded. fopen_s opened
        // it exclusively, so any reader got "access denied".
        g_file = _fsopen(g_path, "wb", _SH_DENYWR);
        if (!g_file)
        {
            g_file = nullptr;
            Log::Write("Recorder: FAILED to open '%s' -- nothing will be recorded "
                       "(read-only folder? UAC?)", g_path);
            return false;
        }

        SkrRec::FileHeader h;
        memset(&h, 0, sizeof(h));
        memcpy(h.magic, SkrRec::Magic(), SkrRec::kMagicBytes);
        h.version = SkrRec::kVersion;
        h.headerBytes = static_cast<uint32_t>(sizeof(h));
        CopyFixed(h.trackName, sizeof(h.trackName), info.mTrackName);

        const char* kind = "Session";
        if (info.mSession == 0) kind = "Test Day";
        else if (info.mSession >= 1 && info.mSession <= 4) kind = "Practice";
        else if (info.mSession >= 5 && info.mSession <= 8) kind = "Qualifying";
        else if (info.mSession == 9) kind = "Warmup";
        else if (info.mSession >= 10 && info.mSession <= 13) kind = "Race";
        CopyFixed(h.sessionName, sizeof(h.sessionName), kind);

        h.session = static_cast<int32_t>(info.mSession);
        h.startET = info.mCurrentET;
        h.startUnixTime = static_cast<int64_t>(time(nullptr));
        CopyFixed(h.recorderVersion, sizeof(h.recorderVersion), SKRREC_VERSION);

        if (fwrite(&h, sizeof(h), 1, g_file) != 1)
        {
            fclose(g_file);
            g_file = nullptr;
            Log::Write("Recorder: FAILED to write header to '%s'", g_path);
            return false;
        }

        g_startET = info.mCurrentET;
        g_frames = 0;
        {
            FILETIME now;
            GetSystemTimeAsFileTime(&now);
            g_sessionStartFileTime = AsU64(now);
        }
        QueryPerformanceCounter(&g_lastFlush);
        Log::Write("Recorder: recording to '%s'", g_path);
        return true;
    }

    // Caller holds the lock. 'keep' false deletes the file -- see the note
    // in Recorder.h on why short sessions are not kept.
    void CloseFile(bool keep)
    {
        if (!g_file)
            return;

        const double seconds = (g_startET >= 0.0) ? (g_lastET - g_startET) : 0.0;

        if (keep)
        {
            WriteRecord(SkrRec::RecEnd, nullptr, 0);

            // Stamp the frame count and duration into the header now that
            // they are known. A picker can then list what is on disk from
            // 248 bytes per file instead of reading each one end to end.
            //
            // Seek, patch the two fields in place, and leave the rest of the
            // header alone -- rewriting the whole struct would risk putting
            // a stale copy back over fields that were right.
            const uint32_t frames = static_cast<uint32_t>(g_frames);
            const float duration = static_cast<float>(seconds);
            const long off = static_cast<long>(offsetof(SkrRec::FileHeader, frameCount));
            if (fseek(g_file, off, SEEK_SET) == 0)
            {
                fwrite(&frames, sizeof(frames), 1, g_file);
                fwrite(&duration, sizeof(duration), 1, g_file);
            }
            else
            {
                Log::Write("Recorder: could not stamp the header -- the file is still "
                           "good, a picker just will not know its length");
            }
        }

        fclose(g_file);
        g_file = nullptr;

        if (keep)
        {
            Log::Write("Recorder: closed '%s' -- %ld frames, %.0f seconds of session",
                       g_path, g_frames, seconds);
            // AFTER the handle is closed, or the rename cannot take. rFactor 2
            // finalises the session's .Vcr at essentially the same moment the
            // session ends, so by now it is on disk under a name we could not
            // have predicted at StartSession.
            PairWithReplay(g_sessionStartFileTime);
        }
        else
        {
            DeleteFileA(g_path);
            Log::Write("Recorder: discarded '%s' -- only %.0f seconds, below MinSessionSeconds=%.0f",
                       g_path, seconds, g_recorderConfig.minSessionSeconds);
        }
        g_path[0] = '\0';
    }

    double SecondsSince(const LARGE_INTEGER& then)
    {
        if (g_qpcFreq.QuadPart == 0 || then.QuadPart == 0)
            return 0.0;
        LARGE_INTEGER now;
        QueryPerformanceCounter(&now);
        return static_cast<double>(now.QuadPart - then.QuadPart) /
               static_cast<double>(g_qpcFreq.QuadPart);
    }
}

void Recorder::StartSession()
{
    if (!g_lockReady)
    {
        InitializeCriticalSection(&g_lock);
        QueryPerformanceFrequency(&g_qpcFreq);
        g_lockReady = true;
    }

    EnterCriticalSection(&g_lock);
    // A file still open here means the previous session ended without an
    // EndSession callback (it happens on some restart flows). Keep whatever
    // it holds rather than losing it.
    CloseFile(true);
    g_afterEnd = false;
    g_knownCount = 0;
    g_startET = -1.0;
    g_lightFrame = g_lightReds = -1;
    g_lastFrameET = -1.0;
    g_lastET = 0.0;
    g_frames = 0;
    g_scoringTicks = 0;
    LeaveCriticalSection(&g_lock);
}

void Recorder::EndSession()
{
    if (!g_lockReady)
        return;
    EnterCriticalSection(&g_lock);
    const double seconds = (g_startET >= 0.0) ? (g_lastET - g_startET) : 0.0;

    // Say why nothing was written, rather than ending the session in
    // silence. Zero scoring ticks means the game never delivered any -- the
    // subscription is missing or the plugin is disabled -- which looks
    // identical to a broken writer unless it is called out here.
    if (!g_file)
    {
        if (!g_recorderConfig.enabled)
            Log::Write("Recorder: nothing recorded -- recording is disabled "
                       "(%ld scoring ticks were seen)", g_scoringTicks);
        else if (g_scoringTicks == 0)
            Log::Write("Recorder: nothing recorded -- NO SCORING CALLBACKS ARRIVED "
                       "this session (is WantsScoringUpdates returning true?)");
        else
            Log::Write("Recorder: nothing recorded -- %ld scoring ticks, but no file "
                       "was ever opened", g_scoringTicks);
    }

    g_afterEnd = true;
    if (g_file && seconds >= g_recorderConfig.minSessionSeconds)
        Log::Write("Recorder: session ended -- still recording until the next session "
                   "or quitting, then pairing with the replay");
    else
        CloseFile(false);
    LeaveCriticalSection(&g_lock);
}

void Recorder::Shutdown()
{
    if (!g_lockReady)
        return;
    EnterCriticalSection(&g_lock);
    // Quitting the game straight out of a session should keep the race, so
    // this does not apply the minimum-length rule.
    CloseFile(true);
    LeaveCriticalSection(&g_lock);
}

bool Recorder::Recording()
{
    return g_file != nullptr;
}

void Recorder::OnScoring(const ScoringInfoV01& info)
{
    // Counted before any guard below, so the end-of-session report can tell
    // "the game never called us" apart from "it did and we declined".
    ++g_scoringTicks;

    if (!g_recorderConfig.enabled || !g_lockReady)
        return;
    if (!info.mVehicle || info.mNumVehicles <= 0)
        return;

    EnterCriticalSection(&g_lock);

    if (g_afterEnd)
    {
        // After EndSession: never a new file; and if the clock goes back
        // (a new session's scoring before its StartSession), stop here.
        if (!g_file || (g_lastFrameET >= 0.0 && info.mCurrentET < g_lastFrameET - 1.0))
        {
            if (g_file)
                CloseFile(true);
            LeaveCriticalSection(&g_lock);
            return;
        }
    }

    g_lastET = info.mCurrentET;

    // Frame thinning, if asked for. Compared against the SESSION clock
    // rather than wall time so a recording's spacing is a property of the
    // race, not of the machine that recorded it.
    if (g_file && g_recorderConfig.minIntervalSeconds > 0.0f && g_lastFrameET >= 0.0)
    {
        const double since = info.mCurrentET - g_lastFrameET;
        // A negative gap means the session clock restarted underneath us --
        // record the frame rather than waiting out a interval that will
        // never elapse.
        if (since >= 0.0 && since < g_recorderConfig.minIntervalSeconds)
        {
            LeaveCriticalSection(&g_lock);
            return;
        }
    }

    if (!g_file && !OpenFile(info))
    {
        // Opening failed and has already said why. Give up for the rest of
        // this RUN rather than retrying 5 times a second all session: the
        // causes are a missing drive, a read-only folder or UAC, none of
        // which fix themselves, and the retries would bury the one useful
        // log line under thousands of copies of itself.
        g_recorderConfig.enabled = false;
        LeaveCriticalSection(&g_lock);
        return;
    }

    int cars = static_cast<int>(info.mNumVehicles);
    if (cars > kMaxCars)
        cars = kMaxCars;

    // Roster first, so a reader that builds its name table as it goes always
    // has the name before the frame that references it.
    for (int i = 0; i < cars; ++i)
    {
        const VehicleScoringInfoV01& v = info.mVehicle[i];
        Known* k = FindOrAdd(v.mID);
        if (!k || k->rosterWritten)
            continue;

        SkrRec::Roster r;
        memset(&r, 0, sizeof(r));
        r.id = static_cast<int32_t>(v.mID);
        // The first place this car was seen at. In a race that is the grid
        // slot; for a car that joins mid-session it is simply where it
        // appeared, which is the honest answer.
        r.startPlace = static_cast<int32_t>(v.mPlace);
        CopyFixed(r.driverName, sizeof(r.driverName), v.mDriverName);
        CopyFixed(r.vehicleName, sizeof(r.vehicleName), v.mVehicleName);
        CopyFixed(r.carClass, sizeof(r.carClass), v.mVehicleClass);
        CopyFixed(k->driverName, sizeof(k->driverName), v.mDriverName);

        if (WriteRecord(SkrRec::RecRoster, &r, sizeof(r)))
            k->rosterWritten = true;
    }

    // The frame: session state, then one struct per car, in one write each.
    SkrRec::FrameSession fs;
    memset(&fs, 0, sizeof(fs));
    fs.currentET = info.mCurrentET;
    fs.endET = info.mEndET;
    fs.maxLaps = static_cast<int32_t>(info.mMaxLaps);
    fs.session = static_cast<int32_t>(info.mSession);
    fs.numVehicles = static_cast<int32_t>(info.mNumVehicles);
    fs.numCars = static_cast<int32_t>(cars);
    fs.trackLength = info.mLapDist;
    fs.isRace = (info.mSession >= 10 && info.mSession <= 13) ? 1 : 0;
    fs.gamePhase = info.mGamePhase;
    fs.yellowFlagState = static_cast<uint8_t>(info.mYellowFlagState);
    for (int i = 0; i < 3; ++i)
        if (info.mSectorFlag[i] == 1)
            fs.sectorYellow |= static_cast<uint8_t>(1u << i);

    int leaderLaps = 0;
    for (int i = 0; i < cars; ++i)
        if (info.mVehicle[i].mTotalLaps > leaderLaps)
            leaderLaps = info.mVehicle[i].mTotalLaps;
    fs.leaderLaps = static_cast<int32_t>(leaderLaps);

    const size_t payload = sizeof(fs) + sizeof(SkrRec::FrameCar) * static_cast<size_t>(cars);
    SkrRec::RecordHeader rh;
    rh.type = static_cast<uint32_t>(SkrRec::RecFrame);
    rh.bytes = static_cast<uint32_t>(payload);

    bool ok = fwrite(&rh, sizeof(rh), 1, g_file) == 1 &&
              fwrite(&fs, sizeof(fs), 1, g_file) == 1;

    for (int i = 0; ok && i < cars; ++i)
    {
        const VehicleScoringInfoV01& v = info.mVehicle[i];
        SkrRec::FrameCar c;
        memset(&c, 0, sizeof(c));
        c.id = static_cast<int32_t>(v.mID);
        c.place = static_cast<int16_t>(v.mPlace);
        // Left zero on purpose: the grid slot is a property of the car,
        // not of the frame, so it is carried once in the roster record
        // rather than repeated 5 times a second for the whole race.
        c.startPlace = 0;
        c.totalLaps = static_cast<int16_t>(v.mTotalLaps);
        c.numPitstops = static_cast<int16_t>(v.mNumPitstops);
        c.numPenalties = static_cast<int16_t>(v.mNumPenalties);
        c.inPits = v.mInPits ? 1 : 0;
        c.isPlayer = v.mIsPlayer ? 1 : 0;
        c.finishStatus = static_cast<int8_t>(v.mFinishStatus);
        c.pitState = v.mPitState;
        c.lapDist = v.mLapDist;
        c.bestLap = v.mBestLapTime;
        c.lastLap = v.mLastLapTime;
        c.bestSector1 = v.mBestSector1;
        c.bestSector2 = v.mBestSector2;
        c.curSector1 = v.mCurSector1;
        c.curSector2 = v.mCurSector2;
        c.lapStartET = v.mLapStartET;
        c.timeBehindNext = v.mTimeBehindNext;
        c.timeBehindLeader = v.mTimeBehindLeader;
        c.lapsBehindNext = static_cast<int32_t>(v.mLapsBehindNext);
        c.lapsBehindLeader = static_cast<int32_t>(v.mLapsBehindLeader);
        c.pathLateral = v.mPathLateral;
        c.posX = static_cast<float>(v.mPos.x);
        c.posZ = static_cast<float>(v.mPos.z);
        c.trackEdge = static_cast<float>(v.mTrackEdge);
        c.yaw = static_cast<float>(atan2(v.mOri[2].x, v.mOri[2].z));
        {
            Known* kk = FindOrAdd(v.mID);
            for (int w = 0; w < 4; ++w)
                c.surface[w] = kk ? kk->surf[w] : 255;
            c.impactET = kk ? kk->impactET : 0.0f;
            c.impactMag = kk ? kk->impactMag : 0.0f;
            memset(c.unused1, 255, sizeof(c.unused1));   // blank: see FrameCar
            c.unused2[0] = c.unused2[1] = 0.0f;
        }

        ok = fwrite(&c, sizeof(c), 1, g_file) == 1;
    }

    if (!ok)
    {
        Log::Write("Recorder: write failed (disk full?) -- stopping this recording");
        CloseFile(true);
        LeaveCriticalSection(&g_lock);
        return;
    }

    ++g_frames;
    g_lastFrameET = info.mCurrentET;

    // The start lights, when they change. Races only: other sessions have
    // no start sequence worth a record.
    if (fs.isRace && (info.mStartLight != g_lightFrame || info.mNumRedLights != g_lightReds))
    {
        g_lightFrame = info.mStartLight;
        g_lightReds = info.mNumRedLights;
        SkrRec::Lights lt;
        memset(&lt, 0, sizeof(lt));
        lt.et = info.mCurrentET;
        lt.startLight = info.mStartLight;
        lt.numRedLights = info.mNumRedLights;
        lt.gamePhase = info.mGamePhase;
        WriteRecord(SkrRec::RecLights, &lt, sizeof(lt));
    }

    // Periodic flush. A crash should cost a few seconds, not the race --
    // but flushing every frame means touching the disk 5 times a second for
    // the length of a race, which is exactly the kind of thing that shows
    // up as a Plugin spike in a frametime capture.
    if (SecondsSince(g_lastFlush) >= g_recorderConfig.flushSeconds)
    {
        fflush(g_file);
        QueryPerformanceCounter(&g_lastFlush);
    }

    LeaveCriticalSection(&g_lock);
}

void Recorder::OnTelemetry(const TelemInfoV01& info)
{
    // ~3000 calls a second across the field, so this returns on a couple of
    // compares in the overwhelmingly common case.
    if (!g_recorderConfig.enabled || !g_recorderConfig.recordTyres || !g_lockReady)
        return;
    if (!g_file)
        return;

    EnterCriticalSection(&g_lock);

    Known* k = g_file ? FindOrAdd(info.mID) : nullptr;
    if (!k)
    {
        LeaveCriticalSection(&g_lock);
        return;
    }

    // Wheel surfaces, kept for the next frame record (see FrameCar).
    for (int w = 0; w < 4; ++w)
        k->surf[w] = info.mWheel[w].mSurfaceType;
    k->impactET = static_cast<float>(info.mLastImpactET);
    k->impactMag = static_cast<float>(info.mLastImpactMagnitude);

    // Damage: a record only when it changes.
    {
        uint8_t now[11] = {};
        for (int i = 0; i < 8; ++i)
            now[i] = info.mDentSeverity[i];
        for (int w = 0; w < 4; ++w)
        {
            if (info.mWheel[w].mFlat)
                now[8] |= 1 << w;
            if (info.mWheel[w].mDetached)
                now[9] |= 1 << w;
        }
        now[10] = (info.mDetached ? 1 : 0) | (info.mOverheating ? 2 : 0);
        if (memcmp(now, k->dmg, sizeof(now)) != 0)
        {
            memcpy(k->dmg, now, sizeof(now));
            SkrRec::Damage dm;
            memset(&dm, 0, sizeof(dm));
            dm.et = info.mElapsedTime;
            dm.id = static_cast<int32_t>(info.mID);
            memcpy(dm.dent, now, 8);
            dm.wheelFlat = now[8];
            dm.wheelOff = now[9];
            dm.flags = now[10];
            WriteRecord(SkrRec::RecDamage, &dm, sizeof(dm));
        }
    }

    const bool changed = strncmp(k->front, info.mFrontTireCompoundName, sizeof(k->front) - 1) != 0 ||
                         strncmp(k->rear, info.mRearTireCompoundName, sizeof(k->rear) - 1) != 0;
    if (!changed)
    {
        LeaveCriticalSection(&g_lock);
        return;
    }

    CopyFixed(k->front, sizeof(k->front), info.mFrontTireCompoundName);
    CopyFixed(k->rear, sizeof(k->rear), info.mRearTireCompoundName);

    SkrRec::Tyre t;
    memset(&t, 0, sizeof(t));
    t.et = info.mElapsedTime;
    t.id = static_cast<int32_t>(info.mID);
    CopyFixed(t.front, sizeof(t.front), info.mFrontTireCompoundName);
    CopyFixed(t.rear, sizeof(t.rear), info.mRearTireCompoundName);
    WriteRecord(SkrRec::RecTyre, &t, sizeof(t));

    LeaveCriticalSection(&g_lock);
}
