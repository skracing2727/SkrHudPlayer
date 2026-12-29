#include "Frames.h"
#include "Telemetry.h"
#include "Log.h"
#include <Windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <vector>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "advapi32.lib")

namespace
{
    // ---- PresentMon 2 API (PresentMonAPI.h, loaded at run time) -------------
    // Only what is used here, so the plugin builds and runs without the SDK:
    // no PresentMon installed simply means no frame channels.
    struct PmQueryElement
    {
        int metric, stat;
        uint32_t deviceId, arrayIndex;
        uint64_t dataOffset, dataSize;
    };
    typedef void* PmSession;
    typedef void* PmFrameQuery;
    typedef int (*PmOpenSession)(PmSession*);
    typedef int (*PmCloseSession)(PmSession);
    typedef int (*PmStartTracking)(PmSession, uint32_t);
    typedef int (*PmStopTracking)(PmSession, uint32_t);
    typedef int (*PmSetEtwFlush)(PmSession, uint32_t);
    typedef int (*PmRegisterFrameQuery)(PmSession, PmFrameQuery*, PmQueryElement*, uint64_t, uint32_t*);
    typedef int (*PmConsumeFrames)(PmFrameQuery, uint32_t, uint8_t*, uint32_t*);
    typedef int (*PmFreeFrameQuery)(PmFrameQuery);

    // PM_METRIC values (enum order in PresentMonAPI.h, API 3.x).
    enum
    {
        PM_CPU_START_QPC = 7, PM_CPU_FRAME_TIME = 8, PM_CPU_BUSY = 9, PM_CPU_WAIT = 10,
        PM_GPU_TIME = 13, PM_GPU_BUSY = 14, PM_GPU_WAIT = 15, PM_DROPPED = 16,
        PM_DISPLAYED_TIME = 17, PM_DISPLAY_LATENCY = 24,
    };
    // Recorded per frame, in this order (Telemetry.cpp names them: kFrameNames).
    const int kPmMetrics[] = { PM_CPU_FRAME_TIME, PM_CPU_BUSY, PM_CPU_WAIT, PM_GPU_BUSY, PM_GPU_WAIT,
                               PM_GPU_TIME, PM_DISPLAY_LATENCY, PM_DISPLAYED_TIME, PM_DROPPED };
    const uint32_t kPmCount = sizeof(kPmMetrics) / sizeof(kPmMetrics[0]);

    struct
    {
        bool enabled = false;      // both only when the ini says so
        bool cpuHook = false;
        char presentMonDll[MAX_PATH] = {};
        int pollMs = 100;
    } g_cfg;

    HANDLE g_thread = nullptr;
    HANDLE g_stop = nullptr;

