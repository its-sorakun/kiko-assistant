// tools/cpu_probe/cpu_probe.cpp - Silicon feature, cache, clock, and hypervisor probe backed by x64 NASM
// Implementation details:
// Invokes native assembly primitives (asm_cpuid, asm_rdtscp, asm_xgetbv) to bypass WMI/registry indirection
// and extract raw hardware vendor, brand string, L1/L2 cache topology, OS-active SIMD extensions (XCR0),
// virtualization/hypervisor presence, and calibrated TSC frequency in clean JSON.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>

extern "C" {
    void asm_cpuid(uint32_t leaf, uint32_t subleaf, uint32_t out_regs[4]);
    uint64_t asm_rdtscp(uint32_t* out_aux);
    uint64_t asm_rdtsc_lfence();
    uint64_t asm_xgetbv(uint32_t xcr_index);
}

static std::string json_escape(const std::string& s) {
    std::string out;
    for (unsigned char c : s) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c >= 0x20) out += static_cast<char>(c);
    }
    return out;
}

static std::string trim_ascii(const std::string& s) {
    size_t start = s.find_first_not_of(" \t\r\n");
    if (start == std::string::npos) return "";
    size_t end = s.find_last_not_of(" \t\r\n");
    return s.substr(start, end - start + 1);
}

