#include "Telemetry.h"
#include "InternalsPlugin.hpp"
#include "TelFormat.h"
#include "Log.h"
#include "Version.h"
#include "Frames.h"
#include <Windows.h>
#include <compressapi.h>
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <ctime>
#include <memory>
#include <vector>

namespace
{
    // ---- settings, from rF2SkrTelemetry.ini beside the DLL -----------------
    struct Settings
    {
        bool  enabled = true;
        bool  beep = true;
        float minStintSeconds = 20.0f;
        float minIntervalSeconds = 0.0f;   // 0 = every physics callback
        double mediumHz = 25.0;
        double slowHz = 2.0;
        bool  fullRate = false;
        int   maxMemoryMB = 1024;
        char  folder[512] = {};
    } g_cfg;

    // ---- channel tables ----------------------------------------------------
    // Each channel is a name, a unit and a function from the game's struct to
    // one float. The CHANNELS record is generated from this table, so adding
    // a line here is the whole job of adding a channel.
    typedef float (*TelFn)(const TelemInfoV01&);
    struct TelChan { const char* name; const char* unit; TelFn fn; };

    const double kG = 9.80665;
    inline float K2C(double k) { return static_cast<float>(k - 273.15); }

    // rF2 tyre temperatures are LEFT/CENTRE/RIGHT across the tread, not
    // inner/outer. On a left-side wheel the left edge is the outer edge; on
    // a right-side wheel it is the inner one. Wheels are FL, FR, RL, RR.
    inline int OuterIdx(int w) { return (w == 0 || w == 2) ? 0 : 2; }
    inline int InnerIdx(int w) { return (w == 0 || w == 2) ? 2 : 0; }

    inline double ExpD(const TelemWheelV01& W, int i) { double d; std::memcpy(&d, W.mExpansion + 8 * i, 8); return std::isfinite(d) ? d : 0.0; }
    inline double ExpF(const TelemWheelV01& W, int i) { float f; std::memcpy(&f, W.mExpansion + 4 * i, 4); return std::isfinite(f) ? f : 0.0; }

#define WHEEL4(label, unit, expr)                                                       \
    { label " FL", unit, [](const TelemInfoV01& t) { const int w = 0; const TelemWheelV01& W = t.mWheel[w]; (void)W; return static_cast<float>(expr); } }, \
    { label " FR", unit, [](const TelemInfoV01& t) { const int w = 1; const TelemWheelV01& W = t.mWheel[w]; (void)W; return static_cast<float>(expr); } }, \
    { label " RL", unit, [](const TelemInfoV01& t) { const int w = 2; const TelemWheelV01& W = t.mWheel[w]; (void)W; return static_cast<float>(expr); } }, \
    { label " RR", unit, [](const TelemInfoV01& t) { const int w = 3; const TelemWheelV01& W = t.mWheel[w]; (void)W; return static_cast<float>(expr); } }

#define CH(label, unit, expr) \
    { label, unit, [](const TelemInfoV01& t) { return static_cast<float>(expr); } }