    class PresentMonSource
    {
    public:
        bool Open()
        {
            const char* tryPaths[] = {
                g_cfg.presentMonDll,
                "C:\\Program Files\\Intel\\PresentMon\\SDK\\PresentMonAPI2Loader.dll",
                "C:\\Program Files\\Intel\\PresentMon\\PresentMonApplication\\PresentMonAPI2Loader.dll",
            };
            for (const char* p : tryPaths)
                if (p[0] && (dll_ = LoadLibraryExA(p, nullptr, LOAD_WITH_ALTERED_SEARCH_PATH)) != nullptr)
                {
                    Log::Write("frames: PresentMon loader %s", p);
                    break;
                }
            if (!dll_)
            {
                Log::Write("frames: PresentMon not found (install Intel PresentMon) -- no GPU frame data");
                return false;
            }
#define GET(var, type, name) var = reinterpret_cast<type>(GetProcAddress(dll_, name)); if (!var) { Log::Write("frames: %s missing in the PresentMon loader", name); return false; }
            GET(open_, PmOpenSession, "pmOpenSession");
            GET(close_, PmCloseSession, "pmCloseSession");
            GET(start_, PmStartTracking, "pmStartTrackingProcess");
            GET(stop_, PmStopTracking, "pmStopTrackingProcess");
            GET(register_, PmRegisterFrameQuery, "pmRegisterFrameQuery");
            GET(consume_, PmConsumeFrames, "pmConsumeFrames");
            GET(free_, PmFreeFrameQuery, "pmFreeFrameQuery");
            flush_ = reinterpret_cast<PmSetEtwFlush>(GetProcAddress(dll_, "pmSetEtwFlushPeriod"));
            flushFrames_ = reinterpret_cast<PmStopTracking>(GetProcAddress(dll_, "pmFlushFrames"));
#undef GET
            int st = open_(&session_);
            if (st != 0)
            {
                Log::Write("frames: PresentMon service not reachable (status %d) -- is 'PresentMonSharedService' running?", st);
                session_ = nullptr;
                return false;
            }
            if (flush_)
                flush_(session_, 50);
            pid_ = GetCurrentProcessId();
#ifdef SKRTEL_TEST
            // Harness: watch another process that is drawing.
            char pidText[32];
            if (GetEnvironmentVariableA("SKRTEL_TEST_PID", pidText, sizeof(pidText)))
                pid_ = static_cast<uint32_t>(atoi(pidText));
#endif
            st = start_(session_, pid_);
            if (st != 0 && st != 7 /* already tracking */)
            {
                Log::Write("frames: PresentMon could not track rF2 (status %d)", st);
                return false;
            }
            tracking_ = true;
            elements_.resize(1 + kPmCount);
            elements_[0] = { PM_CPU_START_QPC, 0, 0, 0, 0, 0 };
            for (uint32_t i = 0; i < kPmCount; ++i)
                elements_[1 + i] = { kPmMetrics[i], 0, 0, 0, 0, 0 };
            st = register_(session_, &query_, elements_.data(), elements_.size(), &blobSize_);
            if (st != 0 || !blobSize_)
            {
                Log::Write("frames: PresentMon frame query refused (status %d)", st);
                query_ = nullptr;
                return false;
            }
            blobs_.resize(static_cast<size_t>(blobSize_) * kBatch);
            Log::Write("frames: PresentMon tracking rF2 (pid %lu), %u bytes per frame", pid_, blobSize_);
            return true;
        }

        // Every frame PresentMon has for rF2 since the last call.
        void Drain(std::vector<int64_t>& qpc, std::vector<float>& vals)
        {
            if (!query_)
                return;
            for (int round = 0; round < 64; ++round)
            {
                uint32_t n = kBatch;
                if (consume_(query_, pid_, blobs_.data(), &n) != 0 || n == 0)
                    return;
                for (uint32_t f = 0; f < n; ++f)
                {
                    const uint8_t* b = blobs_.data() + static_cast<size_t>(f) * blobSize_;
                    uint64_t q = 0;
                    memcpy(&q, b + elements_[0].dataOffset, 8);
                    qpc.push_back(static_cast<int64_t>(q));
                    for (uint32_t i = 0; i < kPmCount; ++i)
                    {
                        const PmQueryElement& e = elements_[1 + i];
                        float v;
                        if (e.dataSize == 8)
                        {
                            double d;
                            memcpy(&d, b + e.dataOffset, 8);
                            v = static_cast<float>(d);
                        }
                        else
                            v = b[e.dataOffset] ? 1.0f : 0.0f;    // bool (dropped)
                        vals.push_back(v);
                    }
                }
                if (n < kBatch)
                    return;
            }
        }

        // Asks the service to hand over whatever it still holds for rF2.
        bool Flush()
        {
            return flushFrames_ && session_ && flushFrames_(session_, pid_) == 0;
        }

        void Close()
        {
            if (query_) free_(query_);
            if (tracking_ && session_) stop_(session_, pid_);
            if (session_) close_(session_);
            query_ = nullptr;
            session_ = nullptr;
            tracking_ = false;
            if (dll_) FreeLibrary(dll_);
            dll_ = nullptr;
        }

