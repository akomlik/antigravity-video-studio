"""
agvs_core/restore_cli.py
Unified model-agnostic CLI entrypoint (`agvs-restore`) for archival photo restoration,
same-event wardrobe color continuity, 16:9 outpainting, Warm Vintage conceptual story
illustration auditions, macOS Keychain secret storage, and Lightroom Classic `AGVSRestore.lrplugin` setup.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import (
    KEYCHAIN_GEMINI_API_KEY_SERVICE,
    find_binary,
    get_gemini_api_key,
    get_image_restore_model_id,
    get_lightroom_modules_dir,
    get_local_lr_plugin_bridge_file,
    get_studio_root,
    mask_secret,
    store_gemini_api_key_in_keychain,
)
from agvs_core.photo_restore import (
    BatchRestoreItem,
    find_lightroom_restored_sibling,
    generate_vintage_story_illustration,
    outpaint_still_to_16x9,
    render_living_parallax_clip,
    restore_archival_photo,
    restore_archival_photos_batch,
    validate_thinking_level,
)

BATCH_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp"}
)
LEGACY_GENERATED_SUFFIX_RE = re.compile(
    r"(?:_(?:AGVS|NB\d+)_(?:Color|Restored|16x9|Parallax)(?:_v\d+)?|-Edit(?:-\d+)?)$",
    re.IGNORECASE,
)
TRAILING_SEQ_RE = re.compile(r"^(.+)-(\d+)$")


def _is_batch_derivative(stem: str, all_folder_stems_folded: set[str]) -> bool:
    """Skips already-generated derivatives (`<OrigStem>-NN` when `<OrigStem>` exists in folder, or legacy tags)."""
    if LEGACY_GENERATED_SUFFIX_RE.search(stem):
        return True
    m = TRAILING_SEQ_RE.match(stem)
    if m and m.group(1).casefold() in all_folder_stems_folded:
        return True
    return False


def install_lightroom_plugin(
    *,
    modules_dir: Optional[Path] = None,
    copy_files: bool = True,
    studio_root: Optional[Path] = None,
) -> dict[str, Any]:
    """
    Idempotently installs `lr_plugins/AGVSRestore.lrplugin` into
    `~/Library/Application Support/Adobe/Lightroom/Modules/AGVSRestore.lrplugin`
    (defaulting to a real local APFS directory copy so macOS Google Drive FileProvider
    symlinks never interfere with Lightroom's C++ `AgToolkit` resource cache),
    clears quarantine xattrs, and writes `~/.config/antigravity_studio/lr_plugin_bridge.json` (0o600).
    """
    root = (studio_root or get_studio_root()).resolve()
    plugin_src = root / "lr_plugins" / "AGVSRestore.lrplugin"
    if not plugin_src.exists() or not (plugin_src / "Info.lua").exists():
        raise FileNotFoundError(f"Lightroom plugin source missing at {plugin_src}")

    target_modules = Path(modules_dir).expanduser().resolve() if modules_dir else get_lightroom_modules_dir()
    target_modules.mkdir(parents=True, exist_ok=True)
    target_plugin = target_modules / "AGVSRestore.lrplugin"

    if target_plugin.is_symlink() or target_plugin.is_file():
        target_plugin.unlink()
    elif target_plugin.exists() and target_plugin.is_dir():
        shutil.rmtree(target_plugin)

    if copy_files:
        shutil.copytree(plugin_src, target_plugin)
        install_method = "copy"
    else:
        target_plugin.symlink_to(plugin_src)
        install_method = "symlink"

    xattr_bin = find_binary("xattr", required=False)
    if xattr_bin:
        subprocess.run([xattr_bin, "-cr", str(plugin_src)], check=False, capture_output=True)
        subprocess.run([xattr_bin, "-cr", str(target_plugin)], check=False, capture_output=True)

    venv_bin_dir = root / ".venv" / "bin"
    active_cli = (
        venv_bin_dir / "agvs-restore"
        if (venv_bin_dir / "agvs-restore").exists()
        else Path(sys.executable).resolve().parent / "agvs-restore"
    )
    bridge_file = get_local_lr_plugin_bridge_file()
    bridge_file.parent.mkdir(parents=True, exist_ok=True)
    bridge_payload = {
        "agvs_restore_bin": str(active_cli),
        "studio_root": str(root),
        "plugin_source": str(plugin_src),
        "installed_path": str(target_plugin),
    }
    bridge_file.write_text(json.dumps(bridge_payload, indent=2), encoding="utf-8")
    try:
        os.chmod(bridge_file, 0o600)
    except OSError:
        pass

    return {
        "status": "ok",
        "install_method": install_method,
        "plugin_source": str(plugin_src),
        "installed_path": str(target_plugin),
        "bridge_config": str(bridge_file),
        "agvs_restore_bin": str(active_cli),
    }


def collect_doctor_report() -> dict[str, Any]:
    """Collects non-network diagnostic status for CLI and Lightroom `PluginInfoProvider.lua`."""
    try:
        from google import genai as _g

        genai_ver = getattr(_g, "__version__", "installed")
    except Exception:
        genai_ver = None

    api_key = get_gemini_api_key(allow_op_fallback=False)
    installed_plugin = get_lightroom_modules_dir() / "AGVSRestore.lrplugin"
    return {
        "status": "ok",
        "model_id": get_image_restore_model_id(),
        "google_genai_version": genai_ver,
        "api_key_found": bool(api_key),
        "masked_key": mask_secret(api_key) if api_key else None,
        "exiftool": find_binary("exiftool", required=False),
        "ffmpeg": find_binary("ffmpeg", required=False),
        "luac": find_binary("luac", required=False),
        "lr_plugin_installed": installed_plugin.exists(),
        "lr_plugin_path": str(installed_plugin),
    }


def _slugify(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", text.strip().lower()).strip("_")
    return (cleaned[:max_len].rstrip("_")) or "story_card"


def _cmd_restore(args: argparse.Namespace, client: Any = None) -> dict[str, Any]:
    validate_thinking_level(args.thinking_level)

    manifest_arg = getattr(args, "batch_manifest", None)
    if manifest_arg:
        manifest_path = Path(manifest_arg).expanduser().resolve()
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Batch manifest JSON not found: {manifest_path}")
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_items = raw_manifest["items"] if isinstance(raw_manifest, dict) else raw_manifest
        if not isinstance(manifest_items, list):
            raise ValueError("Batch manifest must be a JSON list of items or {'items': [...]}")

        def _cli_progress(info: dict[str, Any]) -> None:
            if not args.json:
                print(info.get("caption") or info.get("state", ""), flush=True)

        return restore_archival_photos_batch(
            manifest_items,
            client=client,
            poll_interval_s=float(getattr(args, "poll_interval", 5.0) or 5.0),
            status_file=getattr(args, "status_file", None),
            cancel_flag_file=getattr(args, "cancel_flag_file", None),
            progress_callback=None if args.json else _cli_progress,
        )

    if not getattr(args, "input", None):
        raise ValueError("Either --input or --batch-manifest is required for 'agvs-restore restore'.")

    in_path = Path(args.input).expanduser().resolve()
    if not in_path.exists():
        raise FileNotFoundError(f"Input path does not exist: {in_path}")

    if in_path.is_dir():
        raw_imgs = [
            p
            for p in sorted(in_path.iterdir())
            if p.is_file() and p.suffix.lower() in BATCH_IMAGE_EXTENSIONS
        ]
        all_stems = {p.stem.casefold() for p in raw_imgs}
        targets = [p for p in raw_imgs if not _is_batch_derivative(p.stem, all_stems)]
    else:
        raw_imgs = []
        all_stems = set()
        targets = [in_path]

    if not targets:
        raise ValueError(f"No eligible archival images found in {in_path}")

    explicit_refs: list[Path] = [
        Path(rp).expanduser().resolve()
        for rp in (getattr(args, "reference_image", None) or [])
        if Path(rp).expanduser().is_file()
    ]
    rolling_batch_refs: list[Path] = []
    if in_path.is_dir() and not getattr(args, "no_batch_continuity", False):
        # Seed rolling continuity pool with any already-colorized derivatives in this folder
        for orig_cand in raw_imgs:
            if not _is_batch_derivative(orig_cand.stem, all_stems):
                existing_sib = find_lightroom_restored_sibling(orig_cand, kind="color")
                if existing_sib is not None and existing_sib not in rolling_batch_refs:
                    rolling_batch_refs.append(existing_sib)

    if getattr(args, "batch_api", False):
        if args.mode == "living_parallax":
            raise ValueError("--batch-api is supported for still-image modes only, not 'living_parallax'.")

        seed_outputs: list[str] = []
        remaining_targets = list(targets)
        if (
            in_path.is_dir()
            and len(remaining_targets) > 1
            and not getattr(args, "no_batch_continuity", False)
            and not explicit_refs
            and not rolling_batch_refs
            and args.mode in ("restore_and_colorize", "colorize_only")
        ):
            # Restore 1 fast seed anchor first so the remaining folder batch shares event/wardrobe palette
            seed_src = remaining_targets.pop(0)
            seed_out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else seed_src.parent
            seed_paths = restore_archival_photo(
                seed_src,
                output_dir=seed_out_dir,
                mode=args.mode,
                era_hint=args.era_hint,
                num_candidates=args.candidates,
                target_resolution=args.resolution,
                output_format=args.format,
                thinking_level=args.thinking_level,
                original_metadata_source=seed_src,
                apply_archive_badge=args.archive_badge,
                client=client,
            )
            if seed_paths:
                rolling_batch_refs.append(Path(seed_paths[0]))
                seed_outputs.extend(str(p) for p in seed_paths)
                if not args.json:
                    print(f"[Anchor 1/{len(targets)}] {seed_src.name} -> {', '.join(Path(p).name for p in seed_paths)}")

        active_refs_str = [str(p) for p in (explicit_refs if explicit_refs else rolling_batch_refs[-2:])]
        batch_items: list[BatchRestoreItem] = []
        for idx, src_file in enumerate(remaining_targets):
            orig_meta = (
                Path(args.original_source).expanduser().resolve()
                if (args.original_source and len(targets) == 1)
                else src_file
            )
            out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else orig_meta.parent
            batch_items.append(
                BatchRestoreItem(
                    item_id=str(idx),
                    source_path=str(src_file),
                    original_metadata_source=str(orig_meta),
                    output_dir=str(out_dir),
                    mode=args.mode,
                    era_hint=args.era_hint,
                    num_candidates=args.candidates,
                    target_resolution=args.resolution,
                    output_format=args.format,
                    thinking_level=args.thinking_level,
                    reference_image_paths=active_refs_str,
                    apply_archive_badge=bool(args.archive_badge),
                )
            )

        def _folder_progress(info: dict[str, Any]) -> None:
            if not args.json:
                print(info.get("caption") or info.get("state", ""), flush=True)

        batch_res = restore_archival_photos_batch(
            batch_items,
            client=client,
            poll_interval_s=float(getattr(args, "poll_interval", 5.0) or 5.0),
            status_file=getattr(args, "status_file", None),
            cancel_flag_file=getattr(args, "cancel_flag_file", None),
            progress_callback=None if args.json else _folder_progress,
        )
        combined_outputs = seed_outputs + list(batch_res.get("outputs") or [])
        return {
            **batch_res,
            "mode": args.mode,
            "input_count": len(targets),
            "count": len(combined_outputs),
            "outputs": combined_outputs,
        }

    all_outputs: list[str] = []
    for idx, src_file in enumerate(targets):
        orig_meta = (
            Path(args.original_source).expanduser().resolve()
            if (args.original_source and len(targets) == 1)
            else src_file
        )
        out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else orig_meta.parent
        out_dir.mkdir(parents=True, exist_ok=True)

        if args.mode == "outpaint_16x9":
            res = outpaint_still_to_16x9(
                src_file,
                output_dir=out_dir,
                era_hint=args.era_hint,
                num_candidates=args.candidates,
                output_format=args.format,
                thinking_level=args.thinking_level,
                original_metadata_source=orig_meta,
                client=client,
            )
            paths = [res] if isinstance(res, Path) else list(res)
        elif args.mode == "living_parallax":
            out_mp4 = out_dir / f"{orig_meta.stem}-parallax.mp4"
            mp4_path = render_living_parallax_clip(
                src_file,
                out_mp4,
                duration_s=args.duration,
                era_hint=args.era_hint,
                thinking_level="high" if args.thinking_level == "medium" else args.thinking_level,
                client=client,
            )
            paths = [mp4_path]
        else:
            active_refs = explicit_refs if explicit_refs else rolling_batch_refs[-2:]
            paths = restore_archival_photo(
                src_file,
                output_dir=out_dir,
                mode=args.mode,
                era_hint=args.era_hint,
                num_candidates=args.candidates,
                target_resolution=args.resolution,
                output_format=args.format,
                thinking_level=args.thinking_level,
                original_metadata_source=orig_meta,
                reference_image_paths=active_refs,
                apply_archive_badge=args.archive_badge,
                client=client,
            )
            if (
                in_path.is_dir()
                and not getattr(args, "no_batch_continuity", False)
                and args.mode in ("restore_and_colorize", "colorize_only")
                and paths
            ):
                rolling_batch_refs.append(Path(paths[0]))
        all_outputs.extend(str(p) for p in paths)
        if not args.json:
            print(f"[{idx + 1}/{len(targets)}] {orig_meta.name} -> {', '.join(Path(p).name for p in paths)}")

    return {
        "status": "ok",
        "model_id": get_image_restore_model_id(),
        "mode": args.mode,
        "input_count": len(targets),
        "count": len(all_outputs),
        "outputs": all_outputs,
    }


def _cmd_illustrate(args: argparse.Namespace, client: Any = None) -> dict[str, Any]:
    validate_thinking_level(args.thinking_level)
    if args.output_dir:
        out_dir = Path(args.output_dir).expanduser().resolve()
    elif args.project_dir:
        out_dir = Path(args.project_dir).expanduser().resolve() / ".proxies" / "ai_candidates"
    else:
        out_dir = Path.cwd() / ".proxies" / "ai_candidates"
    out_dir.mkdir(parents=True, exist_ok=True)

    slug = args.slug or _slugify(args.prompt)
    num_cands = max(1, min(3, int(args.candidates)))
    outputs: list[str] = []
    for idx in range(num_cands):
        out_file = out_dir / f"illust_{slug}-{idx + 1:02d}.jpg"
        saved = generate_vintage_story_illustration(
            prompt=args.prompt,
            output_path=out_file,
            subject_reference_path=getattr(args, "subject_ref", None),
            era_or_style=args.era_or_style,
            stamp_label=args.stamp_label,
            thinking_level=args.thinking_level,
            variation_index=idx,
            client=client,
        )
        outputs.append(str(saved))
        if not args.json:
            print(f"[{idx + 1}/{num_cands}] Saved Warm Vintage candidate: {saved}")

    return {
        "status": "ok",
        "model_id": get_image_restore_model_id(),
        "prompt": args.prompt,
        "output_dir": str(out_dir),
        "count": len(outputs),
        "outputs": outputs,
    }


def _cmd_store_key(args: argparse.Namespace) -> dict[str, Any]:
    raw_key = (args.api_key or "").strip() or get_gemini_api_key(allow_keychain=False, allow_op_fallback=True)
    if not raw_key and sys.stdin.isatty():
        raw_key = getpass.getpass("Enter GEMINI_API_KEY to store in macOS Keychain: ").strip()
    info = store_gemini_api_key_in_keychain(raw_key, service_name=args.service)
    if not args.json:
        print(
            f"Stored GEMINI_API_KEY ({info['masked_key']}) in macOS Keychain service '{info['service']}' "
            "for Finder-launched Lightroom Classic."
        )
    return {"status": "ok", **info}


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agvs-restore",
        description="AGVS Archival Photo Restoration, Story Illustrations & Lightroom Classic Bridge",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_res = sub.add_parser("restore", help="Restore/colorize/outpaint archival photo(s)")
    p_res.add_argument("--input", help="Input photo file or batch directory")
    p_res.add_argument("--batch-manifest", help="JSON manifest file of BatchRestoreItem entries (50%%-off Batch API)")
    p_res.add_argument(
        "--batch-api",
        action="store_true",
        help="Use async Gemini Batch API (50%% token cost discount) for bulk image restoration",
    )
    p_res.add_argument("--status-file", help="Optional JSON file path for live Batch API status updates")
    p_res.add_argument("--cancel-flag-file", help="Optional flag file path that triggers clean Batch API cancellation")
    p_res.add_argument("--poll-interval", type=float, default=5.0, help="Batch API poll interval in seconds")
    p_res.add_argument("--original-source", help="Original catalog photo path for EXIF & naming stem")
    p_res.add_argument("--output-dir", help="Destination directory (defaults to original photo's folder)")
    p_res.add_argument(
        "--mode",
        default="restore_and_colorize",
        choices=["restore_and_colorize", "restore_only", "colorize_only", "outpaint_16x9", "living_parallax"],
    )
    p_res.add_argument(
        "--reference-image",
        action="append",
        help="Same-event colorized reference image path for wardrobe & palette continuity (repeatable up to 3)",
    )
    p_res.add_argument(
        "--no-batch-continuity",
        action="store_true",
        help="Disable automatic same-folder rolling color continuity during folder batch runs",
    )
    p_res.add_argument("--era-hint", help="Optional era/subject context (e.g. '1983 university students')")
    p_res.add_argument("--candidates", type=int, default=1, choices=[1, 2, 3])
    p_res.add_argument("--format", default="jpg", choices=["jpg", "tif"])
    p_res.add_argument(
        "--resolution",
        default="match_source",
        choices=["match_source", "match_source_2k_cap", "1K", "2K", "4K"],
    )
    p_res.add_argument("--thinking-level", default="minimal")
    p_res.add_argument("--duration", type=float, default=4.5, help="Duration in seconds for living_parallax")
    p_res.add_argument("--archive-badge", action="store_true", help="Composite subtle ARCHIVE · COLORIZED badge")
    p_res.add_argument("--json", action="store_true", help="Emit structured JSON status output")

    p_ill = sub.add_parser("illustrate", help="Audition Warm Vintage conceptual story cards into .proxies/ai_candidates/")
    p_ill.add_argument("--prompt", required=True, help="Off-camera story beat to illustrate")
    p_ill.add_argument("--subject-ref", help="Real rider/person reference photo if human figure appears (otherwise draws object/gear cutaway with zero invented face)")
    p_ill.add_argument("--project-dir", help="Target project folder (saves to <project>/.proxies/ai_candidates/)")
    p_ill.add_argument("--output-dir", help="Explicit output directory override")
    p_ill.add_argument("--candidates", type=int, default=2, choices=[1, 2, 3])
    p_ill.add_argument("--era-or-style", help="Optional era or cutaway infographic sub-style hint")
    p_ill.add_argument("--stamp-label", default="AGVS ILLUSTRATED RECONSTRUCTION")
    p_ill.add_argument("--thinking-level", default="medium")
    p_ill.add_argument("--slug", help="Optional filename slug")
    p_ill.add_argument("--json", action="store_true", help="Emit structured JSON status output")

    p_inst = sub.add_parser("install-lr-plugin", help="Install AGVSRestore.lrplugin into Lightroom Classic Modules")
    p_inst.add_argument("--target-dir", help="Custom Lightroom Modules folder override")
    p_inst.add_argument("--copy", action="store_true", help="Copy files into Modules (default)")
    p_inst.add_argument("--symlink", action="store_true", help="Symlink instead of copying local bundle files")
    p_inst.add_argument("--json", action="store_true", help="Emit structured JSON status output")

    p_key = sub.add_parser("store-key", help="Safely store GEMINI_API_KEY in macOS Keychain for Finder-launched Lightroom")
    p_key.add_argument("--api-key", help="Explicit API key (defaults to $GEMINI_API_KEY / .env / 1Password)")
    p_key.add_argument("--service", default=KEYCHAIN_GEMINI_API_KEY_SERVICE)
    p_key.add_argument("--json", action="store_true", help="Emit structured JSON status output")

    p_doc = sub.add_parser("doctor", help="Check active image model, API key, SDK, exiftool, ffmpeg, and LR plugin")
    p_doc.add_argument("--json", action="store_true", help="Emit structured JSON status output")

    return parser


def main(argv: Optional[list[str]] = None, *, client: Any = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    want_json = bool(getattr(args, "json", False))

    try:
        if args.command == "restore":
            payload = _cmd_restore(args, client=client)
        elif args.command == "illustrate":
            payload = _cmd_illustrate(args, client=client)
        elif args.command == "install-lr-plugin":
            target_dir = Path(args.target_dir).expanduser().resolve() if args.target_dir else None
            payload = install_lightroom_plugin(modules_dir=target_dir, copy_files=not bool(args.symlink))
            if not want_json:
                print(
                    f"Installed AGVSRestore.lrplugin ({payload['install_method']}) -> {payload['installed_path']}\n"
                    f"Bridge config: {payload['bridge_config']}"
                )
        elif args.command == "store-key":
            payload = _cmd_store_key(args)
        elif args.command == "doctor":
            payload = collect_doctor_report()
            if not want_json:
                print(json.dumps(payload, indent=2))
        else:
            raise ValueError(f"Unknown command: {args.command}")

        if want_json:
            print(json.dumps(payload, ensure_ascii=False))
        return 0
    except Exception as exc:
        if want_json:
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