    const TelChan kTel[] = {
        CH("Speed", "km/h", 3.6 * std::sqrt(t.mLocalVel.x * t.mLocalVel.x +
                                            t.mLocalVel.y * t.mLocalVel.y +
                                            t.mLocalVel.z * t.mLocalVel.z)),
        CH("Lap Number", "", t.mLapNumber),
        CH("Lap Start ET", "s", t.mLapStartET),
        CH("Delta Time", "s", t.mDeltaTime),
        CH("Pos X", "m", t.mPos.x),
        CH("Pos Y", "m", t.mPos.y),
        CH("Pos Z", "m", t.mPos.z),
        // +x is the car's left, +z its back: so positive G Lat is a left
        // turn's pull and positive G Long is accelerating.
        CH("G Lat", "G", t.mLocalAccel.x / kG),
        CH("G Long", "G", -t.mLocalAccel.z / kG),
        CH("G Vert", "G", t.mLocalAccel.y / kG),
        CH("Yaw Rate", "deg/s", t.mLocalRot.y * 57.29578),
        CH("Pitch Rate", "deg/s", t.mLocalRot.x * 57.29578),
        CH("Roll Rate", "deg/s", t.mLocalRot.z * 57.29578),
        CH("Gear", "", t.mGear),
        CH("Engine RPM", "rpm", t.mEngineRPM),
        CH("Engine Max RPM", "rpm", t.mEngineMaxRPM),
        CH("Engine Torque", "Nm", t.mEngineTorque),
        CH("Water Temp", "C", t.mEngineWaterTemp),
        CH("Oil Temp", "C", t.mEngineOilTemp),
        CH("Turbo Boost", "", t.mTurboBoostPressure),
        CH("Throttle", "%", 100.0 * t.mUnfilteredThrottle),
        CH("Brake", "%", 100.0 * t.mUnfilteredBrake),
        CH("Clutch", "%", 100.0 * t.mUnfilteredClutch),
        CH("Steering", "%", 100.0 * t.mUnfilteredSteering),
        CH("Throttle Filtered", "%", 100.0 * t.mFilteredThrottle),
        CH("Brake Filtered", "%", 100.0 * t.mFilteredBrake),
        CH("Steering Filtered", "%", 100.0 * t.mFilteredSteering),
        CH("Steering Torque", "Nm", t.mSteeringShaftTorque),
        CH("Steering Range", "deg", t.mPhysicalSteeringWheelRange),
        CH("Rear Brake Bias", "%", 100.0 * t.mRearBrakeBias),
        CH("Front 3rd Defl", "mm", 1000.0 * t.mFront3rdDeflection),
        CH("Rear 3rd Defl", "mm", 1000.0 * t.mRear3rdDeflection),
        CH("Front Wing Height", "mm", 1000.0 * t.mFrontWingHeight),
        CH("Front Ride Height", "mm", 1000.0 * t.mFrontRideHeight),
        CH("Rear Ride Height", "mm", 1000.0 * t.mRearRideHeight),
        CH("Drag", "N", t.mDrag),
        CH("Front Downforce", "N", t.mFrontDownforce),
        CH("Rear Downforce", "N", t.mRearDownforce),
        CH("Fuel", "l", t.mFuel),
        CH("Fuel Capacity", "l", t.mFuelCapacity),
        CH("Sector", "", t.mCurrentSector & 0x7fffffff),
        CH("In Pit Lane", "", (t.mCurrentSector & 0x80000000) ? 1 : 0),
        CH("Speed Limiter", "", t.mSpeedLimiter),
        CH("Overheating", "", t.mOverheating ? 1 : 0),
        CH("Rear Flap", "", t.mRearFlapActivated),
        CH("Last Impact ET", "s", t.mLastImpactET),
        CH("Last Impact", "", t.mLastImpactMagnitude),
        CH("Battery", "%", 100.0 * t.mBatteryChargeFraction),

        WHEEL4("Susp Defl", "mm", 1000.0 * W.mSuspensionDeflection),
        WHEEL4("Ride Height", "mm", 1000.0 * W.mRideHeight),
        WHEEL4("Susp Force", "N", W.mSuspForce),
        // Kelvin like the tyre temperatures. Written unconverted up to 26.11.13.1:
        // readers correct those files by the version in the header.
        WHEEL4("Brake Temp", "C", K2C(W.mBrakeTemp)),
        WHEEL4("Brake Pressure", "%", 100.0 * W.mBrakePressure),
        WHEEL4("Wheel Speed", "rad/s", W.mRotation),
        WHEEL4("Lat Patch Vel", "m/s", W.mLateralPatchVel),
        WHEEL4("Long Patch Vel", "m/s", W.mLongitudinalPatchVel),
        WHEEL4("Lat Ground Vel", "m/s", W.mLateralGroundVel),
        WHEEL4("Long Ground Vel", "m/s", W.mLongitudinalGroundVel),
        WHEEL4("Camber", "deg", W.mCamber * 57.29578),
        WHEEL4("Toe", "deg", W.mToe * 57.29578),
        WHEEL4("Lat Force", "N", W.mLateralForce),
        WHEEL4("Long Force", "N", W.mLongitudinalForce),
        WHEEL4("Tyre Load", "N", W.mTireLoad),
        WHEEL4("Grip Fract", "", W.mGripFract),
        WHEEL4("Tyre Pressure", "kPa", W.mPressure),
        WHEEL4("Tyre Temp Outer", "C", K2C(W.mTemperature[OuterIdx(w)])),
        WHEEL4("Tyre Temp Centre", "C", K2C(W.mTemperature[1])),
        WHEEL4("Tyre Temp Inner", "C", K2C(W.mTemperature[InnerIdx(w)])),
        WHEEL4("Tyre Carcass Temp", "C", K2C(W.mTireCarcassTemperature)),
        WHEEL4("Tyre Layer Temp Outer", "C", K2C(W.mTireInnerLayerTemperature[OuterIdx(w)])),
        WHEEL4("Tyre Layer Temp Centre", "C", K2C(W.mTireInnerLayerTemperature[1])),
        WHEEL4("Tyre Layer Temp Inner", "C", K2C(W.mTireInnerLayerTemperature[InnerIdx(w)])),
        // TEST: the 24 "for future use" bytes per wheel, read both as 3
        // doubles and as 6 floats, to look for brake wear. Constant ones are
        // dropped by the viewer, so only bytes that change show up.
        WHEEL4("Exp D0", "", ExpD(W, 0)), WHEEL4("Exp D1", "", ExpD(W, 1)), WHEEL4("Exp D2", "", ExpD(W, 2)),
        WHEEL4("Exp F0", "", ExpF(W, 0)), WHEEL4("Exp F1", "", ExpF(W, 1)), WHEEL4("Exp F2", "", ExpF(W, 2)),
        WHEEL4("Exp F3", "", ExpF(W, 3)), WHEEL4("Exp F4", "", ExpF(W, 4)), WHEEL4("Exp F5", "", ExpF(W, 5)),
        WHEEL4("Tyre Wear", "%", 100.0 * W.mWear),
        WHEEL4("Tyre Deflection", "mm", 1000.0 * W.mVerticalTireDeflection),
        WHEEL4("Surface", "", W.mSurfaceType),
        WHEEL4("Flat", "", W.mFlat ? 1 : 0),
    };
#undef CH
#undef WHEEL4
    const uint32_t kTelCount = sizeof(kTel) / sizeof(kTel[0]);

    // Scoring is a fixed small set for the player car; lap distance lives
    // only here, which is why it is recorded at all.
    const char* const kScoreNames[][2] = {
        {"Lap Dist", "m"}, {"Track Length", "m"}, {"Place", ""},
        {"Laps Done", ""}, {"In Pits", ""}, {"Path Lateral", "m"},
        {"Track Edge", "m"}, {"Last Lap", "s"}, {"Best Lap", "s"},
        {"Last S1", "s"}, {"Last S2", "s"}, {"Cur S1", "s"},
        {"Cur S2", "s"}, {"Game Phase", ""}, {"Num Vehicles", ""},
    };
    const uint32_t kScoreCount = sizeof(kScoreNames) / sizeof(kScoreNames[0]);

