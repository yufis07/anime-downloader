"""Batch import: turn a list of anime names, or a folder you already have, into queued downloads
of smaller copies.

* :func:`parse_name_list` reads one show per line.
* :func:`scan_library` reads a folder (one sub-folder per show, or loose files named like
  ``[Group] Show - 03 [1080p].mkv``) and records which episodes you have and at what resolution.
* :func:`find_match` picks the best search result for a name.
* :class:`QualityPolicy` + :func:`pick_source` choose the smaller version of an episode.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .animepahe import Anime, Source
from .mal import _normalize as normalize_title

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".ts", ".m4v", ".webm", ".mov", ".wmv", ".flv"}
MIN_MATCH_SIMILARITY = 0.6
UNKNOWN_RESOLUTION_FALLBACK = 480  # target when the resolution of your files cannot be told

_BRACKETS = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")
_RESOLUTION = re.compile(r"(?<!\d)(2160|1440|1080|900|720|576|540|480|360|240)\s*[pP](?![a-z])")
_RESOLUTION_WXH = re.compile(r"(?<!\d)\d{3,4}\s*[xX]\s*(2160|1440|1080|720|576|480|360)(?!\d)")
_SEASON_EP = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,4})")
_EPISODE_WORD = re.compile(r"(?:\bEpisode|\bEp\.?|\bE)\s*(\d{1,4}(?:\.\d)?)\b", re.I)
_DASH_NUMBER = re.compile(r"[\s._]-[\s._]*(\d{1,4}(?:\.\d)?)(?:v\d)?(?=[\s._\[\(]|$)")
_TRAILING_NUMBER = re.compile(r"[\s._](\d{1,4})(?:v\d)?$")


_ROMAN = {"II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
_SEASON_PATTERNS = (
    re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\s+season\b", re.I),
    re.compile(r"\bseason\s*(\d{1,2})\b", re.I),
    re.compile(r"(?<![A-Za-z0-9])S(\d{1,2})(?=[\s._\-\]\)]|$|E\d)", re.I),
)
_TRAILING_ROMAN = re.compile(r"(?:^|\s)(II|III|IV|V|VI)\s*$")
_TRAILING_DIGIT = re.compile(r"\s([2-9])\s*$")
_SEASON_STRIP = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)\s+season\b|\bseason\s*\d{1,2}\b|(?<![A-Za-z0-9])S\d{1,2}(?=[\s._\-\]\)]|$)", re.I)


def season_of(text: str) -> int | None:
    """The season a title or folder name asks for ("Show 2nd Season", "Show Season 2", "Show S02", "Show II",
    "Show 2"); None when it names none (which means the first season)."""
    text = _BRACKETS.sub(lambda m: m.group(0) if re.search(r"season|S\d", m.group(0), re.I) else " ", text or "")
    text = re.sub(r"[._]+", " ", text)
    for pattern in _SEASON_PATTERNS:
        match = pattern.search(text)
        if match:
            return int(match.group(1))
    match = _TRAILING_ROMAN.search(text.strip())
    if match:
        return _ROMAN[match.group(1)]
    match = _TRAILING_DIGIT.search(text.strip())
    return int(match.group(1)) if match else None


def strip_season(text: str) -> str:
    """The title without its season marker, for comparing names."""
    text = re.sub(r"[._]+", " ", text or "")
    text = _SEASON_STRIP.sub(" ", text)
    text = _TRAILING_ROMAN.sub(" ", text.strip())
    text = _TRAILING_DIGIT.sub(" ", text.strip()) if season_of(text) else text
    return re.sub(r"\s+", " ", text).strip(" -:")


def season_queries(name: str, season: int | None) -> list[str]:
    """Spellings of "<name> season N" the sites use, to search with when the season is 2 or more."""
    base = strip_season(name)
    if not season or season < 2:
        return [name]
    ordinal = {2: "2nd", 3: "3rd"}.get(season, f"{season}th")
    return list(dict.fromkeys([name, f"{base} Season {season}", f"{base} {ordinal} Season", f"{base} {season}"]))


def clean_show_name(text: str) -> str:
    """A folder or file stem without release tags: '[Group] Frieren (2023) [1080p]' -> 'Frieren'."""
    text = _BRACKETS.sub(" ", text)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\b(?:S\d{1,2}|Season\s*\d+)\b", " ", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip(" -")


def parse_name_list(text: str) -> list[str]:
    """One show per line; blank lines and lines starting with '#' are ignored; duplicates are dropped."""
    names, seen = [], set()
    for line in (text or "").splitlines():
        name = line.strip().lstrip("﻿").strip()
        name = re.sub(r"^[-*•]\s+|^\d+[.)]\s+", "", name)  # bullets and numbering
        if not name or name.startswith("#"):
            continue
        key = normalize_title(name)
        if key and key not in seen:
            seen.add(key)
            names.append(name)
    return names


@dataclass
class ParsedFile:
    show: str
    number: float | None
    resolution: int | None
    season: int | None = None


def parse_resolution(text: str) -> int | None:
    match = _RESOLUTION.search(text) or _RESOLUTION_WXH.search(text)
    return int(match.group(1)) if match else None


def parse_episode_filename(filename: str) -> ParsedFile:
    """Show name, episode number and resolution from a file name (any of them may be missing)."""
    stem = Path(filename).stem
    resolution = parse_resolution(stem)
    plain = _BRACKETS.sub(lambda m: " " * len(m.group(0)), stem)  # tags like [1080p] or (BD) do not hold the number
    plain = plain.replace("_", " ")
    number: float | None = None
    cut = len(plain)
    for pattern, group in ((_SEASON_EP, 2), (_EPISODE_WORD, 1), (_DASH_NUMBER, 1), (_TRAILING_NUMBER, 1)):
        match = pattern.search(plain)
        if match:
            number = float(match.group(group))
            cut = match.start()
            break
    show = clean_show_name(stem[:cut] if number is not None else stem)
    season = season_match = _SEASON_EP.search(plain)
    season = int(season_match.group(1)) if season_match else season_of(stem[:cut] if number is not None else stem)
    return ParsedFile(show=show, number=number, resolution=resolution, season=season)


@dataclass
class LibraryShow:
    name: str
    episodes: dict[float, ParsedFile] = field(default_factory=dict)
    bytes: int = 0
    folder: str = ""
    season: int | None = None  # 2 or more for later seasons; None for the first season
    files: list[Path] = field(default_factory=list)  # the video files that make up this show / season

    @property
    def directory(self) -> str:
        """The folder holding most of these files: where copies of this show / season belong."""
        if not self.files:
            return self.folder
        parents = [str(f.parent) for f in self.files]
        return max(set(parents), key=parents.count)

    @property
    def search_name(self) -> str:
        """The name to look up, with the season spelled out when it is not the first."""
        return f"{self.name} Season {self.season}" if self.season and self.season > 1 else self.name

    @property
    def resolution(self) -> int | None:
        """The highest resolution among the files whose name tells it."""
        known = [p.resolution for p in self.episodes.values() if p.resolution]
        return max(known) if known else None


def scan_library(root: Path | str) -> list[LibraryShow]:
    """Shows found under ``root``: every sub-folder that holds video files is one show (its name is the
    folder name); video files directly in ``root`` are grouped by the show name in their file name.

    Seasons are kept apart: ``Show/Season 2/...``, a folder named ``Show S2``, or files named ``S02E03`` each
    become their own entry, so episode numbers of different seasons never mix."""
    root = Path(root)
    shows: dict[tuple[str, int], LibraryShow] = {}

    def add(name: str, season: int | None, path: Path, parsed: ParsedFile, folder: str) -> None:
        key = normalize_title(name)
        if not key:
            return
        show = shows.setdefault((key, season or 1), LibraryShow(name=name, folder=folder, season=season))
        try:
            show.bytes += path.stat().st_size
        except OSError:
            pass
        number = parsed.number if parsed.number is not None else float(len(show.episodes) + 1000)  # unnumbered file
        show.episodes.setdefault(number, parsed)
        show.files.append(path)

    if not root.is_dir():
        return []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith(".") or entry.name.lower() in {"$recycle.bin", "system volume information"}:
            continue
        if entry.is_dir():
            name = clean_show_name(entry.name) or entry.name
            folder_season = season_of(entry.name)
            for path in sorted(entry.rglob("*")):
                if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
                    parsed = parse_episode_filename(path.name)
                    if parsed.resolution is None:  # the folder name may carry the tag: "Show [1080p]"
                        parsed.resolution = parse_resolution(entry.name)
                    season = parsed.season
                    for parent in path.relative_to(entry).parents:  # "Season 2" folders between the show and the file
                        if season is None and parent.name:
                            season = season_of(parent.name) or (1 if re.fullmatch(r"(?i)season\s*0*1|s0*1", parent.name) else None)
                    add(name, season or folder_season, path, parsed, str(entry))
        elif entry.is_file() and entry.suffix.lower() in VIDEO_EXTENSIONS:
            parsed = parse_episode_filename(entry.name)
            add(parsed.show or entry.stem, parsed.season, entry, parsed, str(root))
    return sorted(shows.values(), key=lambda s: (s.name.lower(), s.season or 1))


# ---------------------------------------------------------------------------- matching
def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalize_title(a), normalize_title(b)).ratio()


def _season_score(wanted_names: list[str], wanted_season: int, anime: Anime) -> tuple[float, int]:
    """(similarity of the titles without their season markers, scaled down when the season differs; the
    season the title is for)."""
    base = max(similarity(strip_season(n), strip_season(anime.title)) for n in wanted_names if n)
    their = season_of(anime.title) or 1
    return (base if their == wanted_season else base * 0.5), their


def find_match(name: str, results: Iterable[Anime], extra_names: Iterable[str] = (),
               season: int | None = None) -> tuple[Anime | None, float]:
    """Best search result for ``name`` (also compared with ``extra_names``, e.g. its romaji title).

    Seasons count: a title for a different season than the one asked for ("Show 2nd Season" when you
    gave "Show") scores half, so it is never taken for the match. Otherwise the most similar title wins,
    if it is similar enough. Returns (match or None, similarity 0..1)."""
    names = [name, *extra_names]
    wanted = season or season_of(name) or 1
    best: Anime | None = None
    best_score = 0.0
    for anime in results:
        score, _ = _season_score(names, wanted, anime)
        if score > best_score:
            best, best_score = anime, score
    if best is not None and best_score >= MIN_MATCH_SIMILARITY:
        return best, best_score
    return None, best_score


def other_season_note(name: str, results: Iterable[Anime], season: int | None = None) -> str:
    """"Found 'X' but it is season 1" when the only close titles are for another season (else '')."""
    wanted = season or season_of(name) or 1
    best, best_season, best_score = None, 1, 0.0
    for anime in results:
        base = similarity(strip_season(name), strip_season(anime.title))
        their = season_of(anime.title) or 1
        if their != wanted and base > best_score:
            best, best_season, best_score = anime, their, base
    if best is not None and best_score >= MIN_MATCH_SIMILARITY:
        return f"Only “{best.title}” (season {best_season}) was found, but you asked for season {wanted}."
    return ""


@dataclass
class BatchItem:
    name: str  # as typed, or the folder / file name
    source: str = "list"  # "list" or "folder"
    have: dict[float, ParsedFile] = field(default_factory=dict)  # episodes found in the folder
    existing_resolution: int | None = None
    directory: str = ""  # folder your files of this show are in (folder source)
    samples: list[str] = field(default_factory=list)  # their file names: the naming convention to follow
    season: int | None = None  # 2 or more when a later season is wanted (None = the first one)
    match: Anime | None = None
    candidates: list[Anime] = field(default_factory=list)
    score: float = 0.0
    note: str = ""

    @property
    def matched(self) -> bool:
        return self.match is not None


def items_from_names(names: Iterable[str]) -> list[BatchItem]:
    return [BatchItem(name=n, season=season_of(n)) for n in names]


def items_from_library(shows: Iterable[LibraryShow]) -> list[BatchItem]:
    return [BatchItem(name=s.search_name, source="folder", have=dict(s.episodes),
                      existing_resolution=s.resolution, season=s.season, directory=s.directory,
                      samples=[f.name for f in s.files])
            for s in shows]


def resolve_items(
    items: list[BatchItem],
    search: Callable[[str], list[Anime]],
    alt_names: Callable[[str], list[str]] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Find each item's show with ``search``. For season 2 and later the usual spellings of "<name> season N"
    are searched. When nothing usable turns up, ``alt_names(name)`` (the show's other-language titles) is
    tried. Failures are written to ``item.note``, never raised."""
    for index, item in enumerate(items, 1):
        try:
            season = item.season or season_of(item.name)
            results: list[Anime] = []
            match, score, extra = None, 0.0, []

            def gather(queries: list[str]) -> None:
                nonlocal results, match, score
                for query in queries:
                    found = search(query)
                    results = results + [r for r in found if r.session not in {x.session for x in results}]
                    match, score = find_match(item.name, results, extra, season)
                    if match is not None:
                        return

            gather(season_queries(item.name, season))
            if match is None and alt_names is not None:
                try:
                    extra = [n for n in alt_names(strip_season(item.name)) if n and n != item.name]
                except Exception:  # noqa: BLE001 - the alternative names are a bonus
                    extra = []
                for alt in extra:
                    gather(season_queries(alt, season) if season and season > 1 else [alt])
                    if match is not None:
                        break
            item.candidates, item.match, item.score = results, match, score
            if match:
                item.note = ""
            elif not results:
                item.note = "No match found."
            else:
                item.note = other_season_note(item.name, results, season) or "Nothing similar enough was found."
        except Exception as exc:  # noqa: BLE001 - one bad lookup must not stop the batch
            item.match, item.candidates, item.note = None, [], f"Search failed: {exc}"
        if progress:
            progress(index, len(items))


