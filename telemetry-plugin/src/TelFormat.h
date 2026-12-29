#pragma once
#include <cstdint>

// The on-disk format for a telemetry stint (.skrtel).
//
// WHY THIS EXISTS: rFactor 2's own MoTeC logger declares 97 channels but
// leaves about 25 of them constant -- downforce, drag, aero ride heights,
// wing height, tyre load, lateral force, slide. Every one of those IS handed
// to a plugin in TelemInfoV01 each physics tick, so this plugin simply
// writes down what the game gives it.
//
// SELF-DESCRIBING. Unlike .skrrec, a file does not depend on a struct layout
// shared between writer and reader. It opens with a CHANNELS record naming
// every column (name, unit), and each SAMPLE record is then one double ET
// followed by one float per column, in that order. A reader builds its
// table from the CHANNELS record, so adding a channel to the plugin never
// invalidates an old file or an old reader -- the reader just sees one more
// named column, or one fewer.
//
// Two groups of columns: TELEMETRY (every physics callback, player car) and
// SCORING (about 5Hz, player car: lap distance, place, lap times). Lap
// distance only exists in scoring, so the reader fuses the two -- the plugin
// stays a dumb, cheap writer and all the cleverness lives where it can be
// changed without rebuilding a DLL.
//
// One file per STINT, from getting in the car to getting out. A race restarted
// in between (the session clock goes back) starts a new file.
//
// VERSION 2 (this plugin writes it; readers still accept version 1).
// Version 1 wrote a SAMPLE record per physics tick: every channel, raw
// floats, ~660 bytes a tick. Version 2 keeps the stint in memory and writes
// the file once, when you leave the car: one COLUMN record per channel,
// holding only the samples that channel needs --
//   fast       every tick (G, forces, suspension, tyre surface temps...)
//   medium     MediumHz (speed, position, drag, brake temps)
//   slow       SlowHz (carcass/layer temps, oil, water, wear, fuel)
//   per frame  groups Frames and CpuTime: one sample per frame drawn, at
//              that frame's own time on the ET clock
//   on change  only when the value changes (gear, lap, pedals, flags) --
//              exact: rF2 itself only updates the pedals ~25 times a second
// -- non-exact columns rounded to a power-of-two step by unit, byte-
// shuffled and compressed with Windows' Xpress-Huffman (cabinet.dll). A
// 33-minute race went from 130 MB to 25 MB.
//
// Little-endian, packed. Records are tagged with their payload length so a
// reader skips types it does not know.
namespace SkrTel
{
    const uint32_t kVersion = 2;
    inline const char* Magic() { return "SKRTEL\0\0"; }

    enum RecordType : uint32_t
    {
        RecChannels = 1,   // ChannelsHeader, then count x ChannelDef
        RecSample   = 2,   // uint32 group, double et, then count x float
        RecEnd      = 3,   // clean close; absent if the game died mid-stint
        RecColumn   = 4,   // ColumnHeader, then packedBytes of compressed data
    };

    // Column raw data (before shuffling and compression):
    //   channel == kEtColumn: count doubles, the group's sample times.
    //   otherwise: count uint32 deltas of the sample index (into the
    //   group's time column), then count floats.
    // Shuffled = byte 0 of every element, then byte 1..., element size 8
    // for the ET column and 4 otherwise.
    const uint32_t kEtColumn = 0xFFFFFFFFu;
    const uint32_t kColumnStep = 1;     // flags: hold between points (on change)

    enum Group : uint32_t
    {
        GroupTelemetry = 1,
        GroupScoring   = 2,
        // Every frame rF2 draws (Frames.cpp), each with its own time:
        GroupFrames    = 3,   // PresentMon: frame time, GPU busy/wait, latency...
        GroupCpuTime   = 4,   // render-thread CPU time per frame (own Present hook)
    };

#pragma pack(push, 1)
    struct FileHeader
    {
        char     magic[8];
        uint32_t version;
        uint32_t headerBytes;
        char     trackName[64];
        char     vehicleName[64];
        char     driverName[32];
        int32_t  session;          // rF2 session id, -1 if not yet known
        int32_t  reserved0;
        int64_t  startUnixTime;
        char     pluginVersion[16];
        uint32_t reserved[10];
    };

    struct RecordHeader
    {
        uint32_t type;
        uint32_t bytes;
    };

    struct ChannelsHeader
    {
        uint32_t group;
        uint32_t count;
    };

    struct ChannelDef
    {
        char name[32];
        char unit[12];
    };

    struct ColumnHeader
    {
        uint32_t group;
        uint32_t channel;
        uint32_t count;
        uint32_t rawBytes;
        uint32_t packedBytes;
        uint32_t flags;
    };
#pragma pack(pop)

    static_assert(sizeof(FileHeader) == 248, "FileHeader size changed");
    static_assert(sizeof(ChannelDef) == 44, "ChannelDef size changed");
    static_assert(sizeof(ColumnHeader) == 24, "ColumnHeader size changed");
}
