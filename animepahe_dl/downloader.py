"""Download queue: resolves sources, downloads HLS streams and remuxes to MP4."""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

from . import kwik
from .animeheaven import AnimeHeaven
from .animepahe import AnimePahe, Episode, choose_source
from .batch import QualityPolicy, pick_source, season_of
from .transfer import find_show_dir, plan_in_folder, plan_placement, transfer_file
from .verify import parse_listed_duration, verify_file
from .config import Settings
from .hls import Cancelled, HlsDownloader, load_media_playlist
from .http import CloudflareChallenge
from .mal import MalLookup
from .utils import find_ffmpeg, format_episode, sanitize_filename


class Status(str, Enum):
    QUEUED = "Queued"
    RESOLVING = "Resolving"
    DOWNLOADING = "Downloading"
    MUXING = "Stitching via FFmpeg"
    VERIFYING = "Checking the file"
    MOVING = "Moving to your library"
    DONE = "Completed"
    SKIPPED = "Already exists"
    FAILED = "Failed"
    CANCELLED = "Cancelled"

    @property
    def finished(self) -> bool:
        return self in {Status.DONE, Status.SKIPPED, Status.FAILED, Status.CANCELLED}


_ids = itertools.count(1)


@dataclass
class DownloadTask:
    anime_title: str
    anime_session: str
    episode: Episode
    site: str = "animepahe"
    poster: str = ""
    policy: QualityPolicy | None = None  # batch downloads: which smaller version to take
    existing_resolution: int | None = None  # resolution of the file you already have
    season: int | None = None  # for naming and placing in your library; None = read it from the title
    verified: str = ""  # what the check of the finished file found ("Verified: 23:41, 1280x720")
    transfer_dir: str | None = None  # library folder for this download; None = the setting, "" = stay in downloads
    transfer_copy: bool | None = None  # copy instead of move; None = the setting
    place_in: str = ""  # an exact folder to put the file in (batch from a scanned folder)
    style_samples: list[str] = field(default_factory=list)  # your file names there: the convention to follow
    id: int = field(default_factory=lambda: next(_ids))
    status: Status = Status.QUEUED
    source_label: str = ""
    segments_done: int = 0
    segments_total: int = 0
    bytes_done: int = 0
    message: str = ""
    output_path: str = ""
    cloudflare_blocked: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _speed_window: list[tuple[float, int]] = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    SPEED_WINDOW = 5.0  # seconds

    def record_bytes(self, count: int) -> None:
        now = time.monotonic()
        with self._lock:
            self.bytes_done += count
            self._speed_window.append((now, count))
            self._trim(now)

    def _trim(self, now: float) -> None:
        while self._speed_window and now - self._speed_window[0][0] > self.SPEED_WINDOW:
            self._speed_window.pop(0)

    @property
    def speed(self) -> float:
        """Average bytes/second over the last few seconds (0 when nothing is flowing)."""
        if self.status != Status.DOWNLOADING:
            return 0.0
        now = time.monotonic()
        with self._lock:
            self._trim(now)
            if not self._speed_window:
                return 0.0
            span = max(now - self._speed_window[0][0], 1.0)
            return sum(b for _, b in self._speed_window) / span

    @property
    def remaining_bytes(self) -> float | None:
        """Bytes still to download, estimated from the share already done (None until a few % are in)."""
        if self.status != Status.DOWNLOADING or self.progress < 0.02 or not self.bytes_done:
            return None
        return self.bytes_done / self.progress - self.bytes_done

    @property
    def eta(self) -> float | None:
        """Seconds left at the current speed (None when it cannot be estimated)."""
        remaining, speed = self.remaining_bytes, self.speed
        if remaining is None or speed <= 0:
            return None
        return remaining / speed

    def reset_progress(self) -> None:
        with self._lock:
            self.bytes_done = 0
            self.segments_done = 0
            self._speed_window.clear()

    @property
    def progress(self) -> float:
        if self.status in {Status.DONE, Status.SKIPPED}:
            return 1.0
        return self.segments_done / self.segments_total if self.segments_total else 0.0

    @property
    def episode_label(self) -> str:
        return format_episode(self.episode.number)


