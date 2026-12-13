// tools/nt_syscall/nt_probe.cpp - Direct NT syscall kernel telemetry & PEB inspection executable
// Implementation details:
// Reads TEB/PEB directly via NASM GS-segment primitives, parses ntdll.dll syscall stubs in memory
// to extract the System Service Number (SSN) for NtQuerySystemInformation (with Halo's Gate neighbor scan),
// and executes raw x64 SYSCALL transitions for SystemBasicInformation (0), SystemPerformanceInformation (2),
// and SystemProcessInformation (5), outputting structured JSON telemetry.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <winternl.h>
#include <cstdint>
#include <cstdio>
#include <iostream>
#include <vector>

#ifndef STATUS_INFO_LENGTH_MISMATCH
#define STATUS_INFO_LENGTH_MISMATCH static_cast<int32_t>(0xC0000004L)
#endif

extern "C" {
    void* asm_read_teb();
    void* asm_read_peb();
    int32_t asm_nt_query_system_information(
        uint32_t ssn,
        uint32_t info_class,
        void* buf,
        uint32_t buf_len,
        uint32_t* ret_len
    );
}

// Extracts the dynamic System Service Number from an unhooked x64 ntdll.dll syscall stub:
//   4C 8B D1         mov r10, rcx
//   B8 xx xx 00 00   mov eax, <SSN>
// If an inline EDR hook (0xE9 jmp) sits at offset 0, checks adjacent 32-byte stubs (Halo's Gate pattern).
static bool resolve_ntdll_ssn(const char* funcName, uint32_t& outSsn, bool& wasHooked) {
    HMODULE hNtdll = GetModuleHandleA("ntdll.dll");
    if (!hNtdll) return false;
    const uint8_t* fn = reinterpret_cast<const uint8_t*>(GetProcAddress(hNtdll, funcName));
    if (!fn) return false;

    auto read_stub = [](const uint8_t* p, uint32_t& ssn) -> bool {
        if (p[0] == 0x4C && p[1] == 0x8B && p[2] == 0xD1 && p[3] == 0xB8 && p[6] == 0x00 && p[7] == 0x00) {
            ssn = static_cast<uint32_t>(p[4]) | (static_cast<uint32_t>(p[5]) << 8);
            return true;
        }
        return false;
    };

    if (read_stub(fn, outSsn)) {
        wasHooked = false;
        return true;
    }

    // Fallback scan for neighboring 32-byte aligned ntdll stubs if an inline hook altered the prologue
    if (fn[0] == 0xE9 || fn[3] == 0xE9) {
        wasHooked = true;
        for (int delta = 1; delta <= 32; ++delta) {
            uint32_t neighborSsn = 0;
            if (read_stub(fn + delta * 32, neighborSsn) && neighborSsn >= static_cast<uint32_t>(delta)) {
                outSsn = neighborSsn - static_cast<uint32_t>(delta);
                return true;
            }
            if (read_stub(fn - delta * 32, neighborSsn)) {
                outSsn = neighborSsn + static_cast<uint32_t>(delta);
                return true;
            }
        }
    }
    return false;
}

static uint32_t count_peb_loaded_modules(const PPEB peb) {
    if (!peb || !peb->Ldr) return 0;
    LIST_ENTRY* head = &peb->Ldr->InMemoryOrderModuleList;
    uint32_t count = 0;
    for (LIST_ENTRY* curr = head->Flink; curr && curr != head && count < 4096; curr = curr->Flink) {
        ++count;
    }
    return count;
}

