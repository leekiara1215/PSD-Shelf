"""Find the registered Photoshop executable or an installation in Adobe's default folders."""

import ctypes
import os
import re
import subprocess
import sys
import winreg
from pathlib import Path

PHOTOSHOP_EXE = "Photoshop.exe"
APP_PATH = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{PHOTOSHOP_EXE}"


def photoshop_in_folder(folder):
    directory = Path(folder)
    executable = directory / PHOTOSHOP_EXE
    return executable if directory.is_absolute() and executable.is_file() else None


def detect_photoshop():
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, APP_PATH, 0, winreg.KEY_READ | view) as key:
                    value, _ = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            if isinstance(value, str):
                candidate = Path(os.path.expandvars(value.strip().strip('"')))
                if candidate.name.casefold() == PHOTOSHOP_EXE.casefold():
                    executable = photoshop_in_folder(candidate.parent)
                    if executable:
                        return executable

    roots = dict.fromkeys(os.environ.get(name) for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"))
    candidates = []
    for root in filter(None, roots):
        for folder in (Path(root) / "Adobe").glob("Adobe Photoshop*"):
            executable = photoshop_in_folder(folder)
            if executable:
                candidates.append(executable)
    return max(candidates, key=_installation_priority, default=None)


def _installation_priority(executable):
    name = executable.parent.name.casefold()
    return "beta" not in name, tuple(int(number) for number in re.findall(r"\d+", name))


def launch_photoshop(executable, source):
    # A frozen PSD Shelf gives its DLL directory to child processes by default.
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        subprocess.Popen([str(executable), str(source)], cwd=executable.parent)
    finally:
        if bundle:
            ctypes.windll.kernel32.SetDllDirectoryW(str(bundle))