# ---------------------------------------------------------------------------- which episodes
EPISODE_MODES = ("same", "missing", "all")


def select_episode_numbers(item: BatchItem, available: Iterable[float], mode: str) -> list[float]:
    """Episodes to fetch: ``same`` = the ones you already have, ``missing`` = the ones you lack, ``all``.
    A list item has no files, so ``same`` means everything for it."""
    available = sorted(set(available))
    if mode == "all" or (mode == "same" and not item.have):
        return available
    have = {n for n in item.have if n < 1000}  # unnumbered files are not episodes we can match
    if mode == "same":
        return [n for n in available if n in have]
    return [n for n in available if n not in have]


def numbering_note(item: BatchItem, available: Iterable[float]) -> str:
    """A hint when none of your episode numbers exist on the site (a different numbering, usually for a later
    season): "Your files are numbered 1-12 but the site lists 13-24"."""
    available = sorted(set(available))
    have = sorted(n for n in item.have if n < 1000)
    if not have or not available or set(have) & set(available):
        return ""
    fmt = lambda nums: f"{nums[0]:g}\u2013{nums[-1]:g}"  # noqa: E731
    return f"Your files are numbered {fmt(have)} but the site lists {fmt(available)} - check the season."


# ---------------------------------------------------------------------------- which quality
POLICIES = ("below", "smallest", "fixed")