    private:
        static const uint32_t kBatch = 512;
        HMODULE dll_ = nullptr;
        PmOpenSession open_ = nullptr;
        PmCloseSession close_ = nullptr;
        PmStartTracking start_ = nullptr;
        PmStopTracking stop_ = nullptr;
        PmSetEtwFlush flush_ = nullptr;
        PmStopTracking flushFrames_ = nullptr;     // pmFlushFrames: same signature
        PmRegisterFrameQuery register_ = nullptr;
        PmConsumeFrames consume_ = nullptr;
        PmFreeFrameQuery free_ = nullptr;
        PmSession session_ = nullptr;
        PmFrameQuery query_ = nullptr;
        bool tracking_ = false;
        uint32_t pid_ = 0;
        uint32_t blobSize_ = 0;
        std::vector<PmQueryElement> elements_;
        std::vector<uint8_t> blobs_;
    };

    // ---- CPU time per frame, measured here (no other plugin needed) ---------
    //
    // PresentMon's "CPU busy" runs from one Present() to the next, so under an
    // RTSS (or any in-Present) frame cap it includes the limiter's wait. The
    // true figure is the render thread's own work: this hooks
    // IDXGISwapChain::Present and counts the hardware cycles the calling
    // thread burns BETWEEN Present calls (QueryThreadCycleTime -- immune to
    // the 15.6 ms scheduler tick; excludes time asleep and everything inside
    // Present: limiter wait, driver, and any overlay hooked before us).
    //
    // Coexisting with other Present hooks (rF2SkrOverlay, RTSS...): the vtable
    // slot is patched once and never put back -- another hook may have
    // chained onto ours, and restoring would cut it off or leave it calling
    // freed code. Instead the DLL pins itself in memory and the hook just
    // passes straight through when not recording.
    typedef HRESULT(STDMETHODCALLTYPE* PresentFn)(IDXGISwapChain*, UINT, UINT);
    PresentFn g_origPresent = nullptr;
    volatile LONG g_measure = 0;
    double g_cyclesPerMs = 0.0;

    // Single-writer ring (the render thread), read by the worker.
    const uint32_t kRingCap = 8192;                   // power of two: ~55 s at 144 fps
    struct CpuEntry { int64_t qpc; float ms; };
    CpuEntry g_ring[kRingCap];
    volatile LONG64 g_ringCount = 0;

    DWORD g_renderTid = 0;
    ULONGLONG g_lastAfterCycles = 0;

    HRESULT STDMETHODCALLTYPE HookedPresent(IDXGISwapChain* sc, UINT sync, UINT flags)
    {
        if (!g_measure)
        {
            g_renderTid = 0;
            return g_origPresent(sc, sync, flags);
        }
        ULONGLONG before = 0, after = 0;
        QueryThreadCycleTime(GetCurrentThread(), &before);
        const HRESULT hr = g_origPresent(sc, sync, flags);
        QueryThreadCycleTime(GetCurrentThread(), &after);
        LARGE_INTEGER now;
        QueryPerformanceCounter(&now);

        const DWORD tid = GetCurrentThreadId();
        if (tid == g_renderTid && before >= g_lastAfterCycles)
        {
            const double ms = static_cast<double>(before - g_lastAfterCycles) / g_cyclesPerMs;
            if (ms < 2000.0)
            {
                const LONG64 k = g_ringCount;
                CpuEntry& e = g_ring[static_cast<uint32_t>(k) & (kRingCap - 1)];
                e.qpc = now.QuadPart;
                e.ms = static_cast<float>(ms);
                InterlockedExchange64(&g_ringCount, k + 1);
            }
        }
        g_renderTid = tid;                            // a new thread starts a fresh interval
        g_lastAfterCycles = after;
        return hr;
    }

