// tools/audio_mgr/audio_mgr.cpp - Native Win32 WASAPI Core Audio and COM controller
// Implementation details:
// Directly interfaces with Windows Core Audio COM APIs (IMMDeviceEnumerator, IAudioEndpointVolume,
// IAudioSessionManager2, IAudioSessionControl2, ISimpleAudioVolume, IAudioMeterInformation) and the
// undocumented AudioSes.dll IPolicyConfig vtable to inspect hardware endpoints, control master/mic levels,
// mix per-process audio sessions with live peak meters, and switch default playback devices.

#define INITGUID
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include <shellapi.h>
#include <mmdeviceapi.h>
#include <endpointvolume.h>
#include <audiopolicy.h>
#include <propsys.h>
#include <functiondiscoverykeys_devpkey.h>

#include <algorithm>
#include <cmath>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <string>
#include <vector>

// MinGW-W64 endpointvolume.h forward-declares IAudioMeterInformation without defining its vtable or IID.
// Declaring the standard Windows SDK vtable layout and IID directly exposes real-time audio peak metering.
const IID IID_IAudioMeterInformation_SDK = {
    0xC02216F6, 0x8C67, 0x4B5B, {0x9D, 0x00, 0xD0, 0x08, 0xE7, 0x3E, 0x00, 0x64}
};

#ifndef __IAudioMeterInformation_INTERFACE_DEFINED__
#define __IAudioMeterInformation_INTERFACE_DEFINED__
interface IAudioMeterInformation : public IUnknown {
public:
    virtual HRESULT STDMETHODCALLTYPE GetPeakValue(float* pfPeak) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetMeteringChannelCount(UINT* pnChannels) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetChannelsPeakValues(UINT32 u32ChannelCount, float* afPeakValues) = 0;
    virtual HRESULT STDMETHODCALLTYPE QueryHardwareSupport(DWORD* pdwHardwareSupportMask) = 0;
};
#endif

// Undocumented COM identifiers inside C:\Windows\System32\AudioSes.dll used for default endpoint switching.
// Microsoft keeps IMMDeviceEnumerator read-only for default device selection, so Windows audio utilities
// instantiate CPolicyConfigClient directly via CoCreateInstance.
const CLSID CLSID_CPolicyConfigClient = {
    0x870af99c, 0x171d, 0x4f9e, {0xaf, 0x0d, 0xe6, 0x3d, 0xf4, 0x0c, 0x2b, 0xc9}
};
const IID IID_IPolicyConfig = {
    0xf8679f50, 0x850a, 0x41cf, {0x9c, 0x72, 0x43, 0x0f, 0x29, 0x02, 0x90, 0xc8}
};

