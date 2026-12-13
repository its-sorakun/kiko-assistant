; tools/dxgi_capture/avx2_scan.asm - AVX2 SIMD BGRA black-screen and luminance scanner
; Implementation details:
; Scans 32-bit BGRA frame buffers at 32 bytes (8 pixels) per iteration using 256-bit YMM registers.
; Masks out the Alpha byte (0x00FFFFFF per pixel), computes 8-byte packed absolute sums via VPSADBW
; against zero, accumulates four 64-bit QWORD lanes in parallel, folds horizontally into RAX, handles
; remaining tail pixels in scalar registers, and executes VZEROUPPER per Intel/AMD ABI guidelines.

default rel

section .rdata align=32
    rgb_mask_dword dd 0x00FFFFFF

section .text

global asm_scan_bgra_rgb_sum_avx2

; uint64_t asm_scan_bgra_rgb_sum_avx2(const uint8_t* pixels [rcx], uint64_t pixel_count [rdx])
asm_scan_bgra_rgb_sum_avx2:
    xor eax, eax                ; Scalar fallback accumulator / tail accumulator = 0
    test rcx, rcx
    jz .done
    test rdx, rdx
    jz .done

    vpxor ymm2, ymm2, ymm2      ; ymm2 = 4x 64-bit running RGB sum accumulators
    vpxor ymm3, ymm3, ymm3      ; ymm3 = zero vector for VPSADBW byte summing
    vpbroadcastd ymm4, [rel rgb_mask_dword] ; Mask out Alpha channel (byte 3 of each BGRA pixel)

    mov r9, rdx
    shr r9, 3                   ; r9 = number of 8-pixel (32-byte) AVX2 chunks
    jz .tail_setup

.loop_8px:
    vmovdqu ymm0, [rcx]         ; Load 8 BGRA pixels (32 bytes)
    vpand ymm0, ymm0, ymm4      ; Zero Alpha byte while keeping B, G, R bytes
    vpsadbw ymm0, ymm0, ymm3    ; Sum bytes in 8-byte lanes -> 4x 64-bit lane sums
    vpaddq ymm2, ymm2, ymm0     ; Accumulate into 64-bit lanes (no overflow up to billions of pixels)
    add rcx, 32
    dec r9
    jnz .loop_8px

    ; Horizontal reduction of ymm2 (4x uint64_t) -> scalar rax
    vextracti128 xmm1, ymm2, 1  ; High 128 bits -> xmm1
    vpaddq xmm2, xmm2, xmm1     ; 2x uint64_t sums
    vpshufd xmm1, xmm2, 0xEE    ; Upper qword -> lower qword of xmm1
    vpaddq xmm2, xmm2, xmm1
    vmovq rax, xmm2             ; Total SIMD RGB byte sum -> rax

.tail_setup:
    vzeroupper                  ; Prevent AVX-to-SSE state transition penalties in caller
    and rdx, 7                  ; rdx = leftover tail pixels (0..7)
    jz .done

.tail_loop:
    movzx r8d, byte [rcx]       ; B
    movzx r9d, byte [rcx + 1]   ; G
    movzx r10d, byte [rcx + 2]  ; R (skip Alpha at +3)
    add rax, r8
    add rax, r9
    add rax, r10
    add rcx, 4
    dec rdx
    jnz .tail_loop

.done:
    ret