def build_output_path(settings: Settings, anime_title: str, episode: Episode, resolution: int,
                      audio: str, extension: str = ".mp4") -> Path:
    values = {
        "anime": anime_title,
        "episode": format_episode(episode.number),
        "quality": f"{resolution}p" if resolution else "",
        "audio": audio,
        "title": episode.title or "",
    }
    try:
        name = settings.filename_template.format(**values)
    except (KeyError, IndexError, ValueError):
        name = "{anime} - Episode {episode}".format(**values)
    folder = Path(settings.download_dir) / sanitize_filename(anime_title)
    return folder / (sanitize_filename(name) + extension)


def move_target(settings: Settings, japanese_title: str, episode: Episode, resolution: int,
                audio: str, current: Path) -> Path:
    return build_output_path(settings, japanese_title, episode, resolution, audio, current.suffix)


def move_to_japanese_name(settings: Settings, japanese_title: str, episode: Episode, resolution: int,
                          audio: str, current: Path) -> Path:
    """Move a finished download to the folder/file name built from the Japanese (romaji) title.

    Files are moved one by one (not the whole folder) so episodes still downloading into the
    old folder are not disturbed; the old folder is removed once it is empty. An existing file
    at the destination is never overwritten.
    """
    target = move_target(settings, japanese_title, episode, resolution, audio, current)
    if target == current:
        return current
    if target.exists():
        raise FileExistsError(f"{target.name} already exists in the Japanese-named folder")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(current, target)
    try:
        current.parent.rmdir()
    except OSError:
        pass  # other episodes are still in the old folder
    return target


def remux_to_mp4(ffmpeg: str, source: Path, target: Path) -> None:
    tmp = target.with_name(target.stem + ".converting.mp4")
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
           "-map", "0:v", "-map", "0:a?", "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(tmp)]
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, capture_output=True, text=True, **kwargs)  # noqa: S603
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        lines = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
        raise RuntimeError(f"ffmpeg failed: {lines[-1][:200] if lines else f'exit code {proc.returncode}'}")
    os.replace(tmp, target)


