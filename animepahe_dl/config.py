"""Persistent application settings stored as JSON in the user's app-data folder."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "AnimePaheDL"
DEFAULT_BASE_URL = "https://animepahe.pw"
SITES = ("animepahe", "animeheaven")
SITE_LABELS = {"animepahe": "AnimePahe", "animeheaven": "AnimeHeaven"}
DEFAULT_ANIMEHEAVEN_URL = "https://animeheaven.me"
QUALITIES = (1080, 720, 480, 360)
AUDIO_CHOICES = ("jpn", "eng", "any")
AUDIO_LABELS = {"jpn": "Japanese (sub)", "eng": "English (dub)", "any": "Any audio"}


PORTABLE_MARKERS = ("portable.txt", "portable.flag")


def app_dir() -> Path:
    """Folder of the exe (frozen build) or of the project (running from source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def portable_root(folder: Path | None = None) -> Path | None:
    """The app folder when it is a portable install (a ``portable.txt`` file lies next to the exe)."""
    folder = folder or app_dir()
    return folder if any((folder / marker).is_file() for marker in PORTABLE_MARKERS) else None


def is_portable() -> bool:
    return bool(os.environ.get("ANIMEPAHEDL_DATA")) or portable_root() is not None


def app_data_dir() -> Path:
    """Where settings, library and the verification browser live.

    Portable install (``portable.txt`` next to the exe, or ``ANIMEPAHEDL_DATA`` set): ``<app folder>\\data``
    so everything moves with the folder. Otherwise %APPDATA%\\AnimePaheDL on Windows, ~/.config/AnimePaheDL
    elsewhere."""
    override = os.environ.get("ANIMEPAHEDL_DATA")
    if override:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path
    root = portable_root()
    if root:
        path = root / "data"
        path.mkdir(parents=True, exist_ok=True)
        return path
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    path = base / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_download_dir() -> Path:
    root = portable_root()
    if root:
        return root / "Anime"
    if sys.platform == "win32":
        return Path.home() / "Videos" / "Anime"
    return Path.home() / "Downloads" / "Anime"


@dataclass
class Settings:
    base_url: str = DEFAULT_BASE_URL
    animeheaven_url: str = DEFAULT_ANIMEHEAVEN_URL
    site: str = "animepahe"  # last used download site
    download_dir: str = field(default_factory=lambda: str(default_download_dir()))
    quality: int = 1080
    audio: str = "jpn"
    prefer_non_av1: bool = True
    max_parallel_episodes: int = 2
    segment_workers: int = 8
    ffmpeg_path: str = ""
    # After a download finishes, rename the file and folder to the anime's Japanese title (MyAnimeList).
    rename_japanese: bool = False
    transfer_dir: str = ""  # move finished episodes into this library folder (empty: leave them in download_dir)
    transfer_copy: bool = False  # copy instead of move
    verify_mode: str = "quick"  # check finished files: "off", "quick" (length, streams, size) or "full" (also decode)
    icon_style: str = "blade"  # built-in icon: "blade" or "classic"
    tray_icon: bool = True  # show a system-tray icon (needed for notifications)
    notify_finished: bool = True  # notification when the download queue empties
    notify_new_episodes: bool = True  # notification when the start-up check finds new watchlist episodes
    close_to_tray: bool = False  # closing the window keeps downloading in the tray
    setup_done: bool = False  # the first-run wizard has been shown
    check_updates: bool = True
    update_token: str = ""  # optional read-only GitHub token, needed while the repository is private
    dismissed_update: str = ""  # commit of the update banner the user closed
    last_update_check: float = 0.0
    filename_template: str = "{anime} - Episode {episode}"
    # Identity captured from the Cloudflare verification browser. Cloudflare binds
    # the cf_clearance cookie to the browser's User-Agent, so both must be reused.
    user_agent: str = ""
    cookies: dict[str, str] = field(default_factory=dict)

    @staticmethod
    def default_path() -> Path:
        return app_data_dir() / "settings.json"

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or cls.default_path()
        settings = cls()
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        known = {f.name for f in fields(cls)}
        for key, value in data.items():
            if key in known:
                setattr(settings, key, value)
        if "setup_done" not in data:  # settings from before the wizard existed: do not nag existing users
            settings.setup_done = True
        settings.normalize()
        return settings

    def save(self, path: Path | None = None) -> None:
        path = Path(path or self.default_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def normalize(self) -> None:
        self.base_url = (self.base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            self.base_url = "https://" + self.base_url
        self.animeheaven_url = (self.animeheaven_url or DEFAULT_ANIMEHEAVEN_URL).strip().rstrip("/")
        if not self.animeheaven_url.startswith(("http://", "https://")):
            self.animeheaven_url = "https://" + self.animeheaven_url
        self.transfer_dir = (self.transfer_dir or "").strip()
        if self.verify_mode not in ("off", "quick", "full"):
            self.verify_mode = "quick"
        if self.icon_style not in ("blade", "classic"):
            self.icon_style = "blade"
        if self.site not in SITES:
            self.site = "animepahe"
        try:
            self.quality = int(self.quality)
        except (TypeError, ValueError):
            self.quality = 1080
        if self.audio not in AUDIO_CHOICES:
            self.audio = "jpn"
        self.max_parallel_episodes = max(1, min(6, int(self.max_parallel_episodes or 1)))
        self.segment_workers = max(1, min(32, int(self.segment_workers or 8)))
        if not isinstance(self.cookies, dict):
            self.cookies = {}
        if not self.filename_template.strip():
            self.filename_template = "{anime} - Episode {episode}"
