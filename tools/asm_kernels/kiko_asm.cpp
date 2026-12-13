// tools/asm_kernels/kiko_asm.cpp - Native Win64 C++/NASM shared kernel DLL (kiko_asm.dll)
// Implementation details:
// Binds NASM x64 routines for AVX2+FMA cosine similarity, AVX2 byte pattern scanning, RDRAND/RDSEED
// hardware entropy generation, and hardware AES-NI-128 CBC encryption/decryption (authenticated with
// iterated SHA-256 key derivation and HMAC-SHA256 via Windows CNG bcrypt.dll). Enforces CPUID + XGETBV
// vendor-aware capability validation before dispatching silicon instructions on Intel and AMD CPUs.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include <windows.h>
#include <bcrypt.h>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

extern "C" {
    float asm_cosine_similarity_f32(const float* q, const float* v, uint64_t dim);
    uint64_t asm_find_bytes_avx2(const uint8_t* haystack, uint64_t hlen, const uint8_t* needle, uint64_t nlen);
    uint64_t asm_find_bytes_nocase_avx2(const uint8_t* haystack, uint64_t hlen, const uint8_t* needle, uint64_t nlen);
    int32_t asm_has_null_avx2(const uint8_t* data, uint64_t len);
    void asm_cpuid_raw(uint32_t leaf, uint32_t subleaf, uint32_t out_regs[4]);
    uint64_t asm_xgetbv_raw(uint32_t xcr);
    int32_t asm_rdrand64(uint64_t* out_val);
    int32_t asm_rdseed64(uint64_t* out_val);
    void asm_aes128_expand_enc_keys(const uint8_t key16[16], uint8_t enc_keys[176]);
    void asm_aes128_expand_dec_keys(const uint8_t enc_keys[176], uint8_t dec_keys[176]);
    void asm_aes128_cbc_encrypt(const uint8_t enc_keys[176], uint8_t iv[16], uint8_t* buf, uint64_t blocks);
    void asm_aes128_cbc_decrypt(const uint8_t dec_keys[176], uint8_t iv[16], uint8_t* buf, uint64_t blocks);
}

struct CryptoCaps {
    std::string vendor;
    std::string brand;
    bool isIntel = false;
    bool isAmd = false;
    bool hypervisor = false;
    bool hasAesNi = false;
    bool hasVaes = false;
    bool hasPclmulqdq = false;
    bool hasAvx = false;
    bool hasAvx2 = false;
    bool hasFma = false;
    bool hasRdrand = false;
    bool hasRdseed = false;
    uint64_t xcr0 = 0;
};

