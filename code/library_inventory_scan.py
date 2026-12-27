#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from gal_discovery import is_resource_helper
import tool_paths


EXECUTABLE_EXTS = {".exe", ".bat", ".cmd", ".msi"}
SUPPORT_EXTS = {".ini", ".txt", ".zip", ".rar", ".7z", ".iso", ".mdf", ".mds"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".iso", ".mdf", ".mds"}
DEFAULT_SKIP_DIRS = {
    ".agents",
    ".codex",
    ".git",
    "00_tools",
    "__MACOSX",
    "__pycache__",
    "node_modules",
}
NOISE_NAME_FRAGMENTS = (
    "unins",
    "uninstall",
    "crashhandler",
    "config",
    "setting",
    "setup",
    "update",
    "updater",
    "checker",
    "pcinformationviewer",
    "syscfg",
    "patch",
    "ファイル破損チェック",
    "エンジン設定",
    "セーブファイル設定",
    "注册表恢复",
    "恢复",
    "卸载",
    "升级",
    "补丁",
    "转区",
)
PREFERRED_NAME_FRAGMENTS = (
    "chs",
    "chinese",
    "cn",
    "汉化",
    "中文",
    "简体",
    "中文版",
)


def norm_name(value: str) -> str:
    return value.casefold()


def is_noise_executable(path: str) -> bool:
    name = norm_name(Path(path).name)
    return any(fragment in name for fragment in NOISE_NAME_FRAGMENTS)


def launcher_score(path: str) -> tuple[int, int, str]:
    name = norm_name(Path(path).name)
    score = 0
    if not is_noise_executable(path):
        score += 100
    if any(fragment in name for fragment in PREFERRED_NAME_FRAGMENTS):
        score += 20
    if name in {"bgi.exe", "siglusengine.exe", "start.exe", "startup.exe", "bootstrap.exe"}:
        score += 5
    depth = len(Path(path).parts)
    return (-score, depth, name)


def append_limited(bucket: dict[str, Any], key: str, value: str, limit: int) -> None:
    items = bucket.setdefault(key, [])
    if len(items) < limit:
        items.append(value)
    elif len(items) == limit:
        bucket[f"{key}_truncated"] = True


def should_skip_dir(name: str, skip_dirs: set[str]) -> bool:
    return name in skip_dirs or name.startswith(".") and name not in {"."}


