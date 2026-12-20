"""Bounded local launcher for trusted, explicitly selected production tools."""

import os
import re
import subprocess
from pathlib import Path

BLENDER = ["-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1"]


def launch(command, *args, timeout=300):
    env = dict(os.environ, CI="1", DO_NOT_TRACK="1", HF_NO_BROWSER="1",
               HYPERFRAMES_NO_TELEMETRY="1", HYPERFRAMES_NO_AUTO_INSTALL="1",
               HYPERFRAMES_NO_UPDATE_CHECK="1", HYPERFRAMES_NO_ORPHAN_CLEANUP="1",
               HYPERFRAMES_NO_PREVIEW_DISCOVERY="1")
    if os.name == "nt":
        system = Path(env.setdefault("SystemRoot", r"C:\Windows")) / "System32"
        env.update(ComSpec=str(system / "cmd.exe"), PATHEXT=".COM;.EXE;.BAT;.CMD",
                   PATH=str(system) + os.pathsep + env.get("PATH", ""))
    result = subprocess.run(
        [*command, *args], env=env, shell=False, check=False, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    log = result.stdout.decode("utf-8", "replace")
    if result.returncode:
        raise ValueError(f"{command} exited {result.returncode}: {log[-1500:]}")
    return log


def version(command):
    log = launch(command, "--version", timeout=60)
    match = re.search(r"\b\d+\.\d+(?:\.\d+)?\b", log)
    if not match:
        raise ValueError(f"unknown tool version: {log[:300]}")
    return match.group()