static std::string trim_str(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

static CryptoCaps probe_crypto_caps() {
    CryptoCaps caps;
    uint32_t r0[4] = {0};
    asm_cpuid_raw(0, 0, r0);
    uint32_t maxLeaf = r0[0];

    char vbuf[13] = {0};
    std::memcpy(vbuf + 0, &r0[1], 4);
    std::memcpy(vbuf + 4, &r0[3], 4);
    std::memcpy(vbuf + 8, &r0[2], 4);
    caps.vendor = vbuf;
    caps.isIntel = (caps.vendor == "GenuineIntel");
    caps.isAmd = (caps.vendor == "AuthenticAMD");

    uint32_t rExtMax[4] = {0};
    asm_cpuid_raw(0x80000000u, 0, rExtMax);
    if (rExtMax[0] >= 0x80000004u) {
        char bbuf[49] = {0};
        uint32_t b0[4], b1[4], b2[4];
        asm_cpuid_raw(0x80000002u, 0, b0);
        asm_cpuid_raw(0x80000003u, 0, b1);
        asm_cpuid_raw(0x80000004u, 0, b2);
        std::memcpy(bbuf + 0, b0, 16);
        std::memcpy(bbuf + 16, b1, 16);
        std::memcpy(bbuf + 32, b2, 16);
        caps.brand = trim_str(bbuf);
    }

    if (maxLeaf >= 1) {
        uint32_t r1[4] = {0};
        asm_cpuid_raw(1, 0, r1);
        caps.hasPclmulqdq = (r1[2] & (1u << 1)) != 0;
        caps.hasFma = (r1[2] & (1u << 12)) != 0;
        caps.hasAesNi = (r1[2] & (1u << 25)) != 0;
        bool osxsave = (r1[2] & (1u << 27)) != 0;
        bool cpuAvx = (r1[2] & (1u << 28)) != 0;
        caps.hasRdrand = (r1[2] & (1u << 30)) != 0;
        caps.hypervisor = (r1[2] & (1u << 31)) != 0;

        bool osYmm = false;
        if (osxsave) {
            caps.xcr0 = asm_xgetbv_raw(0);
            osYmm = (caps.xcr0 & 0x6) == 0x6;
        }
        caps.hasAvx = cpuAvx && osYmm;
        caps.hasFma = caps.hasFma && osYmm;

        if (maxLeaf >= 7) {
            uint32_t r7[4] = {0};
            asm_cpuid_raw(7, 0, r7);
            caps.hasAvx2 = ((r7[1] & (1u << 5)) != 0) && osYmm;
            caps.hasRdseed = (r7[1] & (1u << 18)) != 0;
            caps.hasVaes = ((r7[2] & (1u << 9)) != 0) && osYmm;
        }
    }
    return caps;
}

static const CryptoCaps& cached_caps() {
    static CryptoCaps c = probe_crypto_caps();
    return c;
}

static void write_str_buf(char* outBuf, int bufSize, const std::string& msg) {
    if (!outBuf || bufSize <= 0) return;
    size_t copyLen = (msg.size() < static_cast<size_t>(bufSize - 1)) ? msg.size() : static_cast<size_t>(bufSize - 1);
    std::memcpy(outBuf, msg.data(), copyLen);
    outBuf[copyLen] = '\0';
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

// Formats explicit vendor-specific diagnostics when hardware crypto instructions are unavailable.
static std::string build_aesni_error(const CryptoCaps& caps) {
    if (caps.isIntel) {
        std::string extra = caps.hypervisor
            ? "Hypervisor/VM may be masking CPUID.1:ECX[25] on this Intel host."
            : "Intel Pentium/Celeron SKUs or legacy Intel generations/BIOS settings often fuse off AES-NI.";
        return "Hardware AES-NI unavailable on Intel CPU ('" + caps.brand + "'). " + extra;
    }
    if (caps.isAmd) {
        return "Hardware AES-NI (CPUID.1:ECX[25]) unavailable on AMD CPU ('" + caps.brand + "'). Check hypervisor or BIOS settings.";
    }
    return "Hardware AES-NI unsupported on host CPU vendor '" + caps.vendor + "' ('" + caps.brand + "').";
}

static float scalar_cosine_similarity_f32(const float* q, const float* v, uint64_t dim) {
    if (!q || !v || dim == 0) return 0.0f;
    double dot = 0.0, nq = 0.0, nv = 0.0;
    for (uint64_t i = 0; i < dim; ++i) {
        double a = q[i], b = v[i];
        dot += a * b;
        nq += a * a;
        nv += b * b;
    }
    double denomSq = nq * nv;
    if (denomSq <= 0.0) return 0.0f;
    return static_cast<float>(dot / std::sqrt(denomSq));
}

static uint64_t scalar_find_bytes(const uint8_t* h, uint64_t hl, const uint8_t* n, uint64_t nl) {
    if (nl == 0) return 0;
    if (!h || !n || nl > hl) return ~0ULL;
    uint64_t limit = hl - nl;
    for (uint64_t i = 0; i <= limit; ++i) {
        if (h[i] == n[0] && std::memcmp(h + i, n, nl) == 0) return i;
    }
    return ~0ULL;
}

static inline uint8_t fold_ascii_byte(uint8_t b) {
    return (b >= 'A' && b <= 'Z') ? static_cast<uint8_t>(b | 0x20) : b;
}

static uint64_t scalar_find_bytes_nocase(const uint8_t* h, uint64_t hl, const uint8_t* n, uint64_t nl) {
    if (nl == 0) return 0;
    if (!h || !n || nl > hl) return ~0ULL;
    uint64_t limit = hl - nl;
    uint8_t first = fold_ascii_byte(n[0]);
    for (uint64_t i = 0; i <= limit; ++i) {
        if (fold_ascii_byte(h[i]) != first) continue;
        bool match = true;
        for (uint64_t j = 1; j < nl; ++j) {
            if (fold_ascii_byte(h[i + j]) != fold_ascii_byte(n[j])) {
                match = false;
                break;
            }
        }
        if (match) return i;
    }
    return ~0ULL;
}

static int32_t scalar_has_null(const uint8_t* data, uint64_t len) {
    if (!data || len == 0) return 0;
    return (std::memchr(data, 0, len) != nullptr) ? 1 : 0;
}

// Windows CNG SHA-256 and HMAC-SHA256 helpers used strictly for passphrase KDF & ciphertext integrity tag
static bool sha256_hash(const uint8_t* data, size_t len, uint8_t out32[32]) {
    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    bool ok = false;
    if (BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, 0) >= 0) {
        if (BCryptCreateHash(hAlg, &hHash, nullptr, 0, nullptr, 0, 0) >= 0) {
            if (BCryptHashData(hHash, const_cast<PUCHAR>(data), static_cast<ULONG>(len), 0) >= 0 &&
                BCryptFinishHash(hHash, out32, 32, 0) >= 0) {
                ok = true;
            }
            BCryptDestroyHash(hHash);
        }
        BCryptCloseAlgorithmProvider(hAlg, 0);
    }
    return ok;
}

static bool hmac_sha256(const uint8_t key[16], const uint8_t* data, size_t len, uint8_t out32[32]) {
    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    bool ok = false;
    if (BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, BCRYPT_ALG_HANDLE_HMAC_FLAG) >= 0) {
        if (BCryptCreateHash(hAlg, &hHash, nullptr, 0, const_cast<PUCHAR>(key), 16, 0) >= 0) {
            if (BCryptHashData(hHash, const_cast<PUCHAR>(data), static_cast<ULONG>(len), 0) >= 0 &&
                BCryptFinishHash(hHash, out32, 32, 0) >= 0) {
                ok = true;
            }
            BCryptDestroyHash(hHash);
        }
        BCryptCloseAlgorithmProvider(hAlg, 0);
    }
    return ok;
}

