; tools/nt_syscall/nt_syscall.asm - Direct Ring-3 to Ring-0 NT syscall dispatcher and GS-segment TEB/PEB readers
; Implementation details:
; Bypasses ntdll.dll user-mode trampoline stubs by issuing raw x64 SYSCALL (0F 05) instructions with
; dynamically resolved System Service Numbers (SSNs), and reads TEB/PEB pointers directly from the GS segment.

default rel
section .text

global asm_read_teb
global asm_read_peb
global asm_nt_query_system_information

; void* asm_read_teb(void)
asm_read_teb:
    mov rax, gs:[0x30]          ; Read linear NT_TIB Self pointer from GS:0x30
    ret

; void* asm_read_peb(void)
asm_read_peb:
    mov rax, gs:[0x60]          ; Read TEB->ProcessEnvironmentBlock pointer directly from GS:0x60
    ret

; int32_t asm_nt_query_system_information(
;     uint32_t ssn      [rcx],
;     uint32_t cls      [rdx -> syscall r10],
;     void*    buf      [r8  -> syscall rdx],
;     uint32_t buf_len  [r9  -> syscall r8],
;     uint32_t* ret_len [rsp+40 -> syscall r9]
; )
asm_nt_query_system_information:
    mov eax, ecx                ; Load resolved System Service Number into EAX
    mov r10, rdx                ; Kernel syscall ABI expects arg1 in R10 because SYSCALL clobbers RCX with RIP
    mov rdx, r8                 ; Syscall arg2 -> RDX
    mov r8, r9                  ; Syscall arg3 -> R8
    mov r9, qword [rsp + 40]    ; Syscall arg4 -> R9 (5th C argument past return address + 32B shadow space)
    syscall                     ; Execute Ring-3 -> Ring-0 kernel transition (KiSystemCall64)
    ret                         ; Return raw NTSTATUS in EAX