// Binary vtable layout matching AudioSes.dll's internal IPolicyConfig implementation.
// Every preceding virtual slot must be present in exact order so SetDefaultEndpoint resolves at vtable index 13.
interface IPolicyConfig : public IUnknown {
public:
    virtual HRESULT STDMETHODCALLTYPE GetMixFormat(PCWSTR, WAVEFORMATEX**) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetDeviceFormat(PCWSTR, INT, WAVEFORMATEX**) = 0;
    virtual HRESULT STDMETHODCALLTYPE ResetDeviceFormat(PCWSTR) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetDeviceFormat(PCWSTR, WAVEFORMATEX*, WAVEFORMATEX*) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetProcessingPeriod(PCWSTR, INT, INT64*, INT64*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetProcessingPeriod(PCWSTR, INT64*) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetShareMode(PCWSTR, void*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetShareMode(PCWSTR, void*) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetPropertyValue(PCWSTR, INT, const PROPERTYKEY&, PROPVARIANT*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetPropertyValue(PCWSTR, INT, const PROPERTYKEY&, PROPVARIANT*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetDefaultEndpoint(PCWSTR wszDeviceId, ERole role) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetEndpointVisibility(PCWSTR, INT) = 0;
};

// RAII wrapper for COM pointers to guarantee Release() executes on early returns
template <typename T>
struct ComPtr {
    T* ptr = nullptr;
    ~ComPtr() { reset(); }
    void reset(T* next = nullptr) {
        if (ptr) ptr->Release();
        ptr = next;
    }
    T** put() {
        reset();
        return &ptr;
    }
    T* operator->() const { return ptr; }
    operator bool() const { return ptr != nullptr; }
};

static std::string wide_to_utf8(const std::wstring& wstr) {
    if (wstr.empty()) return "";
    int needed = WideCharToMultiByte(CP_UTF8, 0, wstr.c_str(), -1, nullptr, 0, nullptr, nullptr);
    if (needed <= 1) return "";
    std::string out(needed - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, wstr.c_str(), -1, &out[0], needed - 1, nullptr, nullptr);
    return out;
}

static std::string to_lower_ascii(std::string s) {
    for (char& c : s) {
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    }
    return s;
}

static std::string json_escape(const std::string& input) {
    std::string out;
    out.reserve(input.size() + 8);
    for (unsigned char c : input) {
        switch (c) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out += static_cast<char>(c);
                }
        }
    }
    return out;
}

static void print_error_json(const std::string& msg) {
    std::cout << "{\"ok\":false,\"error\":\"" << json_escape(msg) << "\"}" << std::endl;
}

// Extracts the friendly name of an audio endpoint via its Win32 IPropertyStore
static std::string get_device_friendly_name(IMMDevice* device) {
    if (!device) return "Unknown Device";
    ComPtr<IPropertyStore> props;
    if (FAILED(device->OpenPropertyStore(STGM_READ, props.put()))) {
        return "Unknown Device";
    }
    PROPVARIANT varName;
    PropVariantInit(&varName);
    std::string name = "Unknown Device";
    if (SUCCEEDED(props->GetValue(PKEY_Device_FriendlyName, &varName))) {
        if (varName.vt == VT_LPWSTR && varName.pwszVal) {
            name = wide_to_utf8(varName.pwszVal);
        }
        PropVariantClear(&varName);
    }
    return name;
}

static std::string get_device_id(IMMDevice* device) {
    if (!device) return "";
    LPWSTR rawId = nullptr;
    if (FAILED(device->GetId(&rawId)) || !rawId) return "";
    std::string id = wide_to_utf8(rawId);
    CoTaskMemFree(rawId);
    return id;
}

// Translates a Windows PID into its executable filename using PROCESS_QUERY_LIMITED_INFORMATION
// so protected or non-admin audio processes can still be inspected without full VM_READ rights.
static std::string get_process_filename(DWORD pid) {
    if (pid == 0) return "";
    HANDLE hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!hProc) return "";

    wchar_t pathBuf[MAX_PATH * 2];
    DWORD len = static_cast<DWORD>(sizeof(pathBuf) / sizeof(wchar_t));
    std::string result;
    if (QueryFullProcessImageNameW(hProc, 0, pathBuf, &len)) {
        std::wstring fullPath(pathBuf, len);
        size_t slash = fullPath.find_last_of(L"\\/");
        std::wstring fileName = (slash == std::wstring::npos) ? fullPath : fullPath.substr(slash + 1);
        result = wide_to_utf8(fileName);
    }
    CloseHandle(hProc);
    return result;
}

// Parses volume specification: "35" -> 0.35, "+10" / "-15" -> relative delta from current scalar.
static bool parse_scalar_target(const std::string& spec, float currentScalar, float& outScalar) {
    if (spec.empty()) return false;
    bool isRelative = (spec[0] == '+' || spec[0] == '-');
    char* endPtr = nullptr;
    float pct = std::strtof(spec.c_str(), &endPtr);
    if (endPtr == spec.c_str()) return false;

    float target = isRelative ? (currentScalar + pct / 100.0f) : (pct / 100.0f);
    if (target < 0.0f) target = 0.0f;
    if (target > 1.0f) target = 1.0f;
    outScalar = target;
    return true;
}

static int scalar_to_pct(float scalar) {
    int pct = static_cast<int>(std::lround(scalar * 100.0f));
    if (pct < 0) return 0;
    if (pct > 100) return 100;
    return pct;
}

// Shared volume/mute operation executor parameterized over IAudioEndpointVolume vs ISimpleAudioVolume.
template <typename GetVolFn, typename SetVolFn, typename GetMuteFn, typename SetMuteFn>
static bool apply_volume_ops(
    const std::vector<std::string>& ops,
    GetVolFn getVol,
    SetVolFn setVol,
    GetMuteFn getMute,
    SetMuteFn setMute,
    std::string& errorOut
) {
    for (const auto& opRaw : ops) {
        std::string op = to_lower_ascii(opRaw);
        if (op == "mute") {
            setMute(TRUE);
        } else if (op == "unmute") {
            setMute(FALSE);
        } else if (op == "toggle") {
            BOOL cur = FALSE;
            getMute(&cur);
            setMute(!cur);
        } else {
            float curLevel = 1.0f;
            getVol(&curLevel);
            float target = 1.0f;
            if (!parse_scalar_target(op, curLevel, target)) {
                errorOut = "Invalid volume or mute argument: " + opRaw;
                return false;
            }
            setVol(target);
        }
    }
    return true;
}

struct EndpointSummary {
    std::string id;
    std::string name;
    bool isDefault = false;
    int volumePct = 0;
    bool muted = false;
    float peak = 0.0f;
};

static EndpointSummary read_endpoint_summary(IMMDevice* dev, const std::string& defaultId) {
    EndpointSummary info;
    info.id = get_device_id(dev);
    info.name = get_device_friendly_name(dev);
    info.isDefault = (!defaultId.empty() && info.id == defaultId);

    ComPtr<IAudioEndpointVolume> epVol;
    if (SUCCEEDED(dev->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr, reinterpret_cast<void**>(epVol.put())))) {
        float level = 0.0f;
        BOOL muted = FALSE;
        if (SUCCEEDED(epVol->GetMasterVolumeLevelScalar(&level))) {
            info.volumePct = scalar_to_pct(level);
        }
        if (SUCCEEDED(epVol->GetMute(&muted))) {
            info.muted = (muted != FALSE);
        }
    }