    // QueryThreadCycleTime counts at the invariant TSC rate, i.e. the CPU's
    // nominal clock -- the registry's ~MHz converts it whatever the turbo state.
    bool CalibrateCycles()
    {
        HKEY key;
        DWORD mhz = 0, size = sizeof(mhz);
        if (RegOpenKeyExA(HKEY_LOCAL_MACHINE, "HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0",
                          0, KEY_READ, &key) == ERROR_SUCCESS)
        {
            RegQueryValueExA(key, "~MHz", nullptr, nullptr, reinterpret_cast<LPBYTE>(&mhz), &size);
            RegCloseKey(key);
        }
        if (mhz)
        {
            g_cyclesPerMs = mhz * 1000.0;
            return true;
        }
        LARGE_INTEGER f, t0, t1;
        ULONGLONG c0 = 0, c1 = 0;
        QueryPerformanceFrequency(&f);
        QueryThreadCycleTime(GetCurrentThread(), &c0);
        QueryPerformanceCounter(&t0);
        for (;;)                                      // spin: sleeping would not count cycles
        {
            QueryPerformanceCounter(&t1);
            if ((t1.QuadPart - t0.QuadPart) * 1000 >= f.QuadPart * 30)
                break;
        }
        QueryThreadCycleTime(GetCurrentThread(), &c1);
        const double ms = (t1.QuadPart - t0.QuadPart) * 1000.0 / f.QuadPart;
        g_cyclesPerMs = (c1 - c0) / ms;
        return g_cyclesPerMs > 1.0;
    }

    // The swapchain vtable lives in the DXGI runtime: read it from a throwaway
    // device + swapchain and patch the Present slot once.
    bool InstallPresentHook()
    {
        if (g_origPresent)
            return true;
        if (!CalibrateCycles())
        {
            Log::Write("frames: could not calibrate the CPU cycle counter -- no CPU time");
            return false;
        }
        WNDCLASSEXA wc = {};
        wc.cbSize = sizeof(wc);
        wc.lpfnWndProc = DefWindowProcA;
        wc.hInstance = GetModuleHandleA(nullptr);
        wc.lpszClassName = "SkrTelemetryProbe";
        RegisterClassExA(&wc);
        HWND wnd = CreateWindowExA(0, wc.lpszClassName, "probe", WS_OVERLAPPEDWINDOW,
                                   0, 0, 64, 64, nullptr, nullptr, wc.hInstance, nullptr);
        if (!wnd)
            return false;
        DXGI_SWAP_CHAIN_DESC d = {};
        d.BufferCount = 1;
        d.BufferDesc.Width = d.BufferDesc.Height = 64;
        d.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
        d.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        d.OutputWindow = wnd;
        d.SampleDesc.Count = 1;
        d.Windowed = TRUE;
        ID3D11Device* dev = nullptr;
        ID3D11DeviceContext* ctx = nullptr;
        IDXGISwapChain* sc = nullptr;
        D3D_FEATURE_LEVEL fl = D3D_FEATURE_LEVEL_11_0;
        bool ok = false;
        if (SUCCEEDED(D3D11CreateDeviceAndSwapChain(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0,
                                                    &fl, 1, D3D11_SDK_VERSION, &d, &sc, &dev,
                                                    nullptr, &ctx)) && sc)
        {
            void** vt = *reinterpret_cast<void***>(sc);
            DWORD old;
            if (VirtualProtect(&vt[8], sizeof(void*), PAGE_READWRITE, &old))
            {
                g_origPresent = reinterpret_cast<PresentFn>(vt[8]);
                vt[8] = reinterpret_cast<void*>(&HookedPresent);
                VirtualProtect(&vt[8], sizeof(void*), old, &old);
                ok = true;
            }
        }
        if (sc) sc->Release();
        if (ctx) ctx->Release();
        if (dev) dev->Release();
        DestroyWindow(wnd);
        UnregisterClassA(wc.lpszClassName, wc.hInstance);
        if (!ok)
        {
            Log::Write("frames: could not hook Present -- no CPU time");
            return false;
        }
        // Never unload: the patched slot (or a hook chained after ours) keeps
        // calling into this DLL until rF2 exits.
        HMODULE self;
        GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_PIN,
                           reinterpret_cast<LPCSTR>(&HookedPresent), &self);
        Log::Write("frames: Present hooked for CPU time (%.0f cycles/ms)", g_cyclesPerMs);
        return true;
    }

    class CpuReader
    {
    public:
        void Drain(std::vector<int64_t>& qpc, std::vector<float>& vals)
        {
            const LONG64 end = g_ringCount;
            if (next_ < 0 || end < next_)
                next_ = end;
            LONG64 from = next_;
            if (end - from > kRingCap)
                from = end - kRingCap;                    // lapped: older frames are gone
            const size_t start = qpc.size();
            for (LONG64 i = from; i < end; ++i)
            {
                const CpuEntry& e = g_ring[static_cast<uint32_t>(i) & (kRingCap - 1)];
                qpc.push_back(e.qpc);
                vals.push_back(e.ms);
            }
            // Anything the render thread may have overwritten while we copied.
            const LONG64 safeFrom = g_ringCount - kRingCap + 1;
            if (from < safeFrom)
            {
                const size_t drop = static_cast<size_t>(min(safeFrom - from, end - from));
                qpc.erase(qpc.begin() + start, qpc.begin() + start + drop);
                vals.erase(vals.begin() + start, vals.begin() + start + drop);
            }
            next_ = end;
        }

    private:
        LONG64 next_ = -1;
    };

    DWORD WINAPI Worker(LPVOID)
    {
        PresentMonSource pm;
        const bool havePm = pm.Open();
        CpuReader cpu;
        std::vector<int64_t> q;
        std::vector<float> v;
        for (bool last = false; !last;)
        {
            if (WaitForSingleObject(g_stop, g_cfg.pollMs) != WAIT_TIMEOUT)
            {
                // Leaving the car: PresentMon hands frames over a little
                // late, so give the last ones a moment, then one final pass.
                last = true;
                Sleep(250);
                if (havePm && pm.Flush())
                    Sleep(50);
            }
            if (havePm)
            {
                q.clear();
                v.clear();
                pm.Drain(q, v);
                if (!q.empty())
                    Telemetry::AddFrames(Telemetry::FramesPresentMon, q.data(), v.data(),
                                         static_cast<uint32_t>(q.size()));
            }
            q.clear();
            v.clear();
            cpu.Drain(q, v);
            if (!q.empty())
                Telemetry::AddFrames(Telemetry::FramesCpu, q.data(), v.data(),
                                     static_cast<uint32_t>(q.size()));
        }
        pm.Close();
        return 0;
    }
}

