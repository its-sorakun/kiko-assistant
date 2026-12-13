; tools/asm_kernels/hw_crypto.asm - Hardware RNG (RDRAND/RDSEED), CPUID checks, and AES-NI-128 CBC engine
; Implementation details:
; Provides Microsoft x64 ABI primitives strictly using legacy SSE2/AES-NI instructions (no AVX required
; inside AES routines so older Intel Westmere/Ivy Bridge CPUs with AES-NI function safely alongside AMD Zen)
; plus RDRAND/RDSEED hardware entropy extraction with CF underflow retries and XGETBV validation.

default rel
section .text

global asm_cpuid_raw
global asm_xgetbv_raw
global asm_rdrand64
global asm_rdseed64
global asm_aes128_expand_enc_keys
global asm_aes128_expand_dec_keys
global asm_aes128_cbc_encrypt
global asm_aes128_cbc_decrypt

; void asm_cpuid_raw(uint32_t leaf [rcx], uint32_t subleaf [rdx], uint32_t out_regs[4] [r8])
asm_cpuid_raw:
    push rbx                    ; Non-volatile in Win64 ABI; CPUID clobbers EBX
    mov eax, ecx
    mov ecx, edx
    cpuid
    mov dword [r8], eax
    mov dword [r8 + 4], ebx
    mov dword [r8 + 8], ecx
    mov dword [r8 + 12], edx
    pop rbx
    ret

; uint64_t asm_xgetbv_raw(uint32_t xcr [ecx])
asm_xgetbv_raw:
    xgetbv
    shl rdx, 32
    or rax, rdx
    ret

; int32_t asm_rdrand64(uint64_t* out_val [rcx])
; Returns 1 on valid entropy capture, 0 after 32 hardware DRBG underflow retries.
asm_rdrand64:
    test rcx, rcx
    jz .rdrand_fail
    mov edx, 32
.rdrand_retry:
    rdrand rax
    jc .rdrand_ok
    dec edx
    jnz .rdrand_retry
.rdrand_fail:
    xor eax, eax
    ret
.rdrand_ok:
    mov qword [rcx], rax
    mov eax, 1
    ret

; int32_t asm_rdseed64(uint64_t* out_val [rcx])
; Returns 1 on valid physical TRNG seed capture, 0 after 32 retries.
asm_rdseed64:
    test rcx, rcx
    jz .rdseed_fail
    mov edx, 32
.rdseed_retry:
    rdseed rax
    jc .rdseed_ok
    pause
    dec edx
    jnz .rdseed_retry
.rdseed_fail:
    xor eax, eax
    ret
.rdseed_ok:
    mov qword [rcx], rax
    mov eax, 1
    ret

; Internal helper for AES-128 key expansion step: mutates xmm1 into next round key using xmm2 from aeskeygenassist
%macro AES128_KEY_STEP 2
    aeskeygenassist xmm2, xmm1, %1
    pshufd xmm2, xmm2, 0xFF
    movdqa xmm3, xmm1
    pslldq xmm3, 4
    pxor xmm1, xmm3
    pslldq xmm3, 4
    pxor xmm1, xmm3
    pslldq xmm3, 4
    pxor xmm1, xmm3
    pxor xmm1, xmm2
    movdqu [rdx + %2], xmm1
%endmacro

; void asm_aes128_expand_enc_keys(const uint8_t key16[16] [rcx], uint8_t enc_keys[176] [rdx])
asm_aes128_expand_enc_keys:
    movdqu xmm1, [rcx]
    movdqu [rdx], xmm1          ; Round 0 key
    AES128_KEY_STEP 0x01, 16
    AES128_KEY_STEP 0x02, 32
    AES128_KEY_STEP 0x04, 48
    AES128_KEY_STEP 0x08, 64
    AES128_KEY_STEP 0x10, 80
    AES128_KEY_STEP 0x20, 96
    AES128_KEY_STEP 0x40, 112
    AES128_KEY_STEP 0x80, 128
    AES128_KEY_STEP 0x1B, 144
    AES128_KEY_STEP 0x36, 160
    ret

; void asm_aes128_expand_dec_keys(const uint8_t enc_keys[176] [rcx], uint8_t dec_keys[176] [rdx])
; Derives Equivalent Inverse Cipher keys by applying AESIMC to middle round keys 9..1.
asm_aes128_expand_dec_keys:
    movdqu xmm0, [rcx + 160]    ; enc[10] -> dec[0]
    movdqu [rdx], xmm0

    %assign idx 1
    %rep 9
        %assign enc_off (10 - idx) * 16
        %assign dec_off idx * 16
        movdqu xmm0, [rcx + enc_off]
        aesimc xmm0, xmm0
        movdqu [rdx + dec_off], xmm0
        %assign idx idx + 1
    %endrep

    movdqu xmm0, [rcx]          ; enc[0] -> dec[10]
    movdqu [rdx + 160], xmm0
    ret

; void asm_aes128_cbc_encrypt(const uint8_t enc_keys[176] [rcx], uint8_t iv[16] [rdx], uint8_t* buf [r8], uint64_t blocks [r9])
asm_aes128_cbc_encrypt:
    test r9, r9
    jz .enc_done
    movdqu xmm1, [rdx]          ; xmm1 = chaining IV / previous ciphertext

.enc_block_loop:
    movdqu xmm0, [r8]
    pxor xmm0, xmm1             ; CBC XOR with previous ciphertext block

    movdqu xmm2, [rcx]
    pxor xmm0, xmm2             ; Round 0 key whitening

    %assign off 16
    %rep 9
        movdqu xmm2, [rcx + off]
        aesenc xmm0, xmm2
        %assign off off + 16
    %endrep

    movdqu xmm2, [rcx + 160]
    aesenclast xmm0, xmm2

    movdqu [r8], xmm0           ; Write encrypted block in-place
    movdqa xmm1, xmm0           ; Chain output ciphertext into next block's IV
    add r8, 16
    dec r9
    jnz .enc_block_loop

    movdqu [rdx], xmm1          ; Persist updated IV
.enc_done:
    ret

; void asm_aes128_cbc_decrypt(const uint8_t dec_keys[176] [rcx], uint8_t iv[16] [rdx], uint8_t* buf [r8], uint64_t blocks [r9])
asm_aes128_cbc_decrypt:
    test r9, r9
    jz .dec_done
    movdqu xmm1, [rdx]          ; xmm1 = chaining IV / previous ciphertext

.dec_block_loop:
    movdqu xmm0, [r8]
    movdqa xmm3, xmm0           ; Save original ciphertext block for next iteration's CBC XOR

    movdqu xmm2, [rcx]
    pxor xmm0, xmm2

    %assign off 16
    %rep 9
        movdqu xmm2, [rcx + off]
        aesdec xmm0, xmm2
        %assign off off + 16
    %endrep

    movdqu xmm2, [rcx + 160]
    aesdeclast xmm0, xmm2

    pxor xmm0, xmm1             ; Unchain CBC using saved previous ciphertext / IV
    movdqu [r8], xmm0           ; Store plaintext in-place
    movdqa xmm1, xmm3           ; Advance chaining vector
    add r8, 16
    dec r9
    jnz .dec_block_loop

    movdqu [rdx], xmm1
.dec_done:
    ret