    ComPtr<IAudioMeterInformation> meter;
    if (SUCCEEDED(dev->Activate(IID_IAudioMeterInformation_SDK, CLSCTX_ALL, nullptr, reinterpret_cast<void**>(meter.put())))) {
        float peak = 0.0f;
        if (SUCCEEDED(meter->GetPeakValue(&peak))) {
            info.peak = peak;
        }
    }
    return info;
}

static std::vector<EndpointSummary> list_endpoints_for_flow(IMMDeviceEnumerator* enumerator, EDataFlow flow) {
    std::vector<EndpointSummary> items;
    std::string defaultId;
    ComPtr<IMMDevice> defDev;
    if (SUCCEEDED(enumerator->GetDefaultAudioEndpoint(flow, eMultimedia, defDev.put()))) {
        defaultId = get_device_id(defDev.ptr);
    }

    ComPtr<IMMDeviceCollection> collection;
    if (FAILED(enumerator->EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, collection.put()))) {
        return items;
    }
    UINT count = 0;
    if (FAILED(collection->GetCount(&count))) return items;

    for (UINT i = 0; i < count; ++i) {
        ComPtr<IMMDevice> dev;
        if (SUCCEEDED(collection->Item(i, dev.put()))) {
            items.push_back(read_endpoint_summary(dev.ptr, defaultId));
        }
    }
    return items;
}

static void print_endpoints_json(const std::vector<EndpointSummary>& list) {
    std::cout << "[";
    for (size_t i = 0; i < list.size(); ++i) {
        const auto& e = list[i];
        if (i > 0) std::cout << ",";
        std::cout << "{\"id\":\"" << json_escape(e.id) << "\""
                  << ",\"name\":\"" << json_escape(e.name) << "\""
                  << ",\"default\":" << (e.isDefault ? "true" : "false")
                  << ",\"volume\":" << e.volumePct
                  << ",\"muted\":" << (e.muted ? "true" : "false")
                  << ",\"peak\":" << e.peak << "}";
    }
    std::cout << "]";
}