def scan_root(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    root = root.resolve()
    buckets_filter = {item.casefold() for item in args.bucket}
    group_children = bool(args.bucket and not args.top_level)
    max_file_depth = args.max_depth + 1 if group_children else args.max_depth
    skip_dirs = set(DEFAULT_SKIP_DIRS)
    skip_dirs.update(args.skip_dir)
    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "folder": "",
            "executables": [],
            "support_files": [],
            "archive_files": [],
            "executable_count": 0,
            "support_count": 0,
            "archive_count": 0,
            "nested_roots": set(),
        }
    )
    known_groups: set[str] = set()

    for current_text, dirs, files in os.walk(root):
        current = Path(current_text)
        try:
            rel_dir = current.relative_to(root)
        except ValueError:
            continue
        rel_parts = () if str(rel_dir) == "." else rel_dir.parts

        if not rel_parts:
            dirs[:] = sorted(
                name
                for name in dirs
                if not should_skip_dir(name, skip_dirs)
                and (not buckets_filter or name.casefold() in buckets_filter)
            )
            if not group_children:
                known_groups.update(dirs)
        else:
            dirs[:] = sorted(name for name in dirs if not should_skip_dir(name, skip_dirs))
            if group_children and len(rel_parts) == 1 and rel_parts[0].casefold() in buckets_filter:
                known_groups.update(f"{rel_parts[0]}/{name}" for name in dirs)

        if len(rel_parts) >= max_file_depth - 1:
            dirs[:] = []
        if len(rel_parts) + 1 > max_file_depth:
            continue

        for file_name in sorted(files):
            ext = Path(file_name).suffix.casefold()
            if ext not in EXECUTABLE_EXTS and ext not in SUPPORT_EXTS:
                continue
            rel_path = (rel_dir / file_name) if rel_parts else Path(file_name)
            parts = rel_path.parts
            if not parts:
                continue
            top_folder = parts[0]
            if buckets_filter and top_folder.casefold() not in buckets_filter:
                continue
            folder = top_folder
            if group_children and len(parts) > 1:
                folder = f"{parts[0]}/{parts[1]}"
                known_groups.add(folder)
            bucket = buckets[folder]
            bucket["folder"] = folder
            rel_text = rel_path.as_posix()
            parent = str(Path(*parts[:-1]).as_posix()) if len(parts) > 1 else "."
            if ext in EXECUTABLE_EXTS:
                bucket["executable_count"] += 1
                if not is_resource_helper(file_name):
                    bucket["has_candidate"] = True
                append_limited(bucket, "executables", rel_text, args.max_items_per_bucket)
                if len(parts) > 1:
                    bucket["nested_roots"].add(parent)
            else:
                bucket["support_count"] += 1
                append_limited(bucket, "support_files", rel_text, args.max_items_per_bucket)
                if ext in ARCHIVE_EXTS:
                    bucket["archive_count"] += 1
                    append_limited(bucket, "archive_files", rel_text, args.max_items_per_bucket)

    bucket_list: list[dict[str, Any]] = []
    for name in sorted(known_groups | set(buckets)):
        bucket = buckets.get(name) or {
            "folder": name,
            "executables": [],
            "support_files": [],
            "archive_files": [],
            "executable_count": 0,
            "support_count": 0,
            "archive_count": 0,
            "nested_roots": set(),
        }
        executables = list(bucket["executables"])
        candidates = [path for path in executables if not is_resource_helper(Path(path).name)]
        launcher_hints = sorted(candidates, key=launcher_score)[: args.launcher_hints]
        if bucket.get("has_candidate"):
            status = "playable_candidate"
        elif bucket["archive_count"]:
            status = "archive_or_patch_only"
        elif bucket["support_count"]:
            status = "support_only_at_depth"
        else:
            status = "no_candidate_at_depth"
        bucket_list.append(
            {
                "folder": bucket["folder"] or name,
                "status": status,
                "executable_count": bucket["executable_count"],
                "support_count": bucket["support_count"],
                "archive_count": bucket["archive_count"],
                "launcher_hints": launcher_hints,
                "nested_roots": sorted(bucket["nested_roots"]),
                "executables": executables,
                "support_files": bucket["support_files"],
                "archive_files": bucket["archive_files"],
                "executables_truncated": bool(bucket.get("executables_truncated")),
                "support_files_truncated": bool(bucket.get("support_files_truncated")),
                "archive_files_truncated": bool(bucket.get("archive_files_truncated")),
            }
        )

    return {
        "root": str(root),
        "max_depth": args.max_depth,
        "depth_base": "selected_bucket" if group_children else "root",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "bucket_filter": args.bucket,
        "grouping": "bucket_children" if group_children else "top_level",
        "skip_dirs": sorted(skip_dirs),
        "buckets": bucket_list,
    }


def md_cell(value: object) -> str:
    text = str(value)
    return text.replace("|", "\\|").replace("\n", "<br>")


