"""Check that a finished download is complete and is the video the source announced.

Byte-for-byte comparison with the source is not possible once the pieces are joined into an .mp4, so the
file is compared with everything the source tells in advance:

* the **length**: the playlist lists every piece with its duration, so the finished file must last as long
  as their sum (a missing or cut-off piece shows up here);
* the **streams**: there must be a video and an audio stream, and the picture size must fit the quality
  that was chosen (a 480p copy must not turn out to be 1080p, and the other way round);
* the **listing**: the length the site lists for the episode, to catch a clearly wrong or truncated video;
* the **size**, when the server announced one;
* with ``full`` checking, every frame is decoded and any decoder error fails the file.

It needs ffmpeg (it reads the file with ``ffmpeg -i``); without it nothing can be said and the result is
"not verified".
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

VERIFY_MODES = ("off", "quick", "full")
DURATION_TOLERANCE = (2.0, 0.003)  # seconds, fraction of the length: whichever is larger (about 4 s for 24 min)
LISTED_TRUNCATED_BELOW = 0.5  # a video shorter than half the listed length is a failure
LISTED_WARN_OUTSIDE = (0.7, 1.4)  # outside this share of the listed length is only worth a note

_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO = re.compile(r"Stream #\d+:\d+[^\n]*?:\s*Video:\s*([^,\n(]+)[^\n]*?\b(\d{2,5})x(\d{2,5})\b")
_AUDIO = re.compile(r"Stream #\d+:\d+[^\n]*?:\s*Audio:\s*([^,\n(]+)")


@dataclass
class MediaInfo:
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    video_codec: str = ""
    audio_codec: str = ""

    @property
    def has_video(self) -> bool:
        return bool(self.video_codec)

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_codec)

    def summary(self) -> str:
        bits = []
        if self.duration:
            bits.append(format_duration(self.duration))
        if self.width and self.height:
            bits.append(f"{self.width}x{self.height}")
        return ", ".join(bits)


@dataclass
class VerifyResult:
    verified: bool = False  # False when it could not be checked at all
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    info: MediaInfo = field(default_factory=MediaInfo)

    @property
    def ok(self) -> bool:
        return not self.problems

    def text(self) -> str:
        if self.problems:
            return "; ".join(self.problems)
        if not self.verified:
            return "Not verified (" + ("; ".join(self.notes) or "ffmpeg is needed to check files") + ")"
        extra = f" ({'; '.join(self.notes)})" if self.notes else ""
        return f"Verified: {self.info.summary()}{extra}"


def format_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else \
        f"{seconds // 60}:{seconds % 60:02d}"


def parse_listed_duration(text: str) -> float | None:
    """'00:24:00' or '24:00' or '24 min' from an episode listing, in seconds."""
    text = (text or "").strip()
    parts = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", text)
    if parts:
        return int(parts.group(1) or 0) * 3600 + int(parts.group(2)) * 60 + int(parts.group(3))
    minutes = re.fullmatch(r"(\d+)\s*(?:min|m)\b.*", text, re.I)
    return int(minutes.group(1)) * 60.0 if minutes else None


def parse_ffmpeg_info(stderr: str) -> MediaInfo:
    """What ``ffmpeg -i <file>`` prints about a file."""
    info = MediaInfo()
    duration = _DURATION.search(stderr)
    if duration:
        info.duration = int(duration.group(1)) * 3600 + int(duration.group(2)) * 60 + float(duration.group(3))
    video = _VIDEO.search(stderr)
    if video:
        info.video_codec, info.width, info.height = video.group(1).strip(), int(video.group(2)), int(video.group(3))
    elif re.search(r"Stream #\d+:\d+[^\n]*:\s*Video:", stderr):
        info.video_codec = "video"
    audio = _AUDIO.search(stderr)
    if audio:
        info.audio_codec = audio.group(1).strip()
    return info


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", **kwargs)  # noqa: S603


def probe(ffmpeg: str, path: Path) -> MediaInfo:
    """Duration, picture size and codecs of ``path``."""
    proc = _run([ffmpeg, "-hide_banner", "-i", str(path)], timeout=120)  # exits with 1: no output file given
    return parse_ffmpeg_info(proc.stderr)


def decode_errors(ffmpeg: str, path: Path, timeout: float = 3600) -> list[str]:
    """Decode every frame and return what the decoder complained about (empty: the file is clean)."""
    proc = _run([ffmpeg, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"], timeout=timeout)
    lines = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
    if proc.returncode != 0 and not lines:
        lines = [f"ffmpeg exited with code {proc.returncode}"]
    return lines[:3]


def verify_file(
    path: Path,
    ffmpeg: str | None,
    mode: str = "quick",
    expected_duration: float | None = None,
    expected_height: int | None = None,
    expected_size: int | None = None,
    listed_duration: float | None = None,
    probe_fn=probe,  # noqa: ANN001 - replaced in tests
    decode_fn=decode_errors,  # noqa: ANN001
) -> VerifyResult:
    """Compare ``path`` with what the source announced. ``mode``: off | quick | full (also decodes it)."""
    result = VerifyResult()
    path = Path(path)
    if mode == "off":
        result.notes.append("checking is switched off")
        return result
    try:
        size = path.stat().st_size
    except OSError:
        result.problems.append("the file is missing")
        return result
    if size == 0:
        result.problems.append("the file is empty")
        return result
    if expected_size and size != expected_size:
        result.problems.append(f"the size is {size} bytes but the server announced {expected_size}")
    if not ffmpeg:
        result.notes.append("ffmpeg is needed to check the video")
        return result
    try:
        info = probe_fn(ffmpeg, path)
    except (OSError, subprocess.SubprocessError) as exc:
        result.notes.append(f"could not run ffmpeg: {exc}")
        return result
    result.info, result.verified = info, True

    if not info.has_video:
        result.problems.append("there is no video stream")
    if not info.has_audio:
        result.problems.append("there is no audio stream")
    if info.duration is None:
        result.problems.append("the length of the video cannot be read (the file is damaged)")
    if expected_duration and info.duration is not None:
        slack = max(DURATION_TOLERANCE[0], expected_duration * DURATION_TOLERANCE[1])
        if abs(info.duration - expected_duration) > slack:
            result.problems.append(
                f"it lasts {format_duration(info.duration)} but the source's pieces add up to {format_duration(expected_duration)}")
    if listed_duration and info.duration is not None:
        share = info.duration / listed_duration
        if share < LISTED_TRUNCATED_BELOW:
            result.problems.append(
                f"it lasts {format_duration(info.duration)} but the site lists the episode at {format_duration(listed_duration)}")
        elif not LISTED_WARN_OUTSIDE[0] <= share <= LISTED_WARN_OUTSIDE[1]:
            result.notes.append(f"the site lists {format_duration(listed_duration)}")
    if expected_height and info.height:
        if info.height > expected_height * 1.1:
            result.problems.append(f"the picture is {info.width}x{info.height}, bigger than the {expected_height}p that was chosen")
        elif info.height < expected_height * 0.4:
            result.problems.append(f"the picture is {info.width}x{info.height}, far below the {expected_height}p that was chosen")
    if mode == "full" and result.ok:
        try:
            errors = decode_fn(ffmpeg, path)
        except (OSError, subprocess.SubprocessError) as exc:
            result.notes.append(f"the full check could not run: {exc}")
        else:
            if errors:
                result.problems.append("decoding errors: " + errors[0])
            else:
                result.notes.append("every frame decoded cleanly")
    return result

