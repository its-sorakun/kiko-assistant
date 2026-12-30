# Architecture & OS Internals

The following text details the underlying mechanics and API hooks utilized within the codebase. The core philosophy centers on avoiding abstracted desktop managers and interacting directly with fundamental operating system mechanisms.

## 1. LLM Reasoning Integration

Hardcoded intent routing is avoided. The architecture utilizes SDK-level function calling. A schema of available OS hooks is provided to the generative model. Upon receiving input, the model determines which native tool to invoke, mapping natural language to Win32/WinRT bindings. Execution results are piped back to the generative engine to format the final output.

## 2. Desktop Window Manager (DWM) Z-Order Traversal
**File:** `tools/windowing.py` -> `get_active_window()`, `read_active_window_content()`

When executing a command-line interface, the "active window" defaults inherently to the terminal process. Deducing the actual target application requires ignoring the terminal wrapper and crawling the DWM Z-order stack.
- A hook into `user32.dll` is established via `ctypes`.
- The foreground window is retrieved and the associated Process ID is evaluated.
- If the Process ID matches the executing terminal wrapper, traversal proceeds downward using `GetWindow(hwnd, GW_HWNDNEXT)`.
- Minimized (`IsIconic`) windows are explicitly ignored. Bare desktop shells (`WorkerW`, `Progman`) are intercepted to accurately deduce the target application.
- Parsing the title of the underlying window permits extraction of active code editor filenames, facilitating filesystem traversal and raw disk reads.

## 3. WinRT System Media Transport Controls (SMTC)
**File:** `tools/media.py` -> `control_system_media()`

Modern media control is routed through the asynchronous WinRT pipeline rather than via simulated keypresses.
- The `winsdk` projection accesses `Windows.Media.Control`.
- Because the global SMTC session is often dominated by web browsers, target applications are resolved explicitly.
- By utilizing `manager.get_sessions()`, iteration over all suspended or background media sessions occurs. Comparing the `source_app_user_model_id` allows transport signals (play/pause) to be piped specifically to background applications, bypassing the dominant DWM session.

## 4. WMI ACPI Probing, Hardware Inventory & Native Telemetry
**File:** `tools/telemetry.py` -> `get_system_stats()`, `get_hardware_details()`

Hardware telemetry is gathered by bypassing high-level wrappers and querying the Common Information Model (CIM) and Windows Management Instrumentation (WMI).
- Central processing and memory metrics are extracted natively.
- For thermal data, direct probes of user-space ACPI thermal zones (`MSApi_ThermalZoneTemperature`) fail on custom motherboards due to a lack of standard ACPI routing. To circumvent this Ring-3 sandbox limitation, a custom C++ daemon (`cpu_monitor`) is deployed.
- The daemon dynamically loads the AMD Ryzen Master SDK (`Platform.dll`) to establish a persistent session with the official AMD Ring-0 kernel driver (`AMDRyzenMasterDriver.sys`).
- To avoid the severe CPU penalty of cold-booting the kernel session and querying the hardware System Management Unit (SMU) upon every telemetry request, the C++ daemon is designed as a persistent background process. It is eagerly initialized by `main.py` during Kiko's boot sequence. The daemon polls the hardware natively every 3000ms and exposes the live temperature via a Memory Mapped File (Shared Memory), allowing the Python runtime to read the sensors instantaneously with zero overhead.
- An independent Python background thread runs continuously alongside Kiko's LLM evaluation loop, monitoring the CPU's shared memory block and natively querying the GPU via `nvidia-smi`. By utilizing a Schmitt trigger pattern (hysteresis logic), it autonomously fires custom GDI warning overlays directly onto the screen when thermal thresholds are crossed, bypassing the blocking LLM `input()` prompt completely.
- **Deep Hardware Inventory Inspection (`get_hardware_details`)**:
  - Rather than spawning individual PowerShell processes for every hardware metric, Kiko executes a single consolidated CIM query aggregating `Win32_ComputerSystem`, `Win32_BaseBoard`, `Win32_Processor`, `Win32_VideoController`, `Win32_PhysicalMemory`, and `Win32_DiskDrive` in one shot (`creationflags=0x08000000`).
  - **In-Memory Static Caching**: Since physical hardware components remain static between reboots, the parsed CIM inventory is cached in memory (`_cached_hardware_specs`). Initial cold probe requires ~1.69s; all subsequent inquiries execute in **4ms**.
  - **Dynamic Layering**: Live metrics (available RAM, real-time partition free/total space across `C:`, `D:`, `E:`, and battery percentage/AC charging status via `psutil`) are recalculated on demand with zero latency.
  - **AMD iGPU Architecture Disambiguation**: AMD's unified Windows WHQL driver INF genericizes all Rembrandt mobile APUs (Device ID `0x1681`) to `"AMD Radeon(TM) Graphics"`. Kiko correlates the CPU processor model string (`Ryzen 5 7535HS` vs `Ryzen 7 7735HS`) and Compute Unit allocation (6 CUs vs 12 CUs) to accurately resolve the true marketing silicon model (`AMD Radeon 660M (RDNA 2, 6 CUs)` vs `Radeon 680M`).

### Telemetry Data Flow Architecture

```mermaid
graph TD
    subgraph Ring3 [User-Space - Ring 3]
        Kiko[Python Runtime <br/> main.py & telemetry.py]
        Alerts[Background Observer Thread <br/> winsdk Toast Notifications]
        Daemon[C++ Daemon <br/> cpu_monitor.exe]
        MMF[(Memory Mapped File <br/> Shared Memory)]
        PlatformDLL[Platform.dll / Device.dll <br/> AMD SDK]
        
        Kiko -- "Reads Instantaneously <br/> (Zero Overhead)" --> MMF
        Alerts -- "Monitors Real-Time <br/> (Hysteresis Logic)" --> MMF
        Daemon -- "Writes Temperature <br/> (3000ms Polling)" --> MMF
        Daemon -- "Dynamically Loads" --> PlatformDLL
    end

    subgraph Ring0 [Kernel-Space - Ring 0]
        SysDriver[AMDRyzenMasterDriver.sys <br/> Trusted Kernel Service]
        PlatformDLL -- "DeviceIoControl (IOCTL)" --> SysDriver
    end
    
    subgraph Silicon [Physical Hardware]
        SMU[System Management Unit]
        CPUDiodes[CPU Thermal Diodes]
        
        SysDriver -- "PCIe / LPC Bus" --> SMU
        SMU -- "Probes Hardware Registers" --> CPUDiodes
    end
```

## 5. Direct Process Termination & Network Port Socket Resolution
**File:** `tools/process.py` -> `force_kill_process()`, `get_process_by_port()`, `kill_process_by_port()`

Polite application closure requests are omitted in favor of kernel-level termination signals using `taskkill /F`. Such termination forcefully removes the target process from memory, neutralizing hanging threads and unresponsive GUI prompts.
- **Port-to-PID Resolution**: When asked to resolve or terminate an application bound to a specific network port (e.g. port 3001), Kiko inspects active local network sockets using `psutil.net_connections(kind='inet')`, falling back to raw `netstat -ano -p tcp` / `udp` output if needed.
- **Socket and Identity Inspection**: Resolves the exact PID, executable name, and disk path of any process holding the port.
- **Safe Kernel Termination**: Distinguishes between image names and numeric PIDs, issuing `taskkill /F /PID <pid>`. Critical system processes (PIDs 0, 4, `System`, `services.exe`, `csrss.exe`) are explicitly shielded from accidental termination to prevent operating system crashes.

## 6. Registry-Based Executable Resolution
**File:** `tools/process.py` -> `launch_program()`

Relying on the `start` shell command triggers GUI error dialogs when an executable is missing. Executable resolution is handled manually:
1. Native `PATH` probing occurs first.
2. Upon failure, local machine and user Registry hives (`SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall` and WOW6432Node) are crawled.
3. Iterating through Uninstall keys, `DisplayIcon` or `InstallLocation` string values are read to deduce the physical path of the binary on disk.
4. A detached GUI process is spawned (`creationflags=0x00000008`), preventing the spawned application from inheriting file handles and deadlocking the terminal.