    // Per frame (Frames.cpp). PresentMon's, in kPmMetrics order there.
    // "CPU Busy PM" includes a frame limiter's wait (RTSS cap); "CPU Time"
    // (this plugin's Present hook) does not.
    const char* const kFrameNames[][2] = {
        {"Frame Time", "ms"}, {"CPU Busy PM", "ms"}, {"CPU Wait", "ms"}, {"GPU Busy", "ms"},
        {"GPU Wait", "ms"}, {"GPU Time", "ms"}, {"Display Latency", "ms"},
        {"Displayed Time", "ms"}, {"Dropped", ""},
    };
    const uint32_t kFrameCount = sizeof(kFrameNames) / sizeof(kFrameNames[0]);
    const char* const kCpuNames[][2] = { {"CPU Time", "ms"} };
    const uint32_t kCpuCount = 1;

    // ---- rate tiers (see TelFormat.h) ---------------------------------------
    enum Tier { TierFast, TierMedium, TierSlow, TierChange };

    bool NameIs(const char* n, const char* const* list)
    {
        for (; *list; ++list)
            if (strcmp(n, *list) == 0) return true;
        return false;
    }

    bool NameStarts(const char* n, const char* const* list)
    {
        for (; *list; ++list)
            if (strncmp(n, *list, strlen(*list)) == 0) return true;
        return false;
    }

    Tier TierOf(const char* n)
    {
        static const char* const change[] = {
            "Gear", "Lap Number", "Lap Start ET", "Sector", "In Pit Lane", "Speed Limiter",
            "Overheating", "Rear Flap", "Last Impact", "Last Impact ET", "Battery", "Delta Time",
            "Fuel Capacity", "Steering Range", "Rear Brake Bias", "Engine Max RPM",
            "Front Wing Height", "Throttle", "Brake", "Clutch", "Throttle Filtered",
            "Brake Filtered", nullptr };
        static const char* const changePrefix[] = { "Surface ", "Flat ", "Brake Pressure ", nullptr };
        static const char* const slowPrefix[] = {
            "Tyre Carcass Temp", "Tyre Layer Temp", "Oil Temp", "Water Temp", "Tyre Wear", nullptr };
        static const char* const slow[] = { "Fuel", nullptr };
        static const char* const medium[] = { "Speed", "Pos X", "Pos Y", "Pos Z", "Drag", nullptr };
        static const char* const mediumPrefix[] = { "Brake Temp", nullptr };
        if (NameIs(n, change) || NameStarts(n, changePrefix)) return TierChange;
        if (NameIs(n, slow) || NameStarts(n, slowPrefix)) return TierSlow;
        if (NameIs(n, medium) || NameStarts(n, mediumPrefix)) return TierMedium;
        return TierFast;
    }

    // Rounding step by unit, a power of two so the rounded float's low
    // mantissa bits are all zero and compress away. Error <= half a step.
    float StepOf(const char* unit)
    {
        static const struct { const char* u; float q; } k[] = {
            {"N", 1.0f}, {"Nm", 1 / 16.0f}, {"mm", 1 / 128.0f}, {"deg", 1 / 1024.0f},
            {"G", 1 / 1024.0f}, {"m/s", 1 / 256.0f}, {"rad/s", 1 / 64.0f}, {"rpm", 1.0f},
            {"C", 1 / 32.0f}, {"kPa", 1 / 32.0f}, {"deg/s", 1 / 128.0f}, {"%", 1 / 128.0f},
            {"", 1 / 1024.0f}, {"km/h", 1 / 64.0f}, {"m", 1 / 256.0f}, {"l", 1 / 256.0f},
            {"s", 1 / 1024.0f}, {"ms", 1 / 256.0f} };
        for (const auto& e : k)
            if (strcmp(unit, e.u) == 0) return e.q;
        return 1 / 1024.0f;
    }

    // ---- the stint, in memory -------------------------------------------------
    // Grows in fixed blocks and never moves what it holds. A std::vector
    // doubles by copying, and all the fast columns would double on the SAME
    // tick: tens of MB copied inside one physics callback, late in a stint.
    template <typename T>
    class Chunked
    {
    public:
        static const size_t kBlock = 1 << 16;
        void push_back(T v)
        {
            if (n_ % kBlock == 0)
                blocks_.emplace_back(new T[kBlock]);
            blocks_[n_ / kBlock][n_ % kBlock] = v;
            ++n_;
        }
        size_t size() const { return n_; }
        bool empty() const { return n_ == 0; }
        T operator[](size_t i) const { return blocks_[i / kBlock][i % kBlock]; }
        T back() const { return (*this)[n_ - 1]; }
        void clear() { blocks_.clear(); n_ = 0; }
    private:
        std::vector<std::unique_ptr<T[]>> blocks_;
        size_t n_ = 0;
    };

    struct Column
    {
        Tier     tier = TierFast;
        float    step = 0;            // 0 = exact
        double   hz = 0;              // medium/slow
        int64_t  slot = -1;
        Chunked<uint32_t> idx;        // not used by fast columns (every sample)
        Chunked<float> val;
        float    last = 0;            // newest sample, kept or not
    };

    struct Group
    {
        uint32_t id = 0;
        Chunked<double> et;
        std::vector<Column> cols;
    };

    struct Stint
    {
        char  path[MAX_PATH] = {};
        SkrTel::FileHeader header = {};
        Group tel, score, frames, cpu;
        bool  beep = false;
    };