struct SessionIdentity {
    std::string app;
    std::string displayName;
    DWORD pid = 0;
    AudioSessionState state = AudioSessionStateInactive;
    bool isSystemSounds = false;
};

static bool extract_session_identity(IAudioSessionControl* ctrl, SessionIdentity& out) {
    if (!ctrl) return false;
    ctrl->GetState(&out.state);
    // Skip dead sessions that are no longer registered in the Windows mixer
    if (out.state == AudioSessionStateExpired) return false;

    ComPtr<IAudioSessionControl2> ctrl2;
    if (FAILED(ctrl->QueryInterface(__uuidof(IAudioSessionControl2), reinterpret_cast<void**>(ctrl2.put())))) {
        return false;
    }

    out.isSystemSounds = (ctrl2->IsSystemSoundsSession() == S_OK);
    ctrl2->GetProcessId(&out.pid);

    LPWSTR rawDisp = nullptr;
    if (SUCCEEDED(ctrl->GetDisplayName(&rawDisp)) && rawDisp) {
        out.displayName = wide_to_utf8(rawDisp);
        CoTaskMemFree(rawDisp);
    }

    out.app = out.isSystemSounds ? "System Sounds" : get_process_filename(out.pid);
    if (out.app.empty()) {
        out.app = !out.displayName.empty() ? out.displayName : ("PID:" + std::to_string(out.pid));
    }
    return true;
}

static bool open_default_session_enumerator(IMMDeviceEnumerator* enumerator, ComPtr<IAudioSessionEnumerator>& outEnum, std::string& errorOut) {
    ComPtr<IMMDevice> defOut;
    if (FAILED(enumerator->GetDefaultAudioEndpoint(eRender, eMultimedia, defOut.put())) || !defOut) {
        errorOut = "No active default playback device.";
        return false;
    }
    ComPtr<IAudioSessionManager2> sessMgr;
    if (FAILED(defOut->Activate(__uuidof(IAudioSessionManager2), CLSCTX_ALL, nullptr, reinterpret_cast<void**>(sessMgr.put())))) {
        errorOut = "Failed to activate IAudioSessionManager2.";
        return false;
    }
    if (FAILED(sessMgr->GetSessionEnumerator(outEnum.put()))) {
        errorOut = "Failed to enumerate audio sessions.";
        return false;
    }
    return true;
}