void Frames::LoadConfig(const char* ini)
{
    g_cfg.enabled = GetPrivateProfileIntA("Frames", "Enabled", 0, ini) != 0;
    g_cfg.cpuHook = GetPrivateProfileIntA("Frames", "CpuTime", 0, ini) != 0;
    GetPrivateProfileStringA("Frames", "PresentMonDll", "", g_cfg.presentMonDll,
                             sizeof(g_cfg.presentMonDll), ini);
    g_cfg.pollMs = GetPrivateProfileIntA("Frames", "PollMs", 100, ini);
    if (g_cfg.pollMs < 20) g_cfg.pollMs = 20;
    if (g_cfg.pollMs > 1000) g_cfg.pollMs = 1000;
    Log::Write("frames config: enabled=%d cpuTime=%d poll=%dms", g_cfg.enabled, g_cfg.cpuHook,
               g_cfg.pollMs);
}

void Frames::Start()
{
    if (!g_cfg.enabled || g_thread)
        return;
    if (g_cfg.cpuHook && InstallPresentHook())
        InterlockedExchange(&g_measure, 1);
    g_stop = CreateEventA(nullptr, TRUE, FALSE, nullptr);
    g_thread = CreateThread(nullptr, 0, Worker, nullptr, 0, nullptr);
    if (g_thread)
        SetThreadPriority(g_thread, THREAD_PRIORITY_BELOW_NORMAL);
}

void Frames::Stop()
{
    if (!g_thread)
        return;
    InterlockedExchange(&g_measure, 0);
    SetEvent(g_stop);
    if (WaitForSingleObject(g_thread, 5000) != WAIT_OBJECT_0)
        Log::Write("frames: worker did not stop within 5 s");
    CloseHandle(g_thread);
    CloseHandle(g_stop);
    g_thread = g_stop = nullptr;
}
