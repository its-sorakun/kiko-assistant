# tools/process_monitor.py - Real-time background monitor and triage engine for Windows processes and services
# Implementation details:
# Tracks live user/system processes, Windows services via SCM, and listening INET sockets using psutil
# and pure ctypes WinVerifyTrust/CryptCATAdmin APIs (handling both embedded PE signatures and Windows
# Security Catalog signatures without spawning shell subprocesses). Maintains persistent baseline and
# allowlist tables inside db/kiko_cortex.db, flags suspicious behavior into an interactive alert queue,
# triggers non-focus-stealing GDI alert banners via tools/overlay.py, and never terminates or disables
# any process or service without explicit user permission.

import ctypes
import ctypes.wintypes as wt
import datetime
import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

import psutil


_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, ".."))
_DB_PATH = os.path.join(_PROJECT_ROOT, "db", "kiko_cortex.db")
_OVERLAY_SCRIPT = os.path.join(_MODULE_DIR, "overlay.py")

# High-risk execution locations commonly abused by staged payloads and droppers
_STAGING_DIR_TOKENS = (
    "\\appdata\\local\\temp\\",
    "\\windows\\temp\\",
    "\\users\\public\\",
    "\\$recycle.bin\\",
    "\\programdata\\temp\\",
    "\\downloads\\",
)

# Canonical Windows binary names that must reside under Windows system folders
_SYSTEM_BINARY_DIRS = {
    "svchost.exe": ("c:\\windows\\system32\\", "c:\\windows\\syswow64\\"),
    "lsass.exe": ("c:\\windows\\system32\\",),
    "csrss.exe": ("c:\\windows\\system32\\",),
    "wininit.exe": ("c:\\windows\\system32\\",),
    "winlogon.exe": ("c:\\windows\\system32\\",),
    "services.exe": ("c:\\windows\\system32\\",),
    "smss.exe": ("c:\\windows\\system32\\",),
    "lsm.exe": ("c:\\windows\\system32\\",),
    "spoolsv.exe": ("c:\\windows\\system32\\",),
    "dwm.exe": ("c:\\windows\\system32\\",),
    "conhost.exe": ("c:\\windows\\system32\\",),
    "dllhost.exe": ("c:\\windows\\system32\\", "c:\\windows\\syswow64\\"),
    "taskhostw.exe": ("c:\\windows\\system32\\",),
    "searchindexer.exe": ("c:\\windows\\system32\\",),
    "runtimebroker.exe": ("c:\\windows\\system32\\",),
    "explorer.exe": ("c:\\windows\\",),
}

# Critical OS names guarded against accidental termination or service disruption
_CRITICAL_OS_PROCESSES = {
    "system",
    "registry",
    "memcompression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "winlogon.exe",
}

_LOLBIN_ENGINES = {
    "powershell.exe",
    "pwsh.exe",
    "cmd.exe",
    "mshta.exe",
    "wscript.exe",
    "cscript.exe",
    "rundll32.exe",
    "regsvr32.exe",
    "certutil.exe",
    "bitsadmin.exe",
}

_SUS_PARENT_APPS = {
    "winword.exe",
    "excel.exe",
    "powerpnt.exe",
    "outlook.exe",
    "acrord32.exe",
    "acrobat.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
}

_SUS_CMDLINE_PATTERNS = [
    (re.compile(r"(?:^|\s)-(?:e|en|enc|encodedcommand)\s+[A-Za-z0-9+/=]{20,}", re.I), "Encoded PowerShell payload"),
    (re.compile(r"(?:frombase64string|invoke-expression|\biex\b).{0,120}(?:http://|https://|downloadstring|webclient|invoke-webrequest)", re.I), "Obfuscated script download/execution cradle"),
    (re.compile(r"(?:http://|https://).{0,120}(?:mshta|certutil\s+-urlcache|bitsadmin|regsvr32\s+/s\s+/u\s+/i:)", re.I), "Remote LOLBin fetch command line"),
    (re.compile(r"-w(?:indowstyle)?\s+hidden.{0,120}(?:http://|https://|frombase64string|\biex\b|-enc)", re.I), "Hidden-window script execution"),
]


# ---------------------------------------------------------------------------
# Win32 Authenticode + Security Catalog Signature Verification (wintrust.dll)
# ---------------------------------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WINTRUST_FILE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wt.DWORD),
        ("pcwszFilePath", wt.LPCWSTR),
        ("hFile", wt.HANDLE),
        ("pgKnownSubject", ctypes.POINTER(_GUID)),
    ]


class _WINTRUST_DATA(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wt.DWORD),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", wt.DWORD),
        ("fdwRevocationChecks", wt.DWORD),
        ("dwUnionChoice", wt.DWORD),
        ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)),
        ("dwStateAction", wt.DWORD),
        ("hWVTStateData", wt.HANDLE),
        ("pwszURLReference", wt.LPCWSTR),
        ("dwProvFlags", wt.DWORD),
        ("dwUIContext", wt.DWORD),
        ("pSignatureSettings", ctypes.c_void_p),
    ]


class _CATALOG_INFO(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wt.DWORD),
        ("wszCatalogFile", wt.WCHAR * 260),
    ]


