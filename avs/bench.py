"""Reproducible synthetic AVS performance benchmarks.

Tiers:
  smoke    320x180, 24 fps, 2 shots / 72 frames (3 s), with synthetic 48 kHz
           stereo WAV. Intended for unit tests and quick smoke checks.
  mid      1920x1080, 24 fps, 4 shots / 288 frames (12 s), with synthetic
           48 kHz stereo WAV. Intended for practical preliminary baselines.
  chapter  1920x1080, 24 fps, 12 shots / 2400 frames (100 s), with synthetic
           48 kHz stereo WAV. Intended for bounded chapter-scale measurements;
           expect roughly 60-180 seconds per cold build on a typical CPU and
           about 8-12 GB peak output+cache because AVS stores lossless FFV1
           shot intermediates (~6.5 GB for the picture frames alone), so do
           not use this tier for unit tests or as a substitute for a 1-hour
           render. Every AVS FFmpeg invocation keeps its own 300 s timeout.

All source media is generated locally from FFmpeg lavfi color/testsrc2/sine.
Inputs are deterministic, CFR, even dimensions, H.264 yuv420p video and
48 kHz stereo 16-bit PCM WAV. The benchmark never reads private media, never
uses the network, and never modifies existing AVS core files.

Determinism:
  Each repeat uses a fresh cache and output directory. Output SHA-256 values
  are compared for identical (tier, seed, jobs) repeats and across jobs within
  the same report. Any mismatch is recorded as a real pipeline finding; it is
  reported rather than hidden or changed in core code.

Resource and contention limits:
  On Windows, the parent polls its child process tree every 150 ms through
  Toolhelp32 and GetProcessMemoryInfo to record summed working-set peak RSS;
  short-lived child spikes between polls may be missed. Temporary disk is
  sampled as regular files under the run's output and cache directories, with
  separate peak breakdowns. AVS temporary staging outside those roots is
  reported as excluded in `unmeasured`. On other platforms sampling is
  reported in `unmeasured` as null rather than guessed. Contention checks for
  other ffmpeg/ffprobe/python/pythonw processes before and during a run through
  a read-only OS process snapshot, plus a pre-run GetSystemTimes CPU busy
  percentage on Windows; if the probe fails the value is `"unknown"`.
  Benchmarks completed while contention is true are marked and should not be
  treated as clean baselines.

CLI:
  python -B -m avs.bench --tier smoke|mid|chapter --jobs 1 2 4 \
      --seed 0 --out FRESH_DIR [--cache FRESH_CACHE] [--repeat N] \
      [--skip-inspect]

The output directory is a fresh run root. Each run writes to a deterministic
child `tier-<tier>_seed-<seed>_jobs-<jobs>_repeat-<repeat>/` and its own fresh
cache root is `cache/okr01/bench/<run-name>/<child>/` unless `--cache` is
supplied. Existing output or cache paths, or nested paths, are rejected
without deleting or overwriting anything.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

TIERS: dict[str, dict[str, Any]] = {
    "smoke": {
        "width": 320,
        "height": 180,
        "fps": 24,
        "frames": 72,
        "shots": 2,
        "source_frames": 72,
        "audio_seconds": 3,
        "estimated_seconds": 2.0,
        "estimated_disk_mb": 20,
    },
    "mid": {
        "width": 1920,
        "height": 1080,
        "fps": 24,
        "frames": 288,
        "shots": 4,
        "source_frames": 288,
        "audio_seconds": 12,
        "estimated_seconds": 45.0,
        "estimated_disk_mb": 2500,
    },
    "chapter": {
        "width": 1920,
        "height": 1080,
        "fps": 24,
        "frames": 2400,
        "shots": 12,
        "source_frames": 2400,
        "audio_seconds": 100,
        "estimated_seconds": 120.0,
        "estimated_disk_mb": 12000,
    },
}

def _sha256(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run_checked(command: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _version_line(tool: str) -> str:
    exe = shutil.which(tool)
    if not exe:
        raise ValueError(f"{tool} not found on PATH")
    proc = _run_checked([exe, "-version"], timeout=30)
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError(f"{tool} -version failed: {proc.stderr.decode('utf-8', 'replace')[-400:]}")
    return proc.stdout.decode("utf-8", "replace").splitlines()[0].strip()


def _free_bytes(path: Path) -> int:
    return int(shutil.disk_usage(path).free)


def _safe_number(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), 6)


def _validate_args(
    *,
    tier: str,
    jobs: list[int],
    seed: int,
    repeat: int,
    out: Path,
    cache: Path | None,
) -> None:
    if tier not in TIERS:
        raise ValueError(f"invalid tier {tier!r}; expected one of {sorted(TIERS)}")
    if not jobs or any(type(job) is not int or job not in (1, 2, 4) for job in jobs):
        raise ValueError("jobs must be one or more integers from 1, 2, 4")
    if len(set(jobs)) != len(jobs):
        raise ValueError("jobs must not contain duplicates")
    if type(seed) is not int or not 0 <= seed <= 2**32 - 1:
        raise ValueError("seed must be an integer in 0..4294967295")
    if type(repeat) is not int or not 1 <= repeat <= 20:
        raise ValueError("repeat must be an integer in 1..20")
    out_path = Path(out)
    if os.path.lexists(out_path):
        raise FileExistsError(f"refusing to overwrite existing output path: {out_path}")
    if cache is not None:
        cache_path = Path(cache)
        if os.path.lexists(cache_path):
            raise FileExistsError(f"refusing to overwrite existing cache path: {cache_path}")
        out_abs = out_path.resolve()
        cache_abs = cache_path.resolve()
        if out_abs == cache_abs or out_abs.is_relative_to(cache_abs) or cache_abs.is_relative_to(out_abs):
            raise ValueError("output and cache directories must not be equal or contain each other")


def _child_name(tier: str, seed: int, jobs: int, repeat: int) -> str:
    return f"tier-{tier}_seed-{seed}_jobs-{jobs}_repeat-{repeat}"


def _windows_process_snapshot() -> list[tuple[int, int, str]] | None:
    """Return (pid, parent_pid, executable_lower) rows from Toolhelp32."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_snapshot = kernel32.CreateToolhelp32Snapshot
        create_snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        create_snapshot.restype = wintypes.HANDLE
        process_first = kernel32.Process32FirstW
        process_first.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        process_first.restype = wintypes.BOOL
        process_next = kernel32.Process32NextW
        process_next.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        process_next.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        invalid = ctypes.c_void_p(-1).value
        snapshot = create_snapshot(0x00000002, 0)
        if not snapshot or snapshot == invalid:
            return None
        rows: list[tuple[int, int, str]] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = process_first(snapshot, ctypes.byref(entry))
            while ok:
                rows.append(
                    (
                        int(entry.th32ProcessID),
                        int(entry.th32ParentProcessID),
                        str(entry.szExeFile).lower(),
                    )
                )
                ok = process_next(snapshot, ctypes.byref(entry))
        finally:
            close_handle(snapshot)
        return rows
    except Exception:  # noqa: BLE001 - optional OS probes report unavailable
        return None


