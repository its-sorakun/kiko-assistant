# tools/filesystem.py - Native filesystem navigation, metadata extraction, and directory tree inspection
# Implementation details:
# Interacts directly with the Windows filesystem using os.scandir and Win32 file attribute APIs.
# Computes recursive directory footprints, tracks top largest files via in-memory min-heaps,
# resolves Windows environment variables and common user aliases, and manages OS-level file opening.

import os
import datetime
import heapq
import ctypes

def _format_size(size_bytes: int) -> str:
    """Format a byte integer into human-readable B, KB, MB, or GB strings."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.2f} KB"
    elif size_bytes < 1024 ** 3:
        return f"{size_bytes / (1024 ** 2):.2f} MB"
    else:
        return f"{size_bytes / (1024 ** 3):.2f} GB"

def _normalize_target_path(path_str: str) -> str:
    """
    Expands user home shortcuts (~), Windows environment variables (%TEMP%, %APPDATA%),
    and resolves common conversational aliases like 'temp', 'downloads', 'desktop'.
    """
    path_clean = path_str.strip().strip("'\"")
    lower = path_clean.lower()
    if lower in ("temp", "tmp", "temp folder", "temp directory"):
        return os.environ.get("TEMP") or os.path.expandvars(r"%LOCALAPPDATA%\Temp")
    elif lower in ("windows temp", "system temp"):
        return r"C:\Windows\Temp"
    elif lower in ("downloads", "download"):
        return os.path.expanduser("~/Downloads")
    elif lower in ("desktop",):
        return os.path.expanduser("~/Desktop")
    elif lower in ("documents", "doc", "docs"):
        return os.path.expanduser("~/Documents")
    
    expanded = os.path.expandvars(os.path.expanduser(path_clean))
    return os.path.abspath(expanded)

def _scan_directory_stats(dir_path: str, max_files: int = 100000) -> tuple[int, int, int, list]:
    """
    Recursively scans a directory using os.scandir to aggregate total byte size, file count,
    directory count, and top largest files with minimal syscall overhead.
    Returns: (total_bytes, file_count, dir_count, largest_files_heap)
    """
    total_bytes = 0
    file_count = 0
    dir_count = 0
    largest_files = []

    stack = [dir_path]
    while stack and file_count < max_files:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        # Follow symlinks is False to avoid infinite loops and external boundary traversal
                        if entry.is_dir(follow_symlinks=False):
                            dir_count += 1
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            file_count += 1
                            stat = entry.stat(follow_symlinks=False)
                            sz = stat.st_size
                            total_bytes += sz
                            if len(largest_files) < 5:
                                heapq.heappush(largest_files, (sz, entry.path))
                            elif sz > largest_files[0][0]:
                                heapq.heapreplace(largest_files, (sz, entry.path))
                    except (PermissionError, OSError):
                        continue
        except (PermissionError, OSError):
            continue

    largest_files.sort(key=lambda x: x[0], reverse=True)
    return total_bytes, file_count, dir_count, largest_files

def inspect_path(path: str) -> str:
    """
    Inspect comprehensive metadata, disk footprint, and statistics for any file or directory path.
    Supports environment variables ('%TEMP%', '%APPDATA%'), user shortcuts ('~/Downloads'),
    and common aliases ('temp', 'desktop', 'downloads').
    For directories: returns total recursive size, file/folder counts, and top 5 largest files.
    For files: returns exact size, timestamps (created, modified, accessed), and file attributes.
    """
    target = _normalize_target_path(path)
    if not os.path.exists(target):
        return f"Target path does not exist: {target} (resolved from '{path}')"

    try:
        stat_info = os.stat(target)
    except Exception as e:
        return f"Failed to access metadata for '{target}': {e}"

    created_time = datetime.datetime.fromtimestamp(stat_info.st_ctime).strftime("%Y-%m-%d %H:%M:%S")
    modified_time = datetime.datetime.fromtimestamp(stat_info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")

    # Directory inspection branch
    if os.path.isdir(target):
        total_bytes, f_count, d_count, top_files = _scan_directory_stats(target)
        output = [
            f"=== DIRECTORY INSPECTION: {target} ===",
            f"Total Recursive Size: {_format_size(total_bytes)} ({total_bytes:,} bytes)",
            f"Total Files: {f_count:,} | Total Subdirectories: {d_count:,}",
            f"Created: {created_time} | Last Modified: {modified_time}",
        ]
        if top_files:
            output.append("\nTop Largest Files in Directory:")
            for sz, p in top_files:
                rel = os.path.relpath(p, target)
                output.append(f"   -> {_format_size(sz):<10} : {rel}")
        return "\n".join(output)

    # File inspection branch
    else:
        sz = stat_info.st_size
        _, ext = os.path.splitext(target)
        ext_label = ext.lower() if ext else "No extension"

        attrs = []
        if os.name == 'nt':
            file_attrs = ctypes.windll.kernel32.GetFileAttributesW(target)
            if file_attrs != -1:
                if file_attrs & 0x01: attrs.append("Read-Only")
                if file_attrs & 0x02: attrs.append("Hidden")
                if file_attrs & 0x04: attrs.append("System")
                if file_attrs & 0x20: attrs.append("Archive")
                if file_attrs & 0x400: attrs.append("Reparse Point (Symlink/Junction)")

        attr_str = ", ".join(attrs) if attrs else "Normal"
        output = [
            f"=== FILE INSPECTION: {target} ===",
            f"Size: {_format_size(sz)} ({sz:,} bytes)",
            f"Extension / Type: {ext_label}",
            f"Attributes: {attr_str}",
            f"Created: {created_time}",
            f"Last Modified: {modified_time}",
            f"Last Accessed: {datetime.datetime.fromtimestamp(stat_info.st_atime).strftime('%Y-%m-%d %H:%M:%S')}"
        ]
        return "\n".join(output)

def list_directory_contents(folder_path: str) -> str:
    """
    List files and subdirectories inside a given folder with individual sizes, types, and timestamps.
    Use this to inspect what is inside a folder without opening it visually in Windows Explorer.
    Supports '~', environment variables (e.g., '~/Desktop', '%TEMP%'), and common aliases ('temp').
    """
    target = _normalize_target_path(folder_path)
    if not os.path.exists(target):
        return f"Target directory does not exist: {target}"
    if not os.path.isdir(target):
        return f"Target path is a file, not a directory: {target}. Use inspect_path to inspect it."

    try:
        entries = []
        with os.scandir(target) as it:
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    stat = entry.stat(follow_symlinks=False)
                    mod_date = datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                    if is_dir:
                        entries.append(f"   [DIR]  {entry.name:<32} | Modified: {mod_date}")
                    else:
                        sz_str = _format_size(stat.st_size)
                        entries.append(f"   [FILE] {entry.name:<32} | {sz_str:>9} | Modified: {mod_date}")
                except (PermissionError, OSError):
                    entries.append(f"   [???]  {entry.name:<32} | Access Restricted")

        if not entries:
            return f"The directory '{target}' is empty."

        entries.sort()
        header = f"=== CONTENTS OF: {target} ({len(entries)} items) ==="
        return header + "\n" + "\n".join(entries[:100]) + ("\n... [TRUNCATED: more than 100 items]" if len(entries) > 100 else "")
    except PermissionError:
        return f"Access Denied: Windows is preventing read access to '{target}'."
    except Exception as e:
        return f"Failed to list contents: {str(e)}"

def open_directory(folder_path: str) -> str:
    """
    Open a specific folder visually using the native Windows Explorer.
    Supports '~', environment variables, and common aliases (e.g., '~/Documents', '%TEMP%').
    """
    target = _normalize_target_path(folder_path)
    if os.path.exists(target) and os.path.isdir(target):
        os.startfile(target)
        return f"Opened folder in Windows Explorer: {target}"
    elif os.path.exists(target):
        os.startfile(os.path.dirname(target))
        return f"Path is a file. Opened parent directory in Windows Explorer: {os.path.dirname(target)}"
    else:
        return f"Target directory does not exist: {target}"

def open_file(file_path: str) -> str:
    """
    Launch a specific file in its default associated Windows application.
    Supports '~' and environment variables (e.g., '~/Downloads/document.pdf').
    """
    target = _normalize_target_path(file_path)
    if os.path.exists(target):
        os.startfile(target)
        return f"Opened file: {target}"
    else:
        return f"Target file does not exist: {target}"


def _is_binary_sample(sample: bytes) -> tuple[bool, str]:
    """Detects NUL-byte binary payloads via AVX2 while preserving UTF-16 BOM text files."""
    if sample.startswith(b"\xff\xfe") or sample.startswith(b"\xfe\xff"):
        return (False, "utf-16")
    from .asm_kernels import get_kiko_asm
    asm_lib = get_kiko_asm()
    is_bin = (
        bool(asm_lib.kiko_has_null_byte(ctypes.c_char_p(sample), len(sample)))
        if asm_lib is not None
        else (b"\x00" in sample)
    )
    return (is_bin, "utf-8")


def _col_ref_to_index(cell_ref: str) -> int:
    """Converts Excel cell reference (e.g. 'AB12') into 0-based column index."""
    idx = 0
    for ch in cell_ref:
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
        elif "a" <= ch <= "z":
            idx = idx * 26 + (ord(ch) - ord("a") + 1)
        else:
            break
    return max(0, idx - 1)


def _read_xlsx_lines(target: str) -> list[str]:
    """Extracts sheet contents from .xlsx OpenXML archives using stdlib zipfile + ElementTree."""
    import xml.etree.ElementTree as ET
    import zipfile

    out_lines: list[str] = []
    with zipfile.ZipFile(target, "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [
                        (node.text or "")
                        for node in si.iter()
                        if (node.tag.endswith("}t") or node.tag == "t")
                    ]
                    shared_strings.append("".join(parts))

        sheet_paths = sorted(
            n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        for sheet_idx, sheet_path in enumerate(sheet_paths, 1):
            sheet_root = ET.fromstring(zf.read(sheet_path))
            out_lines.append(f"[Sheet {sheet_idx}: {os.path.basename(sheet_path)}]")
            for row_el in sheet_root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_vals: list[str] = []
                for cell in row_el:
                    if not (cell.tag.endswith("}c") or cell.tag == "c"):
                        continue
                    col_idx = _col_ref_to_index(cell.attrib.get("r", ""))
                    while len(row_vals) < col_idx:
                        row_vals.append("")
                    c_type = cell.attrib.get("t", "")
                    val_text = ""
                    if c_type == "inlineStr":
                        val_text = "".join(
                            (n.text or "")
                            for n in cell.iter()
                            if (n.tag.endswith("}t") or n.tag == "t")
                        )
                    else:
                        v_el = next(
                            (c for c in cell if (c.tag.endswith("}v") or c.tag == "v")),
                            None,
                        )
                        if v_el is not None and v_el.text is not None:
                            if c_type == "s" and v_el.text.isdigit():
                                s_i = int(v_el.text)
                                val_text = shared_strings[s_i] if s_i < len(shared_strings) else v_el.text
                            else:
                                val_text = v_el.text
                    row_vals.append(val_text)
                while row_vals and row_vals[-1] == "":
                    row_vals.pop()
                if any(v != "" for v in row_vals):
                    out_lines.append(" | ".join(row_vals))
    return out_lines


def _read_docx_lines(target: str) -> list[str]:
    """Extracts paragraph and table text from Word .docx files via python-docx."""
    import docx

    document = docx.Document(target)
    lines: list[str] = []
    for para in document.paragraphs:
        if para.text.strip():
            lines.append(para.text)
    for tbl in document.tables:
        for row in tbl.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
    return lines


def _format_line_slice(
    target: str,
    total_size: int,
    lines: list[str],
    start_line: int,
    end_line: int,
    max_bytes: int,
    total_lines_override: int = 0,
    line_base_offset: int = 0,
) -> str:
    """Formats line-numbered text slices within max_bytes output budget."""
    total_lines = total_lines_override or len(lines)
    if total_lines == 0 or not lines:
        return f"=== FILE CONTENTS: {target} ({total_size:,} bytes) ===\n[Empty document: 0 lines]"

    if start_line < 0:
        first_line = max(1, total_lines + start_line + 1)
    else:
        first_line = max(1, start_line or 1)

    stop_line = min(total_lines, end_line) if end_line > 0 else total_lines
    if first_line > total_lines:
        return (
            f"=== FILE CONTENTS: {target} ({total_size:,} bytes, {total_lines} lines) ===\n"
            f"[No content at or after line {first_line}]"
        )

    out_lines: list[str] = []
    used_bytes = 0
    last_emitted = first_line - 1
    hit_cap = False

    for abs_ln in range(first_line, stop_line + 1):
        rel_idx = abs_ln - 1 - line_base_offset
        if rel_idx < 0 or rel_idx >= len(lines):
            continue
        formatted = f"{abs_ln}: {lines[rel_idx]}"
        line_bytes = len(formatted.encode("utf-8", errors="replace")) + 1
        if out_lines and (used_bytes + line_bytes) > max_bytes:
            hit_cap = True
            break
        if not out_lines and line_bytes > max_bytes:
            # Cap single ultra-long minified line safely rather than overflowing output budget
            encoded = formatted.encode("utf-8", errors="replace")[: max(128, max_bytes - 32)]
            formatted = encoded.decode("utf-8", errors="ignore") + " ... [LINE TRUNCATED]"
            hit_cap = True
        out_lines.append(formatted)
        used_bytes += line_bytes
        last_emitted = abs_ln
        if hit_cap and len(out_lines) == 1 and abs_ln == stop_line:
            hit_cap = False

    range_str = f"Lines {first_line}-{last_emitted} of {total_lines}"
    trunc_note = f" [TRUNCATED — call start_line={last_emitted + 1} for next page]" if hit_cap else ""
    header = f"=== FILE CONTENTS: {target} ({total_size:,} bytes | {range_str}){trunc_note} ==="
    return header + "\n" + "\n".join(out_lines)


def read_file_contents(
    file_path: str,
    max_bytes: int = 32768,
    start_line: int = 1,
    end_line: int = 0,
) -> str:
    """
    Reads line-numbered contents of a local file directly from disk with AVX2 binary validation.
    Supports plain text, source code, HTML/CSS/CSV/JSON/logs, .xlsx spreadsheets, and .docx documents.
    Use negative start_line (e.g. start_line=-20) to read the end/last lines of large files in one call.
    For PDFs use advanced_pdf_query.
    Args:
        file_path: Path to the file (supports '~' and Windows environment variables).
        max_bytes: Maximum output chunk size in bytes (default 32KB, max 128KB).
        start_line: 1-based starting line (or negative count from end of file, e.g. -20).
        end_line: Optional inclusive 1-based ending line (0 = until max_bytes or EOF).
    """
    target = _normalize_target_path(file_path)
    if not os.path.exists(target):
        return f"File does not exist: {target}. Run perform_global_search if the exact path is unknown."
    if os.path.isdir(target):
        return f"Target path is a directory, not a file: {target}. Use list_directory_contents instead."

    read_cap = max(512, min(int(max_bytes or 32768), 131072))
    req_start = int(start_line) if start_line is not None else 1
    req_end = int(end_line or 0)

    try:
        total_size = os.path.getsize(target)
        ext = os.path.splitext(target)[1].lower()
        print(f"   [📄 Reading file contents: {os.path.basename(target)} ({_format_size(total_size)})...]")

        if ext == ".xlsx":
            lines = _read_xlsx_lines(target)
            return _format_line_slice(target, total_size, lines, req_start, req_end, read_cap)
        if ext == ".docx":
            try:
                lines = _read_docx_lines(target)
            except ImportError:
                return "Cannot read .docx: python-docx is not installed."
            return _format_line_slice(target, total_size, lines, req_start, req_end, read_cap)
        if ext == ".xls":
            return f"Legacy binary .xls format is not supported natively without xlrd: '{target}'. Convert to .xlsx/.csv to read."

        with open(target, "rb") as f:
            sample = f.read(min(total_size, 32768))
            if not sample:
                return f"=== FILE CONTENTS: {target} ===\n[Empty file: 0 bytes]"
            is_binary, encoding = _is_binary_sample(sample)
            if is_binary:
                return f"Refused binary read: '{target}' contains NUL bytes ({_format_size(total_size)}). Use inspect_path or analyze_image instead."

            # Stream huge files (>8MB) to avoid loading multi-megabyte logs fully into RAM
            if total_size > 8 * 1024 * 1024 and encoding == "utf-8":
                if req_start < 0:
                    tail_window = max(read_cap * 2, 262144)
                    seek_pos = max(0, total_size - tail_window)
                    f.seek(seek_pos)
                    tail_raw = f.read()
                    tail_lines = tail_raw.decode("utf-8", errors="replace").splitlines()
                    if seek_pos > 0 and tail_lines:
                        tail_lines = tail_lines[1:]
                    keep = abs(req_start)
                    slice_start = max(1, len(tail_lines) - keep + 1)
                    return _format_line_slice(
                        target, total_size, tail_lines, slice_start, len(tail_lines), read_cap
                    )
                f.seek(0)
                streamed_lines: list[str] = []
                base_offset = max(0, req_start - 1)
                collected_bytes = 0
                for ln_idx, raw_line in enumerate(f, 1):
                    if ln_idx < req_start:
                        continue
                    if req_end > 0 and ln_idx > req_end:
                        break
                    decoded = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    streamed_lines.append(decoded)
                    collected_bytes += len(decoded) + 1
                    if collected_bytes >= read_cap:
                        break
                total_est = base_offset + len(streamed_lines)
                return _format_line_slice(
                    target, total_size, streamed_lines, req_start, total_est, read_cap,
                    total_lines_override=total_est, line_base_offset=base_offset,
                )

            rest = f.read()
            raw = sample + rest
    except PermissionError:
        return f"Access Denied: Windows blocked read access to '{target}'."
    except Exception as exc:
        return f"Failed to read '{target}': {exc}"

    lines = raw.decode(encoding, errors="replace").splitlines()
    return _format_line_slice(target, total_size, lines, req_start, req_end, read_cap)

