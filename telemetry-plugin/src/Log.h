#pragma once

// Minimal file logger, written beside the game exe as rF2SkrTelemetry.log.
//
// Unbuffered, unlike the overlay's version of this. The overlay buffers
// because it logs from many event sites while actually driving, where an
// fopen/write/fclose per call was a measured source of frametime spikes.
// This plugin logs a handful of lines per session -- startup, config, the
// file it opened, the file it closed -- so there is nothing to buffer and
// buffering would only risk losing the last line before a crash, which is
// exactly the line worth having.
namespace Log
{
    void Init();
    void Write(const char* fmt, ...);
}