int main() {
    SetConsoleOutputCP(CP_UTF8);

    void* tebPtr = asm_read_teb();
    PPEB peb = reinterpret_cast<PPEB>(asm_read_peb());
    if (!peb) {
        std::cout << "{\"ok\":false,\"error\":\"Failed to read PEB from GS:[0x60].\"}" << std::endl;
        return 1;
    }

    uint32_t loadedModules = count_peb_loaded_modules(peb);

    uint32_t ssn = 0;
    bool stubHooked = false;
    if (!resolve_ntdll_ssn("NtQuerySystemInformation", ssn, stubHooked)) {
        std::cout << "{\"ok\":false,\"error\":\"Unable to resolve NtQuerySystemInformation SSN from ntdll.dll.\"}" << std::endl;
        return 1;
    }

    // Syscall 1: SystemBasicInformation (class 0)
    SYSTEM_BASIC_INFORMATION basicInfo{};
    uint32_t retLen = 0;
    int32_t stBasic = asm_nt_query_system_information(ssn, 0, &basicInfo, sizeof(basicInfo), &retLen);

    // Syscall 2: SystemPerformanceInformation (class 2)
    SYSTEM_PERFORMANCE_INFORMATION perfInfo{};
    int32_t stPerf = asm_nt_query_system_information(ssn, 2, &perfInfo, sizeof(perfInfo), &retLen);

    // Syscall 3: SystemProcessInformation (class 5) - dynamically sized kernel snapshot
    std::vector<uint8_t> procBuf(256 * 1024);
    int32_t stProc = STATUS_INFO_LENGTH_MISMATCH;
    for (int attempt = 0; attempt < 6; ++attempt) {
        uint32_t needed = 0;
        stProc = asm_nt_query_system_information(
            ssn, 5, procBuf.data(), static_cast<uint32_t>(procBuf.size()), &needed
        );
        if (stProc == STATUS_INFO_LENGTH_MISMATCH) {
            size_t nextSize = (needed > procBuf.size()) ? (needed + 65536) : (procBuf.size() * 2);
            procBuf.resize(nextSize);
        } else {
            break;
        }
    }

    uint64_t totalProcesses = 0;
    uint64_t totalThreads = 0;
    uint64_t totalHandles = 0;
    if (stProc >= 0) {
        size_t offset = 0;
        while (offset < procBuf.size()) {
            const auto* entry = reinterpret_cast<const SYSTEM_PROCESS_INFORMATION*>(procBuf.data() + offset);
            ++totalProcesses;
            totalThreads += entry->NumberOfThreads;
            totalHandles += entry->HandleCount;
            if (entry->NextEntryOffset == 0) break;
            offset += entry->NextEntryOffset;
        }
    }

    uint64_t pageBytes = (stBasic >= 0) ? basicInfo.PhysicalPageSize : 4096;
    uint64_t totalPhysPages = (stBasic >= 0) ? basicInfo.NumberOfPhysicalPages : 0;

    std::cout << "{"
              << "\"ok\":" << ((stBasic >= 0 && stPerf >= 0 && stProc >= 0) ? "true" : "false")
              << ",\"teb_addr\":\"0x" << std::hex << reinterpret_cast<uintptr_t>(tebPtr) << "\""
              << ",\"peb_addr\":\"0x" << reinterpret_cast<uintptr_t>(peb) << "\""
              << std::dec
              << ",\"being_debugged\":" << (peb->BeingDebugged ? "true" : "false")
              << ",\"session_id\":" << peb->SessionId
              << ",\"peb_loaded_modules\":" << loadedModules
              << ",\"nt_query_system_info_ssn\":" << ssn
              << ",\"ntdll_stub_hooked\":" << (stubHooked ? "true" : "false")
              << ",\"kernel_page_size\":" << pageBytes
              << ",\"physical_pages\":" << totalPhysPages
              << ",\"logical_processors\":" << static_cast<unsigned int>(basicInfo.NumberOfProcessors)
              << ",\"processes\":" << totalProcesses
              << ",\"threads\":" << totalThreads
              << ",\"kernel_handles\":" << totalHandles
              << ",\"available_pages\":" << perfInfo.AvailablePages
              << ",\"committed_pages\":" << perfInfo.TotalCommittedPages
              << ",\"commit_limit_pages\":" << perfInfo.TotalCommitLimit
              << ",\"page_faults\":" << perfInfo.PageFaults
              << ",\"paged_pool_pages\":" << perfInfo.PagedPoolUsage
              << ",\"nonpaged_pool_pages\":" << perfInfo.NonPagedPoolUsage
              << ",\"context_switches\":" << perfInfo.ContextSwitches
              << ",\"system_calls\":" << perfInfo.SystemCalls
              << "}" << std::endl;
    return 0;
}

