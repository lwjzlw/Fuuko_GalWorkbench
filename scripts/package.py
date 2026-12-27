"""Build a Windows x64 ZIP from one committed source tree and the six desktop host files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
HOST = (
    "GalWorkbench.exe", "GalWorkbench.exe.config",
    "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll", "WebView2-LICENSE.txt",
)
REQUIRED = {"Start.cmd", "code/gal-cli.cmd", "code/gal_cli.py", "code/gal_app.py", "requirements.txt",
            "workbench.json", "README.md", "LICENSE", "code/desktop_host/GalWorkbench.exe.config"}
RESERVED = re.compile(r"(?i)^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)")
PRIVATE = {"agent_records", "work", "tmp", ".venv", "__pycache__", "resources", "game_analysis",
           "host", "dist", "release", ".git"}


def git(*args: str, stdin: bytes = b"") -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], input=stdin, check=True,
                          stdout=subprocess.PIPE).stdout


def source_tree() -> tuple[str, dict[str, bytes]]:
    """Read blobs by object ID. Ignore staged, untracked and modified working files."""
    if Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != ROOT:
        raise ValueError("Run the packager from the root project's own Git checkout.")
    commit = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    entries = []
    names = set()
    for spec in git("ls-tree", "-rz", commit).split(b"\0"):
        if not spec:
            continue
        metadata, raw = spec.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        name = raw.decode("utf-8")
        parts = name.split("/")
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise ValueError(f"Unexpected link or submodule: {name}")
        if (any(not p or p.endswith((" ", ".")) or RESERVED.match(p) or p.casefold() == ".git" for p in parts)
                or re.search(r'[<>:"\\|?*\x00-\x1f]', name) or name.casefold() in names):
            raise ValueError(f"Nonportable Windows path: {name}")
        if (parts[0].casefold() in PRIVATE or name.casefold().endswith((
                ".sqlite", ".sqlite3", ".db", ".log", ".pyc", ".pyo", ".pem", ".key", ".sav",
                ".exe", ".dll", ".zip", ".nupkg")) or parts[-1].casefold() in {".env", "local_settings.json"}):
            raise ValueError(f"Check release contents: {name}")
        names.add(name.casefold())
        entries.append((name, oid))
    data = git("cat-file", "--batch", stdin=b"".join(oid + b"\n" for _, oid in entries))
    cursor, files = 0, {}
    for name, oid in entries:
        end = data.index(b"\n", cursor)
        actual, kind, size = data[cursor:end].split()
        cursor, end = end + 1, end + 1 + int(size)
        if actual != oid or kind != b"blob" or data[end:end+1] != b"\n":
            raise ValueError(f"Could not verify Git blob: {name}")
        blob = data[cursor:end]
        if name.lower().endswith((".cmd", ".bat")):
            blob = blob.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        files[name] = blob
        cursor = end + 1
    if REQUIRED - files.keys():
        raise ValueError(f"Missing tracked release files: {sorted(REQUIRED - files.keys())}")
    return commit, files


def package(out: Path) -> tuple[Path, Path]:
    commit, files = source_tree()
    manifest = json.loads(files["workbench.json"])
    version = str(manifest.get("version", ""))
    if manifest.get("id") != "gal" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Unexpected workbench id or version.")
    for name in HOST:
        path = ROOT / "host" / name
        if not path.is_file() or path.resolve() != path or not path.stat().st_size:
            raise ValueError(f"Missing or linked host file {name}. Build code/desktop_host/build.ps1 first.")
        files["host/" + name] = path.read_bytes()
    def canonical(content: bytes) -> bytes:
        return content.replace(b"\r\n", b"\n").rstrip()
    if canonical(files["host/GalWorkbench.exe.config"]) != canonical(files["code/desktop_host/GalWorkbench.exe.config"]):
        raise ValueError("Desktop runtime configuration does not match HEAD.")

    out.mkdir(parents=True, exist_ok=True)
    target = out / f"GalWorkbench-{version}.zip"
    checksum = target.with_suffix(".zip.sha256")
    if target.exists() or checksum.exists():
        raise FileExistsError("Choose a clean output directory to preserve previous builds.")
    with ZipFile(target, "x") as archive:
        for name, raw in sorted(files.items()):
            entry = ZipInfo("GalWorkbench/" + name)
            entry.create_system = 0  # Windows, ordinary files
            entry.external_attr = 0x20
            archive.writestr(entry, raw, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(target) as archive:
        if len(archive.infolist()) != len(files) or any(
                archive.read("GalWorkbench/" + n) != b for n, b in files.items()):
            raise ValueError("Archive verification failed.")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    with checksum.open("xb") as stream:
        stream.write(f"{digest}  {target.name}\n".encode("ascii"))
    print(f"{target}  {len(files)} files  commit {commit}  SHA256 {digest}")
    return target, checksum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="Destination folder (default: dist/)")
    package(parser.parse_args().output.resolve())


if __name__ == "__main__":
    main()