    CRITICAL_SECTION g_lock;
    bool        g_lockReady = false;
    bool        g_inRealtime = false;
    Stint*      g_stint = nullptr;    // the stint being recorded, or none
    double      g_firstET = -1.0, g_lastET = -1.0, g_lastWrittenET = -1.0;
    size_t      g_bytes = 0;          // memory held by g_stint's columns
    bool        g_full = false;       // hit MaxMemoryMB: recording stopped
    // The newest telemetry sample's ET and the QPC when it arrived: frames
    // (timed by QPC) are placed on the ET clock from it.
    double      g_anchorET = -1.0;
    int64_t     g_anchorQpc = 0, g_stintQpc = 0;
    double      g_qpcFreq = 0;
    HANDLE      g_writer = nullptr;   // the last stint's writer thread

    // Remembered from scoring, which can arrive before or after the first
    // telemetry sample of a stint.
    long g_session = -1;
    char g_driver[32] = {};

    struct Lock
    {
        Lock() { if (g_lockReady) EnterCriticalSection(&g_lock); }
        ~Lock() { if (g_lockReady) LeaveCriticalSection(&g_lock); }
    };

    void CopyText(char* dst, size_t n, const char* src)
    {
        memset(dst, 0, n);
        if (src)
            strncpy_s(dst, n, src, _TRUNCATE);
    }

    // Filenames: keep what Windows allows, swap the rest for '_'.
    void Sanitise(char* s)
    {
        for (; *s; ++s)
            if (strchr("<>:\"/\\|?*", *s) || static_cast<unsigned char>(*s) < 32)
                *s = '_';
    }

    const char* SessionLabel(long s)
    {
        static char buf[8];
        if (s == 0) return "T";
        if (s >= 1 && s <= 4) { sprintf_s(buf, "P%ld", s); return buf; }
        if (s >= 5 && s <= 8) { sprintf_s(buf, "Q%ld", s - 4); return buf; }
        if (s == 9) return "W";
        if (s >= 10 && s <= 13) { sprintf_s(buf, "R%ld", s - 9); return buf; }
        return "S";
    }

    void SetupGroup(Group& g, uint32_t id, uint32_t count, const char* (*nameAt)(uint32_t),
                    const char* (*unitAt)(uint32_t))
    {
        g.id = id;
        g.cols.resize(count);
        for (uint32_t i = 0; i < count; ++i)
        {
            Column& c = g.cols[i];
            // Scoring is ~5Hz already: every sample, exact.
            c.tier = (id == SkrTel::GroupTelemetry && !g_cfg.fullRate) ? TierOf(nameAt(i)) : TierFast;
            c.step = (c.tier == TierChange || id == SkrTel::GroupScoring || g_cfg.fullRate)
                         ? 0.0f : StepOf(unitAt(i));
            c.hz = c.tier == TierMedium ? g_cfg.mediumHz : c.tier == TierSlow ? g_cfg.slowHz : 0;
        }
    }

    void Open(const TelemInfoV01& t)
    {
        if (CreateDirectoryA(g_cfg.folder, nullptr) == 0 &&
            GetLastError() != ERROR_ALREADY_EXISTS)
        {
            Log::Write("cannot create %s (error %lu) -- telemetry disabled",
                       g_cfg.folder, GetLastError());
            g_cfg.enabled = false;
            return;
        }

        Stint* s = new Stint;
        SYSTEMTIME st;
        GetLocalTime(&st);
        char track[64];
        CopyText(track, sizeof(track), t.mTrackName);
        Sanitise(track);
        char name[200];
        sprintf_s(name, "%04d-%02d-%02d - %02d-%02d-%02d - %s - %s.skrtel",
                  st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond,
                  track, SessionLabel(g_session));
        if (_snprintf_s(s->path, _TRUNCATE, "%s%s", g_cfg.folder, name) < 0)
        {
            Log::Write("folder name too long: %s -- telemetry disabled", g_cfg.folder);
            g_cfg.enabled = false;
            delete s;
            return;
        }

        SkrTel::FileHeader& h = s->header;
        memcpy(h.magic, SkrTel::Magic(), 8);
        h.version = SkrTel::kVersion;
        h.headerBytes = sizeof(h);
        CopyText(h.trackName, sizeof(h.trackName), t.mTrackName);
        CopyText(h.vehicleName, sizeof(h.vehicleName), t.mVehicleName);
        CopyText(h.driverName, sizeof(h.driverName), g_driver);
        h.session = g_session;
        h.startUnixTime = static_cast<int64_t>(time(nullptr));
        CopyText(h.pluginVersion, sizeof(h.pluginVersion), SKRTEL_VERSION);

        SetupGroup(s->tel, SkrTel::GroupTelemetry, kTelCount,
                   [](uint32_t i) { return kTel[i].name; },
                   [](uint32_t i) { return kTel[i].unit; });
        SetupGroup(s->score, SkrTel::GroupScoring, kScoreCount,
                   [](uint32_t i) { return kScoreNames[i][0]; },
                   [](uint32_t i) { return kScoreNames[i][1]; });

        SetupGroup(s->frames, SkrTel::GroupFrames, kFrameCount,
                   [](uint32_t i) { return kFrameNames[i][0]; },
                   [](uint32_t i) { return kFrameNames[i][1]; });
        SetupGroup(s->cpu, SkrTel::GroupCpuTime, kCpuCount,
                   [](uint32_t i) { return kCpuNames[i][0]; },
                   [](uint32_t i) { return kCpuNames[i][1]; });

        g_stint = s;
        g_firstET = t.mElapsedTime;
        LARGE_INTEGER q, f;
        QueryPerformanceCounter(&q);
        QueryPerformanceFrequency(&f);
        g_stintQpc = q.QuadPart;
        g_qpcFreq = static_cast<double>(f.QuadPart);
        g_bytes = 0;
        g_full = false;
        Log::Write("recording %s (%u telemetry channels, in memory until you leave the car)",
                   s->path, kTelCount);
    }