## 7. Hybrid Memory Cortex (Native RAG)
**File:** `tools/memory.py`

To provide long-term state across sessions, Kiko utilizes a dual-layer SQLite memory architecture, intentionally bypassing abstracted vector frameworks like Langchain or ChromaDB to keep the mechanical process transparent.
- **Explicit Identity Store:** A traditional Key-Value table (`core_preferences`) persists explicit facts about the user. These can be retrieved dynamically or injected into the system prompt upon boot.
- **Fuzzy Semantic Engine (RAG):** Conversational history and visual/textual memory contexts are continuously embedded via the Gemini API (generating 3072-dimensional arrays). The resulting float arrays are packed and managed by a native SQLite database (`semantic_memory`).
- **GPU-Accelerated FAISS Retrieval:** Previously relying on CPU-bound brute-force linear Cosine Similarity math, the system was bottlenecked by massive context arrays (like raw heap memory dumps). This has been upgraded to a PyTorch hardware-accelerated pipeline. Upon each user prompt, the query is embedded and passed into a local `FAISS` index deployed on the GPU via CUDA 12.4. The PyTorch tensor math isolates the most contextually relevant historical exchange almost instantaneously, which is seamlessly injected into the LLM's context window prior to generating a response.

## 8. Autonomous Web Scraping & Bot Evasion
**File:** `tools/search.py`

To circumvent LLM hallucinations without relying on expensive, rate-limited third-party search APIs (like SerpAPI), Kiko is equipped with a custom-built, standard-library scraper.
- **Bot Evasion:** Standard `GET` requests to modern search engines quickly result in IP-based CAPTCHA blocks (Cloudflare anomaly pages). To bypass this, the scraper targets the ultra-lightweight `lite.duckduckgo.com/lite/` endpoint using `POST` requests and URL-encoded query payloads.
- **Header Rotation:** A local dictionary of diverse `User-Agent` strings (`user_agents.json`) is maintained. A random UA is injected into the HTTP headers for every request to further obfuscate the scraping activity and simulate real browser heterogeneity.
- **State-Machine HTML Parsing:** Abstracted dependencies like `BeautifulSoup` are purposefully avoided. Instead, a custom state machine inherits from the standard library `html.parser.HTMLParser`. As the raw DOM stream is ingested, the engine dynamically tracks `<td>` tags possessing the `result-snippet` class. 
- **Fragment Buffering:** Because `HTMLParser` fractures data streams upon encountering inner semantic tags (like `<b>` elements highlighting search terms), the state machine actively buffers raw string fragments into a continuous block in memory. It only appends the finalized, assembled snippet to the results array once the enclosing `<td>` tag formally terminates.
- **Two-Stage Crawling:** Scraping snippets alone often lacks sufficient context. The `DuckDuckGoParser` additionally extracts the underlying `href` from the `<a class="result-link">` tag. The scraper then automatically initiates a secondary, deep-dive `GET` request (using the same forged headers) to download the target webpage's complete HTML payload.
- **Event-Driven DOM Stripping:** To prevent the massive HTML overhead of target webpages from crashing the LLM's context window, a second state machine (`WebContentParser`) is deployed. Taking advantage of `HTMLParser`'s event-driven callback architecture, it flips a boolean flag upon encountering `<script>`, `<style>`, or metadata opening tags. The `handle_data` event actively ignores incoming streams while this flag is active, mechanically throwing away all backend code and styling rules on the fly with zero memory overhead. The resulting pure text is capped at 3000 characters and injected directly into Kiko's context window alongside the DuckDuckGo snippets.
- **Direct Webpage Content Fetching (`fetch_webpage_content`)**: When presented with an explicit HTTP/HTTPS URL, search indexing queries frequently fail because static directories or recently created pages lack indexed search snippets. Kiko uses `fetch_webpage_content` to bypass the search engine entirely, directly downloading the target DOM with browser headers and routing it through `WebContentParser` to extract pure readable text up to 4000 characters.
- **Transparent Search URL Redirection**: In the event that the LLM invokes `perform_web_search` with an explicit URL in the query string, regex filters (`https?://[^\s'"<>]+`) intercept the target address immediately and route execution straight to `fetch_webpage_content`, avoiding zero-result DuckDuckGo errors.

## 9. Global Master File Table (MFT) Scanner
**File:** `tools/mft_scanner/fast_search.cpp`, `tools/mft_scanner/__init__.py` -> `perform_global_search()`

To provide instantaneous, system-wide file search without relying on the slow Windows Indexing Service, Kiko hooks directly into the NTFS Master File Table.
- **Kernel-Level MFT Access**: A custom C++ executable leverages `DeviceIoControl` with `FSCTL_ENUM_USN_DATA` to read raw MFT entries directly from disk sectors, entirely bypassing high-level user-space directory traversal.
- **Dynamic Drive Enumeration**: The Python wrapper utilizes `psutil.disk_partitions()` to dynamically discover all physically mounted NTFS volumes (e.g., `C:`, `D:`, `E:`). The C++ executable is sequentially fired across all attached drives natively, completely eliminating the need to hardcode search partitions.
- **Path Resolution**: Because `FSCTL_ENUM_USN_DATA` returns raw 64-bit File Reference Numbers (FRNs) without directory hierarchy, the scanner dynamically translates FRNs into absolute paths by combining `OpenFileById` (with `FILE_FLAG_BACKUP_SEMANTICS`) and `GetFinalPathNameByHandleW`. 
- **Tokenized Fuzzy Substring Search**: Rather than enforcing exact string matches, the search query is fractured into lowercase tokens. The scanner sequentially streams through the raw byte buffer of the MFT in memory, performing a multi-keyword fuzzy substring match against every file record. This allows Kiko to resolve complex user requests (e.g., "devops resume") into exact physical files (e.g., `RajatRaj_Resume_DevOps.pdf`) instantaneously.

## 10. Agentic PDF Analysis (LangGraph Sub-Agent)
**File:** `tools/pdf_rag.py` -> `advanced_pdf_query()`

To prevent large PDF documents from saturating the LLM context window or crashing token limits, Kiko delegates PDF reading to an autonomous LangGraph sub-agent flow.
- **Ephemeral FAISS Memory**: Kiko specifically avoids persistent, bloated databases like ChromaDB for document reads. PDFs are loaded via `PyPDFLoader`, chunked using `RecursiveCharacterTextSplitter`, and piped into a transient FAISS in-memory index that is deliberately cleared upon application exit.
- **CPU-Optimized Embeddings**: Rather than making expensive API round-trips to Gemini to embed massive PDFs, the tool leverages `HuggingFaceEmbeddings` (`all-MiniLM-L6-v2`) via `sentence-transformers`. This generates ultra-fast, 384-dimensional dense vectors natively on the host's CPU.
- **LangGraph Routing**: The sub-agent compiles a lightweight `StateGraph` which retrieves the top `k` semantically relevant chunks. These high-fidelity text segments are formatted and passed natively back into Kiko's main reasoning loop, enabling precise question-answering without exposing the parent model to the raw file bytes.

## 11. Native Filesystem Inspection, Footprint Sizing & Direct File Reading
**File:** `tools/filesystem.py` -> `inspect_path()`, `list_directory_contents()`, `open_directory()`, `open_file()`, `read_file_contents()`