def render_markdown(data: dict[str, Any]) -> str:
    lines = [
        "# GAL Library Inventory Scan",
        "",
        f"- Generated: `{data['generated_at']}`",
        f"- Root: `{data['root']}`",
        f"- Max depth: `{data['max_depth']}`",
        f"- Depth base: `{data.get('depth_base', 'root')}`",
    ]
    if data.get("bucket_filter"):
        lines.append(f"- Buckets: `{'; '.join(data['bucket_filter'])}`")
    if data.get("grouping"):
        lines.append(f"- Grouping: `{data['grouping']}`")
    lines.extend(
        [
            "",
            "| folder | status | exe | archive | launcher hints | nested roots |",
            "| --- | --- | ---: | ---: | --- | --- |",
        ]
    )
    for bucket in data["buckets"]:
        hints = "<br>".join(f"`{item}`" for item in bucket["launcher_hints"]) or "-"
        roots = "<br>".join(f"`{item}`" for item in bucket["nested_roots"][:8]) or "-"
        if len(bucket["nested_roots"]) > 8:
            roots += "<br>..."
        lines.append(
            "| "
            + " | ".join(
                [
                    md_cell(f"`{bucket['folder']}`"),
                    md_cell(bucket["status"]),
                    md_cell(bucket["executable_count"]),
                    md_cell(bucket["archive_count"]),
                    md_cell(hints),
                    md_cell(roots),
                ]
            )
            + " |"
        )

    needs_attention = [
        bucket
        for bucket in data["buckets"]
        if bucket["status"] in {"archive_or_patch_only", "support_only_at_depth", "no_candidate_at_depth"}
    ]
    if needs_attention:
        lines.extend(["", "## Needs Attention", ""])
        for bucket in needs_attention:
            lines.append(
                f"- `{bucket['folder']}`: {bucket['status']} "
                f"(support={bucket['support_count']}, archive={bucket['archive_count']})"
            )

    return "\n".join(lines).rstrip() + "\n"


def write_outputs(data: dict[str, Any], args: argparse.Namespace) -> None:
    json_path = tool_paths.resolve_configured_path(args.output_json, tool_paths.ROOT_DIR)
    md_path = tool_paths.resolve_configured_path(args.output_md, tool_paths.ROOT_DIR)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(data), encoding="utf-8")
    print(f"JSON: {tool_paths.display_path(json_path)}")
    print(f"Markdown: {tool_paths.display_path(md_path)}")
    print(f"Buckets: {len(data['buckets'])}")
    playable = sum(1 for bucket in data["buckets"] if bucket["status"] == "playable_candidate")
    print(f"Playable candidates: {playable}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate a local GAL library inventory scan.")
    parser.add_argument("--root", action="append", help="Root directory to scan. Defaults to configured game roots.")
    parser.add_argument("--bucket", action="append", default=[], help="Top-level folder to include. Can repeat.")
    parser.add_argument(
        "--top-level",
        action="store_true",
        help="Keep selected buckets as one row each instead of splitting by child folder.",
    )
    parser.add_argument("--max-depth", type=int, default=4, help="Maximum file depth relative to root.")
    parser.add_argument("--max-items-per-bucket", type=int, default=80, help="Stored file list cap per bucket.")
    parser.add_argument("--launcher-hints", type=int, default=5, help="Launcher hints to show per bucket.")
    parser.add_argument("--skip-dir", action="append", default=[], help="Additional directory name to skip.")
    parser.add_argument(
        "--output-json",
        default=str(tool_paths.resource_path("library_inventory_scan.json")),
        help="Defaults to workbench resources. Explicit relative paths use the game root.",
    )
    parser.add_argument(
        "--output-md",
        default=str(tool_paths.resource_path("library_inventory_scan.md")),
        help="Defaults to workbench resources. Explicit relative paths use the game root.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_depth < 1:
        parser.error("--max-depth must be >= 1")

    config = tool_paths.load_config()
    roots = [tool_paths.resolve_configured_path(item, tool_paths.ROOT_DIR) for item in args.root or []]
    if not roots:
        roots = tool_paths.configured_game_roots(config)

    for root in roots:
        if not tool_paths.scan_root_available(root):
            parser.error(f"游戏库未连接或身份标记不匹配，已保留原库存报告：{root}")
    results = [scan_root(root, args) for root in roots]
    data: dict[str, Any]
    if len(results) == 1:
        data = results[0]
    else:
        data = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "max_depth": args.max_depth,
            "root": "multiple",
            "depth_base": "selected_bucket" if args.bucket and not args.top_level else "root",
            "bucket_filter": args.bucket,
            "grouping": "bucket_children" if args.bucket and not args.top_level else "top_level",
            "roots": results,
            "buckets": [bucket for result in results for bucket in result["buckets"]],
        }
    write_outputs(data, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