@dataclass(frozen=True)
class QualityPolicy:
    """``below``: one step under the resolution of your files; ``smallest``: the smallest version offered;
    ``fixed``: the best version up to ``value`` p. Whatever the policy, a copy that is not smaller than the
    file you already have is never chosen."""

    kind: str = "below"
    value: int = 480
    allow_av1: bool = False  # AV1 files are smaller at the same resolution but play on fewer devices

    def describe(self, existing: int | None = None) -> str:
        if self.kind == "smallest":
            return "smallest available"
        if self.kind == "fixed":
            return f"up to {self.value}p"
        if existing:
            return f"below {existing}p"
        return f"up to {UNKNOWN_RESOLUTION_FALLBACK}p (resolution of your files unknown)"


def _size_key(source: Source) -> tuple:
    return (source.size_mb or 10**9, source.resolution, 0 if source.av1 else 1)


def pick_source(sources: list[Source], policy: QualityPolicy, audio: str = "jpn",
                existing_resolution: int | None = None) -> Source | None:
    """The version to download under ``policy``; None when no version is smaller than what you have."""
    if not sources:
        return None
    pool = sources
    if audio and audio != "any":
        pool = [s for s in sources if s.audio == audio] or sources
    if not policy.allow_av1 and any(not s.av1 for s in pool):
        pool = [s for s in pool if not s.av1]
    if existing_resolution:
        pool = [s for s in pool if s.resolution < existing_resolution]
        if not pool:
            return None

    kind, cap = policy.kind, policy.value
    if kind == "below":
        if existing_resolution:
            cap = existing_resolution - 1
        else:
            cap = UNKNOWN_RESOLUTION_FALLBACK
    if kind == "smallest":
        if all(s.size_mb for s in pool):  # the page told every size: the lightest file wins
            return min(pool, key=lambda s: (s.size_mb, s.resolution))
        return min(pool, key=lambda s: (s.resolution, 0 if s.av1 else 1))  # AV1 is smaller at equal resolution
    under = [s for s in pool if s.resolution <= cap]
    if under:
        best = max(s.resolution for s in under)
        return min((s for s in under if s.resolution == best), key=_size_key)
    return min(pool, key=lambda s: (s.resolution, _size_key(s)))