    inline float Round(float v, float q) { return q > 0 ? std::round(v / q) * q : v; }

    // One sample of a group: each column keeps it or not, by its tier.
    void Add(Group& g, double et, const float* v)
    {
        const uint32_t n = static_cast<uint32_t>(g.et.size());
        const double t0 = g.et.empty() ? et : g.et[0];
        g.et.push_back(et);
        size_t added = sizeof(double);
        for (size_t i = 0; i < g.cols.size(); ++i)
        {
            Column& c = g.cols[i];
            const float x = Round(v[i], c.step);
            bool keep;
            if (c.tier == TierFast)
                keep = true;
            else if (c.tier == TierChange)
                keep = n == 0 || x != c.last;
            else
            {
                const int64_t slot = static_cast<int64_t>(std::floor((et - t0) * c.hz + 1e-6));
                keep = slot != c.slot;
                c.slot = slot;
            }
            c.last = x;
            if (!keep)
                continue;
            if (c.tier != TierFast)
            {
                c.idx.push_back(n);
                added += sizeof(uint32_t);
            }
            c.val.push_back(x);
            added += sizeof(float);
        }
        g_bytes += added;
        if (g_bytes >= static_cast<size_t>(g_cfg.maxMemoryMB) * 1024 * 1024 && !g_full)
        {
            g_full = true;
            Log::Write("stint reached MaxMemoryMB=%d -- recording stopped, the stint so far "
                       "will be saved when you leave the car", g_cfg.maxMemoryMB);
        }
    }

    // ---- writing (on a thread of its own) ------------------------------------
    // Shuffled = byte 0 of every element, then byte 1, ...: neighbouring
    // values share their high bytes, which is what lets a float series
    // compress at all.
    void Shuffle(const unsigned char* in, size_t bytes, size_t size, std::vector<unsigned char>& out)
    {
        const size_t n = bytes / size;
        out.resize(bytes);
        for (size_t b = 0; b < size; ++b)
            for (size_t i = 0; i < n; ++i)
                out[b * n + i] = in[i * size + b];
    }

    bool WriteColumn(FILE* f, COMPRESSOR_HANDLE comp, uint32_t group, uint32_t channel,
                     uint32_t count, const std::vector<unsigned char>& raw, size_t size, uint32_t flags)
    {
        std::vector<unsigned char> sh, packed;
        SIZE_T got = 0;
        if (!raw.empty())
        {
            Shuffle(raw.data(), raw.size(), size, sh);
            Compress(comp, sh.data(), sh.size(), nullptr, 0, &got);
            packed.resize(got);
            if (!Compress(comp, sh.data(), sh.size(), packed.data(), packed.size(), &got))
                return false;
        }
        SkrTel::ColumnHeader ch = { group, channel, count, static_cast<uint32_t>(raw.size()),
                                    static_cast<uint32_t>(got), flags };
        SkrTel::RecordHeader rh = { SkrTel::RecColumn, static_cast<uint32_t>(sizeof(ch) + got) };
        fwrite(&rh, sizeof(rh), 1, f);
        fwrite(&ch, sizeof(ch), 1, f);
        if (got)
            fwrite(packed.data(), got, 1, f);
        return true;
    }

    void WriteChannels(FILE* f, uint32_t group, uint32_t count,
                       const char* (*nameAt)(uint32_t), const char* (*unitAt)(uint32_t))
    {
        std::vector<unsigned char> b(sizeof(SkrTel::ChannelsHeader) +
                                     count * sizeof(SkrTel::ChannelDef), 0);
        SkrTel::ChannelsHeader* ch = reinterpret_cast<SkrTel::ChannelsHeader*>(b.data());
        ch->group = group;
        ch->count = count;
        SkrTel::ChannelDef* defs = reinterpret_cast<SkrTel::ChannelDef*>(ch + 1);
        for (uint32_t i = 0; i < count; ++i)
        {
            CopyText(defs[i].name, sizeof(defs[i].name), nameAt(i));
            CopyText(defs[i].unit, sizeof(defs[i].unit), unitAt(i));
        }
        SkrTel::RecordHeader rh = { SkrTel::RecChannels, static_cast<uint32_t>(b.size()) };
        fwrite(&rh, sizeof(rh), 1, f);
        fwrite(b.data(), b.size(), 1, f);
    }

    bool WriteGroup(FILE* f, COMPRESSOR_HANDLE comp, Group& g)
    {
        const uint32_t n = static_cast<uint32_t>(g.et.size());
        std::vector<unsigned char> raw(g.et.size() * sizeof(double));
        for (uint32_t i = 0; i < n; ++i)
        {
            const double e = g.et[i];
            memcpy(raw.data() + i * 8, &e, 8);
        }
        if (!WriteColumn(f, comp, g.id, SkrTel::kEtColumn, n, raw, 8, 0))
            return false;
        for (uint32_t ci = 0; ci < g.cols.size(); ++ci)
        {
            Column& c = g.cols[ci];
            const bool fast = c.tier == TierFast;
            if (!fast && n && (c.idx.empty() || c.idx.back() != n - 1))
            {
                // Always end on the stint's last sample, so nothing is
                // extrapolated past the final kept point.
                c.idx.push_back(n - 1);
                c.val.push_back(c.last);
            }
            const uint32_t count = static_cast<uint32_t>(c.val.size());
            raw.resize(count * 8);
            uint32_t prev = 0;
            for (uint32_t i = 0; i < count; ++i)
            {
                const uint32_t at = fast ? i : c.idx[i];
                const uint32_t d = at - prev;     // fast: 0 then 1, 1, 1...
                prev = at;
                const float v = c.val[i];
                memcpy(raw.data() + i * 4, &d, 4);
                memcpy(raw.data() + (count + i) * 4, &v, 4);
            }
            if (!WriteColumn(f, comp, g.id, ci, count, raw, 4,
                             c.tier == TierChange ? SkrTel::kColumnStep : 0))
                return false;
            c.idx.clear();                       // free as we go
            c.val.clear();
        }
        return true;
    }

