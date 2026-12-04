#pragma once

// Settings, read once at Startup from rF2SkrRecorder.ini next to the DLL.
// Written out in full with explanatory comments if the file is absent, so
// the INI documents itself rather than needing a separate readme.
//
// DELIBERATELY SMALL. The overlay's Config is a couple of thousand lines
// because it tunes a whole HUD; this plugin does one thing, and the settings
// are only the handful that decide where files go and how much they cost.
struct RecorderConfig
{
    // Master switch. Turned off in memory too if the first file fails to
    // open, so a broken folder does not retry 5 times a second all session.
    bool enabled = true;

    // Where recordings go. Absolute, and ALWAYS ends in a backslash.
    // Defaults to <rFactor 2>\UserData\Log\SkrRecordings\ -- under UserData
    // rather than beside the DLL because Program Files needs elevation to
    // write to on a default Steam install, and a recorder that silently
    // fails to save is worse than one that refuses to start.
    char outputFolder[512] = {};

    // Sessions shorter than this are deleted when they end. Bouncing through
    // the menus fires StartSession for things that are not races, and a
    // folder full of 5-second stubs makes the real recordings hard to find.
    // Quitting the game mid-session ignores this and keeps the file.
    float minSessionSeconds = 30.0f;

    // Thins the frames out. 0 records every scoring tick (~5Hz), which is
    // what playback wants. 0.5 halves the file for a long endurance race at
    // the cost of coarser gap movement.
    float minIntervalSeconds = 0.0f;

    // Seconds between flushes to disk. A crash should cost seconds of
    // recording, not the race -- but flushing every frame means touching the
    // disk 5 times a second for hours, which is exactly the sort of thing
    // that turns up as a Plugin spike in a frametime capture.
    float flushSeconds = 10.0f;

    // Tyre compounds. These live in TELEMETRY, not scoring, so recording
    // them means asking the game for all-vehicle telemetry: ~3000 callbacks
    // a second across the field. The per-call cost here is an ID lookup and
    // a string compare, and a record is only written when a compound
    // actually changes -- but if you would rather not pay it at all, this
    // is the switch.
    bool recordTyres = true;
};

extern RecorderConfig g_recorderConfig;

namespace Config
{
    // Resolves the INI path beside the DLL, writes the default file if none
    // exists, then reads every value. Called once from Startup.
    void Load();
}
