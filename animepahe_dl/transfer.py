"""Move finished downloads into your own library and name them the way that library does.

The destination folder is looked at, not configured: the show's folder is found by name (also when it is
spelled in romaji or English, or has "Season N" sub-folders) and the existing file names show the convention -
``Show - 03 [1080p].mkv``, ``Show - S02E03 (720p).mp4``, ``Show Episode 03.mp4`` ... - which is applied to the
new episode. A file is never overwritten, and an episode the destination already has stays where it was
downloaded.
"""

from __future__ import annotations

import re
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .batch import (
    VIDEO_EXTENSIONS, BatchItem, Destination, QualityPolicy, clean_show_name, normalize_title, parse_episode_filename, season_of, similarity, strip_season,
)
from .utils import sanitize_filename

MATCH_THRESHOLD = 0.9  # folder names must be this similar to count as the same show
SAMPLE_LIMIT = 40  # files looked at when working out a convention
DEFAULT_SEASON_DIR = ("Season", " ", 1)  # word, gap, zero-pad width

_GROUP_PREFIX = re.compile(r"^\s*\[[^\]]*\]\s*")
_RES_TAG = re.compile(r"(?P<sep>[\s._-]*)(?P<open>[\[\(]?)\s*(?:2160|1440|1080|720|576|540|480|360|240)\s*[pP]\s*(?P<close>[\]\)]?)")
_SEASON_EP = re.compile(r"[Ss](?P<s>\d{1,2})(?P<mid>[ ._-]?)[Ee](?P<e>\d{1,4})")
_EP_WORD = re.compile(r"(?P<sep>[\s._-]*)(?P<word>Episode|Ep\.?|E)(?P<gap>\s*)(?P<num>\d{1,4})(?!\d)", re.I)
_DASH_EP = re.compile(r"(?P<sep>[\s._]+-[\s._]*)(?P<num>\d{1,4})(?:v\d)?(?=[\s._\[\(]|$)")
_TRAILING_EP = re.compile(r"(?P<sep>[\s._]+)(?P<num>\d{1,4})$")
_SEASON_DIR = re.compile(r"^(?P<word>season|series|s)(?P<gap>[ ._-]*)(?P<num>\d{1,2})$", re.I)
_SEASON_DIR_ORDINAL = re.compile(r"^(?P<num>\d{1,2})(?:st|nd|rd|th)[ ._-]*season$", re.I)


# ---------------------------------------------------------------------------- naming convention
def _width(digits: str) -> int:
    """Zero-padding width of a number written as ``digits`` (1 means not padded)."""
    return len(digits) if digits.startswith("0") and len(digits) > 1 else 1


@dataclass(frozen=True)
class NameStyle:
    """``<name><episode token>[ <resolution tag>]``, e.g. "Sousou no Frieren" + " - S01E03" + " [1080p]".

    ``token`` holds ``{s}`` and/or ``{e}`` placeholders for the (padded) season and episode numbers."""

    name: str
    token: str = " - {e}"
    ep_width: int = 2
    season_width: int = 2
    res_open: str | None = None  # None: no resolution tag; else "[", "(" or "" (a bare 1080p)
    res_close: str = ""
    res_sep: str = " "  # what stands before the tag: " ", "." ...

    def with_name(self, name: str) -> "NameStyle":
        return NameStyle(name, self.token, self.ep_width, self.season_width, self.res_open, self.res_close,
                         self.res_sep)

    @property
    def has_season(self) -> bool:
        return "{s}" in self.token

    def render(self, season: int | None, episode: float, resolution: int | None, extension: str) -> str:
        whole, frac = divmod(float(episode), 1)
        number = f"{int(whole):0{self.ep_width}d}" + (f"{frac:g}"[1:] if frac else "")
        text = self.token.replace("{s}", f"{season or 1:0{self.season_width}d}").replace("{e}", number)
        tag = f"{self.res_sep}{self.res_open}{resolution}p{self.res_close}" if self.res_open is not None and resolution else ""
        return sanitize_filename(f"{self.name}{text}{tag}") + extension


