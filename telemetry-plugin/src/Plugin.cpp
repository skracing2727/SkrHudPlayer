// rF2 Internals Plugin entry point for the telemetry logger.
//
// A stand-in for rFactor 2's own MoTeC logger, which declares channels such
// as downforce, aero ride heights and tyre load but leaves them empty. This
// writes everything TelemInfoV01 carries for the player car instead.
//
// DRAWS NOTHING, and hooks nothing unless [Frames] Enabled=1 and CpuTime=1 in
// the ini (both off by default), so it coexists with overlays and
// rF2SkrRecorder and can be left enabled.
#include "InternalsPlugin.hpp"
#include "Log.h"
#include "Telemetry.h"
#include "Version.h"

class SkrTelemetryPlugin : public InternalsPluginV07
{
public:
    void Startup(long version) override
    {
        Log::Init();
        Log::Write("SkrTelemetryPlugin::Startup (game version %ld, plugin %s)",
                   version, SKRTEL_VERSION);
        Telemetry::LoadConfig();
    }

    void Shutdown() override
    {
        Telemetry::Shutdown();
        Log::Write("SkrTelemetryPlugin::Shutdown");
    }

    void EnterRealtime() override
    {
        Log::Write("EnterRealtime");
        Telemetry::EnterRealtime();
    }

    void ExitRealtime() override
    {
        Telemetry::ExitRealtime();
        Log::Write("ExitRealtime");
    }

    // The SDK defaults both subscriptions to off; without these nothing is
    // ever delivered.
    bool WantsScoringUpdates() override { return true; }
    long WantsTelemetryUpdates() override { return 1; }   // player car only

    void UpdateScoring(const ScoringInfoV01& info) override
    {
        Telemetry::OnScoring(info);
    }

    void UpdateTelemetry(const TelemInfoV01& info) override
    {
        Telemetry::OnTelemetry(info);
    }

    void Error(const char* const msg) override
    {
        Log::Write("SkrTelemetryPlugin::Error from game: %s", msg ? msg : "(null)");
    }
};

extern "C" __declspec(dllexport) const char* __cdecl GetPluginName()
{
    return "rF2SkrTelemetry - full player-car telemetry logger";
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
    return static_cast<PluginObject*>(new SkrTelemetryPlugin());
}

extern "C" __declspec(dllexport) void __cdecl DestroyPluginObject(PluginObject* obj)
{
    delete static_cast<SkrTelemetryPlugin*>(obj);
}