static int cmd_status(IMMDeviceEnumerator* enumerator) {
    auto outputs = list_endpoints_for_flow(enumerator, eRender);
    auto inputs = list_endpoints_for_flow(enumerator, eCapture);

    struct SessionEntry {
        SessionIdentity id;
        int volumePct;
        bool muted;
        float peak;
    };
    std::vector<SessionEntry> sessions;

    ComPtr<IAudioSessionEnumerator> sessEnum;
    std::string enumErr;
    if (open_default_session_enumerator(enumerator, sessEnum, enumErr)) {
        int count = 0;
        sessEnum->GetCount(&count);
        for (int i = 0; i < count; ++i) {
            ComPtr<IAudioSessionControl> ctrl;
            if (FAILED(sessEnum->GetSession(i, ctrl.put()))) continue;

            SessionIdentity id;
            if (!extract_session_identity(ctrl.ptr, id)) continue;

            int volPct = 100;
            bool muted = false;
            ComPtr<ISimpleAudioVolume> simpleVol;
            if (SUCCEEDED(ctrl->QueryInterface(__uuidof(ISimpleAudioVolume), reinterpret_cast<void**>(simpleVol.put())))) {
                float level = 1.0f;
                BOOL m = FALSE;
                if (SUCCEEDED(simpleVol->GetMasterVolume(&level))) volPct = scalar_to_pct(level);
                if (SUCCEEDED(simpleVol->GetMute(&m))) muted = (m != FALSE);
            }

            float peak = 0.0f;
            ComPtr<IAudioMeterInformation> meter;
            if (SUCCEEDED(ctrl->QueryInterface(IID_IAudioMeterInformation_SDK, reinterpret_cast<void**>(meter.put())))) {
                meter->GetPeakValue(&peak);
            }

            sessions.push_back({id, volPct, muted, peak});
        }
    }

    std::cout << "{\"ok\":true,\"outputs\":";
    print_endpoints_json(outputs);
    std::cout << ",\"inputs\":";
    print_endpoints_json(inputs);
    std::cout << ",\"sessions\":[";
    for (size_t i = 0; i < sessions.size(); ++i) {
        const auto& s = sessions[i];
        if (i > 0) std::cout << ",";
        std::cout << "{\"app\":\"" << json_escape(s.id.app) << "\""
                  << ",\"display_name\":\"" << json_escape(s.id.displayName) << "\""
                  << ",\"pid\":" << s.id.pid
                  << ",\"volume\":" << s.volumePct
                  << ",\"muted\":" << (s.muted ? "true" : "false")
                  << ",\"state\":\"" << ((s.id.state == AudioSessionStateActive) ? "active" : "inactive") << "\""
                  << ",\"peak\":" << s.peak
                  << ",\"system_sounds\":" << (s.id.isSystemSounds ? "true" : "false") << "}";
    }
    std::cout << "]}" << std::endl;
    return 0;
}

static int apply_endpoint_control(IMMDeviceEnumerator* enumerator, EDataFlow flow, const std::vector<std::string>& ops) {
    ComPtr<IMMDevice> dev;
    HRESULT hr = enumerator->GetDefaultAudioEndpoint(flow, eMultimedia, dev.put());
    if (FAILED(hr) || !dev) {
        print_error_json("No active default audio endpoint found for requested flow.");
        return 1;
    }

    std::string devName = get_device_friendly_name(dev.ptr);
    ComPtr<IAudioEndpointVolume> epVol;
    hr = dev->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr, reinterpret_cast<void**>(epVol.put()));
    if (FAILED(hr) || !epVol) {
        print_error_json("Failed to activate IAudioEndpointVolume on endpoint.");
        return 1;
    }

    std::string errMsg;
    if (!apply_volume_ops(
        ops,
        [&](float* lvl) { return epVol->GetMasterVolumeLevelScalar(lvl); },
        [&](float lvl) { return epVol->SetMasterVolumeLevelScalar(lvl, nullptr); },
        [&](BOOL* m) { return epVol->GetMute(m); },
        [&](BOOL m) { return epVol->SetMute(m, nullptr); },
        errMsg
    )) {
        print_error_json(errMsg);
        return 1;
    }

    float finalLevel = 0.0f;
    BOOL finalMute = FALSE;
    epVol->GetMasterVolumeLevelScalar(&finalLevel);
    epVol->GetMute(&finalMute);

    std::cout << "{\"ok\":true,\"device\":\"" << json_escape(devName) << "\""
              << ",\"flow\":\"" << (flow == eRender ? "output" : "input") << "\""
              << ",\"volume\":" << scalar_to_pct(finalLevel)
              << ",\"muted\":" << (finalMute ? "true" : "false") << "}" << std::endl;
    return 0;
}

