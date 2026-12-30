# tools/__init__.py - Unified tools package aggregator and reflection interface

# Aggregating the modular tools here so main.py doesn't have to change import paths. This keeps the flat API surface intact for the LLM tool schemas while separating the underlying mechanics.
from .process import launch_program, force_kill_process, get_process_by_port, kill_process_by_port
from .process_monitor import (
    scan_processes_and_services,
    inspect_process_or_service,
    manage_process_alert,
    get_process_monitor_status,
)
from .telemetry import get_system_stats, get_hardware_details, get_kernel_telemetry, get_current_model, format_model_name, list_available_models, switch_ai_model
from .windowing import get_active_window, read_active_window_content
from .filesystem import open_directory, list_directory_contents, open_file, read_file_contents, inspect_path
from .registry import query_registry_value
from .media import control_system_media
from .audio import get_audio_status, control_master_audio, control_app_audio, switch_audio_output
from .power import manage_power_state
from .memory import memorize_preferences, get_all_preferences, recall_semantic_memory
from .search import perform_web_search, fetch_webpage_content
from .pdf_rag import advanced_pdf_query
from .job_application_helper import draft_and_copy_job_email
from .clipboard import copy_to_clipboard, read_clipboard
from .vision import analyze_screen, analyze_image
from .mft_scanner import perform_global_search
from .weather import get_current_weather, get_hourly_forcast, get_weekly_forcast
from .permissions_handle import toggle_windows_permission
from .bluetooth_mgr import get_bluetooth_devices, connect_bluetooth_device, toggle_bluetooth_power
from .spotify_mgr import (
    spotify_search_and_play, spotify_transfer_playback, spotify_get_devices, spotify_create_and_fill_playlist, 
    spotify_get_queue, spotify_get_user_playlists, spotify_play_user_playlist, spotify_get_user_stats,
    spotify_get_playlist_tracks, spotify_add_track_to_playlist
)
from .notes import get_notes, create_note, update_note, delete_note
from .security import (
    check_hardware_crypto_support,
    generate_hardware_random,
    aes_encrypt_text,
    aes_decrypt_text,
    fast_pattern_scan,
)

__all__ = [
    "launch_program", 
    "get_system_stats", 
    "open_directory", 
    "get_active_window", 
    "get_hardware_details",
    "get_kernel_telemetry", 
    "query_registry_value", 
    "force_kill_process",
    "get_process_by_port",
    "kill_process_by_port",
    "read_active_window_content",
    "control_system_media",
    "get_audio_status",
    "control_master_audio",
    "control_app_audio",
    "switch_audio_output",
    "manage_power_state",
    "memorize_preferences",
    "get_all_preferences",
    "recall_semantic_memory",
    "perform_web_search",
    "fetch_webpage_content",
    "list_directory_contents",
    "inspect_path",
    "open_file",
    "read_file_contents",
    "advanced_pdf_query",
    "draft_and_copy_job_email",
    "copy_to_clipboard",
    "read_clipboard",
    "analyze_screen",
    "analyze_image",
    "perform_global_search",
    "get_current_weather",
    "get_hourly_forcast",
    "get_weekly_forcast",
    "toggle_windows_permission",
    "get_bluetooth_devices",
    "connect_bluetooth_device",
    "toggle_bluetooth_power",
    "spotify_search_and_play",
    "spotify_transfer_playback",
    "spotify_get_devices",
    "spotify_create_and_fill_playlist",
    "spotify_get_queue",
    "spotify_get_user_playlists",
    "spotify_play_user_playlist",
    "spotify_get_user_stats",
    "spotify_get_playlist_tracks",
    "spotify_add_track_to_playlist",
    "get_notes",
    "create_note",
    "update_note",
    "delete_note",
    "get_current_model",
    "list_available_models",
    "switch_ai_model",
    "check_hardware_crypto_support",
    "generate_hardware_random",
    "aes_encrypt_text",
    "aes_decrypt_text",
    "fast_pattern_scan",
    "scan_processes_and_services",
    "inspect_process_or_service",
    "manage_process_alert",
    "get_process_monitor_status",
]
