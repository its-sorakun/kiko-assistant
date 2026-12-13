# tools/asm_kernels/__init__.py - Typed ctypes interface loader for Kiko's Win64 NASM/C++ kernel DLL
# Implementation details:
# Lazily loads tools/asm_kernels/kiko_asm.dll once per Python process, configures strict 64-bit
# C function signatures (argtypes/restype), and returns None safely if unavailable.

import ctypes
import os

_KIKO_ASM_DLL = None
_LOAD_ATTEMPTED = False


def get_kiko_asm():
    """Returns the loaded kiko_asm.dll WinDLL/CDLL instance with configured C prototypes, or None."""
    global _KIKO_ASM_DLL, _LOAD_ATTEMPTED
    if _LOAD_ATTEMPTED:
        return _KIKO_ASM_DLL

    _LOAD_ATTEMPTED = True
    dll_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kiko_asm.dll")
    if not os.path.exists(dll_path):
        return None

    try:
        lib = ctypes.CDLL(dll_path)

        lib.kiko_cosine_similarity_f32.argtypes = [
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_void_p,
            ctypes.c_uint64,
        ]
        lib.kiko_cosine_similarity_f32.restype = ctypes.c_float

        lib.kiko_find_bytes.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_uint64,
        ]
        lib.kiko_find_bytes.restype = ctypes.c_uint64

        lib.kiko_find_bytes_nocase.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_uint64,
        ]
        lib.kiko_find_bytes_nocase.restype = ctypes.c_uint64

        lib.kiko_has_null_byte.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint64,
        ]
        lib.kiko_has_null_byte.restype = ctypes.c_int32

        lib.kiko_crypto_probe_json.argtypes = [ctypes.c_char_p, ctypes.c_int]
        lib.kiko_crypto_probe_json.restype = ctypes.c_int32

        lib.kiko_hw_random_bytes.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_int32,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        lib.kiko_hw_random_bytes.restype = ctypes.c_int32

        lib.kiko_aes_encrypt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        lib.kiko_aes_encrypt.restype = ctypes.c_int32

        lib.kiko_aes_decrypt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        lib.kiko_aes_decrypt.restype = ctypes.c_int32

        _KIKO_ASM_DLL = lib
    except Exception:
        _KIKO_ASM_DLL = None

    return _KIKO_ASM_DLL

