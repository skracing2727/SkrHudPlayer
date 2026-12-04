// rF2 Internals Plugin entry point for the session recorder.
//
// DRAWS NOTHING AND HOOKS NOTHING. That is the whole point of it being a
// separate plugin from rF2SkrOverlay: rFactor 2 loads every DLL in
// Bin64\Plugins, and only ONE of them may patch the DXGI Present vtable --
// two overlays fighting over it is how you get a black screen or a crash.
// This one implements only data callbacks, so it coexists with the overlay
// (or with anything else) and can simply be left enabled forever.
//
// It also means recording keeps working when the overlay is switched off,
// broken, or mid-rebuild, which is the case that matters: a race you failed
// to record cannot be recorded again.
#include "InternalsPlugin.hpp"
#include "Config.h"
#include "Log.h"
#include "Recorder.h"
#include "Version.h"

// ---------------------------------------------------------------------------
// REPLAY DIAGNOSTIC -- TEMPORARY, DELETE ONCE ANSWERED
//
// THE QUESTION: when rFactor 2 plays a replay loaded cold from its own replay
// browser, does ANY callback still reach a data-only plugin?
//
// What is already known: UpdateScoring does not. The game hands a plugin one
// scoring callback when the replay loads and then nothing at all, which is
// the entire reason .skrrec recordings exist. Shared memory is no escape
// either -- that plugin is fed by the same callback, so it goes stale with
// it. The REST API on port 5397 turned out to be a snapshot taken at replay
// load, not a feed. The only thing confirmed to keep running is the DXGI
// Present hook over in rF2SkrOverlay, and GraphicsInfoV02 carries no clock.
//
// What is NOT known, and what this measures: whether WantsToViewVehicle
// fires. It matters because CameraControlInfoV01 is the one place in the
// documented SDK carrying replay state -- mReplayActive, mReplayCommand, and
// mReplaySetTime/mReplaySeconds for seeking. If it fires during a replay, a
// timing screen can be driven from it and scrubbing can stay in sync. If it
// does not, nothing in the SDK can follow a replay.
//
// SAFETY: WantsToViewVehicle returns 0 (do nothing) unconditionally, so this
// observes and changes nothing -- no camera is moved and no replay command is
// ever issued.
//
// COST: the log is unbuffered (an fopen/write/fclose per line, see Log.h) and
// these callbacks run per frame at 140fps, so writing one line per call would
// itself wreck frametime. Hence: the first few calls, then a summary at most
// every 5 seconds.
// ---------------------------------------------------------------------------
namespace
{
    unsigned long long g_nViewVehicle = 0;   // WantsToViewVehicle calls
    unsigned long long g_nWantsTelem  = 0;   // WantsTelemetryUpdates calls
    unsigned long long g_nScoring     = 0;   // UpdateScoring calls
    unsigned long long g_nTelemetry   = 0;   // UpdateTelemetry calls
    bool      g_sawReplayActive = false;     // mReplayActive ever true
    float     g_lastReplaySeconds = -1.0f;   // last value handed to us
    ULONGLONG g_lastReport = 0;

    // WantsTelemetryUpdates is re-asked constantly by the game (see the note
    // on the override below), so it doubles as a heartbeat: if IT logs during
    // a replay but WantsToViewVehicle never does, that distinguishes "the
    // plugin is idle" from "this one callback is not wired up in replays".
    void ReportIfDue(const char* from)
    {
        const ULONGLONG now = GetTickCount64();
        if (g_lastReport != 0 && now - g_lastReport < 5000)
            return;
        g_lastReport = now;
        Log::Write("DIAG [%s] viewVehicle=%llu wantsTelem=%llu scoring=%llu "
                   "telemetry=%llu replayActiveSeen=%s lastReplaySeconds=%.3f",
                   from, g_nViewVehicle, g_nWantsTelem, g_nScoring, g_nTelemetry,
                   g_sawReplayActive ? "YES" : "no",
                   static_cast<double>(g_lastReplaySeconds));
    }
}

class SkrRecorderPlugin : public InternalsPluginV07
{
public:
    SkrRecorderPlugin() {}
    ~SkrRecorderPlugin() override {}