// Key stretching: 20,000 iterated SHA-256 rounds over (salt || passphrase) -> 16B AES key + 16B HMAC key
static bool derive_keys(const char* passphrase, size_t passLen, const uint8_t salt[16], uint8_t outEncKey[16], uint8_t outMacKey[16]) {
    std::vector<uint8_t> initBuf(16 + passLen);
    std::memcpy(initBuf.data(), salt, 16);
    if (passLen > 0) std::memcpy(initBuf.data() + 16, passphrase, passLen);

    uint8_t digest[32] = {0};
    if (!sha256_hash(initBuf.data(), initBuf.size(), digest)) return false;

    for (int iter = 1; iter < 20000; ++iter) {
        if (!sha256_hash(digest, 32, digest)) return false;
    }

    std::memcpy(outEncKey, digest, 16);
    std::memcpy(outMacKey, digest + 16, 16);
    SecureZeroMemory(digest, sizeof(digest));
    SecureZeroMemory(initBuf.data(), initBuf.size());
    return true;
}

extern "C" {

__declspec(dllexport) float kiko_cosine_similarity_f32(const float* q, const float* v, uint64_t dim) {
    const CryptoCaps& caps = cached_caps();
    if (caps.hasAvx2 && caps.hasFma) {
        return asm_cosine_similarity_f32(q, v, dim);
    }
    return scalar_cosine_similarity_f32(q, v, dim);
}

__declspec(dllexport) uint64_t kiko_find_bytes(const uint8_t* haystack, uint64_t hlen, const uint8_t* needle, uint64_t nlen) {
    const CryptoCaps& caps = cached_caps();
    if (caps.hasAvx2) {
        return asm_find_bytes_avx2(haystack, hlen, needle, nlen);
    }
    return scalar_find_bytes(haystack, hlen, needle, nlen);
}

__declspec(dllexport) uint64_t kiko_find_bytes_nocase(const uint8_t* haystack, uint64_t hlen, const uint8_t* needle, uint64_t nlen) {
    const CryptoCaps& caps = cached_caps();
    if (caps.hasAvx2) {
        return asm_find_bytes_nocase_avx2(haystack, hlen, needle, nlen);
    }
    return scalar_find_bytes_nocase(haystack, hlen, needle, nlen);
}

__declspec(dllexport) int32_t kiko_has_null_byte(const uint8_t* data, uint64_t len) {
    const CryptoCaps& caps = cached_caps();
    if (caps.hasAvx2) {
        return asm_has_null_avx2(data, len);
    }
    return scalar_has_null(data, len);
}

__declspec(dllexport) int32_t kiko_crypto_probe_json(char* outBuf, int bufSize) {
    const CryptoCaps& caps = cached_caps();
    std::string status = caps.hasAesNi ? "READY" : build_aesni_error(caps);
    std::string json = std::string("{")
        + "\"vendor\":\"" + json_escape(caps.vendor) + "\""
        + ",\"brand\":\"" + json_escape(caps.brand) + "\""
        + ",\"is_intel\":" + (caps.isIntel ? "true" : "false")
        + ",\"is_amd\":" + (caps.isAmd ? "true" : "false")
        + ",\"hypervisor\":" + (caps.hypervisor ? "true" : "false")
        + ",\"xcr0\":" + std::to_string(caps.xcr0)
        + ",\"aes_ni\":" + (caps.hasAesNi ? "true" : "false")
        + ",\"vaes\":" + (caps.hasVaes ? "true" : "false")
        + ",\"pclmulqdq\":" + (caps.hasPclmulqdq ? "true" : "false")
        + ",\"avx\":" + (caps.hasAvx ? "true" : "false")
        + ",\"avx2\":" + (caps.hasAvx2 ? "true" : "false")
        + ",\"fma\":" + (caps.hasFma ? "true" : "false")
        + ",\"rdrand\":" + (caps.hasRdrand ? "true" : "false")
        + ",\"rdseed\":" + (caps.hasRdseed ? "true" : "false")
        + ",\"aes_status\":\"" + json_escape(status) + "\""
        + "}";
    write_str_buf(outBuf, bufSize, json);
    return caps.hasAesNi ? 1 : 0;
}

// Generates `length` hardware random bytes using RDSEED (preferred) or RDRAND with stuck-all-ones detection.
// Returns 1 on success, <= 0 on failure with human-readable error written into `infoOut`.
__declspec(dllexport) int32_t kiko_hw_random_bytes(uint8_t* outBuf, uint32_t length, int32_t preferRdseed, char* infoOut, int infoOutSize) {
    if (!outBuf || length == 0) {
        write_str_buf(infoOut, infoOutSize, "Invalid destination buffer or zero length.");
        return -1;
    }

    const CryptoCaps& caps = cached_caps();
    bool useRdseed = (preferRdseed != 0) && caps.hasRdseed;
    if (!useRdseed && !caps.hasRdrand) {
        std::string cpuNote = caps.isIntel
            ? "Older Intel CPU ('" + caps.brand + "') lacks RDRAND (added in Ivy Bridge) and RDSEED (added in Broadwell)."
            : "CPU '" + caps.brand + "' lacks RDRAND/RDSEED instructions.";
        write_str_buf(infoOut, infoOutSize, cpuNote);
        return -10;
    }

    const char* activeSource = useRdseed ? "RDSEED" : "RDRAND";
    uint32_t pos = 0;
    int consecutiveAllOnes = 0;

    while (pos < length) {
        uint64_t word = 0;
        int ok = useRdseed ? asm_rdseed64(&word) : asm_rdrand64(&word);

        // If RDSEED pool temporarily depletes, fall back to RDRAND when available
        if (!ok && useRdseed && caps.hasRdrand) {
            activeSource = "RDRAND (RDSEED fallback)";
            ok = asm_rdrand64(&word);
        }

        if (!ok) {
            write_str_buf(infoOut, infoOutSize, "Hardware RNG underflow after 32 retries (" + std::string(activeSource) + ").");
            return -3;
        }

        if (word == 0xFFFFFFFFFFFFFFFFULL) {
            if (++consecutiveAllOnes >= 2) {
                write_str_buf(infoOut, infoOutSize, "Hardware RNG fault on " + caps.vendor + ": repeated 0xFFFFFFFFFFFFFFFF (AGESA/firmware RDRAND defect).");
                return -2;
            }
        } else {
            consecutiveAllOnes = 0;
        }

        uint32_t chunk = (length - pos < 8) ? (length - pos) : 8;
        std::memcpy(outBuf + pos, &word, chunk);
        pos += chunk;
    }

    write_str_buf(infoOut, infoOutSize, std::string(activeSource) + " (" + caps.vendor + ")");
    return 1;
}

static const uint8_t VAULT_MAGIC[5] = {'K', 'I', 'K', 'O', '1'};

// Output layout: [Magic 5B | Salt 16B | IV 16B | Ciphertext (padded N*16B) | HMAC-SHA256 32B]
__declspec(dllexport) int32_t kiko_aes_encrypt(
    const uint8_t* plaintext,
    uint32_t ptLen,
    const char* passphrase,
    uint8_t* outBuf,
    uint32_t* outLen,
    char* errOut,
    int errOutSize
) {
    const CryptoCaps& caps = cached_caps();
    if (!caps.hasAesNi) {
        write_str_buf(errOut, errOutSize, build_aesni_error(caps));
        return caps.isIntel ? -11 : -10;
    }
    if (!passphrase || passphrase[0] == '\0') {
        write_str_buf(errOut, errOutSize, "Passphrase cannot be empty.");
        return -2;
    }

    uint32_t padLen = 16 - (ptLen % 16);
    uint32_t paddedLen = ptLen + padLen;
    uint32_t totalNeeded = 5 + 16 + 16 + paddedLen + 32;
    if (!outLen) return -1;
    if (!outBuf || *outLen < totalNeeded) {
        *outLen = totalNeeded;
        write_str_buf(errOut, errOutSize, "Output buffer too small.");
        return -4;
    }

    uint8_t saltIv[32] = {0};
    char rngInfo[256] = {0};
    int32_t rngRc = kiko_hw_random_bytes(saltIv, 32, 0, rngInfo, sizeof(rngInfo));
    if (rngRc <= 0) {
        write_str_buf(errOut, errOutSize, std::string("Hardware IV/Salt RNG failed: ") + rngInfo);
        return -5;
    }

    uint8_t encKey[16] = {0}, macKey[16] = {0};
    if (!derive_keys(passphrase, std::strlen(passphrase), saltIv, encKey, macKey)) {
        write_str_buf(errOut, errOutSize, "CNG SHA-256 key derivation failed.");
        return -6;
    }

    std::memcpy(outBuf, VAULT_MAGIC, 5);
    std::memcpy(outBuf + 5, saltIv, 16);       // Salt
    std::memcpy(outBuf + 21, saltIv + 16, 16); // IV

    uint8_t* cipherPtr = outBuf + 37;
    if (ptLen > 0 && plaintext) std::memcpy(cipherPtr, plaintext, ptLen);
    std::memset(cipherPtr + ptLen, static_cast<int>(padLen), padLen); // PKCS#7 padding

    uint8_t ivCopy[16];
    std::memcpy(ivCopy, outBuf + 21, 16);

    uint8_t roundKeys[176] = {0};
    asm_aes128_expand_enc_keys(encKey, roundKeys);
    asm_aes128_cbc_encrypt(roundKeys, ivCopy, cipherPtr, paddedLen / 16);

    uint8_t macTag[32] = {0};
    if (!hmac_sha256(macKey, outBuf, 37 + paddedLen, macTag)) {
        SecureZeroMemory(encKey, sizeof(encKey));
        SecureZeroMemory(macKey, sizeof(macKey));
        SecureZeroMemory(roundKeys, sizeof(roundKeys));
        write_str_buf(errOut, errOutSize, "CNG HMAC-SHA256 authentication failed.");
        return -7;
    }
    std::memcpy(outBuf + 37 + paddedLen, macTag, 32);

    SecureZeroMemory(encKey, sizeof(encKey));
    SecureZeroMemory(macKey, sizeof(macKey));
    SecureZeroMemory(roundKeys, sizeof(roundKeys));

    *outLen = totalNeeded;
    write_str_buf(errOut, errOutSize, "Encrypted via AES-NI-128-CBC (" + caps.vendor + ")");
    return 1;
}

__declspec(dllexport) int32_t kiko_aes_decrypt(
    const uint8_t* blob,
    uint32_t blobLen,
    const char* passphrase,
    uint8_t* outBuf,
    uint32_t* outLen,
    char* errOut,
    int errOutSize
) {
    const CryptoCaps& caps = cached_caps();
    if (!caps.hasAesNi) {
        write_str_buf(errOut, errOutSize, build_aesni_error(caps));
        return caps.isIntel ? -11 : -10;
    }
    if (!blob || blobLen < 5 + 16 + 16 + 16 + 32 || std::memcmp(blob, VAULT_MAGIC, 5) != 0) {
        write_str_buf(errOut, errOutSize, "Invalid vault payload header or truncated ciphertext.");
        return -2;
    }
    uint32_t cipherLen = blobLen - (37 + 32);
    if (cipherLen == 0 || (cipherLen % 16) != 0) {
        write_str_buf(errOut, errOutSize, "Malformed AES block alignment.");
        return -2;
    }
    if (!passphrase || passphrase[0] == '\0') {
        write_str_buf(errOut, errOutSize, "Passphrase cannot be empty.");
        return -2;
    }
    if (!outLen) return -1;
    if (!outBuf || *outLen < cipherLen) {
        *outLen = cipherLen;
        write_str_buf(errOut, errOutSize, "Output buffer too small.");
        return -4;
    }

    uint8_t encKey[16] = {0}, macKey[16] = {0};
    if (!derive_keys(passphrase, std::strlen(passphrase), blob + 5, encKey, macKey)) {
        write_str_buf(errOut, errOutSize, "CNG SHA-256 key derivation failed.");
        return -6;
    }

    // Constant-time HMAC verification BEFORE decrypting any AES blocks
    uint8_t expectedMac[32] = {0};
    if (!hmac_sha256(macKey, blob, 37 + cipherLen, expectedMac)) {
        SecureZeroMemory(encKey, sizeof(encKey));
        SecureZeroMemory(macKey, sizeof(macKey));
        write_str_buf(errOut, errOutSize, "CNG HMAC verification failed.");
        return -7;
    }

    const uint8_t* actualMac = blob + 37 + cipherLen;
    uint8_t macDiff = 0;
    for (int i = 0; i < 32; ++i) macDiff |= static_cast<uint8_t>(expectedMac[i] ^ actualMac[i]);
    if (macDiff != 0) {
        SecureZeroMemory(encKey, sizeof(encKey));
        SecureZeroMemory(macKey, sizeof(macKey));
        write_str_buf(errOut, errOutSize, "Authentication failed (HMAC mismatch): wrong passphrase or tampered vault blob.");
        return -8;
    }

    uint8_t ivCopy[16];
    std::memcpy(ivCopy, blob + 21, 16);
    std::memcpy(outBuf, blob + 37, cipherLen);

    uint8_t encKeys[176] = {0}, decKeys[176] = {0};
    asm_aes128_expand_enc_keys(encKey, encKeys);
    asm_aes128_expand_dec_keys(encKeys, decKeys);
    asm_aes128_cbc_decrypt(decKeys, ivCopy, outBuf, cipherLen / 16);

    SecureZeroMemory(encKey, sizeof(encKey));
    SecureZeroMemory(macKey, sizeof(macKey));
    SecureZeroMemory(encKeys, sizeof(encKeys));
    SecureZeroMemory(decKeys, sizeof(decKeys));

    // Validate PKCS#7 padding
    uint8_t pad = outBuf[cipherLen - 1];
    if (pad == 0 || pad > 16 || pad > cipherLen) {
        write_str_buf(errOut, errOutSize, "Invalid PKCS#7 padding.");
        return -9;
    }
    for (uint32_t i = cipherLen - pad; i < cipherLen; ++i) {
        if (outBuf[i] != pad) {
            write_str_buf(errOut, errOutSize, "Corrupt PKCS#7 padding.");
            return -9;
        }
    }

    *outLen = cipherLen - pad;
    write_str_buf(errOut, errOutSize, "Decrypted via AES-NI-128-CBC (" + caps.vendor + ")");
    return 1;
}

}

