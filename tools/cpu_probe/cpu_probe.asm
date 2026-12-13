; tools/cpu_probe/cpu_probe.asm - Native x64 NASM silicon telemetry primitives (CPUID, RDTSCP, XGETBV)
; Implementation details:
; Exports Microsoft x64 ABI compliant assembly routines to execute privileged/non-C++ CPU instructions:
; CPUID for raw vendor, brand, cache geometry, feature bits, and hypervisor detection; RDTSCP/LFENCE+RDTSC
; for cycle-accurate timestamp counter reads; and XGETBV to inspect OS-enabled XCR0 SIMD register state.

default rel
section .text

global asm_cpuid
global asm_rdtscp
global asm_rdtsc_lfence
global asm_xgetbv

; void asm_cpuid(uint32_t leaf [rcx], uint32_t subleaf [rdx], uint32_t out_regs[4] [r8])
asm_cpuid:
    push rbx                    ; Preserve non-volatile RBX required by Microsoft x64 ABI (cpuid mutates EBX)
    mov eax, ecx                ; EAX = CPUID leaf
    mov ecx, edx                ; ECX = CPUID subleaf
    cpuid                       ; Returns EAX, EBX, ECX, EDX
    mov dword [r8], eax
    mov dword [r8 + 4], ebx
    mov dword [r8 + 8], ecx
    mov dword [r8 + 12], edx
    pop rbx
    ret

; uint64_t asm_rdtscp(uint32_t* out_aux [rcx])
asm_rdtscp:
    mov r8, rcx                 ; Save out_aux pointer before RDTSCP overwrites ECX with IA32_TSC_AUX
    rdtscp                      ; EDX:EAX = 64-bit serialized TSC, ECX = processor/core aux ID
    shl rdx, 32
    or rax, rdx
    test r8, r8
    jz .done_rdtscp
    mov dword [r8], ecx
.done_rdtscp:
    ret

; uint64_t asm_rdtsc_lfence(void)
asm_rdtsc_lfence:
    lfence                      ; Drain prior instructions before sampling timestamp counter
    rdtsc
    shl rdx, 32
    or rax, rdx
    ret

; uint64_t asm_xgetbv(uint32_t xcr_index [ecx])
asm_xgetbv:
    xgetbv                      ; ECX selects extended control register (0 = XCR0); returns EDX:EAX
    shl rdx, 32
    or rax, rdx
    ret