To enforce strict Separation of Concerns (SoC), filesystem and directory operations are decoupled from Desktop Window Manager (DWM) logic and isolated within `tools/filesystem.py`.
- **Fast Win32 Kernel Enumeration (os.scandir)**: Avoids the performance and process-creation overhead of external helper executables. Uses Windows FindFirstFileW and FindNextFileW buffers (WIN32_FIND_DATAW) to read file sizes, timestamps, and attributes directly from kernel directory cache pages without redundant stat() syscalls.
- **Direct Text, Spreadsheet & Document Reading (`read_file_contents`)**: Reads bounded UTF-8/UTF-16 text slices across the whole file before slicing within `max_bytes=32768`, supporting arbitrary `start_line`, `end_line`, negative tail slicing (e.g. `start_line=-20`), and streaming scans for files larger than `8 MB`. Executes `kiko_has_null_byte` (`asm_has_null_avx2` in `kiko_asm.dll`) at 32 bytes per cycle (`VPCMPEQB` against zero) prior to text decoding (while preserving UTF-16 BOM files) to block binaries cleanly. Natively parses `.xlsx` workbooks (`sharedStrings.xml` and `sheet*.xml`) via stdlib `zipfile` + `xml.etree.ElementTree`, extracts paragraphs and tables from `.docx` documents via `python-docx`, and explicitly rejects legacy binary `.xls` files cleanly without crashing.
- **Deep Path Inspection (inspect_path)**:
  - Automatically normalizes Windows environment variables (%TEMP%, %APPDATA%), user home paths (~), and conversational aliases (	emp, downloads, desktop).
  - **Directories**: Recursively traverses directory trees to compute total byte size, file counts, and folder counts. Maintains an in-memory min-heap (heapq) to isolate and report the top 5 largest files consuming space.
  - **Files**: Extracts exact byte sizes, file type extensions, timestamps (created, modified, accessed), and Win32 file attribute flags (Read-Only, Hidden, System, Archive, Reparse Points).
- **Enriched Silent Inspection (list_directory_contents)**: Upgrades raw filename enumeration to formatted, typed listings ([DIR] vs [FILE]) with individual size strings and modification dates.
- **GUI Application and Explorer Spawning**: open_directory and open_file route through os.startfile with path normalization to launch native Explorer and default Windows application handlers cleanly.

## 12. Universal Screen Reading (Direct Memory Hooking & UIA)
**File:** `tools/windowing.py` -> `read_active_window_content()`

When Kiko is asked to read the contents of an active application, filesystem hooks are insufficient because the data exists only in rendered DOM/UI state. 
- **Direct Memory Scanner (Primary):** Instead of relying on fragile OCR or brittle DOM injection, Kiko defaults to a custom C++ native executable (`memory_scanner.exe`) for modern, sandboxed web-apps (e.g., Discord, WhatsApp Web, Electron wrappers). This tool bypasses the UI layer entirely, dropping down to `ReadProcessMemory` to rip raw text strings directly out of the target application's active `PAGE_READWRITE` heap chunks. It cross-sections the memory into samples and employs code-signature heuristics to filter out V8 JavaScript engine noise, extracting pure chat context.
- **Accessibility Tree Hooking (Secondary):** For legacy GUI applications where memory scanning isn't necessary, Kiko gracefully falls back to the native Microsoft UI Automation (UIA) API via the `uiautomation` wrapper. The tool recursively walks the UIA element tree, specifically targeting `TextControl` and `DocumentControl` elements, enforcing a strict `maxDepth=10` limit to prevent infinite hangs on deep DOMs.

## 13. Native Multimodal Frame Buffer Vision & Terminal Image Ingestion
**File:** `tools/vision.py` -> `analyze_screen()`, `analyze_image()`, `main.py` -> `resolve_terminal_input_attachments()`