def _descendants(rows: list[tuple[int, int, str]], root_pid: int | None = None) -> set[int]:
    root = os.getpid() if root_pid is None else root_pid
    wanted = {root}
    changed = True
    while changed:
        changed = False
        for pid, parent, _ in rows:
            if parent in wanted and pid not in wanted:
                wanted.add(pid)
                changed = True
    return wanted


def _windows_process_memory_mb() -> float | None:
    """Return summed working-set MB for the current process and its descendants."""
    if os.name != "nt":
        return None
    rows = _windows_process_snapshot()
    if not rows:
        return None
    try:
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        get_memory = psapi.GetProcessMemoryInfo
        get_memory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        get_memory.restype = wintypes.BOOL
        open_process = kernel32.OpenProcess
        open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_process.restype = wintypes.HANDLE
        wanted = _descendants(rows)
        total = 0
        readable = False
        for pid in wanted:
            handle = open_process(0x0400 | 0x0010, False, pid)
            if not handle:
                continue
            try:
                counters = PROCESS_MEMORY_COUNTERS_EX()
                counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
                if get_memory(handle, ctypes.byref(counters), counters.cb):
                    total += int(counters.WorkingSetSize)
                    readable = True
            finally:
                close_handle(handle)
        return total / (1024 * 1024) if readable and total > 0 else None
    except Exception:  # noqa: BLE001 - optional OS probes report unavailable
        return None


def _dir_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    try:
        for path in root.rglob("*"):
            try:
                if path.is_file() and not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
    except OSError:
        return total
    return total


def _disk_peak_mb(out: Path, cache: Path) -> float:
    return _dir_bytes(out) / (1024 * 1024) + _dir_bytes(cache) / (1024 * 1024)


