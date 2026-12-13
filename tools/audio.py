# tools/audio.py - Native Windows Core Audio (WASAPI) and COM audio mixer controller
# Implementation details:
# Invokes the compiled C++ audio_mgr.exe COM engine to inspect playback/capture endpoints,
# adjust master and microphone volume levels, control per-process ISimpleAudioVolume sessions
# with real-time IAudioMeterInformation peak levels, and switch default devices via IPolicyConfig.

import json
import os
import subprocess

AUDIO_MGR_EXE = os.path.join(os.path.dirname(__file__), "audio_mgr", "audio_mgr.exe")
CREATE_NO_WINDOW = 0x08000000


def _run_audio_mgr(*args: str) -> dict:
    """Executes audio_mgr.exe and returns its parsed JSON payload."""
    if not os.path.exists(AUDIO_MGR_EXE):
        return {"ok": False, "error": f"C++ audio binary missing at {AUDIO_MGR_EXE}. Compilation required."}

    try:
        result = subprocess.run(
            [AUDIO_MGR_EXE, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        return {"ok": False, "error": f"Failed to execute audio_mgr.exe: {exc}"}

    raw_out = (result.stdout or "").strip()
    if not raw_out:
        err_out = (result.stderr or "").strip()
        return {"ok": False, "error": err_out or f"audio_mgr.exe exited with code {result.returncode}."}

    try:
        return json.loads(raw_out)
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"Invalid JSON from audio_mgr.exe: {exc} | raw={raw_out[:200]}"}


def _normalize_ops(volume: str = "", mute: str = "") -> tuple[list[str], str]:
    """Converts LLM volume and mute arguments into validated CLI operations for audio_mgr.exe."""
    ops: list[str] = []

    vol_clean = (volume or "").strip().lower().rstrip("%").strip()
    if vol_clean:
        if vol_clean in ("up", "increase", "louder"):
            ops.append("+10")
        elif vol_clean in ("down", "decrease", "quieter", "lower"):
            ops.append("-10")
        else:
            ops.append(vol_clean)

    mute_clean = (mute or "").strip().lower()
    if mute_clean:
        if mute_clean in ("mute", "true", "yes", "on", "1"):
            ops.append("mute")
        elif mute_clean in ("unmute", "false", "no", "off", "0"):
            ops.append("unmute")
        elif mute_clean == "toggle":
            ops.append("toggle")
        else:
            return ([], f"Invalid mute option '{mute}'. Expected 'mute', 'unmute', or 'toggle'.")

    if not ops:
        return ([], "Specify at least one operation: volume ('0'-'100', '+10', '-10') or mute ('mute', 'unmute', 'toggle').")

    return (ops, "")


def _is_input_device(device_type: str) -> bool:
    return (device_type or "output").strip().lower() in ("mic", "microphone", "input", "capture")


def _format_endpoint_line(ep: dict) -> str:
    tag = "[DEFAULT] " if ep.get("default") else ""
    mute_tag = " [MUTED]" if ep.get("muted") else ""
    peak = ep.get("peak", 0.0)
    peak_tag = f" [SIGNAL peak={peak:.2f}]" if peak > 0.001 else ""
    return f"  - {tag}{ep.get('name')} | Volume: {ep.get('volume')}%{mute_tag}{peak_tag}"


def get_audio_status() -> str:
    """
    Retrieves the live Windows Core Audio (WASAPI) snapshot: active speakers/headphones,
    default microphone level and mute state, and every per-app audio mixer session with
    its volume percentage, mute state, and live audio peak meter.
    """
    print("   [🔊 Querying Windows WASAPI endpoints and per-app audio sessions...]")
    data = _run_audio_mgr("status")
    if not data.get("ok"):
        return f"Audio status error: {data.get('error', 'Unknown error')}"

    lines = ["=== Windows Audio Status ==="]

    outputs = data.get("outputs", [])
    lines.append("Playback Devices (Output):")
    if outputs:
        lines.extend(_format_endpoint_line(ep) for ep in outputs)
    else:
        lines.append("  - None active")

    inputs = data.get("inputs", [])
    lines.append("Capture Devices (Microphone):")
    if inputs:
        lines.extend(_format_endpoint_line(ep) for ep in inputs)
    else:
        lines.append("  - None active")

    sessions = data.get("sessions", [])
    lines.append("Per-App Audio Mixer Sessions (on Default Output):")
    if sessions:
        for s in sessions:
            mute_tag = " [MUTED]" if s.get("muted") else ""
            peak = s.get("peak", 0.0)
            active_tag = " [PLAYING]" if (s.get("state") == "active" or peak > 0.001) else " [idle]"
            lines.append(
                f"  - {s.get('app')} (PID {s.get('pid')}): {s.get('volume')}%{mute_tag}{active_tag}"
            )
    else:
        lines.append("  - No registered application audio sessions.")

    return "\n".join(lines)


def control_master_audio(volume: str = "", mute: str = "", device_type: str = "output") -> str:
    """
    Controls the default Windows master playback volume (speakers/headphones) or default microphone.
    Args:
        volume: Target percentage ('0' to '100') or relative step ('+10', '-15', 'up', 'down').
        mute: Mute state change ('mute', 'unmute', or 'toggle'). Leave empty if unchanged.
        device_type: 'output' (default speakers/headphones) or 'mic' (default microphone input).
    """
    ops, err = _normalize_ops(volume, mute)
    if err:
        return err

    is_mic = _is_input_device(device_type)
    subcmd = "mic" if is_mic else "master"
    flow_label = "microphone" if is_mic else "master output"

    print(f"   [🔊 Adjusting Windows {flow_label} ({', '.join(ops)})...]")
    data = _run_audio_mgr(subcmd, *ops)
    if not data.get("ok"):
        return f"Failed to adjust {flow_label}: {data.get('error', 'Unknown error')}"

    mute_state = "muted" if data.get("muted") else "unmuted"
    return f"{data.get('device')} ({flow_label}) is now at {data.get('volume')}% ({mute_state})."


def control_app_audio(app_name: str, volume: str = "", mute: str = "") -> str:
    """
    Adjusts volume or mute state for a specific application in the Windows Volume Mixer (WASAPI).
    Matches all active audio sessions belonging to the application name (e.g., 'discord', 'chrome',
    'spotify', 'vlc', 'system' for System Sounds).
    Args:
        app_name: Target executable or session substring (e.g., 'discord', 'spotify', 'chrome').
        volume: Target percentage ('0' to '100') or relative step ('+10', '-15', 'up', 'down').
        mute: Mute state change ('mute', 'unmute', or 'toggle'). Leave empty if unchanged.
    """
    target = (app_name or "").strip()
    if not target:
        return "Provide an application name (e.g., 'discord', 'chrome', 'spotify', 'system')."

    ops, err = _normalize_ops(volume, mute)
    if err:
        return err

    print(f"   [🎚️ Adjusting mixer audio for '{target}' ({', '.join(ops)})...]")
    data = _run_audio_mgr("app", target, *ops)
    if not data.get("ok"):
        return f"App audio error: {data.get('error', 'Unknown error')}"

    updates = data.get("updated", [])
    summary = [
        f"{item.get('app')} (PID {item.get('pid')}) -> {item.get('volume')}% ({'muted' if item.get('muted') else 'unmuted'})"
        for item in updates
    ]
    return f"Updated {data.get('matched_count', len(updates))} session(s): " + "; ".join(summary)


def switch_audio_output(device_name: str, device_type: str = "output") -> str:
    """
    Switches the default Windows playback device (or microphone input) using COM IPolicyConfig.
    Args:
        device_name: Substring of the target endpoint friendly name (e.g., 'Headphones', 'Speakers', 'Realtek').
        device_type: 'output' for speakers/headphones (default), or 'mic' for capture devices.
    """
    target = (device_name or "").strip()
    if not target:
        return "Provide a target audio device name substring (e.g., 'Headphones', 'Speakers')."

    is_mic = _is_input_device(device_type)
    flow_arg = "input" if is_mic else "output"
    flow_label = "microphone" if is_mic else "playback device"

    print(f"   [🎧 Switching default {flow_label} to '{target}'...]")
    data = _run_audio_mgr("device", target, flow_arg)
    if not data.get("ok"):
        status = _run_audio_mgr("status")
        key = "inputs" if is_mic else "outputs"
        available = [ep.get("name", "") for ep in status.get(key, [])] if status.get("ok") else []
        avail_str = f" Available {flow_label}s: {', '.join(available)}" if available else ""
        return f"Switch failed: {data.get('error', 'Unknown error')}{avail_str}"

    return f"Default {flow_label} switched to '{data.get('switched_to')}'."