static int cmd_app(IMMDeviceEnumerator* enumerator, const std::string& appQuery, const std::vector<std::string>& ops) {
    ComPtr<IAudioSessionEnumerator> sessEnum;
    std::string enumErr;
    if (!open_default_session_enumerator(enumerator, sessEnum, enumErr)) {
        print_error_json(enumErr);
        return 1;
    }

    std::string needle = to_lower_ascii(appQuery);
    int count = 0;
    sessEnum->GetCount(&count);

    struct UpdatedSession {
        std::string app;
        DWORD pid;
        int volume;
        bool muted;
    };
    std::vector<UpdatedSession> updated;

    for (int i = 0; i < count; ++i) {
        ComPtr<IAudioSessionControl> ctrl;
        if (FAILED(sessEnum->GetSession(i, ctrl.put()))) continue;

        SessionIdentity id;
        if (!extract_session_identity(ctrl.ptr, id)) continue;

        std::string appLower = to_lower_ascii(id.app);
        std::string dispLower = to_lower_ascii(id.displayName);
        if (needle.empty() || (appLower.find(needle) == std::string::npos && dispLower.find(needle) == std::string::npos)) {
            continue;
        }

        ComPtr<ISimpleAudioVolume> simpleVol;
        if (FAILED(ctrl->QueryInterface(__uuidof(ISimpleAudioVolume), reinterpret_cast<void**>(simpleVol.put())))) continue;

        std::string errMsg;
        if (!apply_volume_ops(
            ops,
            [&](float* lvl) { return simpleVol->GetMasterVolume(lvl); },
            [&](float lvl) { return simpleVol->SetMasterVolume(lvl, nullptr); },
            [&](BOOL* m) { return simpleVol->GetMute(m); },
            [&](BOOL m) { return simpleVol->SetMute(m, nullptr); },
            errMsg
        )) {
            print_error_json(errMsg);
            return 1;
        }

        float finalLevel = 1.0f;
        BOOL finalMute = FALSE;
        simpleVol->GetMasterVolume(&finalLevel);
        simpleVol->GetMute(&finalMute);
        updated.push_back({id.app, id.pid, scalar_to_pct(finalLevel), finalMute != FALSE});
    }

    if (updated.empty()) {
        print_error_json("No active audio session matched '" + appQuery + "'.");
        return 1;
    }

    std::cout << "{\"ok\":true,\"matched_count\":" << updated.size() << ",\"updated\":[";
    for (size_t i = 0; i < updated.size(); ++i) {
        if (i > 0) std::cout << ",";
        std::cout << "{\"app\":\"" << json_escape(updated[i].app) << "\""
                  << ",\"pid\":" << updated[i].pid
                  << ",\"volume\":" << updated[i].volume
                  << ",\"muted\":" << (updated[i].muted ? "true" : "false") << "}";
    }
    std::cout << "]}" << std::endl;
    return 0;
}

static int cmd_device(IMMDeviceEnumerator* enumerator, const std::string& query, EDataFlow flow) {
    std::string needle = to_lower_ascii(query);
    ComPtr<IMMDeviceCollection> collection;
    if (FAILED(enumerator->EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, collection.put()))) {
        print_error_json("Failed to enumerate active audio devices.");
        return 1;
    }

    UINT count = 0;
    collection->GetCount(&count);

    std::wstring matchedWideId;
    std::string matchedName;

    for (UINT i = 0; i < count; ++i) {
        ComPtr<IMMDevice> dev;
        if (FAILED(collection->Item(i, dev.put()))) continue;
        std::string name = get_device_friendly_name(dev.ptr);
        std::string id = get_device_id(dev.ptr);
        if (to_lower_ascii(name).find(needle) != std::string::npos || to_lower_ascii(id) == needle) {
            LPWSTR rawId = nullptr;
            if (SUCCEEDED(dev->GetId(&rawId)) && rawId) {
                matchedWideId = rawId;
                matchedName = name;
                CoTaskMemFree(rawId);
                break;
            }
        }
    }

    if (matchedWideId.empty()) {
        print_error_json("No active audio device matched '" + query + "'.");
        return 1;
    }

    ComPtr<IPolicyConfig> policyConfig;
    HRESULT hr = CoCreateInstance(
        CLSID_CPolicyConfigClient, nullptr, CLSCTX_ALL,
        IID_IPolicyConfig, reinterpret_cast<void**>(policyConfig.put())
    );
    if (FAILED(hr) || !policyConfig) {
        print_error_json("Failed to instantiate undocumented IPolicyConfig COM interface.");
        return 1;
    }

    // Apply across all three Windows endpoint roles so games, browsers, and voice apps follow the switch
    HRESULT hrConsole = policyConfig->SetDefaultEndpoint(matchedWideId.c_str(), eConsole);
    HRESULT hrMultimedia = policyConfig->SetDefaultEndpoint(matchedWideId.c_str(), eMultimedia);
    HRESULT hrComms = policyConfig->SetDefaultEndpoint(matchedWideId.c_str(), eCommunications);

    if (FAILED(hrConsole) || FAILED(hrMultimedia)) {
        print_error_json("IPolicyConfig::SetDefaultEndpoint rejected endpoint switch.");
        return 1;
    }

    std::cout << "{\"ok\":true,\"switched_to\":\"" << json_escape(matchedName) << "\""
              << ",\"communications_updated\":" << (SUCCEEDED(hrComms) ? "true" : "false") << "}" << std::endl;
    return 0;
}

