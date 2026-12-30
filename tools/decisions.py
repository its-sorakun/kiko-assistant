# tools/decisions.py - Zero-token structured decision and routing engine using Gemini Decision 1
# Implementation details:
# Interfaces with Google's gemini-decision-1 model via the Decisions API (v1beta) to evaluate
# closed-set questions (binary noul, multiple-choice, or rubric scores) in a single pass.
# Bypasses text generation entirely, returning calibrated outcome probabilities with zero output token usage.

import os
import re
from dotenv import load_dotenv
from google import genai

load_dotenv()

# Lazy client initialization to avoid unnecessary network calls on module import
_decisions_client = None

def get_decisions_client():
    """
    Returns a configured google.genai Client targeting the v1beta endpoint required by Decisions API.
    Reuses the client instance across requests.
    """
    global _decisions_client
    if _decisions_client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key or api_key == "your_new_api_key_goes_here":
            raise ValueError("GEMINI_API_KEY is not configured in .env")
        _decisions_client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    return _decisions_client

# Default subsystem routing criteria mapped to Kiko's tool clusters
DEFAULT_ROUTING_CRITERIA = {
    "casual_chat": "Normal conversation, chit-chat, greetings, feelings, anime, or questions requiring no tool execution.",
    "spotify_music": "Playing, pausing, searching, controlling, or queuing music and playlists on Spotify.",
    "weather": "Inquiries about weather conditions, temperature, rain warnings, or forecasts.",
    "system_hardware": "Checking CPU, GPU, RAM, storage drives, PC specs, hardware details, CPUID/ISA flags, AES-NI crypto support, generating hardware random passwords/tokens via RDRAND/RDSEED, encrypting or decrypting secrets/text via AES-NI, hypervisor status, kernel handles/pools/syscalls, temperature, battery, hardware specifications, managing Windows permissions (camera, microphone, location), or controlling system volume, microphone mute, per-app audio mixer, and switching audio output devices.",
    "window_screen": "Inspecting active window content, memory dump reading, analyzing the visual screen, or inspecting and analyzing image files, pictures, photos, screenshots, or visual attachments.",
    "file_process": "Launching programs, killing processes, checking network ports, auditing or monitoring running user and system processes, inspecting Windows services, handling suspicious process alerts or allowlists, opening folders, finding files, reading text/code file contents, searching inside local files for patterns, or inspecting file/folder size and metadata.",
    "power_standby": "Commands to sleep, nap, enter standby mode, lock the PC, or shut down.",
    "web_research": "Visiting websites, checking URLs or links, browsing web pages, online searches, real-world facts, current events, recent anime/movie releases, or PDF queries.",
    "notes_tasks": "Viewing, creating, updating, or deleting notes and to-dos in the local notes app."
}

def route_intent(user_input: str, custom_criteria: dict = None) -> dict:
    """
    Routes a user's prompt to the most relevant subsystem using gemini-decision-1.
    Returns a dictionary with:
      - 'choice': The selected category key
      - 'confidence': Model confidence score (0.0 to 1.0)
      - 'probabilities': Normalized probability distribution across all categories
      - 'total_input_tokens': Billed input token count (output tokens are always 0)
    """
    client = get_decisions_client()
    criteria = custom_criteria if custom_criteria is not None else DEFAULT_ROUTING_CRITERIA

    try:
        response = client.decisions.create(
            model="gemini-decision-1",
            input=user_input,
            questions={
                "target_subsystem": {
                    "type": "choice",
                    "instructions": "Which subsystem is best suited to handle this user prompt?",
                    "criteria": criteria
                }
            }
        )
        answer = response.answers.get("target_subsystem")
        if not answer:
            return {"choice": "casual_chat", "confidence": 0.0, "probabilities": {}, "error": "No answer returned"}
        
        return {
            "choice": answer.choice,
            "confidence": float(answer.confidence) if answer.confidence is not None else 0.0,
            "probabilities": {k: float(v) for k, v in (answer.probabilities or {}).items()},
            "total_input_tokens": getattr(response.usage, "total_input_tokens", 0)
        }
    except Exception as e:
        # Fall back gracefully so an API hiccup never breaks user interaction
        return {
            "choice": "casual_chat",
            "confidence": 0.0,
            "probabilities": {},
            "error": str(e)
        }