When text extraction is insufficient (such as analyzing video game state, reading screen graphics, or inspecting static images), Kiko coordinates direct GPU frame capture and multimodal vision inference.
- **Direct GPU Ripping & IPC Shared Memory:** For screen reading, a custom C++ tool (`dxgi_capture.exe`) hooks the OS Desktop Window Manager (DWM) via the DXGI Desktop Duplication API, ripping raw frame buffers directly from GPU VRAM in roughly 1ms. To eliminate SSD I/O bottlenecks and disk wear, the executable constructs a Win32 Inter-Process Communication (IPC) Memory Mapped block (Shared Memory `Local\KikoDXGIFrame`) and transfers the raw BGRA pixel array directly into memory, where Pillow reconstructs the physical image grid instantaneously.
- **Dynamic MPO/GDI Fallback:** If a target application utilizes Multi-Plane Overlays (MPO) or Kernel Anti-Cheat causing DXGI to capture a solid black frame, the vision tool autonomously detects zero variance (`ImageStat.mean < 1.0`) and drops down to a Win32 GDI `BitBlt` capture (`ImageGrab.grab(all_screens=True)`). The `CAPTUREBLT` flag forces Windows DWM to composite hardware planes, bypassing the blackout.
- **Multimodal Vision Fallback Chain & Socket Deadline:** Both `analyze_screen` and `analyze_image` enforce an explicit 15-second socket timeout (`http_options={'timeout': 15000}`). Vision inference cascades through verified high-availability models (`gemini-3.5-flash`, `gemini-3.5-flash-lite`, `gemini-3.6-flash`, `gemini-3.1-flash-lite`), catching HTTP 500, 502, 503, 504, `deadline`, `quota`, `resource_exhausted`, and demand spikes to guarantee resilient multimodal execution. Default prompt fallbacks and path quote sanitization ensure function calls succeed even if arguments are omitted.
- **AVX2 Pre-Copy Black-Frame Detection (`avx2_scan.asm`):** Before writing 8–35MB BGRA desktop frames into `Local\KikoDXGIFrame`, `dxgi_capture.exe` checks CPU support via `__builtin_cpu_supports("avx2")` and invokes a custom x64 NASM kernel (`asm_scan_bgra_rgb_sum_avx2`). Using 256-bit YMM registers (`vmovdqu`, `vpand` with `0x00FFFFFF` Alpha masks, `vpsadbw`, and `vpaddq`), it sums pixel RGB values at 32 bytes (8 pixels) per iteration (~2.15ms for full 4K). If average RGB luminance is `< 1.0`, C++ immediately signals exit code `2` (`BLACK_FRAME:0`), letting `vision.py` drop to GDI `BitBlt` without copying megabytes to shared memory or invoking Pillow `ImageStat`.
- **Dynamic Resolution Optimization & Lanczos Downscaling:** Massive images (such as 4K/6K upscaled PNGs exceeding 20MB) saturate network upload bandwidth and trigger HTTP 504 gateway timeouts. To eliminate upload bottlenecks, `analyze_image` inspects image dimensions and dynamically applies `img.thumbnail((2048, 2048), Image.Resampling.LANCZOS)` before serializing to the API. Similarly, `analyze_screen` bounds ultra-wide multi-monitor captures to 2560px max dimension. This slashes payload sizes from ~20MB down to ~300KB in ~700ms while preserving sharp fine-grain details.
- **Terminal CLI Image Ingestion (`resolve_terminal_input_attachments`):** To achieve parity between the WebUI and the Terminal CLI, `main.py` pre-processes terminal inputs before vector embedding and LLM invocation:
  - **Drag-and-Drop Path Parsing:** Detects quoted file paths (`"D:\path\..."` or `'C:\path\...'`) produced when dragging and dropping files from Windows Explorer into PowerShell or Windows Terminal.
  - **Workspace & Appearance Resolution:** Resolves bare filenames or relative paths against the active workspace root, `appearance/` (e.g. Kiko's canonical character artwork), `scratch/`, and `uploads/`.
  - **Automatic `[ATTACHMENT: <path>]` Tagging:** Validated image paths are appended as structured attachment tags, triggering multimodal routing seamlessly.
- **Native Windows Clipboard Image Ingestion (`ImageGrab.grabclipboard`):** When the user triggers visual inspection queries (e.g., "look at this", "what is this image", "check clipboard", "see this") without a file path:
  - Grabs raw DIB/bitmap data directly from the OS clipboard in ~5ms without third-party CLI utilities.
  - Writes the captured bitmap to `scratch/clipboard_capture.png` and appends an attachment tag.
  - If a file object was copied in Windows Explorer, parses the file list and attaches the target image path directly.
- **Autonomous NTFS MFT Resolution for Bare Filenames:** If the user specifies an image filename located outside local workspace folders without an attachment tag, Kiko's prompt instructions and Decision routing cluster arm her with both `perform_global_search` and `analyze_image`. Kiko executes an instantaneous NTFS MFT search across physical drives to locate the file, then passes the discovered path to `analyze_image`.
- **Web UI Upload Pipeline:** Static image uploads and clipboard pastes in the WebUI are posted to `/api/upload`, saved into `scratch/`, and bridged over WebSockets with `[ATTACHMENT: <path>]` tags, matching the terminal pipeline.

## 14. Bidirectional Win32 Clipboard Architecture
**File:** `tools/clipboard.py` -> `copy_to_clipboard()`, `read_clipboard()`

Native clipboard access is provided by dropping down to `ctypes` without third-party wrapper dependencies.
- **Global Memory Injection (`copy_to_clipboard`):** Hooks into `user32.dll` and `kernel32.dll`. Leverages `OpenClipboard`, `EmptyClipboard`, `GlobalAlloc`, `GlobalLock`, and `SetClipboardData` to pipe pure UTF-16 text payloads (`CF_UNICODETEXT`) directly into the host OS clipboard with global memory locking.
- **Direct Memory Retrieval (`read_clipboard`):** Reads the active plain text stored on the Windows clipboard. Calls `IsClipboardFormatAvailable(CF_UNICODETEXT)` to safely verify data format before opening the clipboard. Locks the retrieved memory handle with `GlobalLock`, extracts the null-terminated UTF-16 Unicode string via `ctypes.wstring_at`, unlocks memory, and cleanly closes the clipboard handle in a `finally` block to prevent clipboard locking contention.
- **Universal Availability:** Exported as a core universal tool alongside `copy_to_clipboard`, ensuring Kiko can inspect copied text autonomously without resorting to window memory scanning or screen OCR.

## 15. Isolated Job Application Orchestration
**File:** `tools/job_application_helper.py`

To orchestrate complex workflows like job applications without polluting professional emails with Kiko's underlying persona instructions, a dedicated helper tool isolates the generation phase.
- **Autonomous Multi-Step Reasoning:** Kiko autonomously handles the initial logic pipeline using her primary toolset: processing target HR emails (whether provided directly by the user or extracted autonomously from a PDF via `advanced_pdf_query`), deducing company names, actively crawling the internet for company context (`perform_web_search`), and selecting the most relevant resume from the filesystem.
- **Isolated Generation:** Once the context is gathered, Kiko triggers the `draft_and_copy_job_email` tool. This spins up an isolated `genai.Client` call independent of Kiko's main conversation loop. This guarantees the drafted email strictly adheres to a hardcoded professional meta-prompt, entirely insulated from Kiko's global system instructions (preventing anime quirks in professional emails).
- **Auto-Injection:** To prevent Kiko's conversational wrapper ("Done, senpai!") from accidentally polluting the clipboard, the tool natively calls the internal `copy_to_clipboard` function *before* returning execution to Kiko, ensuring only the pure, drafted email is ready to be pasted.

## 16. Context Token Management
**File:** `main.py` -> `clear_short_term_memory()`

To prevent massive localized data ingestion (such as pulling an 85MB raw heap dump via the C++ memory scanner or chaining multiple DuckDuckGo HTML web parses) from exploding the LLM context window and triggering `429 RESOURCE_EXHAUSTED` rate limits:
- **Autonomous Context Wiping:** Kiko is equipped with a `clear_short_term_memory` tool. When she detects that her context backpack is bloated and she is about to perform another heavy operation (like a web search), she autonomously calls this tool.
- **Global Session Recreation:** Rather than attempting complex manual list truncation, the tool flips a global flag. When Kiko finishes her response, the main loop catches the flag, drops the entire Google GenAI `chat` session object to the garbage collector, and instantly spins up a fresh session with a blank context window, resetting API token consumption to zero on the fly.

## 17. Native Bluetooth & WinRT Radio Management
**File:** `tools/bluetooth_mgr.py`, `tools/bt_manager/bt_manager.cpp`, `tools/bt_manager/ToggleBluetooth.ps1`

Rather than relying on brittle UI automation to manage Bluetooth pairings or radio states, Kiko interacts directly with the lowest levels of the Windows Bluetooth stack, bypassing abstracted UI elements.
- **Native Device Management (C++ `bluetoothapis.h`)**: A custom C++ binary (`bt_manager.exe`) directly invokes `BluetoothFindFirstDevice` and `BluetoothFindNextDevice` to list paired hardware natively. To force connections, Kiko bypasses standard pairing wrappers and drops a direct `BLUETOOTH_SERVICE_ENABLE` or `BLUETOOTH_SERVICE_DISABLE` flag onto the device's `GUID_AUDIO_SINK`. This kernel-level instruction aggressively triggers the Windows audio stack to connect or disconnect the headset without UI prompts.
- **WinRT Master Radio Toggle (`Windows.Devices.Radios`)**: Toggling the master hardware radio switch requires UWP AppContainer privileges on modern Windows builds. To safely proxy this boundary without crashing the Python interpreter, Kiko spawns an isolated PowerShell process. This script utilizes C#-style reflection to properly extract the `AsTask` method for `IAsyncOperation<T>`, bridging the WinRT `GetRadiosAsync` and `SetStateAsync` APIs. 
- **LTSC / UWP Privilege Bypassing (Capability Access Manager)**: Because the `Windows.Devices.Radios` API throws a fatal `DeniedByUser` exception for all Win32 unpackaged desktop apps by default, Kiko utilizes a profound OS capability bypass. She drops down into the Windows Registry (`HKLM\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\radios`) to autonomously inject the global `Allow` permission flag prior to executing the Bluetooth payload. This forces the WinRT kernel to instantaneously authorize the unpackaged PowerShell proxy. Once the Master Radio state is flipped, Kiko meticulously restores the Registry value back to `Deny` (if it was originally disabled) to strictly enforce OS privacy.
- **Battery Query Limitations**: The raw Win32 API `BLUETOOTH_DEVICE_INFO` structurally omits battery life data. Querying battery requires WinRT GATT enumerators (`System.Devices.BatteryLife`), which heavily lag or fail on non-BLE devices. Thus, Kiko restricts enumeration to pure connectivity status to prioritize speed.

## 18. Master Capability Access Manager (Permission Controller)
**File:** `tools/permissions_handle.py`

Modern Windows permissions (Location, Radios, Camera, Microphone) are enforced by the Capability Access Manager Service (`camsvc`). Standard WinRT APIs (e.g., `AppCapability::RequestAccessAsync`) only allow an application to politely request permission for *itself* via a UI prompt, but Microsoft purposefully does not expose a public API to globally toggle the master OS switch programmatically.
- **Native Registry Exploitation**: Rather than relying on C++ wrappers (which would merely obfuscate the operation), Kiko utilizes Python's built-in `winreg` module to drop directly into the `ConsentStore` (`HKLM\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore`).
- **Capability Normalization**: Because Windows registry subkeys diverge from conversational terminology (e.g. `webcam` instead of `camera`, `appointments` instead of `calendar`), `resolve_capability_key` normalizes capability inputs against a registry alias dictionary before opening keys, eliminating `[WinError 2]` failures.
- **Decoupled Scope Execution**: Executes HKLM (Device Level) and HKCU (User Level) writes in decoupled `try/except` blocks. If an unprivileged execution fails to modify HKLM, the user-level toggle still applies cleanly without throwing unhandled exceptions.
- **Global Override**: By executing with Administrator privileges, Kiko can forcefully overwrite the `Value` strings to `Allow` or `Deny` on both the global device level (HKLM) and the per-user level (HKCU). 
- **Dynamic Unlocking**: This allows Kiko to behave autonomously. Before she executes an API call that she knows the Windows Kernel blocks by default (such as Geolocation polling or WinRT Radio toggling), she natively rips open the OS permission boundary, executes the blocked payload, and instantly locks the permission back down, ensuring total operational freedom without compromising host privacy.

## 19. Dynamic Module Hot-Swapping
**File:** `main.py` -> `reload_core_systems()`

To enable live code editing without breaking Kiko's active conversation loop or discarding her short-term memory, her architectural footprint avoids hardcoded static imports in favor of dynamic module generation.
- **Dynamic Pointers**: `main.py` constructs the `available_tools` array at runtime utilizing `getattr(tools, func_name)`. The Google Gemini SDK stores these direct function pointers in memory.
- **Autonomous Hot-Reloading**: Kiko exposes a native `reload_core_systems` tool to the LLM. When triggered, the Python runtime suspends the chat loop, sweeps through `sys.modules`, and executes `importlib.reload()` across all `tools.*` submodules. 
- **Schema Rebuilding**: The tool dynamically pulls the fresh Python code from disk into RAM, recalculates `tools.__all__`, updates the `available_tools` function pointers, and hot-swaps the underlying `genai.Client` config seamlessly, enabling Kiko to update her own code while she is running.

## 20. Hybrid Spotify Orchestration
**File:** `tools/spotify_mgr.py`

While WinRT natively handles generic transport controls (play/pause/skip) locally with zero latency, complex orchestrations (querying the global catalog, fetching playlists, retrieving user top tracks, playing specific URIs) require formal web APIs.
- **Spotify Web API Integration**: Kiko integrates `spotipy` to communicate with the official Spotify Web API to handle advanced library management.
- **Cache Redirection**: To prevent subprocess CWD pollution from spawning orphaned `.cache` files or throwing `SpotifyOauthError` exceptions when Kiko natively launches `main.py` from different shell contexts, the OAuth token `.cache` is strictly hardcoded to an absolute path utilizing `os.path.abspath(__file__)`.
- **Intelligent Architectural Fallback**: Kiko is instructed to use the Web API exclusively for data retrieval and complex queueing. However, for basic playback controls, she bypasses the Web API entirely and falls back to her native WinRT hooks (Section 3). This architectural decision completely eliminates API rate limits and web-latency for simple pause/skip commands, keeping the assistant blazingly fast.

## 21. Sinkhole-Resilient IP Geolocation
**File:** `tools/weather.py` -> `get_location()`

When Kiko needs to infer the physical location of the host machine for environmental queries (like weather), relying on a single IP-to-Location API is mechanically fragile. Power-users frequently route traffic through aggressive DNS sinkholes (Pi-hole, NextDNS, AdGuard Home) that outright blackhole domains associated with telemetry, such as `ip-api.com`, throwing fatal `getaddrinfo` resolution errors.
- **Cascade Fallback Architecture**: To ensure Kiko survives network-level blocks, the geolocation module implements an aggressive, multi-layered fallback cascade.
- **Endpoint Rotation**: The system natively initiates a 3000ms-timeout request to the primary unauthenticated tracker (`ip-api.com`). If the DNS fails or the socket resets, the Python runtime quietly catches the exception and immediately rotates through secondary and tertiary endpoints (`ipapi.co`, then `ipinfo.io`). 
- **Dynamic JSON Parsing**: Because each provider architects their JSON payloads differently (e.g., `lat`/`lon` floats versus a singular `loc` string requiring runtime splitting), the parser mechanically adapts to the specific payload format of whichever API survives the sinkhole, ensuring Kiko always gets her coordinates without bothering the user.

## 22. Global Terminal API Hooking (IFEO & WriteConsoleW)
**Files:** `tools/terminal_hook/injector.cpp`, `tools/terminal_hook/hook.cpp`, `server.py`

To allow Kiko to actively observe and diagnose shell errors globally, without requiring a custom wrapper, Kiko hooks directly into the underlying Win32 console API across the entire OS.
- **Global IFEO Registry Hijack**: To globally monitor all PowerShell instances regardless of how they are spawned, Kiko injects a `Debugger` string into the Image File Execution Options (IFEO) registry key for `powershell.exe`. When Windows attempts to launch PowerShell, it redirects execution to a custom C++ `injector.exe`.
- **Debug Process Bypassing & Transparent ConPTY Proxying**: The `injector.exe` spawns the real PowerShell utilizing the `DEBUG_PROCESS | DEBUG_ONLY_THIS_PROCESS` creation flags. This natively bypasses the IFEO recursive infinite loop. To ensure terminal managers in modern IDEs (such as Antigravity and VS Code `node-pty`) do not drop the terminal session immediately upon launcher startup, `injector.exe` forwards the parent startup context (`GetStartupInfoW(&si)`, `bInheritHandles = TRUE`), preserving all inherited ConPTY PseudoConsole pipe handles. After injecting `hook.dll` via `CreateRemoteThread` and detaching the debugger (`DebugActiveProcessStop`), `injector.exe` sets `SetConsoleCtrlHandler(NULL, TRUE)` to ignore Ctrl+C interrupts, synchronously waits on the child process (`WaitForSingleObject(pi.hProcess, INFINITE)`), and transparently propagates PowerShell's exit code.
- **Direct `kernelbase.dll!WriteConsoleW` Hooking**: The injected `hook.dll` patches the actual implementation of `WriteConsoleW` inside `kernelbase.dll` rather than `kernel32.dll`. On modern 64-bit Windows, `kernel32.dll!WriteConsoleW` is merely a 6-byte forwarder stub; overwriting 14 bytes there corrupts adjacent memory pages. Targeting `kernelbase.dll` provides a full function body accommodating the 14-byte absolute jump (`mov rax, HookedWriteConsoleW; jmp rax; nop; nop`).
- **Microsecond Unhook Window & Multi-Core Cache Flushing**: Console writes are synchronized with a `CRITICAL_SECTION`. To eliminate multi-threaded race conditions caused by IDE background terminal threads (such as ANSI shell integration sequences `\x1b]633;...`), the hook is never left disabled during network calls. Instead, `CallRealWriteConsoleW` disables the hook strictly for the nanoseconds required to execute the underlying Win32 instruction, immediately re-enables it, and synchronizes memory across CPU cores with `FlushInstructionCache(GetCurrentProcess(), targetFunc, 14)`.
- **Synchronous Execution Freeze & Single-Triggering**: To prevent duplicate alerts, the hook matches exclusively against `FullyQualifiedErrorId` signatures in the rolling 4096-character wide buffer. Context is dispatched to Kiko via UDP using dynamic `.kiko_port` resolution. The thread blocks inside `recvfrom` with a 7000ms failover timeout, preventing the shell from rendering the subsequent prompt until Kiko responds.
- **UTF-16 Render Pass**: Upon capturing the response, UTF-8 text is converted to UTF-16 (`MultiByteToWideChar`) and printed via `CallRealWriteConsoleW` with 24-bit ANSI color sequences (`\x1b[38;2;255;105;180m`) before releasing the lock and resuming shell execution.

## 23. Dynamic Empathy Engine (UI Kaomoji Sync)
**Files:** `ui/app.js` -> `updateEmpathyEngine()`

To synchronize Kiko's visual UI avatar with the semantic tone of her LLM generation, the frontend is equipped with an Empathy Engine.
- **Dynamic Regex Extraction:** Rather than relying on a hardcoded dictionary of emotional keywords (which easily break upon finding unrelated emojis like `✨` or `❤️`), the engine executes a regular expression (`/\(([^)]{2,12})\)/g`) over Kiko's incoming WebSocket response.
- **Kaomoji Isolation:** It hunts for complex strings wrapped in parentheses. If the substring lacks consecutive alphabetic characters (e.g., `(hello)`), it is classified as a genuine kaomoji (e.g., `(≧◡≦)` or `(๑>ᴗ<๑)`). 
- **Avatar Injection:** The UI rips the exact kaomoji out of the text block and injects it directly into her visual avatar container (`div.kiko-avatar`), perfectly syncing her facial expression with the unique text face generated by the LLM. If severe error tokens are detected, the UI autonomously shifts the container color to an alert terracotta hue.

## 24. Local Notes App CRUD Integration (Notes-Web)
**File:** `tools/notes.py`

To allow Kiko to natively manage personal notes, a dedicated API wrapper hooks directly into the user's local `notes-web` application (specifically the [`todolist`](https://github.com/its-sorakun/todolist) instance).
- **Direct REST Hooks**: Bypasses slow UI automation by directly executing `GET`, `POST`, `PUT`, and `DELETE` requests against the local Express backend (`http://localhost:5000/api/v1/notes`).
- **Strict Payload Mechanization**: The Express backend evaluates payloads using strict ECMAScript `JSON.parse()`. To prevent `SyntaxError: Bad control character` crashes when passing complex strings (like multiline Markdown), Kiko exclusively utilizes Python's `requests.post(url, json=payload)` structure, ensuring physical newlines and quotes are implicitly escaped at the library level before hitting the wire.
- **Raw Markdown Pass-Through**: The `notes-web` frontend features a mechanical intercept that converts raw markdown into an HTML AST. Kiko leverages this by generating pure markdown strings internally (including tables and checklists) and piping them directly into the JSON `content` field, completely eliminating the need to compile HTML server-side.
- **Dual-Auth Injection**: Authenticates seamlessly by dynamically reading the `NOTES_API_KEY` from the local `.env` and forcefully injecting `x-api-key` headers into every outgoing request.

## 25. Real-Time Model State Tracking, Transient Spike Retries & Dynamic Fallback
**Files:** `tools/telemetry.py` -> `get_current_model()`, `main.py`, `server.py`, `ui/app.js`

To prevent opaque LLM failures and maintain continuous availability, Kiko combines high-speed inference, proactive transient demand retries, and an automated multi-model fallback cascade across both the Terminal CLI and the WebUI.
- **Verified Resilient Fallback Chain**: Primary generation begins on `gemini-3.5-flash-lite`, cascading down a strictly verified sequence of healthy endpoints (`gemini-3.5-flash`, `gemini-3.6-flash`, `gemini-3.1-flash-lite`, `gemma-4-26b-a4b-it`). Deprecated 404 models and unresponsive hanging endpoints are purged to ensure zero-latency failover.
- **Transient Demand Spike Absorption Loop**: Rather than abruptly switching models upon the first momentary HTTP 503 or 504 congestion signal from Google, `send_with_fallback()` and the WebUI WebSocket loop enforce an in-place retry buffer (up to 5 retries with 2-second sleep intervals). This absorbs short-lived demand spikes and keeps the assistant anchored to the primary high-speed model without unnecessary context resets.
- **Strict Client-Side Socket Deadline (15,000ms)**: To protect against unrecoverable remote deadlocks where an endpoint hangs silently on Google's infrastructure, `genai.Client` enforces a hard 15-second request timeout (`http_options={'timeout': 15000}`). If a model stalls, the socket is forcefully aborted, triggering an immediate cascade to the next fallback candidate.
- **Terminal Model Prompts**: The CLI boot sequence announces the active engine (`--- Kiko is waking up! (Gemini 3.5 Flash-Lite) ---`), and dynamically updates the interactive input prompt after any runtime fallback occurs.
- **WebSocket Reactive Pill & REST Reflection**: `server.py` exposes `GET /api/model` and broadcasts `model_info` payloads over WebSockets upon connection and during failover loops. The frontend reflects this via a floating model badge in the top bar, maintaining continuous awareness of model transitions without page reloads.
- **Runtime Reflection Tooling**: The `get_current_model()` tool inspects `sys.modules['main']` dynamically at runtime, allowing Kiko to self-report her exact active model and chain position in conversation without hallucination.

## 26. Low-Power Standby & Win32 Working Set Trimming
**File:** `main.py` -> `enter_low_resource_standby()`, `restore_normal_resources()`, `standby_watchdog_thread()`

To minimize background resource footprint when inactive without terminating the process or interrupting background hardware monitoring, Kiko implements an operating-system-level standby state.
- **Triggers**: Standby is entered via three paths:
  1. An inactivity watchdog thread (`standby_watchdog_thread`) that monitors `last_activity_time` and triggers after 600 seconds (10 minutes) of silence, generating an in-character notice before nodding off.
  2. Manual CLI commands (`standby`, `sleep`).
  3. Autonomous function invocation via the `enter_standby_mode` tool when instructed conversationally.
- **Dynamic CLI Prompt Transition**: During active conversation, the terminal prompt displays `Senpai > `. Upon transitioning into standby, the prompt switches to a minimal `> `. Any keypress or command input immediately wakes the assistant, calculating elapsed nap duration via UTC timestamps and restoring the full interactive prompt.
- **Physical Working Set Trimming & 64-bit Prototype Marshalling**: Long-running Python processes retain substantial virtual memory allocations for LLM client configurations, Pydantic schemas, and tool dictionaries (~120MB+ RSS). Upon entering standby, a Python garbage collection cycle (`gc.collect()`) runs, immediately followed by a call to `psapi.dll!EmptyWorkingSet(GetCurrentProcess())`. Because unconfigured `ctypes` on 64-bit Windows defaults to 32-bit `c_int`, passing the pseudo-handle `(HANDLE)-1` (`0xFFFFFFFFFFFFFFFF`) without explicit `c_void_p` marshalling truncates the pointer and silently throws `ERROR_INVALID_HANDLE (6)`. Explicit `argtypes` and `restype` definitions resolve this, allowing the Windows Memory Manager to successfully unmap inactive pages from physical RAM into the paging file, slashing physical memory usage down to ~15MB. Pages are faulted back into physical RAM on-demand with microsecond latency upon waking.
- **OS Scheduler Priority Throttling**: Standby mode transitions the process priority to `IDLE_PRIORITY_CLASS` (`0x00000040`) via `kernel32.dll!SetPriorityClass`. This guarantees that background observer threads (such as the 2-second thermal monitor) yield 100% of CPU time slices to foreground games or intensive tasks. Waking the assistant immediately restores the priority to `NORMAL_PRIORITY_CLASS` (`0x00000020`).

## 27. Dynamic Tool Schema Pruning via Gemini Decision 1 (Pre-Flight Router)
**Files:** `tools/decisions.py` -> `prune_tools_for_prompt()`, `main.py`

Passing monolithic tool schemas (50+ functions) on every LLM generation causes excessive input token consumption, increases prompt ingestion latency, and risks schema confusion in compact models like `gemini-3.5-flash-lite`.
- **Pre-Flight Zero-Token Classification**: Before passing user prompts to the primary conversational model, `main.py` dispatches the raw prompt to `gemini-decision-1` via the Decisions API (`v1beta`). In ~300ms, the model evaluates a single-choice question across defined subsystems (`spotify_music`, `weather`, `system_hardware`, `window_screen`, `file_process`, `power_standby`, `web_research`, `notes_tasks`, `casual_chat`), returning normalized probabilities with 0 output tokens generated.
- **Dynamic Tool Assembly**: Based on the resolved category, `prune_tools_for_prompt` filters Kiko's 50+ tool schemas down to only the relevant subsystem (typically 4–12 functions) plus universal core utilities (`clear_short_term_memory`, `reload_core_systems`, `enter_standby_mode`, `copy_to_clipboard`).
- **Fail-Safe Fallback**: If the classifier encounters an API error, network timeout, or confidence score below 0.60, the system automatically falls back to Kiko's full tool array, ensuring uninterrupted operational resilience.
- **Self-Aware Architecture**: Kiko's system instruction informs her of this dual-engine design, allowing her to understand and explain her own behind-the-scenes tool routing to the user.
- **Deterministic Regex Fast-Paths**: To avoid latency overhead on unambiguous intents, `prune_tools_for_prompt` includes local regex filters:
  - Follow-up corrections and tool reminders (`try again`, `look again`, `retry`, `use your tools`, `read properly`, `check properly`) retain the full tool array so the model is not deprived of tools needed for follow-up verification.
  - URLs and domain patterns route directly to the `web_research` cluster in 0ms with 100% confidence.
  - Image attachments (`[ATTACHMENT:`), image file extensions (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.gif`), and visual inspection queries route directly to the `window_screen` cluster in 0ms with 100% confidence. This cluster includes both `analyze_image` and `perform_global_search`, ensuring that if a user mentions a bare image filename, Kiko has the tools to locate it on disk and inspect it without schema pruning interference.
  - Explicit text, source code, markup, spreadsheet, Word document, and log file extensions (`.txt`, `.md`, `.py`, `.cpp`, `.asm`, `.html`, `.htm`, `.xml`, `.svg`, `.json`, `.log`, `.csv`, `.ps1`, `.xlsx`, `.docx`, etc.) route directly to `file_process` in 0ms with 100% confidence, exposing `read_file_contents` and `fast_pattern_scan` cleanly (while `.html`/`.htm` links prefixed with `http(s)://` or `www.` stay routed to `web_research`).
  - Explicit background process, Windows service, and security alert queries (`running processes`, `windows services`, `whitelist`, `SEC-<N>`) route to `file_process` in 0ms, and when `has_pending_alerts=True`, `_with_alert_tools()` merges `scan_processes_and_services`, `inspect_process_or_service`, `manage_process_alert`, `force_kill_process`, and `get_process_monitor_status` into any classified turn so short user replies (`"kill it"`, `"allow it"`) always retain valid tool schemas.
- **Dynamic Tool Schema Fallback (`FallbackFunctionMap`)**: When turn-level pruning removes tools from the active schema, the Google GenAI SDK can crash with `KeyError` if the model references a pruned tool from conversational history. Kiko wraps `_extra_utils.get_function_map` with `FallbackFunctionMap`, which intercepts `__missing__` keys and dynamically retrieves the requested function pointer from `all_tools_lookup` without throwing an exception.

## 28. Native Windows Core Audio (WASAPI) & Undocumented `IPolicyConfig`
**Files:** `tools/audio_mgr/audio_mgr.cpp`, `tools/audio.py` -> `get_audio_status()`, `control_master_audio()`, `control_app_audio()`, `switch_audio_output()`

While WinRT SMTC (`tools/media.py`) controls background transport states (play/pause/skip), per-process mixer volumes, endpoint meters, microphone levels, and default audio device routing live under the Vista+ Core Audio COM stack (`Audiosrv` via `MMDevApi.dll` and `AudioSes.dll`).
- **Direct C++ COM Invocation**: Rather than adding `pycaw` or relying on `comtypes` vtable caches, `audio_mgr.exe` initializes a single-threaded COM apartment (`COINIT_APARTMENTTHREADED`) and creates `IMMDeviceEnumerator` directly via `CoCreateInstance`. Each interface invocation lowers directly to x64 COM vtable jumps (`mov rax, [rcx]; call [rax + slot * 8]`), executing status queries and updates in milliseconds without extra Python dependencies.
- **Perceptual Scalar Endpoint Control (`IAudioEndpointVolume`)**: Queries active `eRender` (playback) and `eCapture` (microphone) endpoints. Master and mic levels call `SetMasterVolumeLevelScalar`, applying Windows' logarithmic perceptual taper curve so values (`0–100` or relative `+N`/`-N` deltas) match the taskbar mixer slider rather than raw linear decibels.
- **Per-Application Session Mixing (`IAudioSessionManager2` & `ISimpleAudioVolume`)**: Enumerates active and inactive sessions on the default render endpoint while filtering out `AudioSessionStateExpired` stubs. Upgrades each `IAudioSessionControl` to `IAudioSessionControl2` to inspect `IsSystemSoundsSession()` and extract owner PIDs. PIDs are resolved to executable names using `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` and `QueryFullProcessImageNameW`. Multi-process applications (such as Chromium or Electron) register multiple sessions under the same image name; substring matching applies volume and mute operations across all matching active sessions uniformly via a shared `apply_volume_ops` template helper.
- **Real-Time Peak Metering (`IAudioMeterInformation`) & MinGW Header Definition**: Reads live signal amplitudes (`GetPeakValue`) for endpoints and individual app sessions so Kiko can distinguish actively playing apps from idle sessions. Because MinGW-W64's `endpointvolume.h` only forward-declares `IAudioMeterInformation` without its COM vtable definition or GUID, `audio_mgr.cpp` defines `IID_IAudioMeterInformation_SDK` (`{C02216F6-8C67-4B5B-9D00-D008E73E0064}`) and its 4-method vtable layout directly.
- **Undocumented Endpoint Switching (`IPolicyConfig`)**: Because `IMMDeviceEnumerator` exposes no public API to change the OS default audio endpoint, `audio_mgr.cpp` instantiates `CPolicyConfigClient` (`{870af99c-171d-4f9e-af0d-e63df40c2bc9}`) inside `AudioSes.dll` using `IID_IPolicyConfig` (`{f8679f50-850a-41cf-9c72-430f290290c8}`) and declares its exact COM vtable order so `SetDefaultEndpoint` resolves at slot 13 (`0x68`), updating `eConsole`, `eMultimedia`, and `eCommunications` roles simultaneously.
- **Dual-Subsystem Schema Routing**: All four audio tools are registered in `system_hardware`, while mixer/status tools (`get_audio_status`, `control_master_audio`, `control_app_audio`) are mirrored in `spotify_music` so music-targeted volume adjustments work without schema misses.

## 29. Native x64 NASM Assembly Subsystems (Silicon Telemetry & Direct NT Syscalls)
**Files:** `tools/cpu_probe/cpu_probe.asm`, `tools/cpu_probe/cpu_probe.cpp`, `tools/nt_syscall/nt_syscall.asm`, `tools/nt_syscall/nt_probe.cpp`, `tools/telemetry.py` -> `_probe_cpu_silicon()`, `get_kernel_telemetry()`

Where standard C++ lacks direct instruction keywords or incurs wrapper abstraction, Kiko drops down into compiled Microsoft x64 ABI NASM modules (`.asm` linked directly with MinGW `g++`):
- **Bare-Metal Silicon & Hypervisor Inspection (`cpu_probe.asm` + `cpu_probe.cpp`)**:
  - `asm_cpuid` preserves callee-saved `RBX` (mutated by `cpuid`) and queries leaves `0x0`, `0x1`, `0x7`, `0x40000000`, and `0x80000000–0x80000008` to retrieve raw silicon vendor/brand strings, cache geometry (L1d/L1i/L2/L3), physical/virtual address widths, and virtualization flags (`CPUID.1:ECX[31]` hypervisor bit).
  - `asm_xgetbv` executes `xgetbv` (`XCR0`) to confirm whether Windows actively saves YMM/ZMM AVX registers across context switches rather than trusting CPUID hardware feature bits alone.
  - `asm_rdtscp` / `asm_rdtsc_lfence` sample serialized Time-Stamp Counter cycles (`EDX:EAX`) alongside `IA32_TSC_AUX` core IDs across a 20ms QPC reference window to compute live TSC MHz. Static results are cached once by `get_hardware_details()`.
- **Direct Ring-3 $\rightarrow$ Ring-0 NT Syscall & GS-Segment Inspection (`nt_syscall.asm` + `nt_probe.cpp`)**:
  - `asm_read_teb` (`gs:[0x30]`) and `asm_read_peb` (`gs:[0x60]`) read the Thread and Process Environment Blocks directly from the x64 GS segment register, traversing `PEB->Ldr->InMemoryOrderModuleList` and `BeingDebugged` without Win32 API calls.
  - `resolve_ntdll_ssn` inspects `ntdll.dll!NtQuerySystemInformation` machine code in memory (`4C 8B D1 B8 <SSN>`) to dynamically resolve the OS build's System Service Number (with neighbor stub scanning for inline `0xE9` hooks following Halo's Gate).
  - `asm_nt_query_system_information` places `SSN` in `EAX`, copies arg 1 into `R10` (preserving `RCX` for `SYSCALL`'s saved RIP), maps args 2–4 to `RDX`/`R8`/`R9`, and executes raw `0F 05` (`syscall`) to query `SystemBasicInformation` (0), `SystemPerformanceInformation` (2), and `SystemProcessInformation` (5) directly from the Windows kernel for `get_kernel_telemetry()`.

## 30. Shared Win64 Kernel DLL: AVX2+FMA Cosine Search, Fast Pattern Scan, `RDRAND`/`RDSEED`, and Hardware `AES-NI` Vault
**Files:** `tools/asm_kernels/simd_math.asm`, `tools/asm_kernels/simd_scan.asm`, `tools/asm_kernels/hw_crypto.asm`, `tools/asm_kernels/kiko_asm.cpp`, `tools/asm_kernels/__init__.py`, `tools/memory.py`, `tools/memory_scanner/memory_scanner.cpp`, `tools/security.py`

To eliminate subprocess spawn overhead on high-frequency mathematical and cryptographic routines, Kiko compiles three specialized x64 NASM modules and C++ dispatch guards into a shared Windows PE DLL (`tools/asm_kernels/kiko_asm.dll`), loaded once into Python via `ctypes`:
- **AVX2 + FMA Cosine Similarity (`simd_math.asm` & `tools/memory.py`)**: Replaces pure-Python `struct.unpack('f' * 3072)` loops inside `recall_semantic_memory()`. Passes raw SQLite `BLOB` memory directly to `asm_cosine_similarity_f32` using three parallel `VFMADD231PS` accumulators across 256-bit `YMM` registers, computing dot products and norms across 200 × 3072-dimensional vectors in **0.457ms vs 72.30ms** in Python (**158.2× speedup**) with automatic C++ scalar fallback on CPUs lacking AVX2/FMA.
- **AVX2 32-Byte/Cycle Pattern Matcher & Binary Guard (`simd_scan.asm`, `memory_scanner.cpp`, `fast_pattern_scan`, `read_file_contents`)**: Broadcasts `needle[0]` and `needle[n-1]` into `ymm1`/`ymm2`, filters 32 candidates per loop iteration via `VPCMPEQB` + `VPAND` + `VPMOVMSKB` + `BSF`, and verifies interior bytes only when both boundary characters hit. Includes `asm_find_bytes_nocase_avx2`, which folds uppercase `'A'..'Z'` to `'a'..'z'` in-register via a signed-byte bias (`+37 > 101`) across 32 bytes simultaneously (~1.18ms on 18MB vs ~29.8ms in Python, **25.3× faster** without lowercasing allocations), plus `asm_has_null_avx2` (`kiko_has_null_byte`) to reject NUL-byte binaries during `read_file_contents`. Powers heap-string filtering inside `memory_scanner.exe` and `fast_pattern_scan()` for local files.
- **Physical Hardware Entropy (`hw_crypto.asm` & `generate_hardware_random`)**: Executes `RDSEED` (`0x0F 0xC7 /7`, preferred) and `RDRAND` (`0x0F 0xC7 /6`) with 32-cycle CF-underflow retries, falling back transparently from `RDSEED` pool exhaustion to `RDRAND` while rejecting consecutive `0xFFFFFFFFFFFFFFFF` readings caused by defective AGESA/firmware RNG bugs.
- **Authenticated Hardware `AES-NI` Vault & Intel/AMD Pre-Flight Guard (`hw_crypto.asm`, `kiko_asm.cpp`, `tools/security.py`)**: Implements full AES-128-CBC encryption and Equivalent Inverse Cipher decryption purely via hardware `AES-NI` instructions (`aeskeygenassist`, `aesenc`, `aesenclast`, `aesimc`, `aesdec`, `aesdeclast`) strictly using legacy SSE2 encodings so older Intel Westmere+ and AMD Zen hosts execute safely without requiring AVX. Wraps ciphertexts in Encrypt-then-MAC (`["KIKO1" | RDRAND Salt(16B) | RDRAND IV(16B) | Ciphertext | HMAC-SHA256(32B)]` stretched via 20,000 SHA-256 CNG iterations). Before executing any opcode, `probe_crypto_caps()` evaluates `CPUID` Vendor (`GenuineIntel` vs `AuthenticAMD`), Hypervisor masking (`CPUID.1:ECX[31]`), `XCR0`, `AES-NI` (`CPUID.1:ECX[25]`), `VAES`, `RDRAND`, and `RDSEED`, surfacing vendor-specific Intel vs AMD diagnostics instead of crashing with `STATUS_ILLEGAL_INSTRUCTION`.

## 31. Real-Time Background Process, Service & Socket Security Monitor
**Files:** `tools/process_monitor.py`, `tools/overlay.py`, `tools/decisions.py`, `main.py` -> `process_monitor_thread()`, `scan_processes_and_services()`, `inspect_process_or_service()`, `manage_process_alert()`, `get_process_monitor_status()`

To detect suspicious user processes, system processes, listening sockets, or newly installed Windows services while Kiko runs (including `standby` mode) without spawning IFEO-hooked `powershell.exe` pollers or risking unintended system disruption, monitoring runs purely in-process over native Win32/SCM bindings and remains strictly permission-gated:
- **Zero-Subprocess Incremental Enumeration**: Uses `psutil.process_iter` every ~2 seconds (`~11.3ms` steady-state per pass) with lazy detail hydration (`exe()`, `cmdline()`, `username()`) reserved exclusively for unseen PIDs, paired every ~4 seconds with `psutil.win_service_iter()` querying `name()`, `status()`, `binpath()`, `pid()`, `username()`, `start_type()`, and `display_name()` individually inside explicit `FileNotFoundError`/`AccessDenied` handlers (avoiding `psutil`'s `as_dict()`, which throws `[WinError 2]` inside `QueryServiceConfig2W` on services lacking a registry description). Non-loopback `LISTEN` sockets (`0.0.0.0` / `::`) are correlated per PID via `psutil.net_connections(kind='inet')`.
- **Dual Embedded + Windows Security Catalog Trust Verification (`wintrust.dll`)**: Pure `ctypes` bindings run offline (`WTD_REVOCATION_CHECK_NONE | WTD_CACHE_ONLY_URL_RETRIEVAL`) against both `WinVerifyTrust` (`WTD_CHOICE_FILE`) for embedded PE Authenticode signatures and `CryptCATAdminAcquireContext2` / `CryptCATAdminCalcHashFromFileHandle2` / `CryptCATAdminEnumCatalogFromHash` for catalog-signed OS binaries (such as `notepad.exe`, verified against its `.cat` file under `CatRoot`), caching results in memory keyed by `(normalized_path, size, mtime_ns)`.
- **Deterministic Threat Heuristics & OS Protection Handling**:
  - **System Binary Masquerading & Lookalikes**: Flags canonical Windows executable names (`svchost.exe`, `lsass.exe`, `csrss.exe`, `explorer.exe`, etc.) running outside `System32`/`SysWOW64`/`Windows`, plus character-substitution/transposition lookalikes (`svch0st.exe`, `scvhost.exe`).
  - **Staging Execution & LOLBin / Parent Rules**: Flags unsigned executables running from `\AppData\Local\Temp\`, `\Windows\Temp\`, `\Users\Public\`, `\$Recycle.Bin\`, or `\Downloads\`, encoded/obfuscated PowerShell/download cradles (`-EncodedCommand`, `FromBase64String`, `IEX` + `http`), unusual browser/Office child spawns (`chrome.exe`/`winword.exe` $\rightarrow$ `powershell.exe`/`mshta.exe`), unsigned public listeners, and new or modified Windows services (filtering dynamic per-user `svchost` session services while keeping baseline workspace tools, Antigravity/VS Code extension directories, and benign IFEO `injector.exe` shell wrappers noise-free).
  - **Standard-User vs. Elevated Safety**: Protected `SYSTEM`/PPL binaries that withhold paths with `psutil.AccessDenied` are explicitly marked `access_restricted` rather than misclassified as missing/unsigned, and `is_admin_elevated()` surfaces visibility level accurately.
- **Persistent SQLite Cortex State & Reload Resilience**: Stores `process_baseline`, `process_allowlist`, and `process_alert_history` in `db/kiko_cortex.db` using short-lived thread-safe `sqlite3.connect` calls (separate from `tools/memory.py`'s main-thread connection). Runtime `_STATE` is preserved across `reload_core_systems()` via `globals().get('_STATE')`.
- **Non-Focus-Stealing GDI Overlay + Interactive Permission Gate**: On new detections, spawns `tools/overlay.py --alert` (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` with `LWA_ALPHA` and 12s `WM_TIMER` auto-dismissal) alongside a console alert banner (`SEC-<N>`). In `main.py`, pressing Enter (either active or waking from `standby`) or typing a follow-up injects `format_alerts_for_context()` into the prompt, while `system_instruction` and `manage_process_alert()` enforce explicit user permission before executing `kill`, `stop_service`, `disable_service`, `allow`, or `ignore`.
