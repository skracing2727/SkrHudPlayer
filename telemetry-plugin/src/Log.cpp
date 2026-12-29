#include "Log.h"
#include <Windows.h>
#include <cstdio>
#include <cstdarg>
#include <cstring>

namespace
{
    char g_logPath[MAX_PATH] = {};
    CRITICAL_SECTION g_lock;
    bool g_ready = false;
}

void Log::Init()
{
    if (g_ready)
        return;

    InitializeCriticalSection(&g_lock);

    // Beside the game exe (Bin64), which is always writable enough for a
    // text file even where Plugins is not.
    GetModuleFileNameA(nullptr, g_logPath, MAX_PATH);
    char* lastSlash = strrchr(g_logPath, '\\');
    if (lastSlash)
        *(lastSlash + 1) = '\0';
    strcat_s(g_logPath, MAX_PATH, "rF2SkrTelemetry.log");

    // Keep ONE previous generation. The log is otherwise wiped on every game
    // start, which loses exactly the run you wanted to read whenever a
    // problem shows up once and you restart to try again. A failed move is
    // ignored -- a missing backup must never stop the real log opening.
    char prevPath[MAX_PATH];
    strcpy_s(prevPath, MAX_PATH, g_logPath);
    char* dot = strrchr(prevPath, '.');
    if (dot)
        *dot = '\0';
    strcat_s(prevPath, MAX_PATH, ".prev.log");
    MoveFileExA(g_logPath, prevPath, MOVEFILE_REPLACE_EXISTING);

    FILE* f = nullptr;
    if (fopen_s(&f, g_logPath, "w") == 0 && f)
    {
        fputs("=== rF2SkrTelemetry log ===\n", f);
        fclose(f);
    }

    g_ready = true;
}

void Log::Write(const char* fmt, ...)
{
    if (!g_ready)
        return;

    SYSTEMTIME st;
    GetLocalTime(&st);
    char line[1024];
    int prefixLen = sprintf_s(line, "[%02d:%02d:%02d.%03d] ",
                              st.wHour, st.wMinute, st.wSecond, st.wMilliseconds);
    if (prefixLen < 0)
        prefixLen = 0;

    va_list args;
    va_start(args, fmt);
    _vsnprintf_s(line + prefixLen, sizeof(line) - prefixLen, _TRUNCATE, fmt, args);   // too long: cut, not a crash
    va_end(args);

    EnterCriticalSection(&g_lock);
    FILE* f = nullptr;
    if (fopen_s(&f, g_logPath, "a") == 0 && f)
    {
        fputs(line, f);
        fputc('\n', f);
        fclose(f);
    }
    LeaveCriticalSection(&g_lock);
}