def _windows_cpu_busy_pct(sample_s: float = 0.25) -> float | None:
    """Return total host CPU busy percentage over a short read-only window."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        def to_int(value: FILETIME) -> int:
            return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_times = kernel32.GetSystemTimes
        get_times.argtypes = [ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME)]
        get_times.restype = wintypes.BOOL

        def read_times() -> tuple[int, int, int] | None:
            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not get_times(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            return to_int(idle), to_int(kernel), to_int(user)

        before = read_times()
        if before is None:
            return None
        time.sleep(max(0.05, sample_s))
        after = read_times()
        if after is None:
            return None
        d_idle = after[0] - before[0]
        d_total = (after[1] - before[1]) + (after[2] - before[2])
        if d_total <= 0:
            return None
        busy = max(0.0, min(100.0, (d_total - d_idle) / d_total * 100.0))
        return round(busy, 2)
    except Exception:  # noqa: BLE001 - optional OS probes report unavailable
        return None


def _external_process_counts() -> dict[str, int] | None:
    """Count external ffmpeg/ffprobe/python processes (image name only, no args)."""
    if os.name == "nt":
        rows = _windows_process_snapshot()
        if rows is None:
            return None
        watched = {"python.exe", "pythonw.exe", "ffmpeg.exe", "ffprobe.exe"}
    else:
        try:
            proc = subprocess.run(
                ["ps", "-eo", "pid=,ppid=,comm="],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                return None
            rows = []
            for line in proc.stdout.decode("utf-8", "replace").splitlines():
                parts = line.strip().split(None, 2)
                if len(parts) != 3:
                    continue
                try:
                    pid, parent = int(parts[0]), int(parts[1])
                except ValueError:
                    continue
                rows.append((pid, parent, Path(parts[2]).name.lower()))
            watched = {"python", "python3", "ffmpeg", "ffprobe"}
        except Exception:  # noqa: BLE001 - optional OS probes report unavailable
            return None
    ignored = _descendants(rows)
    counts: dict[str, int] = {}
    for pid, _, name in rows:
        if pid not in ignored and name in watched:
            counts[name] = counts.get(name, 0) + 1
    return counts


def contention_probe() -> str:
    """Return true/false/unknown based on other ffmpeg/python/ffprobe processes.

    The current process and all of its descendants are excluded. A single other
    ffmpeg, ffprobe, python or pythonw process marks the run as contended; this
    is a conservative process-presence threshold, not a measured CPU percentage.
    """
    counts = _external_process_counts()
    if counts is None:
        return "unknown"
    return "true" if counts else "false"


def _machine_info() -> dict[str, Any]:
    memory: int | None = None
    if os.name == "nt":
        try:
            from ctypes import wintypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            global_mem = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
            global_mem.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
            global_mem.restype = wintypes.BOOL
            if global_mem(ctypes.byref(status)):
                memory = int(status.ullTotalPhys)
        except Exception:  # noqa: BLE001 - optional OS probes report unavailable
            memory = None
    elif hasattr(os, "sysconf"):
        try:
            memory = int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
        except (ValueError, OSError, AttributeError):
            memory = None
    return {
        "platform": platform.platform(),
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "cpu": platform.processor() or None,
        "cpu_count": os.cpu_count(),
        "memory_bytes": memory,
        "gpu": None,
    }


def _make_synthetic_project(root: Path, tier_name: str, seed: int) -> dict[str, Any]:
    """Generate deterministic synthetic inputs and an AVS v1 project."""
    spec = TIERS[tier_name]
    w, h, fps, total_frames = spec["width"], spec["height"], spec["fps"], spec["frames"]
    shot_count = spec["shots"]
    media_dir = root / "media"
    media_dir.mkdir(parents=True, exist_ok=False)
    source_frames = spec["source_frames"]
    source = media_dir / "synthetic_source.mp4"
    color = "0x1f3a93" if seed % 2 == 0 else "0x3a1f93"
    testsrc_size = f"{w}x{h}"
    # Pad lavfi input slightly so trim=end_frame always yields exact source_frames.
    padded_dur = f"{(source_frames + 1) / fps:.6f}"
    # A moving testsrc2 pattern is deterministic and keeps encoding representative.
    proc = _run_checked(
        [
            "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={testsrc_size}:rate={fps}:duration={padded_dur}",
            "-f", "lavfi", "-i", f"color=c={color}:s={testsrc_size}:r={fps}:d={padded_dur}",
            "-filter_complex",
            (
                "[0:v]hue=h=15*sin(2*PI*t):s=1.0[fg];"
                "[fg][1:v]blend=all_mode=screen:all_opacity=0.18,"
                f"format=yuv420p,trim=end_frame={source_frames},setpts=N/FRAME_RATE/TB[v]"
            ),
            "-map", "[v]", "-r", str(fps), "-fps_mode", "cfr",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p",
            "-an", str(source),
        ],
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"synthetic video generation failed: {proc.stderr.decode('utf-8', 'replace')[-1200:]}")
    audio = media_dir / "synthetic_music.wav"
    audio_seconds = spec["audio_seconds"]
    freqs = (220 + (seed % 7) * 7, 330 + (seed % 5) * 11)
    proc = _run_checked(
        [
            "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"sine=frequency={freqs[0]}:sample_rate=48000:duration={audio_seconds}",
            "-f", "lavfi", "-i", f"sine=frequency={freqs[1]}:sample_rate=48000:duration={audio_seconds}",
            "-filter_complex",
            "[0:a][1:a]amix=inputs=2:duration=shortest,volume=0.35[a]",
            "-map", "[a]", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(audio),
        ],
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"synthetic audio generation failed: {proc.stderr.decode('utf-8', 'replace')[-1200:]}")
    # Build shot durations that sum exactly to the tier frame count.
    base = total_frames // shot_count
    remainder = total_frames % shot_count
    shot_frames = [base + (1 if i < remainder else 0) for i in range(shot_count)]
    shots = []
    for index, count in enumerate(shot_frames):
        in_frame = min(source_frames - count, (index * base) % max(1, source_frames - count + 1))
        shots.append(
            {
                "id": f"shot{index + 1:02d}",
                "frames": count,
                "asset": "source",
                "in_frame": in_frame,
                "caption": f"Synthetic benchmark shot {index + 1} seed {seed}",
            }
        )
    doc = {
        "version": 1,
        "width": w,
        "height": h,
        "fps": fps,
        "assets": {
            "source": {"kind": "video", "path": "media/synthetic_source.mp4"},
            "music": {"kind": "audio", "path": "media/synthetic_music.wav"},
        },
        "audio": "music",
        "shots": shots,
    }
    project = root / "project.json"
    project.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "project": project,
        "frames": total_frames,
        "shots": shot_count,
        "width": w,
        "height": h,
        "fps": fps,
        "source_input_provenance": "synthetic-ffmpeg-lavfi-testsrc2-color-sine",
        "source_sha256": _sha256(source),
        "audio_sha256": _sha256(audio),
    }


def _command_meta(command: list[str], cwd: Path) -> dict[str, Any]:
    return {"argv": [str(x) for x in command], "cwd": str(cwd)}


def _parse_seconds(value: Any, fallback: float = 0.0) -> float:
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return fallback


def _measure_run(
    *,
    out_root: Path,
    cache_root: Path,
    tier: str,
    seed: int,
    jobs: int,
    repeat: int,
    skip_inspect: bool,
    ffmpeg_version: str,
    ffprobe_version: str,
    bench_argv: list[str],
) -> dict[str, Any]:
    child = _child_name(tier, seed, jobs, repeat)
    run_out = out_root / child
    run_cache = cache_root / child
    if os.path.lexists(run_out) or os.path.lexists(run_cache):
        raise FileExistsError(f"refusing to overwrite existing run paths: {child}")
    run_out.mkdir(parents=True, exist_ok=False)
    run_cache.mkdir(parents=True, exist_ok=False)
    pre_cpu_busy_pct = _windows_cpu_busy_pct(0.25)
    pre_ext_counts = _external_process_counts()
    clean_before = contention_probe()
    start_free = _free_bytes(out_root)
    unmeasured: list[str] = []
    warnings: list[str] = []
    phases: dict[str, float] = {
        "setup_s": 0.0,
        "build_s": 0.0,
        "verify_s": None,  # type: ignore[assignment]
        "inspect_s": None,  # type: ignore[assignment]
    }
    argv_log: dict[str, Any] = {"bench": _command_meta(bench_argv, Path.cwd())}
    rss_peak = 0.0
    disk_peak = 0.0
    high_pre_cpu = pre_cpu_busy_pct is not None and pre_cpu_busy_pct >= 25.0
    contention_true = clean_before == "true" or high_pre_cpu
    contention_unknown = clean_before == "unknown"
    if clean_before == "unknown":
        warnings.append("pre-run contention probe returned unknown")
    if high_pre_cpu:
        warnings.append(f"pre-run host CPU busy was {pre_cpu_busy_pct:.2f}% (>= 25%)")
    max_ext_counts: dict[str, int] = dict(pre_ext_counts or {})
    stop_event = threading.Event()
    rss_measured = False
    disk_peak_out = 0.0
    disk_peak_cache = 0.0

    def sampler() -> None:
        nonlocal rss_peak, disk_peak, disk_peak_out, disk_peak_cache
        nonlocal contention_true, contention_unknown, rss_measured
        while not stop_event.is_set():
            mem = _windows_process_memory_mb()
            if mem is not None:
                rss_measured = True
                rss_peak = max(rss_peak, mem)
            out_mb = _dir_bytes(run_out) / (1024 * 1024)
            cache_mb = _dir_bytes(run_cache) / (1024 * 1024)
            disk_peak_out = max(disk_peak_out, out_mb)
            disk_peak_cache = max(disk_peak_cache, cache_mb)
            disk = out_mb + cache_mb
            disk_peak = max(disk_peak, disk)
            ext_counts = _external_process_counts()
            if ext_counts is not None:
                for name, count in ext_counts.items():
                    max_ext_counts[name] = max(max_ext_counts.get(name, 0), count)
            probe = contention_probe()
            if probe == "true":
                contention_true = True
            elif probe == "unknown":
                contention_unknown = True
            time.sleep(0.15)

    sampler_thread = threading.Thread(target=sampler, daemon=True)
    sampler_thread.start()
    total_start = time.monotonic()
    try:
        setup_start = time.monotonic()
        try:
            synthetic = _make_synthetic_project(run_out, tier, seed)
        finally:
            phases["setup_s"] = round(time.monotonic() - setup_start, 6)

        build_out = run_out / "take.mp4"
        build_cmd = [
            sys.executable, "-B", "-m", "avs", "build", str(synthetic["project"]),
            str(build_out), "--cache", str(run_cache), "--jobs", str(jobs),
        ]
        argv_log["build"] = _command_meta(build_cmd, Path.cwd())
        phases["build_s"] = None  # type: ignore[assignment]
        build_proc = None
        build_start = time.monotonic()
        build_proc = subprocess.run(
            build_cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=1200,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        phases["build_s"] = round(time.monotonic() - build_start, 6)
        if build_proc.returncode != 0:
            raise RuntimeError(
                "avs build failed: "
                + build_proc.stderr.decode("utf-8", "replace")[-1600:]
            )

        receipt = {}
        if build_proc.stdout:
            try:
                receipt = json.loads(build_proc.stdout.decode("utf-8", "replace"))
            except ValueError:
                warnings.append("build stdout was not valid JSON")
        phases["verify_s"] = None  # type: ignore[assignment]
        verify_cmd = [
            sys.executable, "-B", "-m", "avs", "verify", str(synthetic["project"]), str(build_out)
        ]
        argv_log["verify"] = _command_meta(verify_cmd, Path.cwd())
        verify_start = time.monotonic()
        verify_proc = _run_checked(verify_cmd, timeout=300)
        phases["verify_s"] = round(time.monotonic() - verify_start, 6)
        if verify_proc.returncode != 0:
            raise RuntimeError(
                "avs verify failed: " + verify_proc.stderr.decode("utf-8", "replace")[-1200:]
            )
        inspect_result = None
        if skip_inspect:
            phases["inspect_s"] = None  # type: ignore[assignment]
            warnings.append("inspect skipped by --skip-inspect")
        else:
            inspect_dir = run_out / "inspect"
            inspect_cmd = [
                sys.executable, "-B", "-m", "avs.inspect_take",
                str(synthetic["project"]), str(build_out), str(inspect_dir),
            ]
            argv_log["inspect"] = _command_meta(inspect_cmd, Path.cwd())
            inspect_start = time.monotonic()
            inspect_proc = _run_checked(inspect_cmd, timeout=300)
            phases["inspect_s"] = round(time.monotonic() - inspect_start, 6)
            if inspect_proc.returncode != 0:
                phases["inspect_s"] = None  # type: ignore[assignment]
                unmeasured.append("inspect_s: inspect_take returned nonzero; see warnings")
                warnings.append(
                    "inspect_take failed: " + inspect_proc.stderr.decode("utf-8", "replace")[-800:]
                )
            else:
                try:
                    inspect_result = json.loads(inspect_proc.stdout.decode("utf-8", "replace"))
                except ValueError:
                    unmeasured.append("inspect_s: inspect_take stdout was not JSON")
                    warnings.append("inspect_take stdout could not be parsed")
    finally:
        stop_event.set()
        sampler_thread.join(timeout=2)

    if os.name != "nt":
        unmeasured.append("rss_peak_mb: platform process-tree polling unavailable")
        rss_peak = None  # type: ignore[assignment]
    elif not rss_measured or rss_peak <= 0:
        unmeasured.append("rss_peak_mb: Windows process-tree sampling returned no readable values")
        rss_peak = None  # type: ignore[assignment]
    else:
        unmeasured.append("rss_peak_mb: short-lived child spikes between 150ms polls may be missed")
    if pre_cpu_busy_pct is None:
        unmeasured.append("pre_cpu_busy_pct: host CPU busy percentage unavailable")
    if os.name != "nt":
        unmeasured.append("tmp_disk_peak_mb: cross-platform temp disk polling unavailable")
        disk_peak_value: float | None = None
        disk_peak_out_value: float | None = None
        disk_peak_cache_value: float | None = None
    else:
        disk_peak_out = max(disk_peak_out, _dir_bytes(run_out) / (1024 * 1024))
        disk_peak_cache = max(disk_peak_cache, _dir_bytes(run_cache) / (1024 * 1024))
        disk_peak = max(disk_peak, disk_peak_out + disk_peak_cache)
        disk_peak_value = round(disk_peak, 6) if disk_peak > 0 else None
        disk_peak_out_value = round(disk_peak_out, 6) if disk_peak > 0 else None
        disk_peak_cache_value = round(disk_peak_cache, 6) if disk_peak > 0 else None
        if disk_peak_value is None:
            unmeasured.append("tmp_disk_peak_mb: no filesystem peak was sampled")
        unmeasured.append(
            "tmp_disk_peak_mb: OS temp staging outside run output/cache is excluded"
        )
    total_wall = round(time.monotonic() - total_start, 6)
    frames = synthetic["frames"]
    fps = synthetic["fps"]
    duration_seconds = frames / fps
    output_sha = _sha256(build_out) if build_out.is_file() else None
    cache_bytes = _dir_bytes(run_cache)
    end_free = _free_bytes(out_root)
    build_stages: dict[str, Any] | None = None
    journal_path = receipt.get("journal") if isinstance(receipt, dict) else None
    if journal_path:
        try:
            events = [
                json.loads(line)
                for line in Path(journal_path).read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            first = next((e for e in events if e.get("task") == "build"), None)
            final_start = next(
                (e for e in events if e.get("task") == "final" and e.get("state") == "started"),
                None,
            )
            last = next((e for e in reversed(events) if e.get("state") == "delivered"), None)
            if first and last:
                start_elapsed = _parse_seconds(first.get("elapsed"))
                final_elapsed = _parse_seconds(
                    final_start.get("elapsed") if final_start else last.get("elapsed")
                )
                delivered_elapsed = _parse_seconds(last.get("elapsed"))
                build_stages = {
                    "shots_and_prep_s": round(max(0.0, final_elapsed - start_elapsed), 6),
                    "final_assemble_mux_s": round(
                        max(0.0, delivered_elapsed - final_elapsed), 6
                    ),
                    "events": len(events),
                }
        except (OSError, ValueError, TypeError):
            build_stages = None
    if contention_true:
        contention_value = "true"
    elif contention_unknown:
        contention_value = "unknown"
    else:
        contention_value = "false"
    max_ext_media = sum(v for k, v in max_ext_counts.items() if "ffmpeg" in k or "ffprobe" in k)
    max_ext_python = sum(v for k, v in max_ext_counts.items() if "python" in k)
    result: dict[str, Any] = {
        "run_name": child,
        "tier": tier,
        "resolution": f"{synthetic['width']}x{synthetic['height']}",
        "width": synthetic["width"],
        "height": synthetic["height"],
        "fps": fps,
        "frames": frames,
        "duration_s": duration_seconds,
        "shots": synthetic["shots"],
        "jobs": jobs,
        "seed": seed,
        "repeat": repeat,
        "ffmpeg_version": ffmpeg_version,
        "ffprobe_version": ffprobe_version,
        "python_version": platform.python_version(),
        "encoder": "libx264",
        "source_input_provenance": synthetic["source_input_provenance"],
        "source_sha256": synthetic["source_sha256"],
        "audio_sha256": synthetic["audio_sha256"],
        "start_free_disk_bytes": start_free,
        "end_free_disk_bytes": end_free,
        "setup_s": phases["setup_s"],
        "build_s": phases["build_s"],
        "verify_s": phases["verify_s"],
        "inspect_s": phases["inspect_s"],
        "total_wall_s": total_wall,
        "rtf": _safe_number(total_wall / duration_seconds),
        "build_rtf": _safe_number(phases["build_s"] / duration_seconds)
        if isinstance(phases["build_s"], (int, float)) else None,
        "rss_peak_mb": _safe_number(rss_peak) if isinstance(rss_peak, (int, float)) else None,
        "tmp_disk_peak_mb": disk_peak_value,
        "tmp_disk_peak_out_mb": disk_peak_out_value,
        "tmp_disk_peak_cache_mb": disk_peak_cache_value,
        "tmp_disk_peak_scope": "regular files under run output and cache; OS temp staging excluded",
        "cache_bytes": cache_bytes,
        "output_bytes": build_out.stat().st_size if build_out.is_file() else None,
        "output_sha256": output_sha,
        "output_path": str(build_out),
        "cache_path": str(run_cache),
        "build_seconds_step": receipt.get("seconds") if isinstance(receipt, dict) else None,
        "build_stages_s": build_stages,
        "build_shots": receipt.get("shots") if isinstance(receipt, dict) else None,
        "build_warnings": receipt.get("warnings", []) if isinstance(receipt, dict) else [],
        "inspect_sha256": inspect_result.get("sha256") if isinstance(inspect_result, dict) else None,
        "contention": contention_value,
        "contention_detail": {
            "pre_run_probe": clean_before,
            "pre_cpu_busy_pct": pre_cpu_busy_pct,
            "max_external_counts": max_ext_counts if pre_ext_counts is not None else None,
            "max_external_media_count": max_ext_media if pre_ext_counts is not None else None,
            "max_external_python_count": max_ext_python if pre_ext_counts is not None else None,
        },
        "unmeasured": sorted(set(unmeasured)),
        "warnings": warnings,
        "commands": argv_log,
    }
    return result


def _consistency(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_config: dict[tuple[str, int, int], list[str]] = {}
    for row in rows:
        digest = row.get("output_sha256")
        if digest:
            by_config.setdefault((row["tier"], row["seed"], row["jobs"]), []).append(digest)
    repeat_flags = []
    hash_comparison: dict[str, list[str]] = {}
    for key, digests in sorted(by_config.items()):
        label = f"tier-{key[0]}_seed-{key[1]}_jobs-{key[2]}"
        hash_comparison[label] = sorted(set(digests))
        if len(digests) > 1:
            repeat_flags.append(len(set(digests)) == 1)
    repeat_match: bool | None = all(repeat_flags) if repeat_flags else None

    by_tier_seed: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in rows:
        by_tier_seed.setdefault((row["tier"], row["seed"]), []).append(row)
    cross_flags = []
    for group in by_tier_seed.values():
        per_job: dict[int, set[str]] = {}
        for row in group:
            digest = row.get("output_sha256")
            if digest:
                per_job.setdefault(row["jobs"], set()).add(digest)
        if len(per_job) > 1:
            all_digests: set[str] = set().union(*per_job.values())
            cross_flags.append(len(all_digests) == 1)
    cross_jobs_match: bool | None = all(cross_flags) if cross_flags else None
    findings: list[str] = []
    if repeat_match is False:
        findings.append("repeat hash mismatch: identical (tier, seed, jobs) repeats produced different output_sha256")
    if cross_jobs_match is False:
        findings.append("cross-jobs hash mismatch: identical (tier, seed) with different jobs produced different output_sha256")
    return {
        "repeat_match": repeat_match,
        "cross_jobs_match": cross_jobs_match,
        "pipeline_consistency": "mismatch" if findings else ("match" if repeat_flags or cross_flags else "single"),
        "hash_comparison": hash_comparison,
        "findings": findings,
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# AVS synthetic benchmark report",
        "",
        f"- Generated: {report.get('finished_at')}",
        f"- Tier: {report.get('tier')} ({report.get('resolution')}) | seeds: {report.get('seeds')} | jobs: {report.get('jobs')} | repeat: {report.get('repeat')}",
        f"- FFmpeg: {report.get('ffmpeg_version')}",
        f"- Python: {report.get('python_version')}",
        f"- Contention: {report.get('contention')}",
        f"- Pipeline consistency: {report.get('pipeline_consistency')}",
        f"- Repeat match: {report.get('repeat_match')} | Cross-jobs match: {report.get('cross_jobs_match')}",
        "",
        "| run | tier | seed | jobs | repeat | frames | build_s | verify_s | inspect_s | total_s | RTF | RSS MB | disk peak MB | cache MB | contention | SHA-256 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for row in report.get("runs", []):
        def fmt(v: Any) -> str:
            return "null" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))

        lines.append(
            "| "
            + " | ".join(
                [
                    row.get("run_name", ""),
                    row.get("tier", ""),
                    str(row.get("seed", "")),
                    str(row.get("jobs", "")),
                    str(row.get("repeat", "")),
                    str(row.get("frames", "")),
                    fmt(row.get("build_s")),
                    fmt(row.get("verify_s")),
                    fmt(row.get("inspect_s")),
                    fmt(row.get("total_wall_s")),
                    fmt(row.get("rtf")),
                    fmt(row.get("rss_peak_mb")),
                    fmt(row.get("tmp_disk_peak_mb")),
                    fmt((row.get("cache_bytes") or 0) / (1024 * 1024) if row.get("cache_bytes") is not None else None),
                    str(row.get("contention")),
                    f"`{row.get('output_sha256')}`" if row.get("output_sha256") else "null",
                ]
            )
            + " |"
        )
    if report.get("findings"):
        lines += ["", "## Findings", ""] + [f"- {item}" for item in report["findings"]]
    if report.get("unmeasured"):
        lines += ["", "## Unmeasured", ""] + [f"- {item}" for item in report["unmeasured"]]
    if report.get("warnings"):
        lines += ["", "## Warnings", ""] + [f"- {item}" for item in report["warnings"]]
    return "\n".join(lines) + "\n"


def run_benchmark(
    *,
    tier: str = "smoke",
    jobs: list[int] | None = None,
    seed: int = 0,
    out: Path,
    cache: Path | None = None,
    repeat: int = 1,
    skip_inspect: bool = False,
    argv: list[str] | None = None,
) -> dict[str, Any]:
    """Run a benchmark and exclusively write report JSON/Markdown into a fresh out dir."""
    jobs = [1] if jobs is None else list(jobs)
    _validate_args(tier=tier, jobs=jobs, seed=seed, repeat=repeat, out=Path(out), cache=cache)
    ffmpeg_version = _version_line("ffmpeg")
    ffprobe_version = _version_line("ffprobe")
    bench_argv = [sys.executable, "-B", "-m", "avs.bench", *([str(x) for x in argv] if argv is not None else [str(x) for x in sys.argv[1:]])]
    out_root = Path(out).resolve()
    if cache is None:
        cache_root = (Path.cwd() / "cache" / "okr01" / "bench" / out_root.name).resolve()
    else:
        cache_root = Path(cache).resolve()
    if out_root == cache_root or out_root.is_relative_to(cache_root) or cache_root.is_relative_to(out_root):
        raise ValueError("output and cache directories must not be equal or contain each other")
    if os.path.lexists(out_root) or os.path.lexists(cache_root):
        raise FileExistsError("refusing to overwrite an existing output or cache directory")
    # Validate all deterministic child paths before writing anything.
    for jobs_value in jobs:
        for rep in range(1, repeat + 1):
            name = _child_name(tier, seed, jobs_value, rep)
            if os.path.lexists(out_root / name) or os.path.lexists(cache_root / name):
                raise FileExistsError(f"refusing to overwrite existing child run: {name}")
    out_root.mkdir(parents=True, exist_ok=False)
    cache_root.mkdir(parents=True, exist_ok=False)
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rows: list[dict[str, Any]] = []
    try:
        for jobs_value in jobs:
            for rep in range(1, repeat + 1):
                rows.append(
                    _measure_run(
                        out_root=out_root,
                        cache_root=cache_root,
                        tier=tier,
                        seed=seed,
                        jobs=jobs_value,
                        repeat=rep,
                        skip_inspect=skip_inspect,
                        ffmpeg_version=ffmpeg_version,
                        ffprobe_version=ffprobe_version,
                        bench_argv=bench_argv,
                    )
                )
        consistency = _consistency(rows)
        unmeasured = sorted({item for row in rows for item in row.get("unmeasured", [])})
        warnings = sorted({item for row in rows for item in row.get("warnings", [])})
        spec = TIERS[tier]
        report: dict[str, Any] = {
            "schema": "avs-bench-v1",
            "started_at": started_at,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "tier": tier,
            "tier_spec": spec,
            "resolution": f"{spec['width']}x{spec['height']}",
            "seeds": [seed],
            "seed": seed,
            "jobs": jobs,
            "repeat": repeat,
            "skip_inspect": bool(skip_inspect),
            "ffmpeg_version": ffmpeg_version,
            "ffprobe_version": ffprobe_version,
            "python_version": rows[0]["python_version"] if rows else platform.python_version(),
            "encoder": "libx264",
            "machine": _machine_info(),
            "argv": bench_argv,
            "out_dir": str(out_root),
            "cache_dir": str(cache_root),
            "runs": rows,
            **consistency,
            "findings": consistency["findings"],
            "unmeasured": unmeasured,
            "warnings": warnings,
            "contention": "true" if any(row.get("contention") == "true" for row in rows)
            else ("unknown" if any(row.get("contention") == "unknown" for row in rows) else "false"),
            "exit_policy": "exit 0 after reporting; hash mismatches are recorded as pipeline_consistency findings",
        }
        json_path = out_root / "bench_report.json"
        md_path = out_root / "bench_report.md"
        with json_path.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        with md_path.open("x", encoding="utf-8") as stream:
            stream.write(_markdown(report))
        return report
    except Exception:  # noqa: TRY203 - fresh roots are intentionally left for audit
        # Never overwrite any existing output; the fresh root remains for audit.
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--tier", default="smoke", choices=sorted(TIERS))
    parser.add_argument("--jobs", nargs="+", type=int, default=[1], help="one or more of 1 2 4")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--skip-inspect", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run_benchmark(
            tier=args.tier,
            jobs=args.jobs,
            seed=args.seed,
            out=args.out,
            cache=args.cache,
            repeat=args.repeat,
            skip_inspect=args.skip_inspect,
            argv=argv,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"avs.bench failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "out": report["out_dir"],
                "cache": report["cache_dir"],
                "pipeline_consistency": report["pipeline_consistency"],
                "repeat_match": report["repeat_match"],
                "cross_jobs_match": report["cross_jobs_match"],
                "runs": len(report["runs"]),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
