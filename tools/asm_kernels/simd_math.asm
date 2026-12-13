; tools/asm_kernels/simd_math.asm - 256-bit AVX2 + FMA fused float32 vector cosine similarity kernel
; Implementation details:
; Computes dot(q, v) / sqrt(dot(q, q) * dot(v, v)) across 8 single-precision floats per iteration
; using VFMADD231PS fused multiply-add instructions strictly within volatile YMM0-YMM4 registers
; (Microsoft x64 ABI compliant), handles non-multiple-of-8 tail lengths, guards zero magnitudes,
; and executes VZEROUPPER cleanly while preserving the scalar return float in XMM0.

default rel
section .text

global asm_cosine_similarity_f32

; float asm_cosine_similarity_f32(const float* q [rcx], const float* v [rdx], uint64_t dim [r8])
asm_cosine_similarity_f32:
    test rcx, rcx
    jz .return_zero
    test rdx, rdx
    jz .return_zero
    test r8, r8
    jz .return_zero

    vxorps ymm0, ymm0, ymm0     ; ymm0 = 8x dot(q, v) accumulators
    vxorps ymm1, ymm1, ymm1     ; ymm1 = 8x sum(q * q) accumulators
    vxorps ymm2, ymm2, ymm2     ; ymm2 = 8x sum(v * v) accumulators

    mov r9, r8
    shr r9, 3                   ; r9 = count of 8-float (32-byte) blocks
    jz .reduce_lanes

.loop_8f:
    vmovups ymm3, [rcx]
    vmovups ymm4, [rdx]
    vfmadd231ps ymm0, ymm3, ymm4 ; dot    += q * v
    vfmadd231ps ymm1, ymm3, ymm3 ; norm_q += q * q
    vfmadd231ps ymm2, ymm4, ymm4 ; norm_v += v * v
    add rcx, 32
    add rdx, 32
    dec r9
    jnz .loop_8f

.reduce_lanes:
    ; Fold upper 128 bits into lower 128 bits for each accumulator, then sum 4 lanes horizontally
    vextractf128 xmm3, ymm0, 1
    vaddps xmm0, xmm0, xmm3
    vhaddps xmm0, xmm0, xmm0
    vhaddps xmm0, xmm0, xmm0

    vextractf128 xmm3, ymm1, 1
    vaddps xmm1, xmm1, xmm3
    vhaddps xmm1, xmm1, xmm1
    vhaddps xmm1, xmm1, xmm1

    vextractf128 xmm3, ymm2, 1
    vaddps xmm2, xmm2, xmm3
    vhaddps xmm2, xmm2, xmm2
    vhaddps xmm2, xmm2, xmm2

    and r8, 7                   ; Leftover tail floats (0..7)
    jz .finalize

.tail_loop:
    vmovss xmm3, [rcx]
    vmovss xmm4, [rdx]
    vfmadd231ss xmm0, xmm3, xmm4
    vfmadd231ss xmm1, xmm3, xmm3
    vfmadd231ss xmm2, xmm4, xmm4
    add rcx, 4
    add rdx, 4
    dec r8
    jnz .tail_loop

.finalize:
    vmulss xmm1, xmm1, xmm2     ; denom_sq = sum(q*q) * sum(v*v)
    vxorps xmm3, xmm3, xmm3
    vucomiss xmm1, xmm3
    jbe .return_zero            ; Guard zero-norm or NaN inputs before dividing

    vsqrtss xmm1, xmm1, xmm1
    vdivss xmm0, xmm0, xmm1
    vzeroupper                  ; Keep lower 128-bit XMM0 return value intact while clearing upper YMM state
    ret

.return_zero:
    vxorps xmm0, xmm0, xmm0
    vzeroupper
    ret

