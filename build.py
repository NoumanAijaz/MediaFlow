"""
MediaFlow Build Script
Run this to compile mediaflow.py into a standalone .exe
Usage: python build.py [--onedir | --onefile]   (or: venv\\Scripts\\python.exe build.py --onedir)

NOTE: The build MUST run inside the project venv — PyInstaller can only bundle
packages that are importable by the interpreter running the analysis. Building
with a bare system Python silently produces an exe missing cv2/PyQt6 extras.
"""

import argparse
import shutil
import subprocess
import sys
import os
import tempfile
from contextlib import nullcontext

# Modules mediaflow.py imports at top level — all must be present at build time
REQUIRED_MODULES = ["cv2", "numpy", "PyQt6", "PyQt6.QtMultimedia"]
OPTIONAL_MODULES = ["mutagen"]  # lazy-imported fallbacks in the app


def find_build_python(script_dir):
    """Return the interpreter that should run PyInstaller."""
    # 1. If we're already inside the venv, use it
    if sys.executable and os.path.normcase(sys.executable).startswith(os.path.normcase(os.path.join(script_dir, "venv", ""))):
        return [sys.executable]
    # 2. Otherwise prefer the project venv explicitly
    venv_python = os.path.join(script_dir, "venv", "Scripts", "python.exe")
    if os.path.exists(venv_python):
        print(f"[INFO] Using project venv interpreter: {venv_python}")
        return [venv_python]
    # 3. Fall back to whatever python invoked us
    return [sys.executable]


def packaging_environment(python_exe):
    env = os.environ.copy()
    if os.name == "nt":
        # Qt uses Windows' ICU ABI. Searching unrelated development tools on
        # PATH can bundle a different icuuc.dll and prevent QtWidgets loading.
        # PyInstaller discovers wheel DLLs via its package hooks.
        windows = os.environ["SystemRoot"]
        env["PATH"] = os.pathsep.join((
            os.path.dirname(os.path.abspath(python_exe)),
            os.path.join(windows, "System32"),
            windows,
        ))
    return env


def preflight_check(cmd_prefix):
    """Fail fast with a clear error if a hard dependency can't be imported."""
    code = (
        "import importlib, sys\n"
        f"required = {REQUIRED_MODULES!r}\n"
        "missing = []\n"
        "for m in required:\n"
        "    try: importlib.import_module(m)\n"
        "    except ImportError: missing.append(m)\n"
        "if missing:\n"
        "    print('MISSING:' + ','.join(missing)); sys.exit(1)\n"
        "print('deps OK')\n"
    )
    result = subprocess.run(cmd_prefix + ["-c", code], capture_output=True, text=True)
    output = (result.stdout or "").strip()
    print(f"[PREFLIGHT] {output or result.stderr.strip()}")
    if result.returncode != 0:
        print("\n" + "=" * 50)
        print("  [ABORTED] Required packages missing in the build environment.")
        print("  Install them into the venv and retry:")
        print("      venv\\Scripts\\python.exe -m pip install -r requirements.txt")
        print("=" * 50)
        sys.exit(1)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Build MediaFlow into a Windows executable via PyInstaller."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--onedir",
        action="store_true",
        help="Bundle into dist/MediaFlow/ directory (much faster startup: no temp extraction per launch).",
    )
    mode.add_argument(
        "--onefile",
        action="store_true",
        help="Bundle into a single dist/MediaFlow.exe file (default; slower startup due to temp extraction).",
    )
    return parser.parse_args([] if argv is None else argv)


def ensure_output_unlocked(script_dir, *, onedir=False):
    """Abort early if the previous MediaFlow.exe is locked by a running instance.

    PyInstaller only fails on this at the very END of a ~90s build
    (PermissionError removing the old exe), which is confusing. Detect it up
    front — the usual culprit is a still-running MediaFlow.exe (e.g. an error
    dialog left open from a previous broken build).
    """
    exe_path = (
        os.path.join(script_dir, "dist", "MediaFlow", "MediaFlow.exe")
        if onedir
        else os.path.join(script_dir, "dist", "MediaFlow.exe")
    )
    if not os.path.exists(exe_path):
        return
    try:
        with open(exe_path, "r+b"):
            pass
    except OSError:
        running = ""
        try:
            running = subprocess.run(["tasklist", "/FI", "IMAGENAME eq MediaFlow.exe"],
                                     capture_output=True, text=True).stdout or ""
        except Exception:
            pass
        pids = [parts[1] for line in running.splitlines()
                if (parts := line.split()) and len(parts) > 1 and parts[0].lower() == "mediaflow.exe"]
        print("\n" + "=" * 50)
        print("  [ABORTED] dist\\MediaFlow.exe is locked and cannot be replaced.")
        if pids:
            print(f"  Running MediaFlow.exe processes found: {', '.join(pids)}")
            print("  Close the app / its error dialogs, or run:")
            print("      taskkill /F /IM MediaFlow.exe")
        else:
            print("  No visible process found — antivirus may be scanning it.")
            print("  Wait a few seconds and try again.")
        print("=" * 50)
        sys.exit(1)


