#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


PYTHON = sys.executable
CODE_DIR = Path(__file__).resolve().parent
TOOLS_DIR = CODE_DIR.parent
GALTEST_DIR = TOOLS_DIR / "GALtest"
GALTEST_TOOLS_DIR = GALTEST_DIR / "tools"
ANALYSIS_ROOT = TOOLS_DIR / "game_analysis" / "g00"

DEFAULT_G00_VIEWER = TOOLS_DIR / "external" / "G00View_en.exe"
DEFAULT_G00LIB = TOOLS_DIR / "external" / "G00lib.exe"
DEFAULT_GARBRO = TOOLS_DIR / "external" / "GARbro.GUI.exe"


@dataclass
class CommandResult:
    label: str
    args: list[str]
    returncode: int
    stdout: str
    stderr: str


def prompt(message: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default not in (None, "") else ""
    try:
        value = input(f"{message}{suffix}: ").strip()
    except EOFError:
        return ""
    return default if value == "" and default is not None else value


def pause() -> None:
    try:
        input("\n按回车返回 G00 工具菜单...")
    except EOFError:
        pass


def safe_slug(value: str) -> str:
    text = value.strip().replace("\\", "/")
    text = re.sub(r"[<>:\"/\\|?*\x00-\x1f]+", "_", text)
    text = re.sub(r"\s+", " ", text).strip(" ._")
    if not text:
        text = "game"
    digest = hashlib.sha1(value.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{text[:64]}_{digest}"


def game_dir(root: str, rel_path: str) -> Path:
    root_path = Path(root)
    if Path(rel_path).is_absolute():
        return Path(rel_path)
    return root_path / Path(rel_path)


def analysis_dir(display_name: str, rel_path: str) -> Path:
    return ANALYSIS_ROOT / safe_slug(display_name or rel_path)


def relative_to_game(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except (OSError, ValueError):
        return str(path)


def discover_g00_files(base: Path, limit: int = 400) -> list[Path]:
    if not base.exists() or not base.is_dir():
        return []
    result: list[Path] = []
    for path in base.rglob("*.g00"):
        if path.is_file():
            result.append(path)
            if len(result) >= limit:
                break
    return sorted(result, key=lambda item: (len(item.parts), item.name.casefold(), str(item).casefold()))


def choose_path(paths: list[Path], title: str) -> Path | None:
    if not paths:
        print(f"没有找到可用的 {title}。")
        return None
    print()
    print(title)
    print("=" * 28)
    for index, path in enumerate(paths[:80], start=1):
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        print(f"{index:>2}. {path} ({size:,} bytes)")
    if len(paths) > 80:
        print(f"... 还有 {len(paths) - 80} 个候选，命令行可用 --g00-path 指定。")
    while True:
        choice = prompt("选择序号，Q 返回", "1").casefold()
        if choice in {"q", "quit", "cancel"}:
            return None
        if choice.isdigit() and 1 <= int(choice) <= min(len(paths), 80):
            return paths[int(choice) - 1]
        print("请输入列表里的序号，或 Q。")


def run_python_tool(label: str, script_name: str, args: list[str], cwd: Path | None = None) -> CommandResult:
    script = GALTEST_TOOLS_DIR / script_name
    cmd = [PYTHON, str(script), *args]
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    completed = subprocess.run(
        cmd,
        cwd=str(cwd or GALTEST_DIR),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    return CommandResult(label, cmd, completed.returncode, completed.stdout, completed.stderr)


def write_command_result(path: Path, title: str, results: list[CommandResult], intro: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# {title}", "", f"- Generated: `{datetime.now().isoformat(timespec='seconds')}`", "", *intro]
    for result in results:
        lines.extend(
            [
                "",
                f"## {result.label}",
                "",
                "```powershell",
                " ".join(str(part) for part in result.args),
                "```",
                "",
                f"- exit: `{result.returncode}`",
            ]
        )
        if result.stdout:
            lines.extend(["", "### stdout", "", "```text", result.stdout.rstrip(), "```"])
        if result.stderr:
            lines.extend(["", "### stderr", "", "```text", result.stderr.rstrip(), "```"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def game_intro(args: argparse.Namespace, base: Path, out_dir: Path) -> list[str]:
    return [
        f"- Game: `{args.display_name or args.game_path}`",
        f"- Engine: `{args.engine or '-'}`",
        f"- Directory: `{base}`",
        f"- Analysis directory: `{out_dir}`",
    ]


def verify_tools(args: argparse.Namespace) -> Path:
    base = game_dir(args.game_root, args.game_path)
    out_dir = analysis_dir(args.display_name, args.game_path)
    g00s = discover_g00_files(base, args.scan_limit)
    viewer = Path(args.viewer)
    converter = Path(args.converter)
    garbro = Path(args.garbro)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = out_dir / "g00_verify.md"
    rows = [
        ["game_dir_exists", str(base.exists())],
        ["g00_count", str(len(g00s))],
        ["python_decoder", str((GALTEST_TOOLS_DIR / "g00_tool.py").exists())],
        ["G00View_en.exe", str(viewer.exists()), str(viewer)],
        ["G00lib.exe", str(converter.exists()), str(converter)],
        ["GARbro.GUI.exe", str(garbro.exists()), str(garbro)],
    ]
    lines = ["# G00 工具可用性检查", "", f"- Generated: `{datetime.now().isoformat(timespec='seconds')}`", ""]
    lines.extend(["| item | value | path |", "| --- | --- | --- |"])
    for row in rows:
        lines.append("| " + " | ".join(row + [""] * (3 - len(row))) + " |")
    if g00s:
        lines.extend(["", "## G00 candidates", ""])
        lines.extend(f"- `{relative_to_game(path, base)}`" for path in g00s[:40])
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"验证报告: {report}")
    return report


def list_g00(args: argparse.Namespace) -> Path:
    base = game_dir(args.game_root, args.game_path)
    out_dir = analysis_dir(args.display_name, args.game_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    g00s = discover_g00_files(base, args.scan_limit)
    report = out_dir / "g00_files.md"
    csv_path = out_dir / "g00_files.csv"
    lines = [
        "# G00 文件清单",
        "",
        f"- Generated: `{datetime.now().isoformat(timespec='seconds')}`",
        f"- Game: `{args.display_name or args.game_path}`",
        f"- Directory: `{base}`",
        f"- Count: `{len(g00s)}`",
        "",
        "| file | size |",
        "| --- | ---: |",
    ]
    rows = []
    for path in g00s:
        size = path.stat().st_size if path.exists() else 0
        rel = relative_to_game(path, base)
        rows.append({"file": rel, "size": size, "path": str(path)})
        lines.append(f"| `{rel}` | {size} |")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["file", "size", "path"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"G00 清单: {report}")
    print(f"G00 CSV : {csv_path}")
    return report


def resolve_g00_arg(args: argparse.Namespace) -> Path | None:
    base = game_dir(args.game_root, args.game_path)
    configured = str(getattr(args, "g00_path", "") or "").strip()
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            path = base / path
        return path
    return choose_path(discover_g00_files(base, args.scan_limit), "选择 G00 文件")


def inspect_g00(args: argparse.Namespace) -> Path | None:
    base = game_dir(args.game_root, args.game_path)
    out_dir = analysis_dir(args.display_name, args.game_path)
    path = resolve_g00_arg(args)
    if path is None:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_slug(relative_to_game(path, base))
    result = run_python_tool("g00 info", "g00_tool.py", ["info", str(path), "--json"])
    report = out_dir / f"g00_{stem}_info.md"
    write_command_result(report, f"G00 信息 - {path.name}", [result], game_intro(args, base, out_dir))
    print(f"G00 信息: {report}")
    return report


def open_viewer(args: argparse.Namespace) -> Path | None:
    path = resolve_g00_arg(args)
    if path is None:
        return None
    viewer = Path(args.viewer)
    if viewer.exists():
        subprocess.Popen([str(viewer), str(path)], cwd=str(viewer.parent))
        print(f"已用 G00View 打开: {path}")
        return path
    garbro = Path(args.garbro)
    if garbro.exists():
        subprocess.Popen([str(garbro), str(path)], cwd=str(garbro.parent))
        print(f"G00View 不存在，已用 GARbro 打开: {path}")
        return path
    print(f"没有找到 G00View 或 GARbro：{viewer} / {garbro}")
    return None


def open_garbro(args: argparse.Namespace) -> Path | None:
    base = game_dir(args.game_root, args.game_path)
    path = resolve_g00_arg(args) if getattr(args, "g00_path", "") else base
    if path is None:
        return None
    garbro = Path(args.garbro)
    if not garbro.exists():
        print(f"没有找到 GARbro: {garbro}")
        return None
    subprocess.Popen([str(garbro), str(path)], cwd=str(garbro.parent))
    print(f"已用 GARbro 打开: {path}")
    return path


def run_g00lib(source: Path, out_dir: Path, converter: Path, timeout: int) -> CommandResult:
    cmd = [str(converter), str(source), str(out_dir), "/PNG=1", "/UPDATE=1"]
    if not converter.exists():
        return CommandResult("G00lib fallback", cmd, 127, "", f"converter not found: {converter}")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(converter.parent),
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return CommandResult("G00lib fallback", cmd, proc.returncode, stdout or "", stderr or "")
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], text=True, capture_output=True)
            return CommandResult("G00lib fallback", cmd, 124, "", f"timed out after {timeout}s; process tree killed")
    except OSError as exc:
        return CommandResult("G00lib fallback", cmd, 1, "", str(exc))


def convert_g00(args: argparse.Namespace) -> Path | None:
    base = game_dir(args.game_root, args.game_path)
    out_dir = analysis_dir(args.display_name, args.game_path)
    configured = str(getattr(args, "g00_path", "") or "").strip()
    if configured:
        source = Path(configured)
        if not source.is_absolute():
            source = base / source
    elif getattr(args, "all", False):
        source = base
    else:
        chosen = choose_path(discover_g00_files(base, args.scan_limit), "选择要转 PNG 的 G00 文件")
        if chosen is None:
            return None
        source = chosen

    png_dir = Path(getattr(args, "out", "") or "") if getattr(args, "out", "") else out_dir / "png"
    png_dir = png_dir.resolve()
    png_dir.mkdir(parents=True, exist_ok=True)
    resume = getattr(args, "skip_existing", False)
    frames = getattr(args, "all_frames", False)
    prefix = getattr(args, "prefix", "")
    cmd = ["convert", str(source.resolve()), "--out", str(png_dir),
           "--skip-existing" if resume else "--force",
           "--compress-level", str(getattr(args, "compress_level", 9))]
    if frames:
        cmd.append("--all-frames")
    if prefix:
        cmd.append(f"--prefix={prefix}")
    if source.is_dir():
        cmd.extend(["--recursive", "--base", str(source.resolve())])
    if getattr(args, "limit", 0):
        cmd.extend(["--limit", str(args.limit)])
    direct = run_python_tool("direct g00 -> png", "g00_tool.py", cmd)
    results = [direct]

    # A directory fallback would ignore filtering, overwrite existing PNGs and
    # hand unrelated files to the external binary. Only opt-in single files qualify.
    if (direct.returncode and getattr(args, "external_fallback", False)
            and not (resume or frames or prefix) and source.is_file()
            and source.suffix.lower() == ".g00"):
        with source.open("rb") as handle:
            if handle.read(1) in (b"\x00", b"\x01", b"\x02"):
                results.append(run_g00lib(source, png_dir, Path(args.converter), args.timeout))
    pngs = sorted(path for path in png_dir.rglob("*.png") if path.is_file())

    log = out_dir / "g00_convert_log.md"
    intro = [
        *game_intro(args, base, out_dir),
        f"- Source: `{source}`",
        f"- PNG directory: `{png_dir}`",
        f"- PNG files currently found: `{len(pngs)}`",
        f"- 前缀 {prefix or '不限'}，分帧 {'是' if frames else '否'}，续转 {'是' if resume else '否'}。",
        "- 内置转换器支持明文 G00 类型 0、1、2。",
    ]
    write_command_result(log, "G00 转 PNG", results, intro)
    print(f"转换日志: {log}")
    print(f"PNG 输出: {png_dir}")
    print(f"目录内 PNG 总数: {len(pngs)}")
    if results[-1].returncode:
        print(results[-1].stderr.strip(), file=sys.stderr)
        return None
    return log


def command_sheet(args: argparse.Namespace) -> Path:
    base = game_dir(args.game_root, args.game_path)
    out_dir = analysis_dir(args.display_name, args.game_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    g00s = discover_g00_files(base, args.scan_limit)
    sample = g00s[0] if g00s else base / "image.g00"
    report = out_dir / "commands.md"
    lines = [
        "# G00 常用命令",
        "",
        f"- Generated: `{datetime.now().isoformat(timespec='seconds')}`",
        f"- Game: `{args.display_name or args.game_path}`",
        f"- Directory: `{base}`",
        "",
        "先进入工作台目录：",
        "",
        "```powershell",
        f"Set-Location {TOOLS_DIR}",
        "```",
        "",
        "查看头信息：",
        "",
        "```powershell",
        f"py -3 .\\GALtest\\tools\\g00_tool.py info \"{sample}\"",
        "```",
        "",
        "直接转 PNG：",
        "",
        "```powershell",
        f"py -3 .\\GALtest\\tools\\g00_tool.py convert \"{sample}\" --out \"{out_dir / 'png'}\" --force",
        f"py -3 .\\code\\g00_workbench.py --game-root \"{args.game_root}\" --game-path \"{args.game_path}\" --display-name \"{args.display_name}\" convert --g00-path \"{sample}\"",
        "```",
        "",
        "批量转当前游戏目录下的 G00：",
        "",
        "```powershell",
        f"py -3 .\\code\\g00_workbench.py --game-root \"{args.game_root}\" --game-path \"{args.game_path}\" --display-name \"{args.display_name}\" convert --all --limit 50 --skip-existing --all-frames",
        "```",
        "",
        "打开外部查看器：",
        "",
        "```powershell",
        f"& \"{args.viewer}\" \"{sample}\"",
        f"& \"{args.garbro}\" \"{sample.parent}\"",
        "```",
    ]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"命令清单: {report}")
    return report


def run_menu(args: argparse.Namespace) -> int:
    base = game_dir(args.game_root, args.game_path)
    out_dir = analysis_dir(args.display_name, args.game_path)
    while True:
        g00_count = len(discover_g00_files(base, args.scan_limit))
        print()
        print("G00 图片查看/PNG 转换")
        print("=" * 32)
        print(f"目标    : {args.display_name or args.game_path}")
        print(f"目录    : {base}")
        print(f"输出目录: {out_dir}")
        print(f"G00     : {g00_count} 个候选")
        print()
        print("1. 快速验证 G00/GARbro/G00View 工具")
        print("2. 生成 G00 文件清单")
        print("3. 查看一个 G00 的头信息")
        print("4. 用 G00View 打开一个 G00")
        print("5. 转 PNG")
        print("6. 用 GARbro 打开目录/文件")
        print("7. 生成当前游戏命令清单")
        print("Q. 返回")
        choice = prompt("请选择", "1").casefold()
        if choice == "1":
            verify_tools(args)
            pause()
        elif choice == "2":
            list_g00(args)
            pause()
        elif choice == "3":
            inspect_g00(args)
            pause()
        elif choice == "4":
            open_viewer(args)
            pause()
        elif choice == "5":
            convert_g00(args)
            pause()
        elif choice == "6":
            open_garbro(args)
            pause()
        elif choice == "7":
            command_sheet(args)
            pause()
        elif choice in {"q", "quit", "exit", ""}:
            return 0
        else:
            print("请输入 1-7 或 Q。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="G00 image helpers for the GAL workbench.")
    parser.add_argument("--game-root", default="")
    parser.add_argument("--game-path", default="")
    parser.add_argument("--display-name", default="")
    parser.add_argument("--game-id", default="")
    parser.add_argument("--engine", default="")
    parser.add_argument("--save-location", action="append", default=[])
    parser.add_argument("--viewer", default=str(DEFAULT_G00_VIEWER))
    parser.add_argument("--converter", default=str(DEFAULT_G00LIB))
    parser.add_argument("--garbro", default=str(DEFAULT_GARBRO))
    parser.add_argument("--scan-limit", type=int, default=400)
    parser.add_argument("--timeout", type=int, default=15)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("menu").set_defaults(func=run_menu)
    subparsers.add_parser("verify").set_defaults(func=lambda args: 0 if verify_tools(args) else 1)
    subparsers.add_parser("list").set_defaults(func=lambda args: 0 if list_g00(args) else 1)

    info = subparsers.add_parser("info")
    info.add_argument("--g00-path", default="")
    info.set_defaults(func=lambda args: 0 if inspect_g00(args) else 1)

    view = subparsers.add_parser("view")
    view.add_argument("--g00-path", default="")
    view.set_defaults(func=lambda args: 0 if open_viewer(args) else 1)

    garbro = subparsers.add_parser("garbro")
    garbro.add_argument("--g00-path", default="")
    garbro.set_defaults(func=lambda args: 0 if open_garbro(args) else 1)

    convert = subparsers.add_parser("convert")
    convert.add_argument("--g00-path", default="", help="G00 file or directory; relative paths are resolved under the game directory.")
    convert.add_argument("--all", action="store_true", help="convert G00 files found under the game directory.")
    convert.add_argument("--limit", type=int, default=0, help="limit batch conversion count.")
    convert.add_argument("--out", default="", help="custom PNG output directory.")
    convert.add_argument("--prefix", default="", help="literal filename prefix, ignoring case")
    convert.add_argument("--all-frames", action="store_true", help="export each active type-2 frame")
    convert.add_argument("--skip-existing", "--resume", action="store_true", help="preserve completed PNGs")
    convert.add_argument("--compress-level", type=int, choices=range(10), default=9)
    convert.add_argument("--external-fallback", action=argparse.BooleanOptionalAction, default=False,
                         help="opt in to G00lib for one plain file without frame, resume or prefix options")
    convert.set_defaults(func=lambda args: 0 if convert_g00(args) else 1)

    subparsers.add_parser("commands").set_defaults(func=lambda args: 0 if command_sheet(args) else 1)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