    // Writes the stint and frees it. Runs on the writer thread, or directly
    // when the game is shutting down.
    void WriteStint(Stint* s)
    {
        const ULONGLONG t0 = GetTickCount64();
        const size_t n = s->tel.et.size();
        FILE* f = nullptr;
        COMPRESSOR_HANDLE comp = nullptr;
        bool ok = fopen_s(&f, s->path, "wb") == 0 && f &&
                  CreateCompressor(COMPRESS_ALGORITHM_XPRESS_HUFF, nullptr, &comp);
        if (ok)
        {
            setvbuf(f, nullptr, _IOFBF, 1 << 20);
            fwrite(&s->header, sizeof(s->header), 1, f);
            WriteChannels(f, SkrTel::GroupTelemetry, kTelCount,
                          [](uint32_t i) { return kTel[i].name; },
                          [](uint32_t i) { return kTel[i].unit; });
            WriteChannels(f, SkrTel::GroupScoring, kScoreCount,
                          [](uint32_t i) { return kScoreNames[i][0]; },
                          [](uint32_t i) { return kScoreNames[i][1]; });
            ok = WriteGroup(f, comp, s->tel) && WriteGroup(f, comp, s->score);
            if (ok && !s->frames.et.empty())
            {
                WriteChannels(f, SkrTel::GroupFrames, kFrameCount,
                              [](uint32_t i) { return kFrameNames[i][0]; },
                              [](uint32_t i) { return kFrameNames[i][1]; });
                ok = WriteGroup(f, comp, s->frames);
            }
            if (ok && !s->cpu.et.empty())
            {
                WriteChannels(f, SkrTel::GroupCpuTime, kCpuCount,
                              [](uint32_t i) { return kCpuNames[i][0]; },
                              [](uint32_t i) { return kCpuNames[i][1]; });
                ok = WriteGroup(f, comp, s->cpu);
            }
            SkrTel::RecordHeader end = { SkrTel::RecEnd, 0 };
            fwrite(&end, sizeof(end), 1, f);
        }
        long long bytes = f ? _ftelli64(f) : 0;
        // A full disk shows only here. What fitted is kept: readers take a
        // file that was cut short.
        bool cut = f && ferror(f);
        if (f && fclose(f) != 0) cut = true;
        if (comp) CloseCompressor(comp);
        if (ok && cut)
            Log::Write("NOT COMPLETE: %s could not be written to the end (disk full?)", s->path);
        else if (ok)
            Log::Write("saved %s (%zu samples, %zu PresentMon frames, %zu CPU frames, %.1f MB, "
                       "written in %llu ms)", s->path, n, s->frames.et.size(), s->cpu.et.size(),
                       bytes / 1e6, GetTickCount64() - t0);
        else
        {
            Log::Write("FAILED to write %s (error %lu)", s->path, GetLastError());
            DeleteFileA(s->path);
        }
        if (ok && !cut && s->beep)
        {
            Beep(880, 120);
            Beep(1320, 180);
        }
        delete s;
    }

    DWORD WINAPI WriterThread(LPVOID p)
    {
        WriteStint(static_cast<Stint*>(p));
        return 0;
    }

    void WaitForWriter()
    {
        if (g_writer)
        {
            WaitForSingleObject(g_writer, INFINITE);
            CloseHandle(g_writer);
            g_writer = nullptr;
        }
    }

    // Hands the stint to the writer. inBackground=false when the game is
    // closing: the DLL may be unloaded before a thread could finish.
    void Close(bool allowDelete, bool inBackground)
    {
        Stint* s = g_stint;
        if (!s)
            return;
        g_stint = nullptr;
        g_full = false;                          // the next stint records again
        const double secs = (g_lastET >= 0 && g_firstET >= 0) ? g_lastET - g_firstET : 0.0;
        if (allowDelete && secs < g_cfg.minStintSeconds)
        {
            Log::Write("discarded %s (%.1fs, under MinStintSeconds)", s->path, secs);
            delete s;
            return;
        }
        Log::Write("stint over (%.1fs, %zu samples, %.1f MB in memory) -- writing",
                   secs, s->tel.et.size(), g_bytes / 1e6);
        WaitForWriter();                         // one stint at a time
        s->beep = inBackground && g_cfg.beep;
        if (inBackground)
        {
            g_writer = CreateThread(nullptr, 0, WriterThread, s, 0, nullptr);
            if (g_writer)
            {
                // Below the game's threads: it only competes for spare cores.
                SetThreadPriority(g_writer, THREAD_PRIORITY_BELOW_NORMAL);
                return;
            }
        }
        WriteStint(s);
    }

    // A race restarted while you sit in the car: the session clock goes back.
    // What was recorded becomes a file of its own and the next sample starts a
    // new one, so times always increase within a file. Steps under a second
    // are no restart: samples are left out until the clock is past them again.
    const double kClockBack = 1.0;

    void SplitStint(double et)
    {
        Log::Write("session clock went back from %.2f to %.2f -- new file", g_stint->tel.et.back(), et);
        const bool beep = g_cfg.beep;
        g_cfg.beep = false;                      // the tones are for leaving the car
        Close(true, true);
        g_cfg.beep = beep;
        g_lastET = g_lastWrittenET = g_anchorET = -1.0;
    }