int main() {
    SetConsoleOutputCP(CP_UTF8);

    uint32_t regs[4] = {0};
    asm_cpuid(0, 0, regs);
    uint32_t maxBasicLeaf = regs[0];

    // Leaf 0 places the 12-byte ASCII vendor ID across EBX, EDX, ECX (in that exact order)
    char vendorBuf[13] = {0};
    std::memcpy(vendorBuf + 0, &regs[1], 4);
    std::memcpy(vendorBuf + 4, &regs[3], 4);
    std::memcpy(vendorBuf + 8, &regs[2], 4);
    std::string vendor(vendorBuf);

    // Leaf 1 exposes family/model/stepping, basic ISA features, and ECX bit 31 (hypervisor present)
    uint32_t leaf1[4] = {0};
    if (maxBasicLeaf >= 1) asm_cpuid(1, 0, leaf1);

    uint32_t stepping = leaf1[0] & 0xF;
    uint32_t baseModel = (leaf1[0] >> 4) & 0xF;
    uint32_t baseFamily = (leaf1[0] >> 8) & 0xF;
    uint32_t extModel = (leaf1[0] >> 16) & 0xF;
    uint32_t extFamily = (leaf1[0] >> 20) & 0xFF;
    uint32_t family = (baseFamily == 0xF) ? (baseFamily + extFamily) : baseFamily;
    uint32_t model = (baseFamily == 0x6 || baseFamily == 0xF) ? ((extModel << 4) | baseModel) : baseModel;

    bool hasSse42 = (leaf1[2] & (1u << 20)) != 0;
    bool hasAesNi = (leaf1[2] & (1u << 25)) != 0;
    bool hasOsxsave = (leaf1[2] & (1u << 27)) != 0;
    bool cpuHasAvx = (leaf1[2] & (1u << 28)) != 0;
    bool hasFma = (leaf1[2] & (1u << 12)) != 0;
    bool hypervisorPresent = (leaf1[2] & (1u << 31)) != 0;

    // Query OS-enabled XCR0 via XGETBV to confirm Windows saves YMM/ZMM registers across context switches
    uint64_t xcr0 = 0;
    bool osAvxEnabled = false;
    bool osAvx512Enabled = false;
    if (hasOsxsave) {
        xcr0 = asm_xgetbv(0);
        osAvxEnabled = (xcr0 & 0x6) == 0x6;          // Bits 1 (XMM) + 2 (YMM)
        osAvx512Enabled = (xcr0 & 0xE6) == 0xE6;     // YMM + Opmask + ZMM_Hi256 + Hi16_ZMM
    }

    // Leaf 7 subleaf 0 exposes structured extended feature bits (AVX2, SHA, AVX-512F)
    uint32_t leaf7[4] = {0};
    if (maxBasicLeaf >= 7) asm_cpuid(7, 0, leaf7);
    bool cpuHasAvx2 = (leaf7[1] & (1u << 5)) != 0;
    bool cpuHasAvx512F = (leaf7[1] & (1u << 16)) != 0;
    bool hasSha = (leaf7[1] & (1u << 29)) != 0;

    bool activeAvx = cpuHasAvx && osAvxEnabled;
    bool activeAvx2 = cpuHasAvx2 && osAvxEnabled;
    bool activeAvx512 = cpuHasAvx512F && osAvx512Enabled;

    // Extended leaves (0x80000000+): Brand string, cache sizes, RDTSCP, SVM/NX, physical/virtual address bits
    uint32_t extMax[4] = {0};
    asm_cpuid(0x80000000u, 0, extMax);
    uint32_t maxExtLeaf = extMax[0];

    char brandBuf[49] = {0};
    if (maxExtLeaf >= 0x80000004u) {
        uint32_t b0[4], b1[4], b2[4];
        asm_cpuid(0x80000002u, 0, b0);
        asm_cpuid(0x80000003u, 0, b1);
        asm_cpuid(0x80000004u, 0, b2);
        std::memcpy(brandBuf + 0, b0, 16);
        std::memcpy(brandBuf + 16, b1, 16);
        std::memcpy(brandBuf + 32, b2, 16);
    }
    std::string brand = trim_ascii(brandBuf);

    bool hasRdtscp = false;
    bool hasSvm = false;
    uint32_t l1dKb = 0, l1iKb = 0, l2Kb = 0, l3Kb = 0, cacheLineBytes = 0;
    uint32_t physAddrBits = 0, virtAddrBits = 0;

    if (maxExtLeaf >= 0x80000001u) {
        uint32_t ext1[4] = {0};
        asm_cpuid(0x80000001u, 0, ext1);
        hasRdtscp = (ext1[3] & (1u << 27)) != 0;
        hasSvm = (ext1[2] & (1u << 2)) != 0;
    }
    if (maxExtLeaf >= 0x80000006u) {
        uint32_t ext5[4] = {0};
        uint32_t ext6[4] = {0};
        if (maxExtLeaf >= 0x80000005u && vendor == "AuthenticAMD") {
            asm_cpuid(0x80000005u, 0, ext5);
            l1dKb = (ext5[2] >> 24) & 0xFF;
            l1iKb = (ext5[3] >> 24) & 0xFF;
        }
        asm_cpuid(0x80000006u, 0, ext6);
        cacheLineBytes = ext6[2] & 0xFF;
        l2Kb = (ext6[2] >> 16) & 0xFFFF;
        l3Kb = ((ext6[3] >> 18) & 0x3FFF) * 512; // Encoded in 512KB units
    }
    if (maxExtLeaf >= 0x80000008u) {
        uint32_t ext8[4] = {0};
        asm_cpuid(0x80000008u, 0, ext8);
        physAddrBits = ext8[0] & 0xFF;
        virtAddrBits = (ext8[0] >> 8) & 0xFF;
    }

    // Hypervisor leaf 0x40000000 exposes hypervisor vendor string when running under KVM/Hyper-V/VMware
    std::string hvVendor = "Bare Metal (No Hypervisor)";
    if (hypervisorPresent) {
        uint32_t hv[4] = {0};
        asm_cpuid(0x40000000u, 0, hv);
        char hvBuf[13] = {0};
        std::memcpy(hvBuf + 0, &hv[1], 4);
        std::memcpy(hvBuf + 4, &hv[2], 4);
        std::memcpy(hvBuf + 8, &hv[3], 4);
        hvVendor = trim_ascii(hvBuf);
        if (hvVendor.empty()) hvVendor = "Hypervisor Detected";
    }

    // Measure live TSC tick rate across a 20ms QPC window using serialized RDTSCP/RDTSC
    LARGE_INTEGER qpcFreq, qpcStart, qpcNow;
    QueryPerformanceFrequency(&qpcFreq);
    uint32_t auxCoreId = 0;

    auto sample_tsc = [&](uint32_t* aux) -> uint64_t {
        return hasRdtscp ? asm_rdtscp(aux) : asm_rdtsc_lfence();
    };

    QueryPerformanceCounter(&qpcStart);
    uint64_t tscStart = sample_tsc(&auxCoreId);
    Sleep(20);
    uint64_t tscEnd = sample_tsc(&auxCoreId);
    QueryPerformanceCounter(&qpcNow);

    double elapsedSec = static_cast<double>(qpcNow.QuadPart - qpcStart.QuadPart) / static_cast<double>(qpcFreq.QuadPart);
    double tscMhz = (elapsedSec > 0.0) ? (static_cast<double>(tscEnd - tscStart) / (elapsedSec * 1e6)) : 0.0;

    std::cout << "{"
              << "\"ok\":true"
              << ",\"vendor\":\"" << json_escape(vendor) << "\""
              << ",\"brand\":\"" << json_escape(brand) << "\""
              << ",\"family\":" << family
              << ",\"model\":" << model
              << ",\"stepping\":" << stepping
              << ",\"hypervisor_present\":" << (hypervisorPresent ? "true" : "false")
              << ",\"environment\":\"" << json_escape(hvVendor) << "\""
              << ",\"xcr0\":" << xcr0
              << ",\"tsc_mhz\":" << tscMhz
              << ",\"tsc_now\":" << tscEnd
              << ",\"tsc_aux_id\":" << auxCoreId
              << ",\"addr_bits\":{\"physical\":" << physAddrBits << ",\"virtual\":" << virtAddrBits << "}"
              << ",\"cache_kb\":{\"line_bytes\":" << cacheLineBytes << ",\"l1d_per_core\":" << l1dKb
              << ",\"l1i_per_core\":" << l1iKb << ",\"l2_per_core\":" << l2Kb << ",\"l3_shared\":" << l3Kb << "}"
              << ",\"isa\":{"
              << "\"sse4_2\":" << (hasSse42 ? "true" : "false")
              << ",\"avx\":" << (activeAvx ? "true" : "false")
              << ",\"avx2\":" << (activeAvx2 ? "true" : "false")
              << ",\"avx512f\":" << (activeAvx512 ? "true" : "false")
              << ",\"fma\":" << (hasFma ? "true" : "false")
              << ",\"aes_ni\":" << (hasAesNi ? "true" : "false")
              << ",\"sha\":" << (hasSha ? "true" : "false")
              << ",\"amd_svm\":" << (hasSvm ? "true" : "false")
              << ",\"rdtscp\":" << (hasRdtscp ? "true" : "false")
              << "}"
              << "}" << std::endl;
    return 0;
}

