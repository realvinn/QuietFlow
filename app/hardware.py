"""Quick hardware survey -> recommended offline-STT settings.

Used by the Settings window's "Check my hardware" button to size the local
Whisper model to the machine (a 2-core/4 GB laptop should not be told to run
the medium model). Pure standard library, with optional onnxruntime/psutil if
present — never raises, always returns something usable.
"""
import os
import platform

# Whisper sizes we offer locally, smallest -> largest.
_SIZE_ORDER = ["tiny", "base", "small", "medium"]


def _ram_gb():
    """Total physical RAM in GB, or None if it can't be determined."""
    # psutil is the most portable, if it happens to be installed.
    try:
        import psutil
        return round(psutil.virtual_memory().total / 1e9, 1)
    except Exception:
        pass
    # POSIX (Linux/macOS).
    try:
        names = getattr(os, "sysconf_names", {})
        if "SC_PAGE_SIZE" in names and "SC_PHYS_PAGES" in names:
            return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9, 1)
    except Exception:
        pass
    # Windows via GlobalMemoryStatusEx.
    if platform.system() == "Windows":
        try:
            import ctypes

            class _MEMSTAT(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            stat = _MEMSTAT()
            stat.dwLength = ctypes.sizeof(_MEMSTAT)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return round(stat.ullTotalPhys / 1e9, 1)
        except Exception:
            pass
    return None


def _accelerators():
    """Hardware accelerators onnxruntime can actually use on this box."""
    try:
        import onnxruntime as ort
        providers = set(ort.get_available_providers())
    except Exception:
        return []
    found = []
    for tag, label in (("CUDAExecutionProvider", "CUDA"),
                       ("TensorrtExecutionProvider", "TensorRT"),
                       ("DmlExecutionProvider", "DirectML"),
                       ("ROCMExecutionProvider", "ROCm"),
                       ("CoreMLExecutionProvider", "CoreML")):
        if tag in providers:
            found.append(label)
    return found


def survey():
    """Snapshot the machine. All keys always present; values may be None."""
    return {
        "os": f"{platform.system()} {platform.release()}".strip(),
        "cpu_cores": os.cpu_count() or 0,
        "ram_gb": _ram_gb(),
        "accelerators": _accelerators(),
    }


def _tier(cores, ram, has_gpu):
    if has_gpu and (ram is None or ram >= 8):
        return "strong"
    if ram is not None and ram >= 16 and cores >= 8:
        return "strong"
    if ram is None or (ram >= 8 and cores >= 4):
        return "medium"
    return "light"


def recommend(s=None):
    """Turn a survey into a concrete recommendation the UI can apply.

    Returns engine + the model sizes worth offering on this machine + a single
    recommended size + a pip target + a one-line human summary.
    """
    s = s or survey()
    cores = s.get("cpu_cores") or 0
    ram = s.get("ram_gb")
    accel = s.get("accelerators") or []
    has_gpu = bool(accel)

    tier = _tier(cores, ram, has_gpu)
    sizes = {
        "light": ["tiny", "base"],
        "medium": ["tiny", "base", "small"],
        "strong": ["tiny", "base", "small", "medium"],
    }[tier]
    recommended_size = {
        "light": "tiny",
        "medium": "base",
        "strong": "small" if has_gpu else "base",
    }[tier]

    # Both engines run on this app's existing onnxruntime / CPU; prefer the ONNX
    # path when there's a GPU accelerator it can offload to, else faster-whisper
    # (excellent int8 on CPU).
    engine = "onnx" if has_gpu else "faster-whisper"
    pip = "onnx-asr[hub]" if engine == "onnx" else "faster-whisper"

    ram_txt = f"{ram:g} GB RAM" if ram is not None else "RAM unknown"
    accel_txt = ", ".join(accel) if accel else "no GPU accelerator"
    summary = (
        f"{s.get('os', 'This PC')} · {cores or '?'} cores · {ram_txt} · {accel_txt}. "
        f"Tier: {tier}. Suggested: {engine}, '{recommended_size}' model "
        f"(you can also try {', '.join(x for x in sizes if x != recommended_size) or 'others'})."
    )
    return {
        "tier": tier,
        "engine": engine,
        "sizes": sizes,
        "recommended_size": recommended_size,
        "accelerators": accel,
        "pip": pip,
        "summary": summary,
        "survey": s,
    }
