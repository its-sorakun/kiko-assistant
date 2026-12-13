# tools/security.py - Hardware entropy (RDRAND/RDSEED), AES-NI vault, and AVX2 pattern scanning
# Implementation details:
# Exposes user-facing security and fast search tools powered by kiko_asm.dll (NASM x64 + C++):
# Intel/AMD hardware crypto capability probing, physical entropy generation, AES-NI-128-CBC +
# HMAC-SHA256 authenticated encryption/decryption, and 32-byte/cycle AVX2 file pattern scanning.

import base64
import ctypes
import json
import os
import string
from .asm_kernels import get_kiko_asm


def _probe_caps_dict() -> dict:
    asm_lib = get_kiko_asm()
    if asm_lib is None:
        return {"error": "kiko_asm.dll could not be loaded."}
    buf = ctypes.create_string_buffer(2048)
    asm_lib.kiko_crypto_probe_json(buf, len(buf))
    try:
        return json.loads(buf.value.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        return {"error": f"Invalid probe JSON: {exc}"}


def check_hardware_crypto_support() -> str:
    """
    Probes CPUID and XCR0 hardware cryptography and SIMD flags directly from silicon, distinguishing
    Intel (GenuineIntel) vs AMD (AuthenticAMD) and hypervisor support for AES-NI, VAES, PCLMULQDQ,
    AVX2, FMA, RDRAND, and RDSEED.
    """
    print("   [🔐 Inspecting silicon CPUID/XCR0 cryptography and SIMD flags...]")
    caps = _probe_caps_dict()
    if "error" in caps:
        return f"Hardware crypto probe error: {caps['error']}"

    return "\n".join([
        "=== Hardware Cryptography & SIMD Support ===",
        f"CPU Vendor: {caps.get('vendor')} | Model: {caps.get('brand')}",
        f"Hypervisor Active: {caps.get('hypervisor')} | OS XCR0: 0x{caps.get('xcr0', 0):x}",
        f"Symmetric AES: AES-NI={caps.get('aes_ni')} | VAES={caps.get('vaes')} | PCLMULQDQ={caps.get('pclmulqdq')}",
        f"Hardware RNG: RDSEED={caps.get('rdseed')} | RDRAND={caps.get('rdrand')}",
        f"Vector SIMD: AVX={caps.get('avx')} | AVX2={caps.get('avx2')} | FMA={caps.get('fma')}",
        f"Vault Engine Status: {caps.get('aes_status')}",
    ])


def generate_hardware_random(length: int = 24, mode: str = "password") -> str:
    """
    Generates cryptographically random strings or tokens directly from CPU hardware entropy
    instructions (RDSEED / RDRAND) via x64 assembly.
    Args:
        length: Output length in characters (for 'password'/'alnum') or bytes (for 'hex'/'base64').
        mode: 'password' (mixed printable), 'alnum' (letters+digits), 'hex', or 'base64'.
    """
    asm_lib = get_kiko_asm()
    if asm_lib is None:
        return "Hardware RNG error: kiko_asm.dll is unavailable."

    clean_len = max(4, min(int(length or 24), 4096))
    mode_norm = (mode or "password").strip().lower()

    # Over-draw raw entropy slightly for uniform rejection-free modular/character sampling
    byte_count = clean_len if mode_norm in ("hex", "base64") else clean_len * 2
    raw_buf = (ctypes.c_uint8 * byte_count)()
    info_buf = ctypes.create_string_buffer(256)

    print(f"   [🎲 Sampling physical hardware entropy via RDSEED/RDRAND ({clean_len}, mode={mode_norm})...]")
    rc = asm_lib.kiko_hw_random_bytes(raw_buf, byte_count, 1, info_buf, len(info_buf))
    info_msg = info_buf.value.decode("utf-8", errors="replace")
    if rc <= 0:
        return f"Hardware RNG failed (code {rc}): {info_msg}"

    raw_bytes = bytes(raw_buf)
    if mode_norm == "hex":
        output = raw_bytes[:clean_len].hex()
    elif mode_norm == "base64":
        output = base64.urlsafe_b64encode(raw_bytes[:clean_len]).decode("ascii").rstrip("=")
    else:
        alphabet = (
            string.ascii_letters + string.digits
            if mode_norm == "alnum"
            else string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
        )
        # Rejection sampling avoids modulo bias across the hardware byte stream
        limit = 256 - (256 % len(alphabet))
        chars = []
        idx = 0
        while len(chars) < clean_len:
            if idx >= len(raw_bytes):
                asm_lib.kiko_hw_random_bytes(raw_buf, byte_count, 1, info_buf, len(info_buf))
                raw_bytes = bytes(raw_buf)
                idx = 0
            b = raw_bytes[idx]
            idx += 1
            if b < limit:
                chars.append(alphabet[b % len(alphabet)])
        output = "".join(chars)

    return f"Source: {info_msg}\nGenerated ({mode_norm}): {output}"


def aes_encrypt_text(plaintext: str, passphrase: str) -> str:
    """
    Encrypts text in hardware silicon using x64 AES-NI-128-CBC (aeskeygenassist/aesenc) paired
    with hardware RDRAND salt/IV, 20k-round SHA-256 key derivation, and an HMAC-SHA256 tag.
    Performs explicit CPUID checks with Intel vs AMD diagnostics prior to executing AES-NI opcodes.
    """
    asm_lib = get_kiko_asm()
    if asm_lib is None:
        return "AES-NI encrypt failed: kiko_asm.dll is unavailable."

    pt_bytes = (plaintext or "").encode("utf-8")
    pass_bytes = (passphrase or "").encode("utf-8")
    needed = ctypes.c_uint32(5 + 16 + 16 + len(pt_bytes) + 16 + 32)
    out_buf = (ctypes.c_uint8 * needed.value)()
    err_buf = ctypes.create_string_buffer(512)

    print("   [🛡️ Encrypting payload with hardware x64 AES-NI + RDRAND + HMAC-SHA256...]")
    rc = asm_lib.kiko_aes_encrypt(
        pt_bytes if pt_bytes else b"",
        len(pt_bytes),
        pass_bytes,
        out_buf,
        ctypes.byref(needed),
        err_buf,
        len(err_buf),
    )
    msg = err_buf.value.decode("utf-8", errors="replace")
    if rc <= 0:
        return f"AES-NI encryption blocked/failed (code {rc}): {msg}"

    encoded = base64.b64encode(bytes(out_buf[: needed.value])).decode("ascii")
    return f"Engine: {msg}\nVault Token: {encoded}"


def aes_decrypt_text(vault_token: str, passphrase: str) -> str:
    """
    Verifies HMAC-SHA256 integrity and decrypts a base64 AES-NI vault token back to UTF-8 text
    using hardware AES-NI inverse rounds (aesimc/aesdec/aesdeclast).
    """
    asm_lib = get_kiko_asm()
    if asm_lib is None:
        return "AES-NI decrypt failed: kiko_asm.dll is unavailable."

    try:
        blob = base64.b64decode((vault_token or "").strip(), validate=True)
    except Exception as exc:
        return f"Invalid base64 vault token: {exc}"

    pass_bytes = (passphrase or "").encode("utf-8")
    out_len = ctypes.c_uint32(len(blob))
    out_buf = (ctypes.c_uint8 * max(1, len(blob)))()
    err_buf = ctypes.create_string_buffer(512)

    print("   [🔓 Authenticating HMAC-SHA256 and decrypting via hardware x64 AES-NI...]")
    rc = asm_lib.kiko_aes_decrypt(
        blob,
        len(blob),
        pass_bytes,
        out_buf,
        ctypes.byref(out_len),
        err_buf,
        len(err_buf),
    )
    msg = err_buf.value.decode("utf-8", errors="replace")
    if rc <= 0:
        return f"AES-NI decryption failed (code {rc}): {msg}"

    try:
        text = bytes(out_buf[: out_len.value]).decode("utf-8")
    except UnicodeDecodeError as exc:
        return f"Decrypted bytes are not valid UTF-8: {exc}"
    return f"Engine: {msg}\nDecrypted Text:\n{text}"


def fast_pattern_scan(file_path: str, pattern: str, case_sensitive: bool = False) -> str:
    """
    Scans a local file for a text/byte pattern at 32 bytes per cycle using AVX2
    (vpcmpeqb + vpmovmskb via kiko_asm.dll) and returns matching line numbers, byte offsets, and previews.
    Defaults to case-insensitive ASCII matching via in-register SIMD case folding unless case_sensitive=True.
    """
    asm_lib = get_kiko_asm()
    if asm_lib is None:
        return "AVX2 pattern scan error: kiko_asm.dll is unavailable."

    clean_path = os.path.abspath(os.path.expandvars(os.path.expanduser((file_path or "").strip('\'"'))))
    if not os.path.isfile(clean_path):
        return f"File not found: {clean_path}"
    if not pattern:
        return "Provide a non-empty search pattern."

    needle = pattern.encode("utf-8")
    try:
        with open(clean_path, "rb") as f:
            data = f.read()
    except Exception as exc:
        return f"Failed to read '{clean_path}': {exc}"

    mode_label = "exact" if case_sensitive else "case-insensitive"
    print(f"   [⚡ Running AVX2 32-byte/cycle {mode_label} scan on {os.path.basename(clean_path)}...]")
    data_len = len(data)
    needle_len = len(needle)
    base_ptr = ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p).value or 0
    needle_ptr = ctypes.c_char_p(needle)
    search_fn = asm_lib.kiko_find_bytes if case_sensitive else asm_lib.kiko_find_bytes_nocase

    matches = []
    offset = 0
    while offset + needle_len <= data_len and len(matches) < 25:
        rel_idx = search_fn(
            base_ptr + offset,
            data_len - offset,
            needle_ptr,
            needle_len,
        )
        if rel_idx == 0xFFFFFFFFFFFFFFFF:
            break
        abs_idx = offset + int(rel_idx)
        line_no = data.count(b"\n", 0, abs_idx) + 1
        line_start = data.rfind(b"\n", 0, abs_idx) + 1
        line_end = data.find(b"\n", abs_idx)
        if line_end == -1:
            line_end = data_len
        preview = data[line_start:min(line_end, line_start + 160)].decode("utf-8", errors="replace").strip()
        matches.append(f"  - Line {line_no} (byte {abs_idx}): {preview}")
        offset = abs_idx + max(1, needle_len)

    if not matches:
        return f"AVX2 {mode_label} scan found 0 matches for '{pattern}' in {clean_path} ({data_len:,} bytes scanned)."

    header = f"AVX2 {mode_label} scan matched {len(matches)}{'+' if len(matches) == 25 else ''} occurrence(s) of '{pattern}' in {os.path.basename(clean_path)} ({data_len:,} bytes):"
    return "\n".join([header, *matches])

