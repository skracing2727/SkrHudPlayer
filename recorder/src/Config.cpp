#include "Config.h"
#include "Log.h"
#include <Windows.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>

RecorderConfig g_recorderConfig;

namespace
{
    char s_iniPath[MAX_PATH] = {};

    // Written out in full when no INI exists, so the file documents itself.
    // New keys go at the END of their section: an INI is edited by hand, and
    // a key that moves is a key someone loses track of.
    const char* kDefaultIni =
    "; rF2SkrRecorder settings.\n"
    ";\n"
    "; Records a session to disk so the SkrOverlay replay screen can be driven\n"
    "; from the recording later. This plugin draws nothing and hooks nothing,\n"
    "; so it is safe to leave enabled alongside the overlay.\n"
    ";\n"
    "; WHY IT EXISTS: a replay loaded cold from rFactor 2's own replay browser\n"
    "; hands a plugin one scoring callback and then nothing at all, so there is\n"
    "; no live data to draw a timing screen from. Capturing it while the race\n"
    "; is actually running is the way round that.\n"
    "\n"
    "[Recorder]\n"
    "; Master switch.\n"
    "Enabled=1\n"
    "; Where recordings go. Blank means the default, which is\n"
    ";   <rFactor 2>\\UserData\\Log\\SkrRecordings\\\n"
    "; A trailing backslash is added if you leave it off, and missing folders\n"
    "; are created. Avoid anywhere that needs elevation to write to.\n"
    "OutputFolder=\n"
    "; Sessions shorter than this many seconds are deleted when they end, so\n"
    "; bouncing through the menus does not leave a folder full of stubs.\n"
    "; Quitting the game mid-session ignores this and keeps the file.\n"
    "MinSessionSeconds=30\n"
    "; Thins frames out. 0 records every scoring tick (about 5 per second),\n"
    "; which is what playback wants. 0.5 roughly halves the file size at the\n"
    "; cost of coarser gap movement.\n"
    "MinIntervalSeconds=0\n"
    "; Seconds between disk flushes. Lower loses less in a crash; higher\n"
    "; touches the disk less often while driving.\n"
    "FlushSeconds=10\n"
    "; Tyre compounds come from TELEMETRY rather than scoring, so recording\n"
    "; them means asking the game for all-vehicle telemetry -- about 3000\n"
    "; callbacks a second across the field. The work done per call is an ID\n"
    "; lookup and a string compare, and a record is written only when a\n"
    "; compound actually changes.\n"
    "RecordTyres=1\n"
    ;

    float ReadFloat(const char* section, const char* key, float def)
    {
        char buf[64];
        char defStr[64];
        sprintf_s(defStr, "%g", def);
        GetPrivateProfileStringA(section, key, defStr, buf, sizeof(buf), s_iniPath);
        return static_cast<float>(atof(buf));
    }

    bool ReadBool(const char* section, const char* key, bool def)
    {
        return GetPrivateProfileIntA(section, key, def ? 1 : 0, s_iniPath) != 0;
    }

    // Free text. Leaves the caller's buffer -- still holding the compiled-in
    // default -- untouched when the key is absent or blank.
    void ReadString(const char* section, const char* key, char* buf, unsigned int bufSize)
    {
        char tmp[512];
        GetPrivateProfileStringA(section, key, "", tmp, sizeof(tmp), s_iniPath);
        if (tmp[0])
            strncpy_s(buf, bufSize, tmp, _TRUNCATE);
    }
}

void Config::Load()
{
    RecorderConfig& c = g_recorderConfig;

    // The INI sits beside this DLL. GetModuleHandleEx on the address of a
    // function in this very module finds it without needing a DllMain.
    HMODULE self = nullptr;
    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                       GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCSTR>(&Config::Load), &self);

    char dllPath[MAX_PATH] = {};
    GetModuleFileNameA(self, dllPath, MAX_PATH);

    strcpy_s(s_iniPath, dllPath);
    char* slash = strrchr(s_iniPath, '\\');
    if (slash)
        *(slash + 1) = '\0';
    strcat_s(s_iniPath, "rF2SkrRecorder.ini");

    // The DEFAULT output folder, derived from the DLL's own path:
    //   <rF2>/Bin64/Plugins/rF2SkrRecorder.dll
    //   -> <rF2>/UserData/Log/SkrRecordings
    // Under UserData rather than beside the DLL because Program Files needs
    // elevation to write to on a default Steam install, and a recorder that
    // silently fails to save is worse than one that refuses to start.
    char root[MAX_PATH] = {};
    strcpy_s(root, dllPath);
    for (int i = 0; i < 3; ++i)   // strip the filename, then Plugins, then Bin64
    {
        char* s = strrchr(root, '\\');
        if (!s)
            break;
        *s = '\0';
    }
    sprintf_s(c.outputFolder, "%s\\UserData\\Log\\SkrRecordings\\", root);

    if (GetFileAttributesA(s_iniPath) == INVALID_FILE_ATTRIBUTES)
    {
        FILE* f = nullptr;
        if (fopen_s(&f, s_iniPath, "w") == 0 && f)
        {
            fputs(kDefaultIni, f);
            fclose(f);
            Log::Write("Config: wrote default INI to %s", s_iniPath);
        }
        else
        {
            Log::Write("Config: could NOT write %s -- using built-in defaults", s_iniPath);
        }
    }

    c.enabled = ReadBool("Recorder", "Enabled", c.enabled);
    ReadString("Recorder", "OutputFolder", c.outputFolder, sizeof(c.outputFolder));
    c.minSessionSeconds = ReadFloat("Recorder", "MinSessionSeconds", c.minSessionSeconds);
    c.minIntervalSeconds = ReadFloat("Recorder", "MinIntervalSeconds", c.minIntervalSeconds);
    c.flushSeconds = ReadFloat("Recorder", "FlushSeconds", c.flushSeconds);
    c.recordTyres = ReadBool("Recorder", "RecordTyres", c.recordTyres);

    // Every path here is built by concatenation, so the trailing separator is
    // guaranteed once rather than checked at each use.
    const size_t len = strlen(c.outputFolder);
    if (len > 0 && len + 2 < sizeof(c.outputFolder) &&
        c.outputFolder[len - 1] != '\\' && c.outputFolder[len - 1] != '/')
    {
        c.outputFolder[len] = '\\';
        c.outputFolder[len + 1] = '\0';
    }

    // A flush interval of zero would flush every single frame, which is the
    // disk-thrash this setting exists to avoid; clamp rather than obey it.
    if (c.flushSeconds < 1.0f)
        c.flushSeconds = 1.0f;
    if (c.minIntervalSeconds < 0.0f)
        c.minIntervalSeconds = 0.0f;
    if (c.minSessionSeconds < 0.0f)
        c.minSessionSeconds = 0.0f;

    Log::Write("Config: enabled=%d tyres=%d minSession=%.0fs interval=%.2fs flush=%.0fs",
               c.enabled ? 1 : 0, c.recordTyres ? 1 : 0,
               c.minSessionSeconds, c.minIntervalSeconds, c.flushSeconds);
    Log::Write("Config: recordings go to %s", c.outputFolder);
}