def _blank_tags(stem: str) -> str:
    return re.sub(r"[\[\(\{][^\]\)\}]*[\]\)\}]", lambda m: " " * len(m.group(0)), stem)


def _find_token(stem: str) -> tuple[int, int, str, int, int] | None:
    """(start, end, token template, episode width, season width) of the episode number in a file name."""
    plain = _blank_tags(stem)
    match = _SEASON_EP.search(plain)
    if match:
        lead = re.search(r"[\s._-]*$", plain[:match.start()]).group(0)  # type: ignore[union-attr]
        token = f"{lead}S{{s}}{match.group('mid')}E{{e}}"
        return match.start() - len(lead), match.end(), token, _width(match.group("e")), _width(match.group("s"))
    for pattern in (_EP_WORD, _DASH_EP, _TRAILING_EP):
        match = pattern.search(plain)
        if match:
            word = (match.group("word") + match.group("gap")) if pattern is _EP_WORD else ""
            return match.start(), match.end(), f"{match.group('sep')}{word}{{e}}", _width(match.group("num")), 2
    return None


def infer_style(filenames: list[str]) -> NameStyle | None:
    """The most common naming convention among ``filenames`` (None when none has an episode number)."""
    found: list[NameStyle] = []
    for filename in filenames[:SAMPLE_LIMIT]:
        stem = Path(filename).stem
        token = _find_token(stem)
        if not token:
            continue
        start, end, text, ep_width, season_width = token
        name = _GROUP_PREFIX.sub("", stem[:start]).strip()
        res = _RES_TAG.search(stem[end:])
        found.append(NameStyle(name=name, token=text, ep_width=ep_width, season_width=season_width,
                               res_open=res.group("open") if res else None, res_close=res.group("close") if res else "",
                               res_sep=(res.group("sep") or " ") if res else " "))
    if not found:
        return None
    shape = lambda s: (s.token, s.ep_width, s.season_width, s.res_open, s.res_close, s.res_sep)  # noqa: E731
    top, _ = Counter(shape(s) for s in found).most_common(1)[0]
    same = [s for s in found if shape(s) == top]
    return Counter(same).most_common(1)[0][0]


def default_style(name: str, season_dirs: bool) -> NameStyle:
    """The convention used when the destination has nothing to learn from."""
    return NameStyle(name=name, token=" - S{s}E{e}" if season_dirs else " - {e}")


# ---------------------------------------------------------------------------- reading the destination
def _video_files(folder: Path, recursive: bool = False) -> list[Path]:
    try:
        entries = folder.rglob("*") if recursive else folder.iterdir()
        return sorted(p for p in entries if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS)
    except OSError:
        return []


