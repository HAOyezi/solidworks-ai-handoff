"""Build and register only the dedicated SolidWorks pen add-in."""

import argparse
import ctypes
import os
from pathlib import Path
import re
from urllib.parse import urlparse
from urllib.request import url2pathname
import shutil
import subprocess
import winreg


ROOT = Path(__file__).resolve().parent
FRAMEWORK = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
SDK = Path("D:/Program Files/SOLIDWORKS Corp/SOLIDWORKS/api/redist")
DLL = ROOT / "bin/SwPenAddin.1.2.7.dll"
GUID = "{6D2F9B4E-1A78-4C35-8E60-B7D4C9E2F5A3}"
TITLE = "画笔推拉 · 精确距离"
DISCOVERY = "SOFTWARE\\SolidWorks\\Addins\\" + GUID
STARTUP = "Software\\SolidWorks\\AddInsStartup\\" + GUID
CLSID = "SOFTWARE\\Classes\\CLSID\\" + GUID + "\\InprocServer32"


def registry_value(hive, path, name):
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None


def check_registration_owner():
    existing_class = registry_value(winreg.HKEY_LOCAL_MACHINE, CLSID, "Class")
    existing_title = registry_value(winreg.HKEY_LOCAL_MACHINE, DISCOVERY, "Title")
    if existing_class not in (None, "SwPen.Addin") or existing_title not in (None, TITLE):
        raise RuntimeError("The add-in GUID is registered to another component; refusing to overwrite it")
    codebase = registry_value(winreg.HKEY_LOCAL_MACHINE, CLSID, "CodeBase")
    if codebase is None:
        return None
    uri = urlparse(codebase)
    registered = Path(url2pathname(uri.path)).resolve()
    if (uri.scheme != "file" or uri.netloc not in ("", "localhost")
            or registered.parent != DLL.parent.resolve()
            or not re.fullmatch(r"SwPenAddin(?:\.\d+\.\d+\.\d+)?\.dll", registered.name, re.IGNORECASE)):
        raise RuntimeError("This add-in is registered from another directory; uninstall that copy first")
    return registered


def build():
    destination = DLL.parent
    destination.mkdir(exist_ok=True)
    references = [SDK / "SolidWorks.Interop.sldworks.dll", SDK / "SolidWorks.Interop.swpublished.dll",
                  FRAMEWORK / "System.dll", FRAMEWORK / "System.Core.dll", FRAMEWORK / "System.Drawing.dll",
                  FRAMEWORK / "System.Windows.Forms.dll", FRAMEWORK / "System.Web.Extensions.dll"]
    command = [str(FRAMEWORK / "csc.exe"), "/nologo", "/target:library", "/platform:x64", "/optimize+", "/debug:pdbonly",
               "/out:" + str(DLL)] + ["/reference:" + str(path) for path in references]
    subprocess.run(command + [str(ROOT / name) for name in
                              ("Addin.cs", "PenTaskPane.cs", "PenContextBar.cs", "PenContextController.cs")], check=True)
    for name in ("SolidWorks.Interop.sldworks.dll", "SolidWorks.Interop.swpublished.dll"):
        shutil.copy2(SDK / name, destination / name)
    print("Built " + str(DLL))


def install():
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError("Installation requires an administrator terminal for SolidWorks add-in registration")
    if not DLL.is_file():
        raise FileNotFoundError("Build the add-in before installing")
    registered = check_registration_owner()
    if registered is not None and registered != DLL.resolve():
        subprocess.run([str(FRAMEWORK / "RegAsm.exe"), str(registered), "/nologo", "/unregister"], check=True)
    subprocess.run([str(FRAMEWORK / "RegAsm.exe"), str(DLL), "/nologo", "/codebase"], check=True)
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, DISCOVERY, 0,
                           winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_DWORD, 0)
        winreg.SetValueEx(key, "Title", 0, winreg.REG_SZ, TITLE)
        winreg.SetValueEx(key, "Description", 0, winreg.REG_SZ, "原生平面推拉、精确距离与几何实测")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, STARTUP, 0,
                           winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_DWORD, 1)
    print("Registered SwPen.Addin and enabled startup for the current user; no SolidWorks documents touched")


def uninstall():
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError("Uninstall requires an administrator terminal")
    registered = check_registration_owner() or DLL
    subprocess.run([str(FRAMEWORK / "RegAsm.exe"), str(registered), "/nologo", "/unregister"], check=True)
    for hive, path in ((winreg.HKEY_CURRENT_USER, STARTUP), (winreg.HKEY_LOCAL_MACHINE, DISCOVERY)):
        try:
            winreg.DeleteKeyEx(hive, path, winreg.KEY_WOW64_64KEY, 0)
        except FileNotFoundError:
            pass
    print("Removed only SwPen.Addin registration; source files and CAD documents were retained")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("build", "install", "uninstall"))
    args = parser.parse_args()
    {"build": build, "install": install, "uninstall": uninstall}[args.action]()


if __name__ == "__main__":
    main()
