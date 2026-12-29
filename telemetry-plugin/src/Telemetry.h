#pragma once

struct ScoringInfoV01;
struct TelemInfoV01;

// Writes one .skrtel file per stint (see TelFormat.h).
//
// A stint is the time between EnterRealtime (you are in the car) and
// ExitRealtime (you are back in the garage or menus). The file is opened
// lazily on the first telemetry sample, so getting in and straight back out
// leaves nothing behind, and a stint shorter than MinStintSeconds is deleted
// on close. Closing a kept stint beeps, like the MoTeC logger does.
//
// Nothing touches the disk while you drive: each callback appends the
// samples each channel needs (see TelFormat.h for the rate tiers) to memory,
// under MaxMemoryMB (recording stops there). Leaving the car hands the stint
// to a writer thread of its own, which compresses it, writes the file and
// beeps. Telemetry arrives at the physics callback rate, player car only.
#include <cstdint>

namespace Telemetry
{
    // Frames.cpp hands over a batch of frames: QPC times and, per frame,
    // the source's values in its channel order. Mapped to ET here.
    enum FrameSource : uint32_t { FramesPresentMon = 3, FramesCpu = 4 };
    void AddFrames(uint32_t source, const int64_t* qpc, const float* vals, uint32_t n);

    void LoadConfig();
    void EnterRealtime();
    void ExitRealtime();          // closes the stint and beeps
    void OnTelemetry(const TelemInfoV01& info);
    void OnScoring(const ScoringInfoV01& info);
    void Shutdown();
#ifdef SKRTEL_TEST
    void TestFeed(bool scoring, double et, const float* v);
#endif              // closes and keeps, no beep
}