def ensure_smtc_dll(script_dir):
    """Locate (or build) mediaflow_smtc.dll for Windows media-key support.

    Returns the DLL path if available, else None. The bridge is optional: a
    missing DLL simply disables media keys / the system overlay, so this never
    aborts the build.
    """
    if os.name != "nt":
        return None

    dll_name = "mediaflow_smtc.dll"
    candidates = [
        os.path.join(script_dir, dll_name),
        os.path.join(script_dir, "mediaflow-smtc", "target", "release", dll_name),
        os.path.join(script_dir, "mediaflow-smtc", "target", "debug", dll_name),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c

    # Not prebuilt — try to compile it with cargo if available.
    manifest = os.path.join(script_dir, "mediaflow-smtc", "Cargo.toml")
    if not os.path.isfile(manifest):
        print("[INFO] No mediaflow-smtc crate found; skipping SMTC bridge.")
        return None

    import shutil
    cargo = shutil.which("cargo")
    if not cargo:
        print("[INFO] cargo not found on PATH; building without Windows media-key support.")
        return None

    print("[INFO] Building SMTC media-key bridge with cargo (release)...")
    try:
        result = subprocess.run(
            [cargo, "build", "--release", "--manifest-path", manifest],
            cwd=script_dir, capture_output=True, text=True,
        )
    except Exception as exc:
        print(f"[WARN] SMTC bridge build failed to start: {exc}")
        return None

    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-5:]
        print("[WARN] SMTC bridge cargo build failed; continuing without media keys.")
        for line in tail:
            print(f"       {line}")
        return None

    built = os.path.join(script_dir, "mediaflow-smtc", "target", "release", dll_name)
    if os.path.isfile(built):
        print(f"[INFO] SMTC bridge built: {built}")
        return built

    print("[WARN] SMTC bridge build reported success but DLL is missing; skipping.")
    return None


def main(argv=None):
    args = parse_args(argv)
    onedir = bool(args.onedir)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    cmd_prefix = find_build_python(script_dir)

    # Verify the interpreter that will do the bundling can see every hard dep.
    # This prevents the classic failure mode where the exe builds 'successfully'
    # but dies on launch with ModuleNotFoundError: No module named 'cv2'.
    preflight_check(cmd_prefix)

    # Fail fast if the previous exe is locked instead of failing at the end
    ensure_output_unlocked(script_dir, onedir=onedir)

    rust_binary = None
    rust_candidates = [
        os.path.join(script_dir, "mediaflow-core.exe"),
        os.path.join(script_dir, "mediaflow-core", "target", "release", "mediaflow-core.exe"),
        os.path.join(script_dir, "mediaflow-core", "target", "debug", "mediaflow-core.exe"),
    ]
    for c in rust_candidates:
        if os.path.isfile(c):
            rust_binary = c
            break

    # ── Windows SMTC bridge DLL (media keys + system media overlay) ──
    smtc_dll = ensure_smtc_dll(script_dir)

    cmd = cmd_prefix + [
        "-m", "PyInstaller",
        "--onedir" if onedir else "--onefile",
        "--noconfirm",
        "--windowed",
        "--name", "MediaFlow",
        "--add-data", f"logo.png{os.pathsep}.",
        "--add-data", f"logo.ico{os.pathsep}.",
        "--add-data", f"assets/library-cover.jpg{os.pathsep}assets",
        "--icon", "logo.ico",
        "--hidden-import", "cv2",
        "--hidden-import", "numpy",
        "--exclude-module", "PyQt6.QtWebEngineWidgets",
        "--exclude-module", "PyQt6.QtWebEngineCore",
        "--exclude-module", "PyQt6.QtWebEngine",
    ]
    if rust_binary:
        print(f"[INFO] Bundling Rust core engine: {rust_binary}")
        cmd.extend(["--add-binary", f"{rust_binary}{os.pathsep}."])
    else:
        print("[INFO] No compiled mediaflow-core.exe found; building with native Python fallback only.")

    if smtc_dll:
        print(f"[INFO] Bundling SMTC media-key bridge: {smtc_dll}")
        cmd.extend(["--add-binary", f"{smtc_dll}{os.pathsep}."])
    else:
        print("[INFO] No mediaflow_smtc.dll available; building without Windows media-key support.")

    cmd.append(os.path.join(script_dir, "mediaflow.py"))

    print("=" * 50)
    print("  MediaFlow — Building .exe")
    print("=" * 50)
    dist_dir = os.path.join(script_dir, "dist")
    os.makedirs(dist_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist_dir) if os.name == "nt" else nullcontext() as staging:
        if staging:
            cmd.extend(["--distpath", staging])
        print(f"\nCommand: {' '.join(cmd)}\n")
        result = subprocess.run(cmd, cwd=script_dir, env=packaging_environment(cmd_prefix[0]))
        if staging and result.returncode == 0:
            if onedir:
                target_dir = os.path.join(dist_dir, "MediaFlow")
                staged_dir = os.path.join(staging, "MediaFlow")
                backup_dir = os.path.join(dist_dir, "MediaFlow.old")
                if os.path.exists(backup_dir):
                    shutil.rmtree(backup_dir, ignore_errors=True)
                moved_old = False
                try:
                    if os.path.exists(target_dir):
                        os.replace(target_dir, backup_dir)
                        moved_old = True
                    os.replace(staged_dir, target_dir)
                except Exception:
                    if moved_old and not os.path.exists(target_dir) and os.path.exists(backup_dir):
                        os.replace(backup_dir, target_dir)
                    raise
                else:
                    if moved_old:
                        shutil.rmtree(backup_dir, ignore_errors=True)
            else:
                os.replace(os.path.join(staging, "MediaFlow.exe"), os.path.join(dist_dir, "MediaFlow.exe"))

    if result.returncode == 0:
        exe_path = (
            os.path.join(script_dir, "dist", "MediaFlow", "MediaFlow.exe")
            if onedir
            else os.path.join(script_dir, "dist", "MediaFlow.exe")
        )
        print("\n" + "=" * 50)
        print("  [SUCCESS] Build successful!")
        print(f"  Output: {exe_path}")
        if not onedir:
            print("  Tip: Use `python build.py --onedir` for much faster app startup.")
        print("=" * 50)
    else:
        print("\n  [FAILED] Build failed.")
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