    void DefaultFolder(char* out, size_t n)
    {
        // <rFactor 2>\Bin64\rFactor2.exe -> <rFactor 2>\UserData\Log\SkrTelemetry\ .
        char exe[MAX_PATH];
        GetModuleFileNameA(nullptr, exe, MAX_PATH);
        for (int i = 0; i < 2; ++i)
        {
            char* s = strrchr(exe, '\\');
            if (s) *s = '\0';
        }
        sprintf_s(out, n, "%s\\UserData\\Log\\SkrTelemetry\\", exe);
    }
}

void Telemetry::LoadConfig()
{
    if (!g_lockReady)
    {
        InitializeCriticalSection(&g_lock);
        g_lockReady = true;
    }

    // The INI lives beside this DLL. Written with defaults and comments if
    // absent, so it documents itself.
    char ini[MAX_PATH];
    HMODULE self = nullptr;
    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                       GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCSTR>(&Telemetry::LoadConfig), &self);
    GetModuleFileNameA(self, ini, MAX_PATH);
    char* dot = strrchr(ini, '.');
    if (dot) strcpy_s(dot, MAX_PATH - (dot - ini), ".ini");

    if (GetFileAttributesA(ini) == INVALID_FILE_ATTRIBUTES)
    {
        FILE* f = nullptr;
        if (fopen_s(&f, ini, "w") == 0 && f)
        {
            fputs("; rF2SkrTelemetry -- logs the player car's full telemetry, one\n"
                  "; .skrtel file per stint (from getting in the car to getting out).\n"
                  "; The stint is kept in memory and written when you leave the car.\n"
                  "[Telemetry]\n"
                  "; 0 turns logging off entirely.\n"
                  "Enabled=1\n"
                  "; Two short tones when a stint is saved, as you leave the car.\n"
                  "Beep=1\n"
                  "; Stints shorter than this are deleted rather than kept.\n"
                  "MinStintSeconds=20\n"
                  "; 0 logs every physics callback. 0.02 caps it at 50Hz.\n"
                  "MinIntervalSeconds=0\n"
                  "; Rates for the slower channels (speed/position/drag/brake temps,\n"
                  "; and carcass/layer temps/oil/water/wear/fuel). Gear, pedals, flags\n"
                  "; are stored when they change; everything else every callback.\n"
                  "MediumHz=25\n"
                  "SlowHz=2\n"
                  "; 1 = every channel every callback, unrounded (about 3x bigger).\n"
                  "FullRate=0\n"
                  "; A stint stops recording when it holds this much memory.\n"
                  "MaxMemoryMB=1024\n"
                  "; Blank = <rFactor 2>\\UserData\\Log\\SkrTelemetry\\\n"
                  "OutputFolder=\n"
                  "\n"
                  "[Frames]\n"
                  "; For people who study frame times, off by default. Enabled=1 records every\n"
                  "; frame rF2 draws: frame time, GPU busy/wait and display latency from Intel\n"
                  "; PresentMon (a separate program, installed with its service).\n"
                  "Enabled=0\n"
                  "; With Enabled=1, CpuTime=1 adds the render thread's CPU time per frame. It\n"
                  "; hooks Present, as overlays do. 0 leaves Present alone.\n"
                  "CpuTime=0\n"
                  "; Blank = Intel PresentMon's default install folder.\n"
                  "PresentMonDll=\n"
                  "; How often the frames are collected (ms), on a thread of its own.\n"
                  "PollMs=100\n", f);
            fclose(f);
        }
    }

    char buf[512];
    g_cfg.enabled = GetPrivateProfileIntA("Telemetry", "Enabled", 1, ini) != 0;
    g_cfg.beep = GetPrivateProfileIntA("Telemetry", "Beep", 1, ini) != 0;
    GetPrivateProfileStringA("Telemetry", "MinStintSeconds", "20", buf, sizeof(buf), ini);
    g_cfg.minStintSeconds = static_cast<float>(atof(buf));
    GetPrivateProfileStringA("Telemetry", "MinIntervalSeconds", "0", buf, sizeof(buf), ini);
    g_cfg.minIntervalSeconds = static_cast<float>(atof(buf));
    GetPrivateProfileStringA("Telemetry", "MediumHz", "25", buf, sizeof(buf), ini);
    g_cfg.mediumHz = atof(buf) > 0 ? atof(buf) : 25.0;
    GetPrivateProfileStringA("Telemetry", "SlowHz", "2", buf, sizeof(buf), ini);
    g_cfg.slowHz = atof(buf) > 0 ? atof(buf) : 2.0;
    g_cfg.fullRate = GetPrivateProfileIntA("Telemetry", "FullRate", 0, ini) != 0;
    g_cfg.maxMemoryMB = GetPrivateProfileIntA("Telemetry", "MaxMemoryMB", 1024, ini);
    if (g_cfg.maxMemoryMB < 16) g_cfg.maxMemoryMB = 16;
    GetPrivateProfileStringA("Telemetry", "OutputFolder", "", buf, sizeof(buf), ini);
    if (buf[0])
    {
        strcpy_s(g_cfg.folder, buf);
        size_t n = strlen(g_cfg.folder);
        if (n && g_cfg.folder[n - 1] != '\\' && n + 1 < sizeof(g_cfg.folder))
            strcat_s(g_cfg.folder, "\\");
    }
    else
        DefaultFolder(g_cfg.folder, sizeof(g_cfg.folder));
    Frames::LoadConfig(ini);

    Log::Write("config: enabled=%d beep=%d minStint=%.1f minInterval=%.3f medium=%.1fHz "
               "slow=%.1fHz fullRate=%d maxMemory=%dMB folder=%s",
               g_cfg.enabled, g_cfg.beep, g_cfg.minStintSeconds, g_cfg.minIntervalSeconds,
               g_cfg.mediumHz, g_cfg.slowHz, g_cfg.fullRate, g_cfg.maxMemoryMB, g_cfg.folder);
}