def evaluate_condition(input_text: str, question: str) -> tuple[bool, float]:
    """
    Evaluates a binary Yes/No question against an input string using a 'noul' question.
    Returns (is_true, probability).
    """
    client = get_decisions_client()
    try:
        response = client.decisions.create(
            model="gemini-decision-1",
            input=input_text,
            questions={
                "check": {
                    "type": "noul",
                    "instructions": question
                }
            }
        )
        answer = response.answers.get("check")
        if not answer:
            return (False, 0.0)
        
        prob = float(answer.noul) if hasattr(answer, "noul") and answer.noul is not None else 0.0
        return (prob >= 0.5, prob)
    except Exception:
        return (False, 0.0)

def evaluate_batch(input_text: str, questions_dict: dict) -> dict:
    """
    Evaluates multiple questions (noul, choice, score) in parallel against a single input.
    Input data is only billed once across all questions.
    """
    client = get_decisions_client()
    try:
        response = client.decisions.create(
            model="gemini-decision-1",
            input=input_text,
            questions=questions_dict
        )
        return {k: v for k, v in response.answers.items()}
    except Exception as e:
        return {"error": str(e)}

# Subsystem-to-tool mappings for dynamic schema pruning
CATEGORY_TOOL_MAPPING = {
    "spotify_music": [
        "spotify_search_and_play", "spotify_transfer_playback", "spotify_get_devices",
        "spotify_create_and_fill_playlist", "spotify_get_queue", "spotify_get_user_playlists",
        "spotify_play_user_playlist", "spotify_get_user_stats", "spotify_get_playlist_tracks",
        "spotify_add_track_to_playlist", "control_system_media",
        "get_audio_status", "control_master_audio", "control_app_audio"
    ],
    "weather": [
        "get_current_weather", "get_hourly_forcast", "get_weekly_forcast", "toggle_windows_permission"
    ],
    "system_hardware": [
        "get_system_stats", "get_hardware_details", "get_kernel_telemetry", "get_current_model",
        "list_available_models", "switch_ai_model", "get_bluetooth_devices",
        "connect_bluetooth_device", "toggle_bluetooth_power", "toggle_windows_permission",
        "get_audio_status", "control_master_audio", "control_app_audio", "switch_audio_output",
        "check_hardware_crypto_support", "generate_hardware_random", "aes_encrypt_text", "aes_decrypt_text"
    ],
    "window_screen": [
        "get_active_window", "read_active_window_content", "analyze_screen", "analyze_image", "perform_global_search", "read_clipboard"
    ],
    "file_process": [
        "launch_program", "force_kill_process", "get_process_by_port", "kill_process_by_port",
        "scan_processes_and_services", "inspect_process_or_service", "manage_process_alert", "get_process_monitor_status",
        "open_directory", "list_directory_contents", "open_file", "read_file_contents", "inspect_path", "perform_global_search",
        "query_registry_value", "fast_pattern_scan"
    ],
    "power_standby": [
        "manage_power_state"
    ],
    "web_research": [
        "perform_web_search", "fetch_webpage_content", "advanced_pdf_query", "draft_and_copy_job_email", "copy_to_clipboard"
    ],
    "notes_tasks": [
        "get_notes", "create_note", "update_note", "delete_note"
    ],
    "casual_chat": []
}

UNIVERSAL_TOOL_NAMES = [
    "clear_short_term_memory",
    "reload_core_systems",
    "enter_standby_mode",
    "copy_to_clipboard",
    "read_clipboard",
    "memorize_preferences",
    "get_all_preferences"
]

def _prune_category(category: str, all_tools_lookup: dict) -> list:
    target_tool_names = set(CATEGORY_TOOL_MAPPING.get(category, []))
    target_tool_names.update(UNIVERSAL_TOOL_NAMES)
    return [all_tools_lookup[name] for name in target_tool_names if name in all_tools_lookup]


_ALERT_TOOL_NAMES = (
    "scan_processes_and_services",
    "inspect_process_or_service",
    "manage_process_alert",
    "force_kill_process",
    "get_process_monitor_status",
)


def _with_alert_tools(pruned: list, all_tools_lookup: dict, has_pending_alerts: bool) -> list:
    if not has_pending_alerts:
        return pruned
    seen = {getattr(fn, "__name__", None) for fn in pruned}
    merged = list(pruned)
    for name in _ALERT_TOOL_NAMES:
        fn = all_tools_lookup.get(name)
        if fn is not None and name not in seen:
            merged.append(fn)
            seen.add(name)
    return merged


