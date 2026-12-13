; tools/asm_kernels/simd_scan.asm - AVX2 32-byte-per-cycle SIMD byte pattern matcher
; Implementation details:
; Broadcasts needle[0] and needle[nlen - 1] into 256-bit YMM registers and sweeps haystack memory at
; 32 bytes per iteration via VPCMPEQB + VPAND + VPMOVMSKB, verifying interior bytes only when both
; endpoints hit in parallel. Tail positions below 32 bytes fall cleanly into scalar verification.

default rel
section .text

global asm_find_bytes_avx2

; uint64_t asm_find_bytes_avx2(
;     const uint8_t* haystack [rcx],
;     uint64_t       hlen     [rdx],
;     const uint8_t* needle   [r8],
;     uint64_t       nlen     [r9]
; )
; Returns zero-based byte index of first match, or 0xFFFFFFFFFFFFFFFF (-1) when not found.
asm_find_bytes_avx2:
    push rbx
    push rsi
    push rdi
    push r12
    push r13
    push r14
    push r15

    test r9, r9
    jz .ret_zero                ; Empty needle matches offset 0
    test rcx, rcx
    jz .ret_not_found
    test r8, r8
    jz .ret_not_found
    cmp rdx, r9
    jb .ret_not_found           ; Haystack shorter than needle

    mov rbx, rdx
    sub rbx, r9                 ; rbx = max_start_offset (inclusive)
    lea r10, [r9 - 1]           ; r10 = last_char_offset = nlen - 1

    ; Broadcast needle[0] -> ymm1 and needle[nlen - 1] -> ymm2
    movzx eax, byte [r8]
    vmovd xmm1, eax
    vpbroadcastb ymm1, xmm1

    movzx eax, byte [r8 + r10]
    vmovd xmm2, eax
    vpbroadcastb ymm2, xmm2

    xor rsi, rsi                ; rsi = current search start index in haystack
    lea r14, [rcx + r10]        ; r14 = haystack + (nlen - 1) so [r14 + rsi] uses valid 2-reg addressing

    ; SIMD loop requires at least 32 valid start offsets (rsi + 31 <= rbx)
    cmp rbx, 31
    jb .scalar_tail

    lea r12, [rbx - 31]         ; Upper bound (inclusive) for 32-byte SIMD start index

.avx2_loop:
    cmp rsi, r12
    ja .scalar_tail

    vmovdqu ymm3, [rcx + rsi]
    vmovdqu ymm4, [r14 + rsi]
    vpcmpeqb ymm3, ymm3, ymm1   ; Match candidate starts
    vpcmpeqb ymm4, ymm4, ymm2   ; Match candidate ends at +(nlen - 1)
    vpand ymm3, ymm3, ymm4      ; Filter candidates matching both ends simultaneously
    vpmovmskb eax, ymm3
    test eax, eax
    jnz .check_mask

    add rsi, 32
    jmp .avx2_loop

.check_mask:
    bsf edi, eax                ; edi = lowest bit index (0..31)
    lea r11, [rsi + rdi]        ; Candidate absolute index in haystack

    ; When nlen <= 2, start & end match already guarantees a complete match
    cmp r9, 2
    jbe .found_at_r11

    ; Verify interior bytes 1 .. (nlen - 2) without mutating rbx (max_start_offset) or eax (bitmask)
    lea r15, [rcx + r11]        ; Base pointer to candidate substring
    mov rdx, 1
.inner_cmp:
    cmp rdx, r10
    jae .found_at_r11
    movzx r13d, byte [r15 + rdx]
    cmp r13b, byte [r8 + rdx]
    jne .next_bit
    inc rdx
    jmp .inner_cmp

.found_at_r11:
    mov rax, r11
    jmp .cleanup_vzero

.next_bit:
    lea edx, [eax - 1]
    and eax, edx                ; Clear lowest set bit and inspect remaining hits in this 32B block
    jnz .check_mask

    add rsi, 32
    jmp .avx2_loop

.scalar_tail:
    cmp rsi, rbx
    ja .ret_not_found

.tail_pos_loop:
    lea r15, [rcx + rsi]
    xor rdx, rdx
.tail_byte_loop:
    cmp rdx, r9
    jae .found_at_rsi
    movzx eax, byte [r15 + rdx]
    cmp al, byte [r8 + rdx]
    jne .tail_advance
    inc rdx
    jmp .tail_byte_loop

.tail_advance:
    inc rsi
    cmp rsi, rbx
    jbe .tail_pos_loop

.ret_not_found:
    mov rax, -1
    jmp .cleanup_vzero

.found_at_rsi:
    mov rax, rsi
    jmp .cleanup_vzero

.ret_zero:
    xor eax, eax

.cleanup_vzero:
    vzeroupper
    pop r15
    pop r14
    pop r13
    pop r12
    pop rdi
    pop rsi
    pop rbx
    ret