def _task_destination(item: BatchItem, destination: Destination | None) -> dict:
    """Keyword arguments for ``DownloadManager.add`` that send this item's episodes to ``destination``."""
    if destination is None:
        return {}  # whatever Settings says
    if destination.kind == "none":
        return {"transfer_dir": ""}  # explicitly stay in the download folder
    if destination.kind == "source" and item.directory:
        return {"transfer_dir": item.directory, "transfer_copy": destination.copy,
                "place_in": item.directory, "style_samples": list(item.samples)}
    if destination.kind == "folder" and destination.folder:
        return {"transfer_dir": destination.folder, "transfer_copy": destination.copy}
    return {}


# ---------------------------------------------------------------------------- queueing
def alt_names_from_anilist(details_client) -> Callable[[str], list[str]]:  # type: ignore[no-untyped-def]
    """``alt_names`` for :func:`resolve_items`: the romaji and English titles AniList knows for a name."""
    def alt(name: str) -> list[str]:
        found = details_client.fetch(name)
        return [found.romaji, found.english] if found else []
    return alt


@dataclass(frozen=True)
class Destination:
    """Where finished episodes of a batch go.

    ``kind``: ``none`` (stay in the download folder), ``source`` (back into the folder each show was scanned
    from, named like those files) or ``folder`` (into ``folder``: its show folders and naming are followed)."""

    kind: str = "none"
    folder: str = ""
    copy: bool = False

    def describe(self) -> str:
        if self.kind == "source":
            return "the folder they were scanned from"
        if self.kind == "folder":
            return self.folder
        return "the download folder"


