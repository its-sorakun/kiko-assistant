# Kiko: Native OS-Aware Assistant

Kiko is an experimental, event-driven virtual assistant designed to explore the intersection between modern Large Language Model (LLM) function calling and low-level Windows OS mechanics. 

Instead of treating the operating system as a black box and interacting via high-level graphical UI automation (like simulated mouse clicks or fragile OCR scraping), the project is engineered to drop down to the underlying mechanisms. Kiko interfaces directly with the native Win32 API, Windows Management Instrumentation (WMI), and the asynchronous Windows Runtime (WinRT).

Unlike other virtual assistants that just call an API for text generation, add a voice, and call it a day, Kiko actually knows how to use your computer. She can read your files, understand what's on your screen, change your settings, and control your music, launch/kill your apps just like a real person sitting at your computer.

> For a highly verbose breakdown of the specific kernel and user-space hooks employed, refer to [INTERNALS.md](INTERNALS.md).

## What Kiko Can Do

Because Kiko is hooked directly into the OS rather than relying on clunky GUI automation, she wields god-tier control over your Windows environment. She can do things most assistants simply cannot:

- **Casual Chat**: She can chat with you just like a normal AI assistant, understanding your emotions and responding accordingly. *(Example: "Kiko, I had a really long day today, can we just talk?" or "Kiko, I just watched Tenki No Ko, Makoto Shinkai nailed it again, you know?")*
- **Ultra-Fast Global File Search**: Finds *any* file across all your hard drives in milliseconds using a raw NTFS Master File Table scanner. It completely bypasses the agonizingly slow Windows Indexing Service. *(Example: "Kiko, where is my monthly transaction report xlsx file kept? Open the parent folder if you find it.")*
- **Instant Background Media Control**: Hooks into the [WinRT System Media Transport Controls](https://learn.microsoft.com/en-us/uwp/api/windows.media.systemmediatransportcontrols?view=winrt-28000) to perfectly manage your music in the background. *(Example: "Kiko, pause the music." or "Kiko, skip this music." or "Kiko, isn't the currently playing music good? What song is this?")*
- **Native Core Audio & Per-App Volume Mixer (WASAPI)**: Drops straight into Windows Core Audio COM interfaces via a custom C++ utility (`audio_mgr.exe`) to check live playback/mic states, read real-time audio peak meters, adjust master speakers or microphone volume/mute, mix per-application volumes (`Discord`, `Spotify`, `Chrome`, `System Sounds`), and switch your default audio output device using `AudioSes.dll`'s undocumented `IPolicyConfig` interface. *(Example: "Kiko, mute Discord, lower Chrome to 25%, or switch my audio output to Headphones.")*
- **Real CPU & GPU Thermals & Full Hardware Inventory**: Reads your actual CPU die temperatures directly through a custom C++ daemon interfacing with AMD's Ring-0 monitoring driver, extracts GPU temperatures via `nvidia-smi`, probes raw CPU silicon (`CPUID`, `XGETBV`, `RDTSCP` via x64 NASM assembly), and runs consolidated cached CIM hardware probes (including AMD iGPU RDNA disambiguation and live `psutil` disk/battery metrics). Continuously monitors thermals in the background and fires raw Win32 warning overlays when thresholds are crossed. *(Example: "Kiko, why are my fans spinning so loud? Are my CPU thermals spiking?" or "Show me my full PC specs and AVX2/hypervisor status.")*
- **Direct Kernel & NT Syscall Telemetry (`NtQuerySystemInformation` + AVX2 Frame Scan)**: Executes bare-metal x64 `SYSCALL` (`0F 05`) transitions (bypassing `ntdll.dll` user-mode trampolines with dynamic SSN resolution) and reads `GS:[0x60]` PEB/TEB structures to inspect live kernel handles, OS processes/threads, paged/non-paged memory pools, and context switches cleanly—alongside a 256-bit `AVX2` assembly kernel inside `dxgi_capture` that pre-scans 4K frames for black screens in ~2ms. *(Example: "Kiko, check my kernel handles, paged pool, and syscall telemetry.")*
- **Launch & Kill Anything**: Crawls your Windows Registry to natively spawn applications, or drops a kernel-level `taskkill /F` to violently rip hung programs out of memory. *(Example: "Kiko, Discord is frozen again, kill it and restart it.")*
- **System Power State Control**: Invokes the built-in `shutdown.exe` utility and the native `user32.dll` (`LockWorkStation`) to seamlessly lock, restart, or forcefully shut down the host machine. *(Example: "Kiko, lock my PC, I am going outside.")*
- **Reads Your Active Editor**: Silently inspects the DWM window stack to figure out exactly what file you are currently coding in, then reads the raw bytes straight from your disk — no messy clipboard pasting required! *(Example: "Kiko, look at the python script I have open right now, why is this function crashing?")*
- **Direct Memory Scraping**: For heavily sandboxed apps that block normal text extraction, Kiko unleashes a custom C++ scanner to rip text strings directly out of the target application's live heap memory. *(Example: "Kiko, read my active Discord chat and summarize what my friends are arguing about.")*
- **Native Screen Vision**: Hooks into the DXGI Desktop Duplication API to capture your raw screen directly from GPU VRAM in ~1ms. If an anti-cheat blocks it, she violently forces composition via GDI fallback to pipe the frame straight into her vision model. *(Example: "Kiko, look at my screen, is this weapon good enough for my character?")*
- **Multimodal Image Reading (WebUI & Terminal CLI)**: Supports drag-and-drop file paths, local workspace image resolution, automatic NTFS MFT lookup when given only a filename, native Windows clipboard image grabbing (`Win+Shift+S` or copied image files), and WebUI uploads/`Ctrl+V` pastes—all auto-downscaled via Lanczos resampling for fast multimodal analysis. *(Example: Drag an image into PowerShell, copy a screenshot, or just say "Kiko, look at `wallpaper.png`.")*
- **Native Filesystem Inspection & Recursive Folder Sizing**: Decoupled into `tools/filesystem.py`, leveraging Windows kernel `os.scandir` directory caches to calculate exact recursive folder byte sizes, surface top-5 largest space-consuming files, list typed directory entries, and inspect Win32 file timestamps and attributes. *(Example: "Kiko, how big is my `%TEMP%` folder and what files are taking up space?")*
- **Agentic Directory & Codebase Ingestion**: Point her at any massive folder and she'll recursively ingest the entire directory tree, selectively ripping file contents straight into her memory to understand your entire project architecture. *(Example: "Kiko, scan my `~/Documents/Projects/Kiko-Assistant` codebase and explain how the code is structured.")*
- **Chat With PDFs**: Unleashes a dedicated LangGraph RAG sub-agent to embed massive documents into a local FAISS vector index so you can interrogate your files naturally — zero cloud uploads required. *(Example: "Kiko, find the 'Transaction_History.pdf', read it, and tell me how can I manage my expenses for the next month.")*
- **Live Web Browsing**: Bypasses AI hallucinations entirely by autonomously browsing the live internet, deep-diving into target URLs, and stripping the raw HTML down to pure text to feed her context. *(Example: "Kiko, tell me the latest India VS Sri Lanka cricket scores, and future schedules.")*
- **Realtime Weather**: Pulls real-time conditions, 7-day forecasts or 5 hour forcasts, based on your coordinates. If your Windows Location is disabled, she doesn't just fail — she asks if she should turn on the location permissions or city name, if you say to turn on location permission, she autonomously enables Windows Location, fetches the weather, and immediately locks the permission back down. *(Example: "Kiko, how's the weather looking outside right now?" or "Kiko, do I need an umbrella?")*
- **Job Application Orchestrator**: Fully automates your job email draft. Give her a target email or JD, and she will extract the company name, scrape their live website for details, evaluate your locally stored resumes via MFT file search, and write a hyper-tailored cold email. *(Example: "Kiko, I want to apply to hr@companyname.com, write an email using the resume that best fits an AI engineering role.")*
- **Bidirectional Native Clipboard**: Reads and injects plain UTF-16 text directly into the Windows clipboard via raw `kernel32` and `user32` Win32 calls without external CLI wrappers. *(Example: "Kiko, what's currently on my clipboard?" or "Kiko, draft a message and copy it to my clipboard.")*
- **Hardware RNG & Authenticated AES-NI Vault**: Generates cryptographically strong passwords and tokens straight from silicon `RDSEED`/`RDRAND`, and encrypts/decrypts secrets using raw `AES-NI` opcodes paired with HMAC-SHA256 authentication and Intel/AMD `CPUID` safety guards. *(Example: "Kiko, generate a 24-char hardware random password" or "Encrypt this note with AES-NI.")*
- **Kernel-Level Bluetooth Control**: Forcefully toggles your Bluetooth radio on/off, queries battery levels, and connects/disconnects paired devices using a custom C++ binary that injects flags straight into the Bluetooth stack — completely bypassing the flaky Windows UI! *(Example: "Kiko, turn on bluetooth" or "Kiko, my headphones disconnected, force connect to 'WH-1000XM4'.")*
- **Dynamic Permission Bypassing & Privacy Control**: Autonomously rips open locked OS capabilities in the Registry (`ConsentStore`) across HKLM/HKCU with automatic alias resolution (`camera` → `webcam`, `mic` → `microphone`, `gps` → `location`) to execute restricted commands or act as a master privacy switch. *(Example: "Kiko, turn off my camera and lock my microphone permissions right now.")*
- **Full Spotify Integration**: Searches the global catalog, generates custom playlists, queries your listening stats, and transfers playback between your hardware devices using the Spotify Web API. *(Example: "Kiko, transfer my music to my Phone and queue up some Genshin Impact music.")*
- **Local Notes App Integration**: Hooks into your local [notes-web](https://github.com/its-sorakun/todolist) application. Kiko bypasses standard UI interfaces by directly communicating with the backend REST API using strict JSON parsing and raw Markdown. She can fetch, create, update, and delete your notes on the fly. *(Example: "Kiko, what's on my grocery list note?" or "Kiko, create a new note for my meeting tomorrow.")*
- **Persistent Memory**: Silently logs your preferences, system quirks, and past conversations into a local SQLite database. She builds a permanent profile of how you work and uses it to hyper-personalize her behavior without needing to be told twice. *(Example: "Kiko, always remember that I prefer vedic tea over chai.")*
- **Global OS Terminal Hook**: Hijacks your entire system's PowerShell instances using an Image File Execution Options (IFEO) registry injection. A custom C++ injector acts as a transparent ConPTY proxy, while an injected DLL hooks directly into `kernelbase!WriteConsoleW` with thread-safe multi-core synchronization to buffer terminal output. When you make an error, it synchronously paralyzes the terminal, blasts the error to Kiko via UDP, and natively injects her roast back into your shell (with full emoji support) before unfreezing the prompt! *(Example: Open a normal PowerShell window anywhere, typo a command, and she will roast you globally.)*

*(Note: If I forgot to add something, check out INTERNALS.md — or just consider it a hidden easter egg xD)*

## How It Works (The Reasoning Engine)

At her core, Kiko runs a dual-engine pipeline built on the `google.genai` SDK: a zero-output-token pre-flight router (`gemini-decision-1`) paired with `gemini-3.5-flash-lite` as the primary conversational engine, backed by an automated retry buffer (5 attempts with 2s delays for transient HTTP 503/504 spikes), a strict 15-second socket deadline, and a verified fallback chain (`gemini-3.5-flash`, `gemini-3.6-flash`, `gemini-3.1-flash-lite`, `gemma-4-26b-a4b-it`).

She entirely ditches the legacy assistant architecture of hardcoded `if/else` intent routing and regex-only command matching. Instead, she operates as a pruned autonomous agentic loop:

1. **Zero-Token Pre-Flight Routing & Schema Pruning**: Before invoking the main chat model, `tools/decisions.py` classifies the prompt in ~300ms using `gemini-decision-1` (with 0ms deterministic regex fast-paths for URLs, images/attachments, and retries), pruning 50+ tools down to only the relevant subsystem while wrapping SDK lookup in `FallbackFunctionMap` so out-of-band tool references still resolve cleanly.
2. **Autonomous Tool Chaining**: When you issue a command, Kiko doesn't just trigger one function. She parses the underlying intent and autonomously chains multiple tools together. (e.g., Inspecting an unattached filename triggers an MFT search to resolve the path before invoking multimodal vision, or fetching weather checks and restores Registry location consent).
3. **Air-Gapped Execution**: Gemini makes the decisions, but it never touches your host machine directly. It simply returns a JSON payload of requested tool calls, which the local Python runtime securely executes via direct Win32/WinRT/C++ bindings.
4. **Recursive Context Integration**: The raw execution results (like dumped heap memory, MFT search hits, or thermal sensor readouts) are fed back into her context window, allowing her to continuously reason about the current state of your PC before finally speaking to you.

## Core Capabilities & Implementation Details

- **DWM Z-Order Interception**: When queried about the user's active context, Kiko bypasses the invoking terminal. By traversing the Desktop Window Manager (DWM) Z-order stack downwards, she can ignore terminal wrappers and identify the true underlying foreground application, even intercepting bare desktop shells (`WorkerW`, `Progman`).
- **WinRT Media Hooking (SMTC)**: Media control completely bypasses simulated keyboard media keys. Kiko hooks into the asynchronous WinRT System Media Transport Controls (SMTC) via the `winsdk` projection. This allows her to iterate through background audio sessions and pipe transport signals specifically to hidden background processes (like Spotify), bypassing dominant global media sessions.
- **Native Registry Resolution**: Applications are launched natively by crawling Windows Registry hives (`SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall` and `WOW6432Node`) to discover physical executable paths, rather than relying on environment variables or the `start` shell command.
- **Direct Memory & Thermal Probing**: Hardware vitals are read via `psutil`. Thermal data extraction is attempted through Windows Management Instrumentation (WMI) ACPI hooks, exposing the limitations of user-space thermal diode access without Ring-0 drivers.
- **Native Windows Toast Alerts**: Uses the `winsdk` to push native Windows Action Center notifications. A dedicated background thread continuously monitors the shared memory block, evaluating real-time thermal data against hysteresis logic (preventing notification spam) and issuing alerts immediately when safe thresholds are exceeded.
- **Native OS-Level Location & Weather Polling**: Instead of relying on hardcoded location fallbacks, Kiko integrates directly into the Windows OS Capability Access Manager (`camsvc`) via raw Registry hooking. She autonomously evaluates the global device-level location `ConsentStore` state. If disabled, she prompts the user for consent, physically toggles the OS master switch in `HKEY_LOCAL_MACHINE` to perform IP-based geolocation via the OpenWeatherMap API, and immediately locks the permission back down to strictly enforce user privacy.
- **Kernel-Level Termination & Port Socket Inspection**: Applications are closed by dropping kernel-level termination signals (`taskkill /F`), forcefully removing hung or unresponsive processes from memory by image name or PID. Kiko also directly inspects active network sockets (via `psutil` and `netstat`), allowing her to identify and terminate whatever application is hogging a specific network port on demand. *(Example: "Kiko, kill the application running on port 3001.")*
- **Autonomous Web Scraping & Bot Evasion**: Bypasses the need for expensive third-party search APIs. Kiko utilizes the Python standard library to construct a two-stage raw HTTP state-machine parser. By targeting the lightweight `lite.duckduckgo.com` POST endpoint and rotating randomly generated `User-Agent` headers, the scraper evades CAPTCHA blocks. A secondary crawler deep-dives into the top target URL, actively stripping backend DOM code on the fly to feed pure context directly into the LLM.
- **GPU-Accelerated & AVX2 SIMD Vector Memory Engine**: Long-term semantic conversational memory stores embeddings in SQLite (`semantic_memory`). Recall accelerates vector search via an in-process x64 `AVX2 + FMA` shared kernel (`kiko_asm.dll` → `simd_math.asm`) computing zero-copy 3072-dimensional cosine similarity ~158× faster than pure Python, alongside local PyTorch/FAISS GPU indexing (CUDA 12.4) for massive document blobs.
- **Global Master File Table (MFT) Scanner**: Drops down to raw NTFS kernel structures via `FSCTL_ENUM_USN_DATA` using a custom C++ executable (`mft_scanner`). It bypasses the agonizingly slow Windows Indexing Service to recursively scan the entire physical disk in milliseconds, utilizing a highly optimized tokenized fuzzy substring matching algorithm. The wrapper explicitly utilizes `psutil` to dynamically discover all mounted NTFS volumes natively, sequentially blasting through `C:`, `D:`, and all other physical drives seamlessly without hardcoding target partitions.
- **Agentic PDF Analysis (LangGraph + FAISS)**: Instead of passing raw PDF byte strings into the LLM context, Kiko delegates PDF analysis to a dedicated LangGraph sub-agent workflow. The document is ingested via `PyPDFLoader`, semantically mapped using high-speed CPU-optimized HuggingFace embeddings (`all-MiniLM-L6-v2`), and cached in a purely ephemeral in-memory FAISS vector database. Kiko retrieves exactly the chunks she needs natively without external AI framework bloat dragging down generation speed.
- **Bi-Directional UDP Terminal Interceptor**: To allow Kiko to actively observe and diagnose shell errors, a custom Win32 C++ wrapper (`kiko_shell.exe`) hijacks the `STDERR` pipe of a spawned PowerShell process. Instead of blocking on a TCP handshake, it uses connectionless UDP. If Kiko fails to bind to port 5555, she iterates to a free port and writes it to `.kiko_port` which the C++ wrapper reads dynamically. Kiko captures the ephemeral UDP port from the incoming packet and fires her LLM-generated hint back to the exact socket, where a detached C++ `std::thread` injects it directly into the user's stream.
- **Direct Memory Hooking & AVX2 Pattern Scanner**: Instead of relying on fragile UIAutomation trees or OCR, Kiko defaults to a custom C++ Direct Memory Scanner (`memory_scanner.exe`) accelerated with a 32-byte/cycle `AVX2` (`vpcmpeqb` + `vpmovmskb`) matcher (`simd_scan.asm`) for scanning raw process heaps and local files (`fast_pattern_scan`) at RAM bandwidth.
- **Native Multimodal Frame Buffer Vision**: When text extraction isn't enough (like analyzing a video game state or reading an image), Kiko invokes a custom C++ tool (`dxgi_capture.exe`) that hooks the OS Desktop Window Manager (DWM) via the DXGI Desktop Duplication API. This rips the raw frame buffer directly from the GPU VRAM in roughly 1ms. To completely eliminate SSD I/O bottlenecks, the C++ executable blasts the raw 33MB+ pixel grid directly into Python via a Win32 Inter-Process Communication (IPC) Shared Memory Mapped block. Python rebuilds the grid in RAM instantaneously. If the game utilizes Multi-Plane Overlays (MPO) or Kernel Anti-Cheat that causes DXGI to capture a black screen, the vision tool autonomously detects the zero-variance frame and drops down to a legacy Win32 GDI `BitBlt` capture to violently force DWM composition, piping the final bytes directly into Gemini's multimodal vision encoder.
- **Context Token Management**: To prevent raw heap dumps or intensive recursive web searches from exploding the LLM context window and triggering API rate limits, Kiko is armed with a short-term memory wipe tool. She can autonomously evaluate her own context bloat and wipe her session history on the fly before initiating heavy queries.
- **Native Win32 Clipboard (`copy_to_clipboard` & `read_clipboard`)**: Enables Kiko to both inject and read UTF-16 Unicode text directly from the host OS clipboard via `kernel32` and `user32` `ctypes` memory locks (`GlobalAlloc`, `GlobalLock`, `GetClipboardData`), bypassing external CLI binaries.
- **x64 NASM Assembly Subsystems (`kiko_asm.dll`, `cpu_probe`, `dxgi_capture`, `nt_syscall`)**: Six compiled NASM x64 modules handle instructions C++ cannot express cleanly: `cpu_probe.asm` pulls raw cache topology, hypervisor presence (`CPUID.1:ECX[31]`), `XCR0` SIMD OS state, and cycle frequency; `avx2_scan.asm` sums RGB pixels across 32-byte YMM chunks (`vpsadbw`) in `dxgi_capture` to abort black DXGI frames before shared-memory copying; `nt_syscall.asm` reads `GS:[0x30]`/`GS:[0x60]` TEB/PEB pointers and dispatches raw Ring-3 $\rightarrow$ Ring-0 `SYSCALL` telemetry using dynamically resolved `ntdll.dll` SSNs; `simd_math.asm` computes 256-bit `AVX2+FMA` semantic memory cosine similarity in-process; `simd_scan.asm` drives 32B/cycle pattern matching; and `hw_crypto.asm` exposes hardware `RDSEED`/`RDRAND` RNG plus authenticated `AES-NI-128-CBC` with explicit Intel vs AMD `CPUID` error diagnostics.
- **Native Core Audio (WASAPI) & `IPolicyConfig` Device Switching**: `tools/audio_mgr/audio_mgr.exe` interfaces directly with `IMMDeviceEnumerator`, `IAudioEndpointVolume`, `IAudioSessionManager2`, `ISimpleAudioVolume`, `IAudioMeterInformation`, and `AudioSes.dll`'s undocumented `IPolicyConfig` vtable in C++ COM—delivering sub-20ms master/mic control, multi-process per-app volume mixing, live peak metering, and programmatic default playback device switching.
- **Low-Power Standby & Win32 Working Set Trimming**: An inactivity watchdog (or conversational sleep command) drops process priority to `IDLE_PRIORITY_CLASS`, runs garbage collection, and invokes `psapi.dll!EmptyWorkingSet` with explicit 64-bit pointer marshalling to trim physical RAM usage down to ~15MB while background thermal monitoring remains active.
- **Terminal CLI Image Ingestion & Smart Downscaling**: Pre-flight terminal parsing detects dragged Explorer paths, resolves workspace filenames, grabs raw bitmaps or copied files via `PIL.ImageGrab.grabclipboard()`, and applies Lanczos downscaling (2048px cap) before multimodal vision inference so oversized screenshots never trigger gateway timeouts.
- **Agentic Job Application Helper**: A dedicated orchestration workflow that fully automates job applications. When given a target HR email (either provided directly in chat or autonomously extracted from a target document), Kiko deduces the company name, performs a live web search for company details, and evaluates available resumes to select the best fit(If multiple resumes exists, it will select the best fit based on the job description and your field). She then passes the data to an isolated helper tool that drafts a strictly professional email (bypassing her persona) and natively injects the final draft directly into the clipboard.
- **Dynamic Hot-Swapping**: Kiko's tools architecture dynamically resolves function pointers straight from module exports at runtime. Kiko is equipped with a `reload_core_systems` tool, allowing her to natively trigger Python's `importlib.reload()` on all her internal subsystems and rebuild her Gemini API schema dynamically without dropping the chat session loop, enabling live code editing.
- **Real-Time Model Visibility & Fallback Tracking**: Continuously monitors and exposes Kiko's active AI model state across both the interactive Terminal and the WebUI, combining 5x 2s transient spike absorption retries, 15s client socket timeouts, live WebSocket badge updates, and `get_current_model()` runtime reflection.

## Configuration & Usage

### Prerequisites
- Python 3.10 to 3.13 (Note: If using Python 3.14+, you must manually update `requirements.txt` to point to a newer PyTorch CUDA index like `cu126`, as `cu124` wheels are no longer compiled for newer Python releases).
- Windows 10 or Windows 11 (required for WinRT SMTC hooks)
- An Nvidia GPU supporting CUDA 12.4+ (highly recommended to prevent the FAISS/PyTorch RAG engines from falling back to agonizingly slow CPU computation).
- A Gemini API Key from Google AI Studio
- For temperature polling: AMD Ryzen CPU and AMD Ryzen Master Monitoring SDK installed on the host system (currently supports only AMD Ryzen CPUs)

### Installation

1. Clone the repository to your local machine.
2. Install the required native bindings and dependencies:
   ```bash
   pip install -r requirements.txt
   ```
   *(Note: The `winsdk` package may trigger local C++ compilation if pre-compiled wheels are unavailable for your specific Python architecture. This will spike CPU usage temporarily).*

### Configuration

**1. Create the Environment File:**
Create a `.env` file in the root directory of the project and insert your API credentials:

```env
# Google Gemini API
GEMINI_API_KEY=your_actual_api_key_here

# Spotify Developer API
SPOTIPY_CLIENT_ID=your_spotify_client_id_here
SPOTIPY_CLIENT_SECRET=your_spotify_client_secret_here
SPOTIPY_REDIRECT_URI=http://127.0.0.1:8080(or any port which is not used by any other application)
```

**2. Spotify OAuth Setup:**
To get Kiko working with your personal Spotify account:
1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and log in.
2. Click **Create app**. Give it a name like "Kiko Assistant".
3. In the App settings, find the **Redirect URIs** section.
4. Add EXACTLY `http://127.0.0.1:8080` (Do *not* use `localhost`, it will fail).
5. Copy your **Client ID** and **Client Secret** from the dashboard and paste them into your `.env` file.

*(Note: The Spotify Redirect URI must strictly use the loopback IP `127.0.0.1` and exactly match the URI registered in your Spotify Developer Dashboard. Using the string `localhost` will be rejected by Spotify's OAuth flow).*

### Execution

Execute the main script from your terminal:
```bash
python main.py
```
Kiko will initialize the chat session. You can immediately begin interacting via natural language commands to inspect your system, launch applications, or manipulate background media.

## License

This project is licensed under the **Apache License 2.0**. 
See the [LICENSE](LICENSE) file for more details.
