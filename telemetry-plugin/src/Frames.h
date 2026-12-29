#pragma once
#include <cstdint>

// OFF unless [Frames] Enabled=1 in the ini: nothing below then runs.
//
// Every frame rF2 draws, recorded alongside the telemetry (see TelFormat.h,
// groups Frames and CpuTime). Two sources, read on a thread of this
// plugin's own, ~10 times a second -- nothing runs on the game's threads:
//
//  * PresentMon (Intel, installed with its service): per frame, frame time,
//    GPU busy / wait, display latency, dropped -- from Windows' own graphics
//    event tracing, the same data CapFrameX/FrameView/RTSS use. No admin
//    needed: the PresentMon service does the tracing.
//
//  * A Present hook of this plugin's own: per frame, the render thread's
//    real CPU time, excluding time inside Present (two cycle-counter reads
//    on the render thread, nothing else). Under an
//    RTSS cap PresentMon's CPU busy includes the limiter's wait, so this is
//    the CPU figure that means "how long rF2 worked on the frame".
//
// Either source missing just means its channels are absent from the file.
namespace Frames
{
    void LoadConfig(const char* ini);
    void Start();       // EnterRealtime
    void Stop();        // ExitRealtime / Shutdown: joins the thread
}