int main() {
    SetConsoleOutputCP(CP_UTF8);

    // Parse full UTF-16 CLI arguments so non-ASCII Windows device names never get mangled by ANSI codepages
    int argc = 0;
    LPWSTR* wargv = CommandLineToArgvW(GetCommandLineW(), &argc);
    std::vector<std::string> args;
    if (wargv) {
        for (int i = 0; i < argc; ++i) {
            args.push_back(wide_to_utf8(wargv[i]));
        }
        LocalFree(wargv);
    }

    if (args.size() < 2) {
        print_error_json("Usage: audio_mgr <status | master [ops...] | mic [ops...] | app <name> [ops...] | device <name> [input|output]>");
        return 1;
    }

    HRESULT hrInit = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    if (FAILED(hrInit) && hrInit != RPC_E_CHANGED_MODE) {
        print_error_json("CoInitializeEx failed.");
        return 1;
    }

    int exitCode = 1;
    {
        ComPtr<IMMDeviceEnumerator> enumerator;
        HRESULT hr = CoCreateInstance(
            __uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
            IID_PPV_ARGS(enumerator.put())
        );
        if (FAILED(hr) || !enumerator) {
            print_error_json("Failed to create IMMDeviceEnumerator.");
        } else {
            std::string cmd = to_lower_ascii(args[1]);
            if (cmd == "status") {
                exitCode = cmd_status(enumerator.ptr);
            } else if (cmd == "master") {
                if (args.size() < 3) {
                    print_error_json("master requires at least one operation (0-100, +N, -N, mute, unmute, toggle).");
                } else {
                    std::vector<std::string> ops(args.begin() + 2, args.end());
                    exitCode = apply_endpoint_control(enumerator.ptr, eRender, ops);
                }
            } else if (cmd == "mic") {
                if (args.size() < 3) {
                    print_error_json("mic requires at least one operation (0-100, +N, -N, mute, unmute, toggle).");
                } else {
                    std::vector<std::string> ops(args.begin() + 2, args.end());
                    exitCode = apply_endpoint_control(enumerator.ptr, eCapture, ops);
                }
            } else if (cmd == "app") {
                if (args.size() < 4) {
                    print_error_json("app requires <name> and at least one operation (0-100, +N, -N, mute, unmute, toggle).");
                } else {
                    std::vector<std::string> ops(args.begin() + 3, args.end());
                    exitCode = cmd_app(enumerator.ptr, args[2], ops);
                }
            } else if (cmd == "device") {
                if (args.size() < 3) {
                    print_error_json("device requires <name_or_id>.");
                } else {
                    EDataFlow flow = eRender;
                    if (args.size() >= 4) {
                        std::string f = to_lower_ascii(args[3]);
                        if (f == "input" || f == "mic" || f == "capture") flow = eCapture;
                    }
                    exitCode = cmd_device(enumerator.ptr, args[2], flow);
                }
            } else {
                print_error_json("Unknown subcommand: " + args[1]);
            }
        }
    }

    if (SUCCEEDED(hrInit)) CoUninitialize();
    return exitCode;
}