    void Startup(long version) override
    {
        Log::Init();
        Log::Write("SkrRecorderPlugin::Startup (game version %ld, recorder %s)",
                   version, SKRREC_VERSION);
        // DIAG -- so a diagnostic build is never mistaken for a normal one in
        // a log someone sends back later.
        Log::Write("DIAG replay-callback diagnostic build ACTIVE "
                   "(WantsToViewVehicle observes only, returns 0)");
        Config::Load();
    }

    void Shutdown() override
    {
        // Quitting the game straight out of a session must not lose the
        // race, so this closes and KEEPS whatever is open.
        Recorder::Shutdown();
        Log::Write("SkrRecorderPlugin::Shutdown");
    }

    void StartSession() override
    {
        Log::Write("SkrRecorderPlugin::StartSession");
        Recorder::StartSession();
    }

    void EndSession() override
    {
        Recorder::EndSession();
        Log::Write("SkrRecorderPlugin::EndSession");
    }

    // WITHOUT THIS THE PLUGIN RECORDS NOTHING AT ALL. The SDK defaults
    // WantsScoringUpdates to FALSE, so UpdateScoring below is simply never
    // called -- silently, with every other callback still firing, which
    // makes it look like the writer is broken rather than the subscription
    // missing. Caught exactly that way on the first test session.
    bool WantsScoringUpdates() override { return true; }

    void UpdateScoring(const ScoringInfoV01& info) override
    {
        ++g_nScoring;                                   // DIAG
        Recorder::OnScoring(info);
    }

    // DIAG -- see the REPLAY DIAGNOSTIC block above. Observes only: returning
    // 0 means "do nothing", so no camera or replay command is ever issued.
    unsigned char WantsToViewVehicle(CameraControlInfoV01& camControl) override
    {
        ++g_nViewVehicle;
        if (camControl.mReplayActive)
            g_sawReplayActive = true;
        g_lastReplaySeconds = camControl.mReplaySeconds;

        // First few in full -- if this callback fires at all, these lines are
        // the proof, and they show what the replay fields actually contain.
        if (g_nViewVehicle <= 5)
            Log::Write("DIAG WantsToViewVehicle #%llu replayActive=%d "
                       "mReplaySeconds=%.3f id=%ld camType=%ld",
                       g_nViewVehicle, camControl.mReplayActive ? 1 : 0,
                       static_cast<double>(camControl.mReplaySeconds),
                       camControl.mID, camControl.mCameraType);

        ReportIfDue("view");
        return 0;
    }

    // Telemetry scope: 1 = player car only, 2 = every vehicle.
    //
    // Widened ONLY for the tyre column. Compound lives in TelemInfoV01 and
    // scoring carries no tyre data whatsoever, so there is no cheaper way to
    // know what the rest of the field is running -- but it costs roughly
    // 3000 callbacks a second, which is why it is a switch rather than
    // always on. With it off this plugin asks for the player's car alone and
    // ignores that too.
    //
    // The game re-asks this constantly rather than once at startup, so it
    // genuinely follows the setting at runtime.
    long WantsTelemetryUpdates() override
    {
        ++g_nWantsTelem;                                // DIAG heartbeat
        ReportIfDue("telem");
        return (g_recorderConfig.enabled && g_recorderConfig.recordTyres) ? 2 : 1;
    }

    void UpdateTelemetry(const TelemInfoV01& info) override
    {
        ++g_nTelemetry;                                 // DIAG
        Recorder::OnTelemetry(info);
    }

    void Error(const char* const msg) override
    {
        Log::Write("SkrRecorderPlugin::Error from game: %s", msg ? msg : "(null)");
    }
};

//
// Plugin exports required by rFactor 2.
//

extern "C" __declspec(dllexport) const char* __cdecl GetPluginName()
{
    return "rF2SkrRecorder - records sessions for replay-screen playback";
}

extern "C" __declspec(dllexport) PluginObjectType __cdecl GetPluginType()
{
    return PO_INTERNALS;
}

extern "C" __declspec(dllexport) int __cdecl GetPluginVersion()
{
    return 7;
}

extern "C" __declspec(dllexport) PluginObject* __cdecl CreatePluginObject()
{
    return static_cast<PluginObject*>(new SkrRecorderPlugin());
}

extern "C" __declspec(dllexport) void __cdecl DestroyPluginObject(PluginObject* obj)
{
    delete static_cast<SkrRecorderPlugin*>(obj);
}