void Telemetry::EnterRealtime()
{
    Lock l;
    g_inRealtime = true;
    g_lastET = g_lastWrittenET = -1.0;
    g_anchorET = -1.0;
    Frames::Start();
}

void Telemetry::ExitRealtime()
{
    Frames::Stop();                              // outside the lock: it adds under it
    Lock l;
    g_inRealtime = false;
    Close(true, true);
}

void Telemetry::OnTelemetry(const TelemInfoV01& t)
{
    Lock l;
    if (!g_cfg.enabled || !g_inRealtime)
        return;
    if (g_stint && !g_stint->tel.et.empty() && t.mElapsedTime < g_stint->tel.et.back() - kClockBack)
        SplitStint(t.mElapsedTime);
    if (g_full)
        return;
    // A paused game keeps calling with the same clock; those add nothing.
    if (t.mElapsedTime == g_lastET)
        return;
    if (g_lastWrittenET >= 0 && (t.mElapsedTime <= g_lastWrittenET ||
        t.mElapsedTime - g_lastWrittenET < g_cfg.minIntervalSeconds))
    {
        g_lastET = t.mElapsedTime;
        return;
    }

    if (!g_stint)
    {
        Open(t);
        if (!g_stint)
            return;
    }

    float v[kTelCount];
    for (uint32_t i = 0; i < kTelCount; ++i)
        v[i] = kTel[i].fn(t);
    Add(g_stint->tel, t.mElapsedTime, v);
    g_lastET = g_lastWrittenET = t.mElapsedTime;
    LARGE_INTEGER q;
    QueryPerformanceCounter(&q);
    g_anchorET = t.mElapsedTime;
    g_anchorQpc = q.QuadPart;
}

void Telemetry::AddFrames(uint32_t source, const int64_t* qpc, const float* vals, uint32_t n)
{
    Lock l;
    if (!g_stint || g_full || g_anchorET < 0 || g_qpcFreq <= 0)
        return;
    Group& g = source == FramesPresentMon ? g_stint->frames : g_stint->cpu;
    const uint32_t per = source == FramesPresentMon ? kFrameCount : kCpuCount;
    // Frames drawn while the clock stood still (paused, menus) or before the
    // stint began have no place on the lap: dropped.
    const int64_t late = static_cast<int64_t>(0.5 * g_qpcFreq);
    double lastEt = g.et.empty() ? -1e300 : g.et.back();
    for (uint32_t i = 0; i < n; ++i)
    {
        if (qpc[i] < g_stintQpc || qpc[i] > g_anchorQpc + late)
            continue;
        const double et = g_anchorET + (qpc[i] - g_anchorQpc) / g_qpcFreq;
        if (et <= lastEt)
            continue;                            // keep each group's times increasing
        Add(g, et, vals + static_cast<size_t>(i) * per);
        lastEt = et;
    }
}

void Telemetry::OnScoring(const ScoringInfoV01& s)
{
    Lock l;
    g_session = s.mSession;
    const VehicleScoringInfoV01* me = nullptr;
    for (long i = 0; s.mVehicle && i < s.mNumVehicles; ++i)
        if (s.mVehicle[i].mIsPlayer) { me = &s.mVehicle[i]; break; }
    if (!me)
        return;
    CopyText(g_driver, sizeof(g_driver), me->mDriverName);

    // Scoring often sees a restart first. Both clocks must agree on it.
    if (g_stint && !g_stint->tel.et.empty() && !g_stint->score.et.empty() &&
        s.mCurrentET < g_stint->tel.et.back() - kClockBack &&
        s.mCurrentET < g_stint->score.et.back() - kClockBack)
        SplitStint(s.mCurrentET);
    if (!g_stint || g_full)
        return;
    // A last reading from before a restart does not belong in the new file.
    if (g_stint->score.et.empty() && s.mCurrentET > g_stint->tel.et.back() + kClockBack)
        return;
    const float v[kScoreCount] = {
        static_cast<float>(me->mLapDist), static_cast<float>(s.mLapDist),
        static_cast<float>(me->mPlace), static_cast<float>(me->mTotalLaps),
        me->mInPits ? 1.0f : 0.0f, static_cast<float>(me->mPathLateral),
        static_cast<float>(me->mTrackEdge), static_cast<float>(me->mLastLapTime),
        static_cast<float>(me->mBestLapTime), static_cast<float>(me->mLastSector1),
        static_cast<float>(me->mLastSector2), static_cast<float>(me->mCurSector1),
        static_cast<float>(me->mCurSector2), static_cast<float>(s.mGamePhase),
        static_cast<float>(s.mNumVehicles),
    };
    Add(g_stint->score, s.mCurrentET, v);
}

#ifdef SKRTEL_TEST
// Harness only: one sample of channel values, as OnTelemetry/OnScoring
// would have computed them, so a recorded stint can be replayed through the
// real storage and writer.
void Telemetry::TestFeed(bool scoring, double et, const float* v)
{
    Lock l;
    if (!g_stint)
    {
        static TelemInfoV01 t;
        strcpy_s(t.mTrackName, "Replayed");
        t.mElapsedTime = et;
        Open(t);
    }
    if (g_full)
        return;
    Add(scoring ? g_stint->score : g_stint->tel, et, v);
    if (!scoring)
        g_lastET = et;
}
#endif

void Telemetry::Shutdown()
{
    Frames::Stop();
    Lock l;
    Close(false, false);
    WaitForWriter();
}