def prune_tools_for_prompt(
    user_input: str,
    all_tools_lookup: dict,
    default_tools: list,
    has_pending_alerts: bool = False,
) -> tuple[str, list, float]:
    """
    Dynamically prunes Kiko's 50+ tool schemas down to only the relevant subsystem for the user's prompt.
    Uses gemini-decision-1 for sub-second intent classification with local deterministic fast-paths.
    Returns: (chosen_category, pruned_tool_list, confidence)
    """
    # Fast-path 1: Contextual retries, corrections, or tool-usage reminders ("try again", "use your tools", "read properly")
    # Retain all tools so the model is not deprived of whatever tool the previous turn needed
    retry_correction_regex = r'\b(try again|look again|search again|check again|retry|one more time|do it again|do that again|run again|use your tools|use tools|read properly|check properly|actually read|doing it wrong)\b'
    if re.search(retry_correction_regex, user_input, re.I):
        return ("all_tools", default_tools, 1.0)

    # Fast-path 2: Explicit web URLs or domain addresses directly route to web_research in 0ms
    # Excludes .html/.htm unless prefixed by http(s):// or www. so local HTML files route to file_process
    if re.search(r'https?://\S+|www\.\S+|\b[a-zA-Z0-9.-]+\.(?:com|org|net|dev|io|edu|gov)\b', user_input, re.I):
        pruned = _prune_category("web_research", all_tools_lookup)
        if pruned:
            return ("web_research", _with_alert_tools(pruned, all_tools_lookup, has_pending_alerts), 1.0)

    # Fast-path 3: Image attachments, image filenames/extensions, or visual queries route directly to window_screen
    image_ext_regex = r'\.(?:png|jpe?g|webp|bmp|gif)\b'
    visual_keywords_regex = r'\b(look at this|check this image|what is this image|clipboard image|see this image|inspect this picture|what do you see in this)\b'
    if '[ATTACHMENT:' in user_input or re.search(image_ext_regex, user_input, re.I) or re.search(visual_keywords_regex, user_input, re.I):
        pruned = _prune_category("window_screen", all_tools_lookup)
        if pruned:
            return ("window_screen", _with_alert_tools(pruned, all_tools_lookup, has_pending_alerts), 1.0)

    # Fast-path 4: Local document, spreadsheet, web markup, code, or log extensions route directly to file_process in 0ms
    text_ext_regex = r'\.(?:txt|md|py|cpp|c|h|hpp|asm|js|ts|html|htm|css|xml|svg|json|yaml|yml|toml|ini|cfg|conf|log|csv|sql|ps1|bat|sh|xlsx|docx)\b'
    if re.search(text_ext_regex, user_input, re.I):
        pruned = _prune_category("file_process", all_tools_lookup)
        if pruned:
            return ("file_process", pruned, 1.0)

    # Fast-path 5: Explicit background process, Windows service, and security alert commands route directly in 0ms
    proc_monitor_regex = r'\b(running process(?:es)?|background process(?:es)?|windows service(?:s)?|sus(?:picious)? process(?:es)?|process monitor|active services|whitelist|allowlist|stop_service|disable_service)\b|\bSEC-\d+\b'
    if re.search(proc_monitor_regex, user_input, re.I):
        pruned = _prune_category("file_process", all_tools_lookup)
        if pruned:
            return ("file_process", pruned, 1.0)

    routing = route_intent(user_input)
    category = routing.get("choice", "casual_chat")
    confidence = routing.get("confidence", 0.0)

    # If classification is ambiguous or encountered an API error, fall back safely to all tools
    if routing.get("error") or confidence < 0.60:
        return ("all_tools", default_tools, confidence)

    pruned = _prune_category(category, all_tools_lookup)

    # If no matching tool was resolved, fall back safely
    if not pruned:
        return ("all_tools", default_tools, confidence)

    return (category, _with_alert_tools(pruned, all_tools_lookup, has_pending_alerts), confidence)

if __name__ == "__main__":
    # Diagnostic test harness and latency benchmark
    import time
    
    test_queries = [
        "Can you play some synthwave on Spotify?",
        "Is it going to rain in Tokyo today?",
        "Why is my CPU running so hot right now?",
        "Hey Kiko, how are you feeling today?",
        "You can go to sleep now, Kiko. Good night!",
        "Kill the process on port 3000",
        "Who won the latest Formula 1 Grand Prix?"
    ]
    
    print("=== Testing Gemini Decisions API (gemini-decision-1) ===")
    for q in test_queries:
        t0 = time.time()
        res = route_intent(q)
        elapsed_ms = (time.time() - t0) * 1000
        choice = res.get("choice")
        conf = res.get("confidence", 0.0)
        tokens = res.get("total_input_tokens", 0)
        print(f"[{elapsed_ms:.0f}ms] '{q}'")
        print(f"   -> Category: {choice} (conf: {conf:.2%}, tokens: {tokens})\n")