class DownloadManager:
    """Thread-based download queue. The GUI polls :meth:`snapshot` to render progress."""

    def __init__(self, api: AnimePahe, settings: Settings,
                 on_cloudflare: Callable[[], None] | None = None, mal: MalLookup | None = None,
                 animeheaven: AnimeHeaven | None = None,
                 on_episode_done: Callable[["DownloadTask"], None] | None = None) -> None:
        self.api = api
        self.on_episode_done = on_episode_done
        self.animeheaven = animeheaven
        self.settings = settings
        self._mal = mal
        self._japanese_cache: dict[str, str | None] = {}
        self._lookup_failed: dict[str, float] = {}  # anime title -> when the last lookup failed (do not hammer)
        self._alt_names: dict[str, list[str]] = {}  # anime title -> its other spellings (English, romaji, synonyms)
        self._japanese_error = ""  # reason of the last failed lookup, shown on the task
        self._mal_lock = threading.Lock()  # also keeps Jikan requests to one at a time
        self.on_cloudflare = on_cloudflare
        self._tasks: list[DownloadTask] = []
        self._cond = threading.Condition()
        self._active = 0
        self._stopping = False
        self._run_gate = threading.Event()  # cleared while paused
        self._run_gate.set()
        self._dispatcher = threading.Thread(target=self._dispatch_loop, name="dispatcher", daemon=True)
        self._dispatcher.start()

    # ---------------------------------------------------------------- public API
    def add(self, anime_title: str, anime_session: str, episodes: list[Episode],
            site: str = "animepahe", poster: str = "", policy: QualityPolicy | None = None,
            existing_resolution: int | None = None, season: int | None = None, transfer_dir: str | None = None,
            transfer_copy: bool | None = None, place_in: str = "",
            style_samples: list[str] | None = None) -> list[DownloadTask]:
        new = [DownloadTask(anime_title, anime_session, ep, site=site, poster=poster, policy=policy,
                            existing_resolution=existing_resolution, season=season, transfer_dir=transfer_dir,
                            transfer_copy=transfer_copy, place_in=place_in, style_samples=list(style_samples or []))
               for ep in episodes]
        with self._cond:
            existing = {(t.site, t.anime_session, t.episode.session) for t in self._tasks if not t.status.finished}
            new = [t for t in new if (t.site, t.anime_session, t.episode.session) not in existing]
            self._tasks.extend(new)
            self._cond.notify_all()
        return new

    def snapshot(self) -> list[DownloadTask]:
        with self._cond:
            return list(self._tasks)

    def move_task(self, task_id: int, where: str) -> bool:
        """Change the start order of a waiting download: ``where`` is 'top', 'up' or 'down' (relative to
        the other waiting downloads). Returns False when nothing moved."""
        with self._cond:
            waiting = [i for i, t in enumerate(self._tasks) if t.status == Status.QUEUED]
            positions = {self._tasks[i].id: n for n, i in enumerate(waiting)}
            if task_id not in positions:
                return False
            n = positions[task_id]
            target = {"top": 0, "up": n - 1, "down": n + 1}.get(where, n)
            if target == n or not 0 <= target < len(waiting):
                return False
            task = self._tasks.pop(waiting[n])
            waiting_after = [i for i, t in enumerate(self._tasks) if t.status == Status.QUEUED]
            index = waiting_after[target] if target < len(waiting_after) else len(self._tasks)
            self._tasks.insert(index, task)
            self._cond.notify_all()
            return True

    def cancel(self, task_id: int) -> None:
        with self._cond:
            for task in self._tasks:
                if task.id == task_id and not task.status.finished:
                    task.cancel_event.set()
                    if task.status == Status.QUEUED:
                        task.status = Status.CANCELLED
            self._cond.notify_all()

    def cancel_all(self) -> None:
        for task in self.snapshot():
            self.cancel(task.id)

    def retry(self, task_id: int) -> None:
        with self._cond:
            for task in self._tasks:
                if task.id == task_id and task.status in {Status.FAILED, Status.CANCELLED}:
                    self._reset(task)
            self._cond.notify_all()

    def retry_failed(self, only_cloudflare: bool = False) -> int:
        count = 0
        with self._cond:
            for task in self._tasks:
                if task.status == Status.FAILED and (task.cloudflare_blocked or not only_cloudflare):
                    self._reset(task)
                    count += 1
            self._cond.notify_all()
        return count

    def clear_finished(self) -> None:
        with self._cond:
            self._tasks = [t for t in self._tasks if not t.status.finished]

    @property
    def paused(self) -> bool:
        return not self._run_gate.is_set()

    def pause_all(self) -> None:
        """Stop starting new episodes and hold running ones between segments."""
        self._run_gate.clear()

    def resume_all(self) -> None:
        self._run_gate.set()
        with self._cond:
            self._cond.notify_all()

    def is_busy(self) -> bool:
        with self._cond:
            return any(not t.status.finished for t in self._tasks)

    def wait_all(self, poll: float = 0.5) -> None:
        while self.is_busy():
            time.sleep(poll)

    def shutdown(self) -> None:
        self.cancel_all()
        self._run_gate.set()  # release anything waiting on pause
        with self._cond:
            self._stopping = True
            self._cond.notify_all()

    # ---------------------------------------------------------------- internals
    @staticmethod
    def _reset(task: DownloadTask) -> None:
        task.status = Status.QUEUED
        task.message = ""
        task.reset_progress()
        task.cloudflare_blocked = False
        task.cancel_event = threading.Event()

    def _dispatch_loop(self) -> None:
        while True:
            with self._cond:
                while not self._stopping and (
                    self.paused
                    or self._active >= self.settings.max_parallel_episodes
                    or not any(t.status == Status.QUEUED for t in self._tasks)
                ):
                    self._cond.wait(timeout=1.0)
                if self._stopping:
                    return
                task = next(t for t in self._tasks if t.status == Status.QUEUED)
                task.status = Status.RESOLVING
                self._active += 1
            threading.Thread(target=self._run_task, args=(task,), name=f"task-{task.id}", daemon=True).start()

    def _run_task(self, task: DownloadTask) -> None:
        try:
            self._process(task)
            if task.status in {Status.DONE, Status.SKIPPED} and self.on_episode_done:
                try:
                    self.on_episode_done(task)
                except Exception:  # noqa: BLE001 - history is a convenience, never fail a download over it
                    pass
        except Cancelled:
            task.status = Status.CANCELLED
            task.message = "Cancelled"
        except CloudflareChallenge as exc:
            task.status = Status.FAILED
            task.cloudflare_blocked = True
            task.message = str(exc)
            if self.on_cloudflare:
                self.on_cloudflare()
        except Exception as exc:  # noqa: BLE001 - surface every failure in the UI
            task.status = Status.CANCELLED if task.cancel_event.is_set() else Status.FAILED
            task.message = "Cancelled" if task.cancel_event.is_set() else str(exc)
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify_all()

    def japanese_title(self, anime_title: str) -> str | None:
        """Japanese (romaji) title from MyAnimeList (cached per anime); None when unavailable."""
        with self._mal_lock:
            if anime_title in self._japanese_cache:
                return self._japanese_cache[anime_title]
            if time.monotonic() - self._lookup_failed.get(anime_title, -1e9) < 300:
                return None  # failed a moment ago (offline?): the next episode does not wait for it again
            try:
                if self._mal is None:
                    self._mal = MalLookup()
                match = self._mal.japanese_title(anime_title)
            except Exception as exc:  # noqa: BLE001 - lookup is optional; keep the English name
                self._japanese_error = str(exc)
                self._lookup_failed[anime_title] = time.monotonic()
                return None  # not cached, so the next episode tries again
            self._japanese_error = ""
            title = match.title if match else None
            self._alt_names[anime_title] = list(match.names) if match else []
            self._japanese_cache[anime_title] = title
            return title

    def _check_cancel(self, task: DownloadTask) -> None:
        if task.cancel_event.is_set():
            raise Cancelled()

    def _process(self, task: DownloadTask) -> None:
        if task.site == "animeheaven":
            return self._process_animeheaven(task)
        settings = self.settings
        task.status = Status.RESOLVING
        task.message = "Reading episode page"
        sources = self.api.sources(task.anime_session, task.episode.session)
        if task.policy is not None:  # batch: the smaller copy of something you have (or a small copy of a new show)
            source = pick_source(sources, task.policy, settings.audio, task.existing_resolution)
            if source is None:
                task.status = Status.SKIPPED
                have = f" (you have {task.existing_resolution}p)" if task.existing_resolution else ""
                task.message = f"No smaller version available{have}"
                return
        else:
            source = choose_source(sources, settings.quality, settings.audio, settings.prefer_non_av1)
        if source is None:
            raise RuntimeError("No playable source found")
        task.source_label = source.label

        final_mp4 = build_output_path(settings, task.anime_title, task.episode, source.resolution, source.audio)
        final_ts = final_mp4.with_suffix(".ts")
        japanese = self.japanese_title(task.anime_title) if settings.rename_japanese else None
        candidates = [final_mp4, final_ts]
        if japanese:
            jp_mp4 = build_output_path(settings, japanese, task.episode, source.resolution, source.audio)
            candidates += [jp_mp4, jp_mp4.with_suffix(".ts")]
        for existing in candidates:
            if existing.exists() and existing.stat().st_size > 0:
                task.status = Status.SKIPPED
                task.output_path = str(existing)
                task.message = ""
                return
        held = self._in_library_already(task, source.resolution)
        if held is not None:
            task.status = Status.SKIPPED
            task.output_path = str(held)
            task.message = "Already in your library"
            return

        self._check_cancel(task)
        task.message = "Resolving stream"
        stream = kwik.resolve(self.api.http, source.url, self.api.referer)
        segments = load_media_playlist(self.api.http, stream.playlist_url, stream.referer)
        task.segments_total = len(segments)

        work_dir = Path(settings.download_dir) / ".parts" / sanitize_filename(
            f"{task.anime_session[:8]}-{task.episode.session[:12]}-{source.resolution}-{source.audio}"
        )

        def on_progress(done: int, total: int, added: int) -> None:
            task.segments_done, task.segments_total = done, total
            if added:
                task.record_bytes(added)

        task.status = Status.DOWNLOADING
        task.message = ""
        combined = work_dir / "combined.ts"
        HlsDownloader(
            self.api.http, segments, stream.referer, work_dir,
            workers=settings.segment_workers, cancel_event=task.cancel_event, progress=on_progress,
            pause_gate=self._run_gate,
        ).download(combined)

        self._check_cancel(task)
        task.status = Status.MUXING
        final_mp4.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg = find_ffmpeg(settings.ffmpeg_path)
        output = final_mp4
        if ffmpeg:
            task.message = "Joining segments into MP4"
            try:
                remux_to_mp4(ffmpeg, combined, final_mp4)
            except RuntimeError as exc:
                output = final_ts
                shutil.move(str(combined), output)
                task.message = f"Saved as .ts ({exc})"
        else:
            output = final_ts
            shutil.move(str(combined), output)
            task.message = "Saved as .ts (install ffmpeg for .mp4)"
        shutil.rmtree(work_dir, ignore_errors=True)
        try:
            (Path(settings.download_dir) / ".parts").rmdir()
        except OSError:
            pass
        if output == final_mp4:
            task.message = ""
        total = sum(s.duration for s in segments)
        output = self._verify(task, output, total or None, source.resolution)
        if task.status == Status.FAILED:
            return
        output = self._finish_file(task, output, source.resolution, japanese, source.audio)
        task.output_path = str(output)
        task.status = Status.DONE

    # ------------------------------------------------------------------ checking the result
    def _verify(self, task: DownloadTask, output: Path, expected_duration: float | None,
                expected_height: int | None) -> Path:
        """Compare the finished file with what the source announced (see verify.py). A file that fails is kept
        but renamed "(unverified)", never moved into your library, and the download is marked failed."""
        mode = self.settings.verify_mode
        if mode == "off":
            return output
        task.status = Status.VERIFYING
        task.message = "Checking the finished file"
        result = verify_file(output, find_ffmpeg(self.settings.ffmpeg_path), mode, expected_duration, expected_height,
                             listed_duration=parse_listed_duration(task.episode.duration))
        task.verified = result.text()
        if result.problems:
            bad = output.with_name(f"{output.stem} (unverified){output.suffix}")
            try:
                os.replace(output, bad)
                output = bad
            except OSError:
                pass
            task.output_path = str(output)
            task.status = Status.FAILED
            task.message = "Check failed: " + task.verified
            return output
        task.message = ""
        return output

    # ------------------------------------------------------------------ your library
    def _finish_file(self, task: DownloadTask, output: Path, resolution: int, japanese: str | None,
                     audio: str) -> Path:
        """Last step of a download: move it into your library (named like the files already there), or
        else apply the romaji rename inside the download folder."""
        if self._transfer_root(task):
            return self._transfer(task, output, resolution, japanese)
        return self._apply_japanese_name(task, output, resolution, audio, japanese)

    def _transfer_root(self, task: DownloadTask) -> str:
        """The library folder for this download: its own (batch) or the one in Settings; "" for none."""
        return task.transfer_dir if task.transfer_dir is not None else self.settings.transfer_dir

    def _destination(self, task: DownloadTask) -> Path | None:
        root = self._transfer_root(task)
        return Path(root) if root and Path(root).is_dir() else None

    def _library_titles(self, task: DownloadTask, japanese: str | None) -> list[str]:
        """Every spelling of the show the library folder might use: the site's title, romaji, English, synonyms."""
        names = [task.anime_title, japanese or "", *self._alt_names.get(task.anime_title, [])]
        return [t for t in dict.fromkeys(names) if t]

    def _place(self, task: DownloadTask, resolution: int, extension: str, japanese: str | None):  # type: ignore[no-untyped-def]
        """Where the episode belongs in the destination library (a transfer.Placement), or None if the
        destination is not there."""
        root = self._destination(task)
        if root is None:
            return None
        season = task.season or season_of(task.anime_title)
        new_name = japanese if (japanese and self.settings.rename_japanese) else task.anime_title
        if task.place_in:  # the exact folder your files of this show are in
            return plan_in_folder(Path(task.place_in), task.style_samples, new_name, season, task.episode.number,
                                  resolution or None, extension, allow_other_versions=task.policy is not None)
        titles = self._library_titles(task, japanese)
        if find_show_dir(root, titles, season) is None:
            # no folder under the site's title: ask for the show's other spellings (once per show) and look again,
            # e.g. the site says "Frieren: Beyond Journey's End" and your folder is "Sousou no Frieren"
            japanese = japanese or self.japanese_title_for(task)
            titles = self._library_titles(task, japanese)
        return plan_placement(root, titles, new_name, season, task.episode.number,
                              resolution or None, extension, allow_other_versions=task.policy is not None)

    def _in_library_already(self, task: DownloadTask, resolution: int) -> Path | None:
        """The destination folder when it already has this episode (so nothing needs downloading)."""
        if not self._transfer_root(task):
            return None
        placement = self._place(task, resolution, ".mp4", None)
        if placement is not None and placement.skip:
            return placement.path
        return None

    def _transfer(self, task: DownloadTask, output: Path, resolution: int, japanese: str | None) -> Path:
        settings = self.settings
        if self._destination(task) is None:
            task.message = f"Kept in the downloads folder (the library folder {self._transfer_root(task)} was not found)"
            return output
        if japanese is None and settings.rename_japanese:
            japanese = self.japanese_title_for(task)
        copy = task.transfer_copy if task.transfer_copy is not None else settings.transfer_copy
        task.status = Status.MOVING
        task.message = "Moving to your library"
        try:
            placement = self._place(task, resolution, output.suffix, japanese)
            final = transfer_file(output, placement, copy=copy)  # type: ignore[arg-type]
        except OSError as exc:
            task.message = f"Kept in the downloads folder ({exc})"
            return output
        task.message = f"{'Copied' if copy else 'Moved'} to {final.parent}"
        return final

    def _apply_japanese_name(self, task: DownloadTask, output: Path, resolution: int, audio: str,
                             japanese: str | None = None) -> Path:
        """Rename the finished file/folder to the Japanese (romaji) title when the setting is on."""
        settings = self.settings
        if not settings.rename_japanese:
            return output
        japanese = japanese or self.japanese_title_for(task)
        if not japanese:
            reason = (f"MyAnimeList lookup failed: {self._japanese_error}" if self._japanese_error
                      else "no match found on MyAnimeList")
            task.message = f"Kept original name ({reason})"
            return output
        if output == move_target(settings, japanese, task.episode, resolution, audio, output):
            task.message = f"Name already matches MyAnimeList title ({japanese})"
        try:
            return move_to_japanese_name(settings, japanese, task.episode, resolution, audio, output)
        except OSError as exc:
            task.message = f"Kept English name ({exc})"
            return output

    def japanese_title_for(self, task: DownloadTask) -> str | None:
        """AnimeHeaven lists the romaji title itself; AnimePahe titles are looked up on MyAnimeList."""
        if task.site == "animeheaven" and self.animeheaven:
            try:
                title = self.animeheaven.japanese_title(task.anime_session)
            except Exception:  # noqa: BLE001
                title = ""
            if title:
                return title
        return self.japanese_title(task.anime_title)

    def _process_animeheaven(self, task: DownloadTask) -> None:
        settings = self.settings
        site = self.animeheaven
        if site is None:
            raise RuntimeError("AnimeHeaven is not configured")
        task.status = Status.RESOLVING
        task.message = "Reading episode page"
        final_mp4 = build_output_path(settings, task.anime_title, task.episode, 0, task.episode.audio or "jpn")
        candidates = [final_mp4, final_mp4.with_suffix(".ts")]
        japanese = self.japanese_title_for(task) if settings.rename_japanese else None
        if japanese:
            jp = move_target(settings, japanese, task.episode, 0, task.episode.audio or "jpn", final_mp4)
            candidates += [jp, jp.with_suffix(".ts")]
        for existing in candidates:
            if existing.exists() and existing.stat().st_size > 0:
                task.status = Status.SKIPPED
                task.output_path = str(existing)
                task.message = ""
                return

        held = self._in_library_already(task, 0)
        if held is not None:
            task.status = Status.SKIPPED
            task.output_path = str(held)
            task.message = "Already in your library"
            return

        self._check_cancel(task)
        url = site.video_url(task.episode.session)
        task.source_label = "AnimeHeaven"
        work_dir = Path(settings.download_dir) / ".parts" / sanitize_filename(
            f"ah-{task.anime_session}-{task.episode.session[:12]}")
        task.status = Status.DOWNLOADING
        task.message = ""

        if ".m3u8" in url.lower():
            segments = load_media_playlist(site.http, url, site.referer)
            task.segments_total = len(segments)

            def on_hls(done: int, total: int, added: int) -> None:
                task.segments_done, task.segments_total = done, total
                if added:
                    task.record_bytes(added)

            combined = work_dir / "combined.ts"
            HlsDownloader(site.http, segments, site.referer, work_dir, workers=settings.segment_workers,
                          cancel_event=task.cancel_event, progress=on_hls, pause_gate=self._run_gate).download(combined)
            self._check_cancel(task)
            downloaded, needs_remux = combined, True
        else:
            def on_bytes(done: int, total: int, added: int) -> None:
                task.segments_done, task.segments_total = done, total or done
                if added:
                    task.record_bytes(added)

            def wait_if_paused() -> None:
                while not self._run_gate.wait(0.25):
                    if task.cancel_event.is_set():
                        raise Cancelled()

            part = work_dir / "video.mp4.part"
            try:
                site.http.download_file(url, part, referer=site.referer, progress=on_bytes,
                                        should_stop=task.cancel_event.is_set, wait_if_paused=wait_if_paused)
            except InterruptedError:
                raise Cancelled() from None
            downloaded, needs_remux = part, False

        task.status = Status.MUXING if needs_remux else Status.DOWNLOADING
        final_mp4.parent.mkdir(parents=True, exist_ok=True)
        output = final_mp4
        ffmpeg = find_ffmpeg(settings.ffmpeg_path) if needs_remux else None
        if needs_remux and ffmpeg:
            task.message = "Joining segments into MP4"
            try:
                remux_to_mp4(ffmpeg, downloaded, final_mp4)
            except RuntimeError as exc:
                output = final_mp4.with_suffix(".ts")
                shutil.move(str(downloaded), output)
                task.message = f"Saved as .ts ({exc})"
        elif needs_remux:
            output = final_mp4.with_suffix(".ts")
            shutil.move(str(downloaded), output)
            task.message = "Saved as .ts (install ffmpeg for .mp4)"
        else:
            os.replace(downloaded, final_mp4)
        shutil.rmtree(work_dir, ignore_errors=True)
        try:
            (Path(settings.download_dir) / ".parts").rmdir()
        except OSError:
            pass
        output = self._verify(task, output, sum(s.duration for s in segments) or None if needs_remux else None, None)
        if task.status == Status.FAILED:
            return
        output = self._finish_file(task, output, 0, japanese, task.episode.audio or "jpn")
        task.output_path = str(output)
        task.status = Status.DONE