_WINTRUST_LOCK = threading.Lock()
_wintrust_ready = False
_wintrust = None
_kernel32 = None
# WINTRUST_ACTION_GENERIC_VERIFY_V2: {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
_WVT_ACTION_GENERIC_VERIFY_V2 = _GUID(
    0x00AAC56B,
    0xCD44,
    0x11D0,
    (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
)


def _init_wintrust() -> None:
    """Bind 64-bit safe prototypes once for WinVerifyTrust and CryptCATAdmin calls."""
    global _wintrust_ready, _wintrust, _kernel32
    if _wintrust_ready:
        return
    with _WINTRUST_LOCK:
        if _wintrust_ready:
            return
        wt_dll = ctypes.windll.wintrust
        k32_dll = ctypes.windll.kernel32

        wt_dll.WinVerifyTrust.argtypes = [wt.HWND, ctypes.POINTER(_GUID), ctypes.c_void_p]
        wt_dll.WinVerifyTrust.restype = ctypes.c_long

        wt_dll.CryptCATAdminAcquireContext2.argtypes = [
            ctypes.POINTER(wt.HANDLE),
            ctypes.c_void_p,
            wt.LPCWSTR,
            ctypes.c_void_p,
            wt.DWORD,
        ]
        wt_dll.CryptCATAdminAcquireContext2.restype = wt.BOOL
        wt_dll.CryptCATAdminReleaseContext.argtypes = [wt.HANDLE, wt.DWORD]
        wt_dll.CryptCATAdminReleaseContext.restype = wt.BOOL

        wt_dll.CryptCATAdminCalcHashFromFileHandle2.argtypes = [
            wt.HANDLE,
            wt.HANDLE,
            ctypes.POINTER(wt.DWORD),
            ctypes.POINTER(ctypes.c_ubyte),
            wt.DWORD,
        ]
        wt_dll.CryptCATAdminCalcHashFromFileHandle2.restype = wt.BOOL

        wt_dll.CryptCATAdminEnumCatalogFromHash.argtypes = [
            wt.HANDLE,
            ctypes.POINTER(ctypes.c_ubyte),
            wt.DWORD,
            wt.DWORD,
            ctypes.POINTER(wt.HANDLE),
        ]
        wt_dll.CryptCATAdminEnumCatalogFromHash.restype = wt.HANDLE
        wt_dll.CryptCATAdminReleaseCatalogContext.argtypes = [wt.HANDLE, wt.HANDLE, wt.DWORD]
        wt_dll.CryptCATAdminReleaseCatalogContext.restype = wt.BOOL
        wt_dll.CryptCATCatalogInfoFromContext.argtypes = [
            wt.HANDLE,
            ctypes.POINTER(_CATALOG_INFO),
            wt.DWORD,
        ]
        wt_dll.CryptCATCatalogInfoFromContext.restype = wt.BOOL

        k32_dll.CreateFileW.argtypes = [
            wt.LPCWSTR,
            wt.DWORD,
            wt.DWORD,
            ctypes.c_void_p,
            wt.DWORD,
            wt.DWORD,
            wt.HANDLE,
        ]
        k32_dll.CreateFileW.restype = wt.HANDLE
        k32_dll.CloseHandle.argtypes = [wt.HANDLE]
        k32_dll.CloseHandle.restype = wt.BOOL

        _wintrust = wt_dll
        _kernel32 = k32_dll
        _wintrust_ready = True


def _verify_embedded_authenticode(file_path: str) -> int:
    """Verify embedded PE Authenticode signature offline without UI or network CRL stalls."""
    _init_wintrust()
    file_info = _WINTRUST_FILE_INFO(ctypes.sizeof(_WINTRUST_FILE_INFO), file_path, None, None)
    trust_data = _WINTRUST_DATA()
    trust_data.cbStruct = ctypes.sizeof(_WINTRUST_DATA)
    trust_data.dwUIChoice = 2  # WTD_UI_NONE
    trust_data.fdwRevocationChecks = 0  # WTD_REVOKE_NONE
    trust_data.dwUnionChoice = 1  # WTD_CHOICE_FILE
    trust_data.pFile = ctypes.pointer(file_info)
    trust_data.dwStateAction = 1  # WTD_STATEACTION_VERIFY
    # WTD_REVOCATION_CHECK_NONE (0x10) | WTD_CACHE_ONLY_URL_RETRIEVAL (0x1000)
    trust_data.dwProvFlags = 0x10 | 0x1000

    invalid_hwnd = wt.HWND(-1)
    status = _wintrust.WinVerifyTrust(invalid_hwnd, ctypes.byref(_WVT_ACTION_GENERIC_VERIFY_V2), ctypes.byref(trust_data))
    trust_data.dwStateAction = 2  # WTD_STATEACTION_CLOSE
    _wintrust.WinVerifyTrust(invalid_hwnd, ctypes.byref(_WVT_ACTION_GENERIC_VERIFY_V2), ctypes.byref(trust_data))
    return status & 0xFFFFFFFF


def _verify_windows_catalog(file_path: str) -> Optional[str]:
    """Check whether a Windows binary (e.g. notepad.exe) is verified via a .cat security catalog."""
    _init_wintrust()
    cat_admin = wt.HANDLE()
    if not _wintrust.CryptCATAdminAcquireContext2(ctypes.byref(cat_admin), None, "SHA256", None, 0):
        return None
    try:
        # GENERIC_READ (0x80000000), FILE_SHARE_READ|WRITE|DELETE (7), OPEN_EXISTING (3)
        file_handle = _kernel32.CreateFileW(file_path, 0x80000000, 7, None, 3, 0, None)
        invalid_handle = wt.HANDLE(-1).value
        if not file_handle or file_handle == invalid_handle:
            return None
        try:
            hash_len = wt.DWORD(0)
            _wintrust.CryptCATAdminCalcHashFromFileHandle2(cat_admin, file_handle, ctypes.byref(hash_len), None, 0)
            if hash_len.value == 0:
                return None
            hash_buf = (ctypes.c_ubyte * hash_len.value)()
            if not _wintrust.CryptCATAdminCalcHashFromFileHandle2(cat_admin, file_handle, ctypes.byref(hash_len), hash_buf, 0):
                return None
            prev_cat = wt.HANDLE()
            cat_ctx = _wintrust.CryptCATAdminEnumCatalogFromHash(cat_admin, hash_buf, hash_len.value, 0, ctypes.byref(prev_cat))
            if not cat_ctx:
                return None
            try:
                cat_info = _CATALOG_INFO(ctypes.sizeof(_CATALOG_INFO))
                if _wintrust.CryptCATCatalogInfoFromContext(cat_ctx, ctypes.byref(cat_info), 0):
                    return cat_info.wszCatalogFile
                return "verified_catalog"
            finally:
                _wintrust.CryptCATAdminReleaseCatalogContext(cat_admin, cat_ctx, 0)
        finally:
            _kernel32.CloseHandle(file_handle)
    finally:
        _wintrust.CryptCATAdminReleaseContext(cat_admin, 0)


# ---------------------------------------------------------------------------
# Persistent State (Preserved Across tools.reload_core_systems() Hot-Swaps)
# ---------------------------------------------------------------------------

class _MonitorState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.initialized = False
        self.running = False
        self.last_poll_ts = 0.0
        self.last_poll_ms = 0.0
        self.last_error = ""
        self.known_pids: set[int] = set()
        self.known_services: dict[str, dict] = {}
        self.sig_cache: dict[tuple[str, int, int], dict] = {}
        self.active_alerts: dict[str, dict] = {}
        self.suppressed_keys: set[tuple[str, str, str]] = set()
        self.alert_seq = 0
        self.overlay_proc: Optional[subprocess.Popen] = None
        self.alert_callback: Optional[Callable[[dict], None]] = None


# Reuse singleton state if the module is hot-reloaded so background watcher state stays intact
_STATE: _MonitorState = globals().get("_STATE") or _MonitorState()


def is_admin_elevated() -> bool:
    """Return True when the current Python process holds Administrator privileges."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _ensure_db_tables() -> None:
    """Create persistent baseline, allowlist, and alert audit tables in kiko_cortex.db."""
    os.makedirs(os.path.dirname(_DB_PATH), exist_ok=True)
    with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS process_baseline ("
            "kind TEXT NOT NULL, identifier TEXT NOT NULL, exe_path TEXT NOT NULL, "
            "first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "PRIMARY KEY(kind, identifier, exe_path))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS process_allowlist ("
            "kind TEXT NOT NULL, identifier TEXT NOT NULL, exe_path TEXT NOT NULL, "
            "note TEXT DEFAULT '', added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "PRIMARY KEY(kind, identifier, exe_path))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS process_alert_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, alert_key TEXT, kind TEXT, "
            "identifier TEXT, exe_path TEXT, severity TEXT, reasons TEXT, "
            "resolution TEXT DEFAULT 'pending', "
            "detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.commit()


def _load_allowlist_set() -> set[tuple[str, str, str]]:
    _ensure_db_tables()
    with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
        rows = conn.execute("SELECT kind, identifier, exe_path FROM process_allowlist").fetchall()
    return {(r[0].lower(), r[1].lower(), _normalize_path(r[2])) for r in rows}


def _load_baseline_set() -> set[tuple[str, str, str]]:
    _ensure_db_tables()
    with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
        rows = conn.execute("SELECT kind, identifier, exe_path FROM process_baseline").fetchall()
    return {(r[0].lower(), r[1].lower(), _normalize_path(r[2])) for r in rows}


def _save_baseline_entries(entries: list[tuple[str, str, str]]) -> None:
    if not entries:
        return
    _ensure_db_tables()
    with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO process_baseline(kind, identifier, exe_path) VALUES (?, ?, ?)",
            entries,
        )
        conn.commit()


def _record_alert_history(alert: dict, resolution: str = "pending") -> None:
    _ensure_db_tables()
    with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
        conn.execute(
            "INSERT INTO process_alert_history(alert_key, kind, identifier, exe_path, severity, reasons, resolution) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                alert.get("alert_id", ""),
                alert.get("kind", ""),
                alert.get("name", ""),
                alert.get("exe_path", ""),
                alert.get("severity", "MEDIUM"),
                " | ".join(alert.get("reasons", [])),
                resolution,
            ),
        )
        conn.commit()


def _normalize_path(path: Optional[str]) -> str:
    if not path:
        return ""
    cleaned = path.strip().strip('"').replace("/", "\\")
    if cleaned.startswith("\\??\\"):
        cleaned = cleaned[4:]
    if cleaned.lower().startswith("\\systemroot\\"):
        win_dir = os.environ.get("SystemRoot", r"C:\Windows")
        cleaned = os.path.join(win_dir, cleaned[len("\\systemroot\\"):])
    elif cleaned.lower().startswith("system32\\"):
        win_dir = os.environ.get("SystemRoot", r"C:\Windows")
        cleaned = os.path.join(win_dir, cleaned)
    return os.path.normpath(cleaned).lower()


def _parse_service_binary(binpath: str) -> str:
    """Extract the executable path from a Windows service ImagePath command line."""
    raw = (binpath or "").strip()
    if not raw:
        return ""
    if raw.startswith('"'):
        end_quote = raw.find('"', 1)
        if end_quote > 1:
            return _normalize_path(raw[1:end_quote])
    # Unquoted service paths (possibly with spaces in System32/Program Files)
    low = raw.lower()
    for ext in (".exe", ".sys", ".dll", ".bat", ".cmd", ".ps1"):
        idx = low.find(ext)
        if idx != -1:
            end_pos = idx + len(ext)
            if end_pos == len(raw) or raw[end_pos].isspace():
                return _normalize_path(raw[:end_pos])
    return _normalize_path(raw.split()[0])


def verify_binary_signature(path: str) -> dict:
    """Check embedded Authenticode and Windows Catalog trust for a binary path with caching."""
    norm = _normalize_path(path)
    if not norm:
        return {"trusted": False, "status": "unavailable", "detail": "No executable path"}
    try:
        st = os.stat(norm)
    except PermissionError:
        return {"trusted": False, "status": "access_denied", "detail": "Permission denied reading binary"}
    except OSError:
        return {"trusted": False, "status": "missing", "detail": "Executable file not found on disk"}

    cache_key = (norm, int(st.st_size), int(st.st_mtime_ns))
    with _STATE.lock:
        cached = _STATE.sig_cache.get(cache_key)
    if cached is not None:
        return cached

    status_code = _verify_embedded_authenticode(norm)
    if status_code == 0:
        result = {"trusted": True, "status": "authenticode_valid", "detail": "Valid embedded Authenticode signature"}
    else:
        cat_file = _verify_windows_catalog(norm)
        if cat_file:
            # Verify the Security Catalog file itself rather than trusting presence blindly
            cat_code = _verify_embedded_authenticode(cat_file) if os.path.exists(cat_file) else 0
            if cat_code == 0:
                result = {"trusted": True, "status": "catalog_valid", "detail": f"Signed via Windows catalog ({os.path.basename(cat_file)})"}
            else:
                result = {"trusted": False, "status": f"catalog_untrusted_0x{cat_code:08x}", "detail": "Catalog signature verification failed"}
        elif status_code == 0x800B0100:
            result = {"trusted": False, "status": "unsigned", "detail": "No Authenticode or catalog signature"}
        else:
            result = {"trusted": False, "status": f"untrusted_0x{status_code:08x}", "detail": f"WinVerifyTrust code 0x{status_code:08x}"}

    with _STATE.lock:
        if len(_STATE.sig_cache) > 4096:
            _STATE.sig_cache.clear()
        _STATE.sig_cache[cache_key] = result
    return result


def _is_lookalike_system_name(exe_name_lower: str) -> Optional[str]:
    """Detect common character substitutions or edit-distance-1 typos of critical OS binary names."""
    if exe_name_lower in _SYSTEM_BINARY_DIRS:
        return None
    normalized = (
        exe_name_lower
        .replace("0", "o")
        .replace("1", "l")
        .replace("3", "e")
        .replace("5", "s")
    )
    if normalized in _SYSTEM_BINARY_DIRS:
        return normalized
    if not exe_name_lower.endswith(".exe"):
        return None
    stem = exe_name_lower[:-4]
    for canon in _SYSTEM_BINARY_DIRS:
        c_stem = canon[:-4]
        if abs(len(stem) - len(c_stem)) <= 1 and len(c_stem) >= 5:
            # Transposition check (e.g. scvhost vs svchost)
            if sorted(stem) == sorted(c_stem) and sum(a != b for a, b in zip(stem, c_stem)) == 2:
                return canon
    return None


def _is_under_project_workspace(norm_exe: str) -> bool:
    root_prefix = os.path.normpath(_PROJECT_ROOT).lower() + "\\"
    return bool(norm_exe) and norm_exe.startswith(root_prefix)


def _is_benign_terminal_hook_spawn(proc_name: str, parent_name: str, norm_exe: str, cmdline: str) -> bool:
    """Allow expected IFEO terminal_hook powershell/cmd wrappers without hiding malicious cmdline flags."""
    if proc_name.lower() not in ("powershell.exe", "cmd.exe"):
        return False
    if parent_name.lower() != "injector.exe":
        return False
    for pat, _desc in _SUS_CMDLINE_PATTERNS:
        if pat.search(cmdline or ""):
            return False
    return norm_exe.startswith("c:\\windows\\system32\\")


def _evaluate_process(
    proc_info: dict,
    parent_name: str,
    listening_ports: list[str],
    allowlist: set[tuple[str, str, str]],
    baseline: set[tuple[str, str, str]],
) -> Optional[dict]:
    """Apply deterministic security heuristics to a running process; return alert dict if suspicious."""
    pid = proc_info["pid"]
    name = (proc_info.get("name") or "").strip()
    name_low = name.lower()
    if pid in (0, 4) or name_low in ("system idle process", "system", "registry", "memcompression"):
        return None

    exe_raw = proc_info.get("exe") or ""
    norm_exe = _normalize_path(exe_raw)
    cmdline = proc_info.get("cmdline_str") or ""
    access_restricted = bool(proc_info.get("access_restricted"))

    key = ("process", name_low, norm_exe)
    if key in allowlist:
        return None

    if _is_benign_terminal_hook_spawn(name_low, parent_name, norm_exe, cmdline):
        return None

    reasons: list[str] = []
    severity = "MEDIUM"

    # Protected SYSTEM/PPL processes deny image path reads without kernel elevation;
    # only check obvious name spoofing when OS withholds the image path.
    lookalike = _is_lookalike_system_name(name_low)
    if lookalike:
        reasons.append(f"Process name '{name}' mimics critical system binary '{lookalike}'")
        severity = "HIGH"

    if not access_restricted and norm_exe:
        expected_dirs = _SYSTEM_BINARY_DIRS.get(name_low)
        if expected_dirs and not any(norm_exe.startswith(d) for d in expected_dirs):
            reasons.append(f"System binary '{name}' executing outside Windows system directories ({exe_raw})")
            severity = "HIGH"

        in_staging = any(tok in norm_exe for tok in _STAGING_DIR_TOKENS)
        is_workspace = _is_under_project_workspace(norm_exe)

        sig_needed = in_staging or bool(listening_ports) or bool(reasons) or (key not in baseline and not is_workspace)
        sig = verify_binary_signature(norm_exe) if sig_needed else {"trusted": True, "status": "baseline_trusted"}

        if in_staging and not sig["trusted"] and not is_workspace:
            reasons.append(f"Unsigned binary running from staging folder ({sig['status']}): {exe_raw}")
            if not any(tok in norm_exe for tok in ("\\downloads\\",)):
                severity = "HIGH"

        # Untrusted/unexpected public socket listener
        if listening_ports and not sig["trusted"] and not is_workspace and key not in baseline:
            reasons.append(f"Unsigned process listening on network socket ({', '.join(listening_ports)})")

        # Newly spawned unknown unsigned process outside Program Files / Windows / workspace
        standard_app_dirs = (
            "c:\\windows\\",
            "c:\\program files\\",
            "c:\\program files (x86)\\",
        )
        trusted_user_dirs = (
            "\\appdata\\local\\programs\\",
            "\\scoop\\apps\\",
            "\\.antigravity-ide\\extensions\\",
            "\\.vscode\\extensions\\",
        )
        if (
            not reasons
            and key not in baseline
            and not is_workspace
            and not sig["trusted"]
            and not any(norm_exe.startswith(d) for d in standard_app_dirs)
            and not any(tok in norm_exe for tok in trusted_user_dirs)
        ):
            reasons.append(f"New unverified/unsigned process outside standard app folders ({sig['status']}): {exe_raw}")
    else:
        sig = {"trusted": False, "status": "access_restricted" if access_restricted else "unknown"}

    # Command-line and parent-child LOLBin checks apply regardless of path/signature
    for pattern, label in _SUS_CMDLINE_PATTERNS:
        if pattern.search(cmdline):
            reasons.append(f"{label} detected in command line")
            severity = "HIGH"
            break

    parent_low = (parent_name or "").lower()
    if parent_low in _SUS_PARENT_APPS and name_low in _LOLBIN_ENGINES:
        # Browsers sometimes spawn cmd/powershell only for dev tools or extensions; still flag clearly
        reasons.append(f"Unusual child execution: '{parent_name}' spawned '{name}'")
        severity = "HIGH"

    if not reasons:
        return None

    return {
        "kind": "process",
        "severity": severity,
        "name": name,
        "pid": pid,
        "ppid": proc_info.get("ppid", 0),
        "parent_name": parent_name or "Unknown",
        "exe_path": exe_raw or "(Protected / AccessDenied)",
        "norm_exe": norm_exe,
        "cmdline": cmdline[:600] if cmdline else ("(AccessDenied)" if access_restricted else ""),
        "username": proc_info.get("username") or ("AccessDenied" if access_restricted else "Unknown"),
        "signature_status": sig.get("status", "unknown"),
        "signature_detail": sig.get("detail", ""),
        "listening_ports": listening_ports,
        "reasons": reasons,
    }


def _evaluate_service(
    svc_info: dict,
    is_new_service: bool,
    bin_changed: bool,
    allowlist: set[tuple[str, str, str]],
    baseline: set[tuple[str, str, str]],
) -> Optional[dict]:
    """Evaluate a Windows service (initial high-risk anomalies or newly registered/modified services)."""
    svc_name = svc_info.get("name") or ""
    binpath = svc_info.get("binpath") or ""
    norm_exe = _parse_service_binary(binpath)
    key = ("service", svc_name.lower(), norm_exe)
    if key in allowlist:
        return None

    reasons: list[str] = []
    severity = "MEDIUM"
    sig = {"trusted": True, "status": "unchecked", "detail": ""}

    in_staging = any(tok in norm_exe for tok in _STAGING_DIR_TOKENS) if norm_exe else False
    is_workspace = _is_under_project_workspace(norm_exe)
    bin_low = binpath.lower()

    if any(tok in bin_low for tok in ("powershell", "cmd.exe /c", "mshta", "wscript", "regsvr32", "rundll32")):
        reasons.append(f"Service command launches scripting/LOLBin host: {binpath}")
        severity = "HIGH"

    if norm_exe and in_staging and not is_workspace:
        sig = verify_binary_signature(norm_exe)
        if not sig["trusted"]:
            reasons.append(f"Service executes unsigned binary from staging path ({sig['status']}): {norm_exe}")
            severity = "HIGH"

    if is_new_service or bin_changed or (key not in baseline and svc_info.get("status") == "running"):
        if norm_exe and sig["status"] == "unchecked":
            sig = verify_binary_signature(norm_exe)
        if bin_changed:
            reasons.append(f"Existing Windows service binary path changed to: {binpath}")
            severity = "HIGH"
        elif is_new_service and not sig["trusted"] and not is_workspace:
            reasons.append(f"New Windows service registered with unverified binary ({sig['status']}): {binpath}")
            severity = "HIGH" if "c:\\windows\\" not in norm_exe else "MEDIUM"
        elif is_new_service and not reasons:
            reasons.append(f"Newly installed Windows service detected ({svc_info.get('start_type', 'unknown')}): {binpath}")

    if not reasons:
        return None

    return {
        "kind": "service",
        "severity": severity,
        "name": svc_name,
        "display_name": svc_info.get("display_name") or svc_name,
        "pid": svc_info.get("pid") or 0,
        "ppid": 0,
        "parent_name": "services.exe (SCM)",
        "exe_path": norm_exe or binpath or "(Empty ImagePath)",
        "norm_exe": norm_exe,
        "cmdline": binpath[:600],
        "username": svc_info.get("username") or "LocalSystem",
        "service_status": svc_info.get("status") or "unknown",
        "start_type": svc_info.get("start_type") or "unknown",
        "signature_status": sig.get("status", "unknown"),
        "signature_detail": sig.get("detail", ""),
        "listening_ports": [],
        "reasons": reasons,
    }


def _collect_processes_snapshot() -> tuple[dict[int, dict], dict[int, str]]:
    """Collect running user/system process metadata safely, distinguishing OS AccessDenied from errors."""
    procs: dict[int, dict] = {}
    name_map: dict[int, str] = {}

    for p in psutil.process_iter(["pid", "ppid", "name"]):
        info = p.info
        pid = info["pid"]
        name = info.get("name") or ""
        name_map[pid] = name
        procs[pid] = {
            "pid": pid,
            "ppid": info.get("ppid") or 0,
            "name": name,
            "exe": None,
            "cmdline_str": "",
            "username": "",
            "access_restricted": False,
            "_proc_obj": p,
        }
    return procs, name_map


def _hydrate_process_details(entry: dict) -> None:
    """Populate exe, cmdline, and username lazily so already-known PIDs cost almost zero CPU."""
    p = entry.pop("_proc_obj", None)
    if p is None:
        return
    try:
        entry["exe"] = p.exe()
    except psutil.AccessDenied:
        entry["access_restricted"] = True
    except (psutil.NoSuchProcess, OSError):
        pass

    try:
        cmd = p.cmdline()
        entry["cmdline_str"] = " ".join(cmd) if cmd else ""
    except psutil.AccessDenied:
        entry["access_restricted"] = True
    except (psutil.NoSuchProcess, OSError):
        pass

    try:
        entry["username"] = p.username() or ""
    except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
        pass


def _collect_services_snapshot() -> dict[str, dict]:
    """Read Windows services via SCM safely (avoiding psutil as_dict() WinError 2 on missing descriptions)."""
    services: dict[str, dict] = {}
    for svc in psutil.win_service_iter():
        try:
            name = svc.name()
            status = svc.status()
        except (psutil.NoSuchProcess, OSError):
            continue

        binpath = ""
        pid = None
        username = ""
        start_type = ""
        display_name = name
        try:
            binpath = svc.binpath() or ""
        except (FileNotFoundError, psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            pass
        try:
            pid = svc.pid()
        except (FileNotFoundError, psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            pass
        try:
            username = svc.username() or ""
        except (FileNotFoundError, psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            pass
        try:
            start_type = svc.start_type() or ""
        except (FileNotFoundError, psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            pass
        try:
            display_name = svc.display_name() or name
        except (FileNotFoundError, psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            pass

        services[name.lower()] = {
            "name": name,
            "display_name": display_name,
            "status": status,
            "binpath": binpath,
            "pid": pid,
            "username": username,
            "start_type": start_type,
        }
    return services


def _collect_listening_ports_by_pid() -> dict[int, list[str]]:
    """Map PID -> non-loopback LISTEN socket labels via psutil."""
    out: dict[int, list[str]] = {}
    try:
        conns = psutil.net_connections(kind="inet")
    except (psutil.AccessDenied, OSError):
        return out

    for c in conns:
        if c.status == psutil.CONN_LISTEN and c.pid and c.laddr:
            ip = c.laddr.ip
            if ip in ("127.0.0.1", "::1"):
                continue
            out.setdefault(c.pid, []).append(f"{ip}:{c.laddr.port}")
    return out


def _fire_overlay_banner(alert: dict) -> None:
    """Spawn non-focus-stealing Win32 GDI security alert banner via tools/overlay.py."""
    if not os.path.exists(_OVERLAY_SCRIPT):
        return
    kind_label = "SUS SERVICE" if alert["kind"] == "service" else "SUS PROCESS"
    pid_part = f" (PID {alert['pid']})" if alert.get("pid") else ""
    title = f"[KIKO SECURITY] {kind_label}: {alert['name']}{pid_part}"
    reason_text = alert["reasons"][0] if alert.get("reasons") else "Suspicious activity detected"
    body = f"{reason_text}\nPath: {alert.get('exe_path', '')}"

    with _STATE.lock:
        if _STATE.overlay_proc and _STATE.overlay_proc.poll() is None:
            try:
                _STATE.overlay_proc.terminate()
            except OSError:
                pass
        try:
            _STATE.overlay_proc = subprocess.Popen(
                [
                    sys.executable,
                    _OVERLAY_SCRIPT,
                    "--alert",
                    title,
                    body,
                    alert.get("severity", "MEDIUM"),
                    "12",
                ],
                creationflags=0x08000000,  # CREATE_NO_WINDOW suppresses extra console window while GUI shows
            )
        except OSError:
            pass


def _register_alert(alert: dict, notify: bool = True) -> Optional[dict]:
    """Deduplicate and store an alert into active queue + SQLite history; emit banner + callback."""
    suppress_key = (
        alert["kind"],
        alert["name"].lower(),
        alert.get("norm_exe", ""),
    )
    with _STATE.lock:
        if suppress_key in _STATE.suppressed_keys:
            return None
        _STATE.suppressed_keys.add(suppress_key)
        _STATE.alert_seq += 1
        alert_id = f"SEC-{_STATE.alert_seq}"
        alert["alert_id"] = alert_id
        alert["detected_at"] = datetime.datetime.now().strftime("%H:%M:%S")
        alert["status"] = "pending"
        alert["prompted"] = False
        _STATE.active_alerts[alert_id] = alert
        cb = _STATE.alert_callback

    _record_alert_history(alert, "pending")
    if notify:
        _fire_overlay_banner(alert)
        if cb is not None:
            try:
                cb(alert)
            except Exception:
                pass
    return alert


def initialize_baseline(notify_existing_threats: bool = True) -> dict:
    """Snapshot benign running processes/services into baseline and check initial state for threats."""
    t0 = time.perf_counter()
    allowlist = _load_allowlist_set()
    baseline = _load_baseline_set()

    procs, name_map = _collect_processes_snapshot()
    listen_map = _collect_listening_ports_by_pid()
    services = _collect_services_snapshot()

    new_baseline_entries: list[tuple[str, str, str]] = []
    initial_alerts: list[dict] = []

    for pid, entry in procs.items():
        _hydrate_process_details(entry)
        parent_name = name_map.get(entry["ppid"], "Unknown")
        alert = _evaluate_process(entry, parent_name, listen_map.get(pid, []), allowlist, baseline)
        if alert:
            registered = _register_alert(alert, notify=notify_existing_threats)
            if registered:
                initial_alerts.append(registered)
        else:
            key = ("process", entry["name"].lower(), _normalize_path(entry.get("exe")))
            if key[2] and key not in baseline:
                new_baseline_entries.append(key)

    for svc_key, svc_info in services.items():
        # Strip dynamic Windows per-user session suffix (e.g. CDPUserSvc_5868a) from baseline spam check
        alert = _evaluate_service(svc_info, is_new_service=False, bin_changed=False, allowlist=allowlist, baseline=baseline)
        if alert:
            registered = _register_alert(alert, notify=notify_existing_threats)
            if registered:
                initial_alerts.append(registered)
        else:
            norm_bin = _parse_service_binary(svc_info.get("binpath", ""))
            bkey = ("service", svc_key, norm_bin)
            if norm_bin and bkey not in baseline:
                new_baseline_entries.append(bkey)

    _save_baseline_entries(new_baseline_entries)

    with _STATE.lock:
        _STATE.known_pids = set(procs.keys())
        _STATE.known_services = services
        _STATE.initialized = True
        _STATE.last_poll_ts = time.time()
        _STATE.last_poll_ms = (time.perf_counter() - t0) * 1000.0

    return {
        "processes": len(procs),
        "services": len(services),
        "baseline_added": len(new_baseline_entries),
        "alerts": initial_alerts,
        "elapsed_ms": round(_STATE.last_poll_ms, 1),
    }


def poll_once(notify: bool = True, check_services: bool = True) -> list[dict]:
    """Run one incremental scan for newly spawned user/system processes, services, and open sockets."""
    if not _STATE.initialized:
        res = initialize_baseline(notify_existing_threats=notify)
        return res["alerts"]

    t0 = time.perf_counter()
    allowlist = _load_allowlist_set()
    baseline = _load_baseline_set()

    procs, name_map = _collect_processes_snapshot()
    listen_map = _collect_listening_ports_by_pid()

    with _STATE.lock:
        prev_pids = _STATE.known_pids
        prev_services = _STATE.known_services

    new_alerts: list[dict] = []
    new_pids = [pid for pid in procs if pid not in prev_pids]

    for pid in new_pids:
        entry = procs[pid]
        _hydrate_process_details(entry)
        parent_name = name_map.get(entry["ppid"], "Unknown")
        alert = _evaluate_process(entry, parent_name, listen_map.get(pid, []), allowlist, baseline)
        if alert:
            registered = _register_alert(alert, notify=notify)
            if registered:
                new_alerts.append(registered)

    # Also catch any existing user process that newly opened an unexpected public listening socket
    for pid, ports in listen_map.items():
        if pid in prev_pids and pid in procs:
            entry = procs[pid]
            if "_proc_obj" in entry:
                _hydrate_process_details(entry)
            key = ("process", entry["name"].lower(), _normalize_path(entry.get("exe")))
            if key not in baseline and key not in allowlist and not entry.get("access_restricted"):
                sig = verify_binary_signature(entry.get("exe") or "")
                if not sig["trusted"] and not _is_under_project_workspace(_normalize_path(entry.get("exe"))):
                    parent_name = name_map.get(entry["ppid"], "Unknown")
                    alert = _evaluate_process(entry, parent_name, ports, allowlist, baseline)
                    if alert:
                        registered = _register_alert(alert, notify=notify)
                        if registered:
                            new_alerts.append(registered)

    updated_services = prev_services
    if check_services:
        services = _collect_services_snapshot()
        updated_services = services
        for svc_key, svc_info in services.items():
            old = prev_services.get(svc_key)
            is_new = old is None
            bin_changed = bool(old and _normalize_path(old.get("binpath")) != _normalize_path(svc_info.get("binpath")))
            # Avoid alerting on benign Windows per-session user service suffixes present at baseline
            if is_new and re.search(r"_[0-9a-f]{4,8}$", svc_key):
                norm_bin = _parse_service_binary(svc_info.get("binpath", ""))
                if "c:\\windows\\system32\\svchost.exe" in norm_bin:
                    continue
            if is_new or bin_changed:
                alert = _evaluate_service(svc_info, is_new_service=is_new, bin_changed=bin_changed, allowlist=allowlist, baseline=baseline)
                if alert:
                    registered = _register_alert(alert, notify=notify)
                    if registered:
                        new_alerts.append(registered)

    with _STATE.lock:
        _STATE.known_pids = set(procs.keys())
        _STATE.known_services = updated_services
        _STATE.last_poll_ts = time.time()
        _STATE.last_poll_ms = (time.perf_counter() - t0) * 1000.0

    return new_alerts


def start_monitor_loop(on_alert: Optional[Callable[[dict], None]] = None, poll_interval: float = 2.0) -> None:
    """Run continuous monitoring loop (intended for a daemon thread active across chat and standby)."""
    with _STATE.lock:
        _STATE.alert_callback = on_alert
        _STATE.running = True

    try:
        initialize_baseline(notify_existing_threats=True)
    except Exception as exc:
        with _STATE.lock:
            _STATE.last_error = str(exc)

    cycle = 0
    while True:
        try:
            cycle += 1
            # Inspect Windows services every 2nd cycle (~4s) to keep SCM overhead negligible
            poll_once(notify=True, check_services=(cycle % 2 == 0))
            with _STATE.lock:
                _STATE.last_error = ""
        except Exception as exc:
            with _STATE.lock:
                _STATE.last_error = str(exc)
        time.sleep(poll_interval)


def get_pending_security_alerts(only_unprompted: bool = False) -> list[dict]:
    """Return pending security alerts ordered oldest-first."""
    with _STATE.lock:
        alerts = [dict(a) for a in _STATE.active_alerts.values() if a.get("status") == "pending"]
        if only_unprompted:
            alerts = [a for a in alerts if not a.get("prompted")]
    return alerts


def mark_alerts_prompted(alert_ids: list[str]) -> None:
    """Mark alerts as shown inside Kiko's prompt context while keeping them pending user decision."""
    with _STATE.lock:
        for aid in alert_ids:
            if aid in _STATE.active_alerts:
                _STATE.active_alerts[aid]["prompted"] = True


def format_alerts_for_context(alerts: list[dict]) -> str:
    """Format pending alerts into a concise structured summary for Kiko's decision prompt."""
    if not alerts:
        return ""
    lines = ["[PENDING BACKGROUND SECURITY ALERTS - NEVER KILL/DISABLE WITHOUT EXPLICIT PERMISSION]"]
    for a in alerts:
        kind_tag = "Windows Service" if a["kind"] == "service" else "Process"
        pid_str = f"PID {a['pid']}" if a.get("pid") else "no active PID"
        lines.append(
            f"- Alert ID: {a['alert_id']} | Severity: {a['severity']} | {kind_tag}: {a['name']} ({pid_str}) | "
            f"User: {a.get('username')} | Parent: {a.get('parent_name')} | Sig: {a.get('signature_status')} | "
            f"Path: {a.get('exe_path')} | Reasons: {'; '.join(a.get('reasons', []))}"
        )
    return "\n".join(lines)


def _resolve_alert_entry(alert_or_target: str) -> Optional[dict]:
    key = (alert_or_target or "").strip()
    if not key:
        return None
    with _STATE.lock:
        if key.upper() in _STATE.active_alerts:
            return dict(_STATE.active_alerts[key.upper()])
        low = key.lower()
        for a in _STATE.active_alerts.values():
            if a.get("status") != "pending":
                continue
            if str(a.get("pid")) == key or a["name"].lower() == low:
                return dict(a)
    return None


def _compute_sha256(path: str) -> str:
    norm = _normalize_path(path)
    if not norm or not os.path.isfile(norm):
        return "Unavailable"
    try:
        h = hashlib.sha256()
        with open(norm, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError as exc:
        return f"ReadError ({exc})"


# ---------------------------------------------------------------------------
# User-Facing Assistant Tools
# ---------------------------------------------------------------------------

def get_process_monitor_status() -> str:
    """
    Reports live status of Kiko's background process and Windows service security watcher,
    including elevation status (Administrator vs Standard User), baseline/allowlist sizes,
    last scan latency, and any pending security alerts awaiting user decision.
    """
    _ensure_db_tables()
    with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
        baseline_count = conn.execute("SELECT COUNT(*) FROM process_baseline").fetchone()[0]
        allow_count = conn.execute("SELECT COUNT(*) FROM process_allowlist").fetchone()[0]

    with _STATE.lock:
        running = _STATE.running
        last_ms = _STATE.last_poll_ms
        last_err = _STATE.last_error
        proc_cnt = len(_STATE.known_pids)
        svc_cnt = len(_STATE.known_services)
        pending = [a for a in _STATE.active_alerts.values() if a.get("status") == "pending"]

    priv = "Administrator (full user + system process visibility)" if is_admin_elevated() else "Standard User (user processes full; SYSTEM/PPL paths marked AccessDenied)"
    lines = [
        "=== Background Process & Service Security Monitor ===",
        f"Watcher Active: {running} (runs whenever Kiko is open, including standby)",
        f"Privileges: {priv}",
        f"Tracked Now: {proc_cnt} processes | {svc_cnt} Windows services",
        f"Persistent DB: {baseline_count} baselined entries | {allow_count} user-whitelisted entries",
        f"Last Poll Latency: {last_ms:.1f} ms" + (f" | Last Error: {last_err}" if last_err else ""),
        f"Pending Alerts: {len(pending)}",
    ]
    for a in pending:
        lines.append(f"  - {a['alert_id']} [{a['severity']}] {a['kind']} '{a['name']}' (PID {a.get('pid', 0)}): {'; '.join(a['reasons'])}")
    return "\n".join(lines)


def scan_processes_and_services(include_all: bool = False) -> str:
    """
    Performs an immediate on-demand audit of running user and system processes, Windows background
    services, and listening network ports. Highlights suspicious detections, pending alerts, and top
    resource consumers. Set include_all=True to include a broader table of active processes and services.
    """
    print("   [🛡️ Auditing live user/system processes, Windows services, and sockets...]")
    alerts = poll_once(notify=False, check_services=True)
    pending = get_pending_security_alerts()

    procs, name_map = _collect_processes_snapshot()
    services = _collect_services_snapshot()
    listen_map = _collect_listening_ports_by_pid()

    top_mem = []
    protected_cnt = 0
    for pid, entry in procs.items():
        p = entry.get("_proc_obj")
        rss_mb = 0.0
        if p is not None:
            try:
                rss_mb = p.memory_info().rss / (1024 * 1024)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                protected_cnt += 1
        top_mem.append((rss_mb, pid, entry["name"], name_map.get(entry["ppid"], "")))
    top_mem.sort(reverse=True)

    running_svcs = sorted([s for s in services.values() if s.get("status") == "running"], key=lambda x: x["name"].lower())
    elev_note = "Administrator" if is_admin_elevated() else "Standard User (SYSTEM/PPL details partially protected)"

    out = [
        f"=== System Process & Service Audit ({elev_note}) ===",
        f"Running Processes: {len(procs)} (protected stats unavailable: {protected_cnt}) | Listening PIDs: {len(listen_map)}",
        f"Windows Services: {len(running_svcs)} running / {len(services)} total",
        f"New Threats Flagged This Scan: {len(alerts)} | Total Pending Alerts: {len(pending)}",
    ]

    if pending:
        out.append("\n[Pending Suspicious Items Awaiting Your Decision]")
        out.append(format_alerts_for_context(pending))

    limit_procs = 25 if include_all else 10
    out.append(f"\n[Top {limit_procs} Processes by RAM]")
    for rss_mb, pid, name, pname in top_mem[:limit_procs]:
        ports = f" | Ports: {', '.join(listen_map[pid][:3])}" if pid in listen_map else ""
        out.append(f"  PID {pid:<6} | {name:<28} | {rss_mb:7.1f} MB | parent={pname}{ports}")

    if include_all:
        out.append(f"\n[Running Windows Services (showing first 30 of {len(running_svcs)})]")
        for s in running_svcs[:30]:
            out.append(f"  {s['name']:<32} | PID={str(s.get('pid') or '-'):<6} | {s.get('username', ''):<22} | {s.get('binpath', '')}")

    return "\n".join(out)


def inspect_process_or_service(target: str) -> str:
    """
    Deeply inspects a flagged alert ID (e.g. 'SEC-1'), PID, process name, or Windows service name.
    Reports executable path, parent process, command line, user account, Authenticode/Catalog signature,
    SHA-256 hash, open network sockets, and exact alert trigger reasons.
    """
    query = (target or "").strip()
    if not query:
        return "Provide an Alert ID (e.g. 'SEC-1'), numeric PID, process name, or Windows service name."

    alert = _resolve_alert_entry(query)
    if alert:
        sha = _compute_sha256(alert.get("exe_path", ""))
        lines = [
            f"=== Deep Triage: {alert['alert_id']} ({alert['kind'].upper()}) ===",
            f"Name: {alert['name']} | Severity: {alert['severity']} | Status: {alert['status']}",
            f"PID: {alert.get('pid', 0)} | Parent: {alert.get('parent_name')} (PPID {alert.get('ppid', 0)})",
            f"Account: {alert.get('username')}",
            f"Binary Path: {alert.get('exe_path')}",
            f"Command Line: {alert.get('cmdline') or '(empty)'}",
            f"Signature: {alert.get('signature_status')} ({alert.get('signature_detail')})",
            f"SHA-256: {sha}",
            f"Listening Sockets: {', '.join(alert.get('listening_ports') or []) or 'None'}",
            f"Flag Reasons: {'; '.join(alert.get('reasons') or [])}",
            "Allowed Actions (require explicit senpai permission): kill, allow, stop_service, disable_service, ignore",
        ]
        return "\n".join(lines)

    # Check live process by PID or name
    matches = []
    for p in psutil.process_iter(["pid", "ppid", "name"]):
        if str(p.info["pid"]) == query or (p.info.get("name") or "").lower() == query.lower():
            matches.append(p)
    if matches:
        p = matches[0]
        entry = {"pid": p.info["pid"], "ppid": p.info.get("ppid") or 0, "name": p.info.get("name") or "", "exe": None, "cmdline_str": "", "username": "", "access_restricted": False, "_proc_obj": p}
        _hydrate_process_details(entry)
        exe = entry.get("exe") or "(Protected / AccessDenied)"
        sig = verify_binary_signature(exe) if entry.get("exe") else {"status": "access_restricted", "detail": "OS restricted access"}
        parent_name = "Unknown"
        try:
            parent_name = psutil.Process(entry["ppid"]).name() if entry["ppid"] else "None"
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            pass
        listen_map = _collect_listening_ports_by_pid()
        return "\n".join([
            f"=== Live Process Inspection: {entry['name']} (PID {entry['pid']}) ===",
            f"Parent: {parent_name} (PPID {entry['ppid']}) | Account: {entry.get('username') or 'AccessDenied'}",
            f"Executable: {exe}",
            f"Command Line: {entry.get('cmdline_str') or ('(AccessDenied)' if entry['access_restricted'] else '(empty)')}",
            f"Signature: {sig.get('status')} ({sig.get('detail')})",
            f"SHA-256: {_compute_sha256(entry.get('exe') or '')}",
            f"Listening Sockets: {', '.join(listen_map.get(entry['pid'], [])) or 'None'}",
        ])

    # Check live Windows service by name or display name
    services = _collect_services_snapshot()
    svc = services.get(query.lower())
    if not svc:
        svc = next((s for s in services.values() if s["display_name"].lower() == query.lower()), None)
    if svc:
        bin_exe = _parse_service_binary(svc.get("binpath", ""))
        sig = verify_binary_signature(bin_exe) if bin_exe else {"status": "unavailable", "detail": "Empty binpath"}
        return "\n".join([
            f"=== Live Windows Service Inspection: {svc['name']} ===",
            f"Display Name: {svc['display_name']} | Status: {svc['status']} | Start Type: {svc['start_type']}",
            f"PID: {svc.get('pid') or 'Stopped'} | Account: {svc['username']}",
            f"ImagePath: {svc['binpath']}",
            f"Resolved Binary: {bin_exe or 'Unavailable'}",
            f"Signature: {sig.get('status')} ({sig.get('detail')})",
            f"SHA-256: {_compute_sha256(bin_exe)}",
        ])

    return f"No active alert, running process, or Windows service matching '{query}'."


def manage_process_alert(alert_or_target: str, action: str) -> str:
    """
    Executes an explicit user decision on a flagged process, Windows service, or alert ID ('SEC-1').
    NEVER call this automatically or destructively without explicit user permission.
    Supported actions:
      - 'allow' / 'whitelist': Trusts this process or service in persistent allowlist and resolves alert.
      - 'ignore': Dismisses the pending alert for this session without whitelisting permanently.
      - 'kill': Terminates the flagged process PID (only after explicit permission from senpai).
      - 'stop_service': Stops the named Windows service cleanly via 'sc stop'.
      - 'disable_service': Stops the service and disables auto-start via 'sc config ... start= disabled'.
    """
    act = (action or "").strip().lower()
    target = (alert_or_target or "").strip()
    if not target or act not in {"allow", "whitelist", "ignore", "kill", "stop_service", "disable_service"}:
        return "Invalid arguments. Provide alert_or_target and action in: allow, whitelist, ignore, kill, stop_service, disable_service."

    alert = _resolve_alert_entry(target)

    if act in ("allow", "whitelist"):
        if alert:
            kind = alert["kind"]
            ident = alert["name"].lower()
            exe_norm = alert.get("norm_exe") or _normalize_path(alert.get("exe_path", ""))
        else:
            # Allow manually whitelisting a live service or process by name/PID
            services = _collect_services_snapshot()
            svc = services.get(target.lower())
            if svc:
                kind = "service"
                ident = svc["name"].lower()
                exe_norm = _parse_service_binary(svc.get("binpath", ""))
            else:
                kind = "process"
                ident = target.lower()
                exe_norm = ""
                for p in psutil.process_iter(["pid", "name", "exe"]):
                    if str(p.info["pid"]) == target or (p.info.get("name") or "").lower() == ident:
                        ident = (p.info.get("name") or ident).lower()
                        exe_norm = _normalize_path(p.info.get("exe"))
                        break

        _ensure_db_tables()
        with sqlite3.connect(_DB_PATH, timeout=5.0) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO process_allowlist(kind, identifier, exe_path, note) VALUES (?, ?, ?, ?)",
                (kind, ident, exe_norm, "User approved"),
            )
            conn.commit()
        if alert:
            with _STATE.lock:
                _STATE.active_alerts[alert["alert_id"]]["status"] = "allowed"
            _record_alert_history(alert, "allowed")
        return f"Whitelisted {kind} '{ident}' ({exe_norm or 'any path'}). Alerts suppressed for future runs."

    if act == "ignore":
        if not alert:
            return f"No pending alert matching '{target}' to ignore."
        with _STATE.lock:
            _STATE.active_alerts[alert["alert_id"]]["status"] = "ignored"
        _record_alert_history(alert, "ignored")
        return f"Ignored alert {alert['alert_id']} ({alert['name']}) for this session."

    if act == "kill":
        pid_to_kill = None
        proc_name = target
        if alert and alert["kind"] == "process":
            pid_to_kill = alert.get("pid")
            proc_name = alert.get("name", target)
            norm_exe = alert.get("norm_exe", "")
        elif target.isdigit():
            pid_to_kill = int(target)
            try:
                proc = psutil.Process(pid_to_kill)
                proc_name = proc.name()
                norm_exe = _normalize_path(proc.exe())
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                norm_exe = ""
        else:
            norm_exe = ""
            for p in psutil.process_iter(["pid", "name", "exe"]):
                if (p.info.get("name") or "").lower() == target.lower():
                    pid_to_kill = p.info["pid"]
                    proc_name = p.info["name"]
                    norm_exe = _normalize_path(p.info.get("exe"))
                    break

        if not pid_to_kill or pid_to_kill in (0, 4):
            return f"Refusing or unable to terminate target '{target}' (missing or protected PID)."

        if proc_name.lower() in _CRITICAL_OS_PROCESSES and norm_exe.startswith("c:\\windows\\system32\\"):
            return f"Refusing to kill critical Windows system process '{proc_name}' inside System32."

        res = subprocess.run(["taskkill", "/F", "/PID", str(pid_to_kill)], capture_output=True, text=True)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            return f"Failed to kill {proc_name} (PID {pid_to_kill}): {err or 'Access denied (requires Administrator)'}"

        if alert:
            with _STATE.lock:
                _STATE.active_alerts[alert["alert_id"]]["status"] = "killed"
            _record_alert_history(alert, "killed")
        return f"Terminated process {proc_name} (PID {pid_to_kill})."

    # stop_service / disable_service
    svc_name = alert["name"] if (alert and alert["kind"] == "service") else target
    if not svc_name:
        return "No service name resolved."

    stop_res = subprocess.run(["sc.exe", "stop", svc_name], capture_output=True, text=True, creationflags=0x08000000)
    msgs = []
    if stop_res.returncode == 0:
        msgs.append(f"Stopped service '{svc_name}'")
    else:
        stop_out = (stop_res.stdout or stop_res.stderr or "").strip()
        # Error 1062 means service is already stopped; surface any other failure clearly
        if "1062" in stop_out:
            msgs.append(f"Service '{svc_name}' is already stopped")
        else:
            msgs.append(f"sc stop warning ({stop_res.returncode}): {stop_out}")

    if act == "disable_service":
        dis_res = subprocess.run(["sc.exe", "config", svc_name, "start=", "disabled"], capture_output=True, text=True, creationflags=0x08000000)
        if dis_res.returncode == 0:
            msgs.append(f"Disabled startup for service '{svc_name}'")
        else:
            dis_out = (dis_res.stdout or dis_res.stderr or "").strip()
            msgs.append(f"sc config failed ({dis_res.returncode}): {dis_out}")

    if alert:
        with _STATE.lock:
            _STATE.active_alerts[alert["alert_id"]]["status"] = act
        _record_alert_history(alert, act)

    return "; ".join(msgs)