@dataclass
class QueueResult:
    item: BatchItem
    queued: int = 0
    note: str = ""


def queue_items(items: list[BatchItem], provider, manager, site: str, mode: str,  # type: ignore[no-untyped-def]
                policy: QualityPolicy, progress: Callable[[int, int], None] | None = None,
                destination: Destination | None = None) -> list[QueueResult]:
    """Queue the chosen episodes of every matched item. ``provider`` is the site client
    (``episodes(session)``), ``manager`` a DownloadManager. Failures end up in the result's note."""
    results: list[QueueResult] = []
    todo = [i for i in items if i.match is not None]
    for index, item in enumerate(todo, 1):
        result = QueueResult(item)
        results.append(result)
        try:
            episodes = provider.episodes(item.match.session)
            wanted = set(select_episode_numbers(item, [e.number for e in episodes], mode))
            chosen = [e for e in episodes if e.number in wanted]
            if not chosen:
                result.note = ((numbering_note(item, [e.number for e in episodes]) if mode == "same" else "")
                               or "Nothing to download for this show.")
            else:
                where = _task_destination(item, destination)
                added = manager.add(item.match.title, item.match.session, chosen, site=site, poster=item.match.poster,
                                    season=item.season, **where,
                                    policy=policy if site == "animepahe" else None,
                                    existing_resolution=item.existing_resolution if site == "animepahe" else None)
                result.queued = len(added)
                if len(added) < len(chosen):
                    result.note = f"{len(chosen) - len(added)} already in the queue."
        except Exception as exc:  # noqa: BLE001 - keep going with the other shows
            result.note = f"Failed: {exc}"
        if progress:
            progress(index, len(todo))
    return results
