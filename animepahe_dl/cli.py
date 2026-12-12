"""Command-line interface (handy for scripting or when the GUI is not wanted).

Examples::

    AnimePaheDL.exe cli search "frieren"
    AnimePaheDL.exe cli search "frieren" --site animeheaven
    AnimePaheDL.exe cli japanese "Frieren: Beyond Journey's End"
    AnimePaheDL.exe cli download https://animepahe.pw/anime/<uuid> -e 1-12 -q 720 -a eng
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .animeheaven import AnimeHeaven, parse_anime_id
from .animepahe import AnimePahe, parse_anime_session
from .batch import (
    EPISODE_MODES, POLICIES, Destination, QualityPolicy, alt_names_from_anilist, items_from_library, items_from_names,
    numbering_note, parse_name_list, queue_items, resolve_items, scan_library, select_episode_numbers,
)
from .details import DetailsClient
from .transfer import preview_target
from .verify import VERIFY_MODES, parse_listed_duration, verify_file
from .config import Settings
from .downloader import DownloadManager, Status
from .http import CloudflareChallenge, HttpClient, HttpError
from .mal import MalLookup
from .utils import format_episode, format_speed, parse_episode_selection


def _apply_verify(settings: Settings, args: argparse.Namespace) -> None:
    if getattr(args, "verify", None):
        settings.verify_mode = args.verify


def cmd_verify(args: argparse.Namespace) -> int:
    """Check video files: they must last as long as expected, have picture and sound, and (--full) decode cleanly."""
    from .utils import find_ffmpeg

    settings = Settings.load()
    ffmpeg = find_ffmpeg(settings.ffmpeg_path)
    if not ffmpeg:
        print("ffmpeg was not found, so files cannot be checked (install it, or set its path in Settings).", file=sys.stderr)
        return 2
    expected = parse_listed_duration(args.duration) if args.duration else None
    bad = 0
    for name in args.files:
        result = verify_file(Path(name), ffmpeg, "full" if args.full else "quick", expected_duration=expected,
                             expected_height=args.height)
        print(f"{'OK  ' if result.ok else 'FAIL'} {name}: {result.text()}")
        bad += not result.ok
    return 1 if bad else 0


def _apply_transfer(settings: Settings, args: argparse.Namespace) -> None:
    if getattr(args, "transfer_to", None):
        settings.transfer_dir = args.transfer_to
    if getattr(args, "copy", False):
        settings.transfer_copy = True


def _heaven(settings: Settings) -> AnimeHeaven:
    return AnimeHeaven(HttpClient(), settings.animeheaven_url)


def _build(args: argparse.Namespace) -> tuple[Settings, AnimePahe]:
    settings = Settings.load()
    if args.base_url:
        settings.base_url = args.base_url
    if args.cookie:
        for pair in args.cookie:
            name, _, value = pair.partition("=")
            settings.cookies[name.strip()] = value.strip()
    if args.user_agent:
        settings.user_agent = args.user_agent
    settings.normalize()
    http = HttpClient(settings.user_agent, settings.cookies)
    return settings, AnimePahe(http, settings.base_url)


def cmd_search(args: argparse.Namespace) -> int:
    settings, api = _build(args)
    if args.site == "animeheaven":
        heaven = _heaven(settings)
        for index, anime in enumerate(heaven.search(args.query), 1):
            print(f"{index:2}. {anime.title}")
            print(f"    {heaven.base_url}/anime.php?{anime.session}")
        return 0
    for index, anime in enumerate(api.search(args.query), 1):
        print(f"{index:2}. {anime.title}  [{anime.subtitle}]")
        print(f"    {api.base_url}/anime/{anime.session}")
    return 0


def cmd_japanese(args: argparse.Namespace) -> int:
    try:
        match = MalLookup().japanese_title(args.title)
    except HttpError as exc:
        print(f"MyAnimeList lookup failed: {exc}", file=sys.stderr)
        return 2
    if not match:
        print("No match found on MyAnimeList.")
        return 1
    print(match.title)
    print(f"  {match.url}")
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    settings, api = _build(args)
    if args.quality:
        settings.quality = args.quality
    if args.audio:
        settings.audio = args.audio
    if args.output:
        settings.download_dir = args.output
    if args.parallel:
        settings.max_parallel_episodes = args.parallel
    if args.japanese_names:
        settings.rename_japanese = True
    _apply_transfer(settings, args)
    _apply_verify(settings, args)
    settings.normalize()

    heaven = _heaven(settings)
    site = "animeheaven" if args.site == "animeheaven" or parse_anime_id(args.anime) else "animepahe"
    provider = heaven if site == "animeheaven" else api
    session = parse_anime_id(args.anime) if site == "animeheaven" else parse_anime_session(args.anime)
    if session:
        title = provider.anime_title(session)
    else:
        results = provider.search(args.anime)
        if not results:
            print("No anime found.")
            return 1
        session, title = results[0].session, results[0].title
    print(f"Anime: {title} ({site})")
    episodes = provider.episodes(session)
    wanted = set(parse_episode_selection(args.episodes, [e.number for e in episodes]))
    chosen = [e for e in episodes if e.number in wanted]
    if not chosen:
        print("No matching episodes.")
        return 1
    print(f"Downloading {len(chosen)} episode(s) to {settings.download_dir}")

    manager = DownloadManager(api, settings, animeheaven=heaven)
    manager.add(title, session, chosen, site=site)
    return _run_until_done(manager)


def _run_until_done(manager: DownloadManager) -> int:
    try:
        while manager.is_busy():
            line = " | ".join(
                f"E{format_episode(t.episode.number)} {t.status.value} {t.progress:4.0%} {format_speed(t.speed)}"
                for t in manager.snapshot() if not t.status.finished
            )
            print("\r" + line[:200].ljust(200), end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        manager.shutdown()
        print("\nCancelled.")
        return 130
    print()
    failed = 0
    for task in manager.snapshot():
        print(f"E{format_episode(task.episode.number)}: {task.status.value} {task.output_path} {task.message}".rstrip())
        failed += task.status == Status.FAILED
    return 1 if failed else 0


def cmd_batch(args: argparse.Namespace) -> int:
    """Look up a list of names (or the shows in a folder) and queue smaller copies."""
    settings, api = _build(args)
    if args.output:
        settings.download_dir = args.output
    if args.audio:
        settings.audio = args.audio
    if args.parallel:
        settings.max_parallel_episodes = args.parallel
    _apply_verify(settings, args)
    settings.normalize()
    heaven = _heaven(settings)
    site = args.site
    provider = heaven if site == "animeheaven" else api

    if args.folder:
        shows = scan_library(args.folder)
        if not shows:
            print(f"No video files found in {args.folder}")
            return 1
        items = items_from_library(shows)
        mode = args.episodes or "same"
    else:
        names: list[str] = list(parse_name_list("\n".join(args.name or [])))
        if args.list:
            names += parse_name_list(Path(args.list).read_text(encoding="utf-8-sig"))
        names = parse_name_list("\n".join(names))
        if not names:
            print("Give names with --name, a text file with --list, or a folder with --folder.")
            return 1
        items = items_from_names(names)
        mode = args.episodes or "all"
    policy = QualityPolicy(args.policy, args.quality, args.allow_av1)
    destination = None  # None: whatever Settings says
    if args.into_source:
        if not args.folder:
            print("--into-source needs --folder (the folder the shows are scanned from).")
            return 1
        destination = Destination("source", copy=args.copy)
    elif args.transfer_to:
        destination = Destination("folder", args.transfer_to, args.copy)

    print(f"Looking up {len(items)} show(s) on {site}…")
    resolve_items(items, provider.search, alt_names_from_anilist(DetailsClient()))
    plan_total = 0
    for item in items:
        have = f" (you have {len(item.have)} ep, {item.existing_resolution or '?'}p)" if item.have else ""
        if item.match is None:
            print(f"  ✖ {item.name}{have}: {item.note}")
            continue
        try:
            episodes = provider.episodes(item.match.session)
        except Exception as exc:  # noqa: BLE001
            print(f"  ✖ {item.name}: could not list episodes ({exc})")
            item.match = None
            continue
        numbers = [e.number for e in episodes]
        wanted = select_episode_numbers(item, numbers, mode)
        count = len(wanted)
        plan_total += count
        hint = numbering_note(item, numbers) if mode == "same" else ""
        example = (preview_target(item, destination, policy, wanted[0], settings.transfer_dir) if wanted else "")
        print(f"  ✔ {item.name}{have} → {item.match.title} ({item.score:.0%}): {count} episode(s), "
              f"{policy.describe(item.existing_resolution) if site == 'animepahe' else 'the site has one quality'}"
              + (f"\n      ! {hint}" if hint else "") + (f"\n      \u2192 e.g. {example}" if example else ""))
    matched = [i for i in items if i.match is not None]
    if args.dry_run or not matched:
        print(f"\n{len(matched)} of {len(items)} matched, {plan_total} episode(s). Nothing queued"
              + (" (dry run)." if args.dry_run else "."))
        return 0 if matched else 1
    if not args.yes and input(f"\nQueue {plan_total} episode(s) from {len(matched)} show(s)? [y/N] ").strip().lower() != "y":
        print("Cancelled.")
        return 0

    manager = DownloadManager(api, settings, animeheaven=heaven)
    results = queue_items(matched, provider, manager, site, mode, policy, destination=destination)
    for r in results:
        if r.note:
            print(f"  {r.item.name}: {r.note}")
    print(f"Queued {sum(r.queued for r in results)} episode(s) into {settings.download_dir}")
    return _run_until_done(manager)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="AnimePaheDL cli", description="AnimePahe downloader")
    parser.add_argument("--base-url", help="Site address, e.g. https://animepahe.pw")
    parser.add_argument("--cookie", action="append", help="Extra cookie NAME=VALUE (e.g. cf_clearance=...)")
    parser.add_argument("--user-agent", help="User-Agent of the browser that produced cf_clearance")
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="Search anime by title")
    search.add_argument("query")
    search.add_argument("--site", choices=("animepahe", "animeheaven"), default="animepahe")
    search.set_defaults(func=cmd_search)

    japanese = sub.add_parser("japanese", help="Look up an English title on MyAnimeList and print its Japanese (romaji) title")
    japanese.add_argument("title")
    japanese.set_defaults(func=cmd_japanese)

    download = sub.add_parser("download", help="Download episodes")
    download.add_argument("anime", help="Anime URL, session id or search text (first hit is used)")
    download.add_argument("--site", choices=("animepahe", "animeheaven"), default="animepahe",
                          help="Where to download from (an animeheaven.me/anime.php?... link picks it automatically)")
    download.add_argument("-e", "--episodes", default="all", help="e.g. 1-12,15 or 20- (default: all)")
    download.add_argument("-q", "--quality", type=int, choices=(1080, 720, 480, 360))
    download.add_argument("-a", "--audio", choices=("jpn", "eng", "any"))
    download.add_argument("-o", "--output", help="Download folder")
    download.add_argument("-p", "--parallel", type=int, help="Episodes downloaded at the same time")
    download.add_argument("--japanese-names", action="store_true",
                          help="Rename the file and folder to the Japanese title (MyAnimeList) once downloaded")
    download.add_argument("--verify", choices=VERIFY_MODES,
                          help="Check each finished file (default quick: length, streams, size; full also decodes it)")
    download.add_argument("--transfer-to", metavar="LIBRARY",
                          help="Move finished episodes into this library folder, named like the files already there")
    download.add_argument("--copy", action="store_true", help="With --transfer-to: copy instead of move")
    download.set_defaults(func=cmd_download)

    batch = sub.add_parser("batch", help="Look up a list of names or the shows in a folder and download smaller copies")
    batch.add_argument("--name", action="append", help="A show name (repeat for several)")
    batch.add_argument("--list", help="Text file with one show name per line")
    batch.add_argument("--folder", help="A folder of shows you already have (one sub-folder per show, or loose files)")
    batch.add_argument("--site", choices=("animepahe", "animeheaven"), default="animepahe")
    batch.add_argument("--policy", choices=POLICIES, default="below",
                       help="below: one step under your files (default); smallest: the smallest version; "
                            "fixed: best version up to --quality")
    batch.add_argument("--quality", type=int, default=480, choices=(1080, 720, 480, 360),
                       help="Cap for --policy fixed (default 480)")
    batch.add_argument("--episodes", choices=EPISODE_MODES,
                       help="same = the episodes you have (default for --folder), missing = the ones you lack, "
                            "all = everything (default for names)")
    batch.add_argument("--allow-av1", action="store_true", help="Also consider AV1 files (smaller, play on fewer devices)")
    batch.add_argument("-a", "--audio", choices=("jpn", "eng", "any"))
    batch.add_argument("-o", "--output", help="Download folder")
    batch.add_argument("-p", "--parallel", type=int, help="Episodes downloaded at the same time")
    batch.add_argument("--verify", choices=VERIFY_MODES,
                       help="Check each finished file (default quick: length, streams, size; full also decodes it)")
    batch.add_argument("--into-source", action="store_true",
                       help="With --folder: put each finished episode back into the folder it was scanned from, "
                            "named like your files there")
    batch.add_argument("--transfer-to", metavar="LIBRARY",
                       help="Move finished episodes into this library folder, named like the files already there")
    batch.add_argument("--copy", action="store_true", help="With --transfer-to: copy instead of move")
    batch.add_argument("--dry-run", action="store_true", help="Only show what would be downloaded")
    batch.add_argument("-y", "--yes", action="store_true", help="Do not ask for confirmation")
    batch.set_defaults(func=cmd_batch)

    verify = sub.add_parser("verify", help="Check video files for missing pieces, wrong length or damage")
    verify.add_argument("files", nargs="+")
    verify.add_argument("--duration", help="Expected length, e.g. 24:00 or 00:23:40")
    verify.add_argument("--height", type=int, help="Expected picture height in pixels (e.g. 720)")
    verify.add_argument("--full", action="store_true", help="Also decode every frame (slow)")
    verify.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except CloudflareChallenge as exc:
        print(f"\n{exc}\nOpen the site in your browser, copy the cf_clearance cookie and your "
              "browser's User-Agent, then pass --cookie cf_clearance=... --user-agent \"...\"",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