def _subdirs(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


def _season_dir_parts(name: str) -> tuple[str, str, int, int] | None:
    """(word, gap, pad width, season number) of a season folder name; word 'ordinal' is "2nd Season"."""
    match = _SEASON_DIR.match(name)
    if match:
        return match.group("word"), match.group("gap"), _width(match.group("num")), int(match.group("num"))
    match = _SEASON_DIR_ORDINAL.match(name)
    if match:
        return "ordinal", " ", 1, int(match.group("num"))
    return None


def season_dir_style(show_dir: Path) -> tuple[str, str, int] | None:
    """(word, gap, pad width) of the "Season 2" / "S02" / "2nd Season" sub-folders in ``show_dir``; None if none."""
    found = [parts[:3] for d in _subdirs(show_dir) if (parts := _season_dir_parts(d.name))]
    return Counter(found).most_common(1)[0][0] if found else None


def season_dir_name(style: tuple[str, str, int], season: int) -> str:
    word, gap, width = style
    if word == "ordinal":
        suffix = "th" if 10 <= season % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(season % 10, "th")
        return f"{season}{suffix} Season"
    return f"{word}{gap}{season:0{width}d}"


def _multi_season_files(folder: Path) -> bool:
    return any((parse_episode_filename(f.name).season or 1) > 1 for f in _video_files(folder))


def find_show_dir(root: Path, titles: list[str], season: int | None) -> Path | None:
    """The folder in ``root`` that holds this show and season; ``titles`` are the spellings it may have."""
    wanted_season = season or 1
    keys = {normalize_title(strip_season(t)) for t in titles if t}
    best: tuple[float, Path] | None = None
    children = _subdirs(root)
    candidates = list(children)
    for child in children[:80]:  # libraries grouped by letter or status: "A/Attack on Titan", "Ongoing/Show"
        if _season_dir_parts(child.name) is None and not _video_files(child):
            candidates += _subdirs(child)
    for folder in candidates:
        base = strip_season(clean_show_name(folder.name) or folder.name)
        if not normalize_title(base):
            continue
        score = 1.0 if normalize_title(base) in keys else max((similarity(base, strip_season(t)) for t in titles if t),
                                                              default=0.0)
        if score < MATCH_THRESHOLD:
            continue
        their = season_of(folder.name)
        if their is not None:  # "Show S2" / "Show 2nd Season" folders hold that season only
            fits = their == wanted_season
        elif wanted_season == 1:
            fits = True
        else:  # a plain "Show" folder only takes later seasons if it is already organised that way
            fits = bool(season_dir_style(folder)) or _multi_season_files(folder)
        if fits and (best is None or score > best[0]):
            best = (score, folder)
    return best[1] if best else None


def _neighbour_season_files(show_dir: Path, season: int) -> list[Path]:
    """Files of the season folder closest to ``season`` (the one before it if there is one)."""
    folders = []
    for d in _subdirs(show_dir):
        parts = _season_dir_parts(d.name)
        if parts and _video_files(d):
            folders.append((parts[3], d))
    if not folders:
        return []
    earlier = [f for f in folders if f[0] < season]
    number, folder = max(earlier) if earlier else min(folders)
    return _video_files(folder)


def library_uses_season_dirs(root: Path) -> bool:
    """True when most show folders (that have sub-folders at all) use "Season N" sub-folders."""
    with_dirs = [f for f in _subdirs(root)[:60] if _subdirs(f)]
    return bool(with_dirs) and sum(1 for f in with_dirs if season_dir_style(f)) * 2 >= len(with_dirs)


def library_style(root: Path) -> NameStyle | None:
    """The convention most common across the whole destination (a sample of its shows)."""
    names: list[str] = []
    for show in _subdirs(root)[:40]:
        files = _video_files(show) or [f for d in _subdirs(show)[:2] for f in _video_files(d)]
        names += [f.name for f in files[:3]]
    return infer_style(names)


# ---------------------------------------------------------------------------- placing a file
@dataclass
class Placement:
    path: Path  # where the file goes
    skip: str = ""  # non-empty: leave the file where it is, and this is why


def plan_placement(root: Path, titles: list[str], new_folder_name: str, season: int | None, episode: float,
                   resolution: int | None, extension: str, allow_other_versions: bool = False) -> Placement:
    """Where "<show>, this season, this episode" belongs in ``root`` and what to call the file.

    ``titles``: the spellings to look for an existing folder under; ``new_folder_name``: the name for a
    new show folder (and for the file names inside it). With ``allow_other_versions`` an episode that is there
    in a different resolution does not count as present (a smaller copy of a file you already have)."""
    root = Path(root)
    base_name = strip_season(new_folder_name) or new_folder_name
    uses_dirs = library_uses_season_dirs(root)
    wanted_season = season or 1
    show_dir = find_show_dir(root, titles, season)

    if show_dir is not None:
        dir_style = season_dir_style(show_dir)
        target_dir = show_dir / season_dir_name(dir_style, wanted_season) if dir_style else show_dir
        samples = (_video_files(target_dir)
                   or (_neighbour_season_files(show_dir, wanted_season) if dir_style else [])
                   or _video_files(show_dir, recursive=True))
        style = infer_style([f.name for f in samples])
        if style is None:
            learned = library_style(root) or default_style(base_name, uses_dirs)
            style = learned.with_name(clean_show_name(show_dir.name) or base_name)
    else:
        if wanted_season > 1 and not uses_dirs:
            target_dir = root / sanitize_filename(f"{base_name} Season {wanted_season}")  # a sibling folder
        else:
            target_dir = root / sanitize_filename(base_name)
            if uses_dirs or wanted_season > 1:
                target_dir = target_dir / season_dir_name(DEFAULT_SEASON_DIR, wanted_season)
        learned = library_style(root) or default_style(base_name, uses_dirs)
        style = learned.with_name(base_name)

    have = set()
    for f in _video_files(target_dir):
        parsed = parse_episode_filename(f.name)
        if allow_other_versions and parsed.resolution != resolution:
            continue
        have.add(parsed.number)
    if float(episode) in have:
        return Placement(path=target_dir, skip="that episode is already in the destination folder")
    return Placement(path=target_dir / style.render(season, episode, resolution, extension))


def plan_in_folder(target_dir: Path, sample_names: list[str], fallback_name: str, season: int | None,
                   episode: float, resolution: int | None, extension: str,
                   allow_other_versions: bool = False) -> Placement:
    """Place an episode into a folder that is already known (the one your files were scanned from), named like
    ``sample_names`` (your files of that show). With no samples the files in the folder, then a plain default,
    are the model."""
    target_dir = Path(target_dir)
    style = infer_style(sample_names) or infer_style([f.name for f in _video_files(target_dir)])
    if style is None:
        style = default_style(strip_season(fallback_name) or fallback_name, bool(season and season > 1))
    have = set()
    for f in _video_files(target_dir):
        parsed = parse_episode_filename(f.name)
        if allow_other_versions and parsed.resolution != resolution:
            continue
        have.add(parsed.number)
    if float(episode) in have:
        return Placement(path=target_dir, skip="that episode is already in the destination folder")
    return Placement(path=target_dir / style.render(season, episode, resolution, extension))


LADDER = (1080, 720, 480, 360)


def example_resolution(policy: QualityPolicy, existing: int | None) -> int:
    """The resolution a copy will probably have, for showing an example name."""
    if policy.kind == "smallest":
        return LADDER[-1]
    if policy.kind == "fixed":
        return max((r for r in LADDER if r <= policy.value), default=LADDER[-1])
    if existing:
        return next((r for r in LADDER if r < existing), LADDER[-1])
    return 480


def preview_target(item: BatchItem, destination: Destination | None, policy: QualityPolicy, episode: float,
                   settings_dir: str = "") -> str:
    """Where and under what name an episode of ``item`` would be saved, e.g. ``Dandadan/Season 2/Dandadan - S02E03
    [480p].mp4`` (the folder part is relative to the library root). '' when it stays in the download folder."""
    kind = destination.kind if destination else ("folder" if settings_dir else "none")
    folder = destination.folder if destination and destination.kind == "folder" else settings_dir
    resolution = example_resolution(policy, item.existing_resolution)
    season = item.season
    if kind == "source" and item.directory:
        target = Path(item.directory)
        placement = plan_in_folder(target, item.samples, item.name, season, episode, resolution, ".mp4",
                                   allow_other_versions=True)
        return f"{target.name}/{placement.path.name}" if not placement.skip else ""
    if kind == "folder" and folder and Path(folder).is_dir():
        root = Path(folder)
        placement = plan_placement(root, [item.match.title if item.match else item.name], item.match.title if item.match
                                   else item.name, season, episode, resolution, ".mp4", allow_other_versions=True)
        if placement.skip:
            return ""
        try:
            return placement.path.relative_to(root).as_posix()
        except ValueError:
            return str(placement.path)
    return ""


def transfer_file(source: Path, placement: Placement, copy: bool = False) -> Path:
    """Move (or copy) ``source`` to ``placement``; never overwrites. Returns the final path."""
    if placement.skip:
        raise FileExistsError(placement.skip)
    target = Path(placement.path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"{target.name} already exists in {target.parent}")
    if copy:
        shutil.copy2(source, target)
    else:
        shutil.move(str(source), str(target))
        try:
            source.parent.rmdir()  # the show folder in the download directory, once it is empty
        except OSError:
            pass
    return target
