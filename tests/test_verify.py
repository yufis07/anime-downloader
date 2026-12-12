import shutil
import subprocess
from pathlib import Path

import pytest

from animepahe_dl.verify import (
    MediaInfo, decode_errors, format_duration, parse_ffmpeg_info, parse_listed_duration, probe, verify_file,
)

STDERR = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'ep.mp4':
  Duration: 00:23:41.12, start: 0.000000, bitrate: 1403 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(tv, bt709), 1280x720 [SAR 1:1 DAR 16:9], 1200 kb/s, 23.98 fps
  Stream #0:1[0x2](jpn): Audio: aac (LC) (mp4a / 0x6134706d), 48000 Hz, stereo, fltp, 192 kb/s
"""


def fake_probe(**kw):
    info = MediaInfo(**{"duration": 1421.0, "width": 1280, "height": 720, "video_codec": "h264", "audio_codec": "aac", **kw})
    return lambda ffmpeg, path: info


@pytest.fixture()
def video(tmp_path):
    path = tmp_path / "ep.mp4"
    path.write_bytes(b"x" * 100)
    return path


def test_parse_ffmpeg_info():
    info = parse_ffmpeg_info(STDERR)
    assert (info.duration, info.width, info.height) == (1421.12, 1280, 720)
    assert info.video_codec == "h264" and info.audio_codec == "aac" and info.summary() == "23:41, 1280x720"
    assert parse_ffmpeg_info("Invalid data found when processing input").duration is None
    assert parse_ffmpeg_info("  Duration: N/A, bitrate: N/A").duration is None


def test_listed_duration_and_format():
    assert parse_listed_duration("00:24:00") == 1440 and parse_listed_duration("24:00") == 1440
    assert parse_listed_duration("24 min") == 1440 and parse_listed_duration("") is None
    assert format_duration(1421) == "23:41" and format_duration(3725) == "1:02:05"


def test_a_good_file_passes(video):
    result = verify_file(video, "ffmpeg", "quick", expected_duration=1420.0, expected_height=720,
                         listed_duration=1440.0, probe_fn=fake_probe())
    assert result.ok and result.verified and result.text() == "Verified: 23:41, 1280x720"


def test_problems_are_reported(video):
    def check(**kw):
        probe_kw = kw.pop("probe", {})
        return verify_file(video, "ffmpeg", "quick", probe_fn=fake_probe(**probe_kw), **kw)

    assert "pieces add up" in check(expected_duration=1500.0).text()  # missing piece
    assert check(expected_duration=1421.0 + 2.5).ok  # within the tolerance
    assert "no audio" in check(probe={"audio_codec": ""}).text()
    assert "no video" in check(probe={"video_codec": ""}).text()
    assert "damaged" in check(probe={"duration": None}).text()
    assert "bigger than the 480p" in check(expected_height=480).text()  # 720p file for a 480p request
    assert "far below" in check(expected_height=1080, probe={"height": 360, "width": 640}).text()
    assert check(expected_height=720, probe={"height": 536, "width": 1280}).ok  # cinema crop is fine
    assert "site lists the episode" in check(listed_duration=3000.0).text()  # under half the listed length
    odd = check(listed_duration=1000.0)  # 42 % longer: only a note
    assert odd.ok and "the site lists" in odd.text()


def test_size_missing_and_unverifiable_cases(video, tmp_path):
    assert "announced 99" in verify_file(video, "ffmpeg", expected_size=99, probe_fn=fake_probe()).text()
    assert "missing" in verify_file(tmp_path / "none.mp4", "ffmpeg").text()
    empty = tmp_path / "e.mp4"
    empty.write_bytes(b"")
    assert "empty" in verify_file(empty, "ffmpeg").text()
    unchecked = verify_file(video, None)
    assert unchecked.ok and not unchecked.verified and "ffmpeg is needed" in unchecked.text()
    assert verify_file(video, "ffmpeg", "off").text().startswith("Not verified")


def test_full_mode_runs_the_decoder(video):
    clean = verify_file(video, "ffmpeg", "full", probe_fn=fake_probe(), decode_fn=lambda f, p: [])
    assert clean.ok and "every frame decoded cleanly" in clean.text()
    broken = verify_file(video, "ffmpeg", "full", probe_fn=fake_probe(), decode_fn=lambda f, p: ["Invalid NAL unit size"])
    assert not broken.ok and "decoding errors: Invalid NAL unit size" in broken.text()
    quick = verify_file(video, "ffmpeg", "quick", probe_fn=fake_probe(), decode_fn=lambda f, p: ["never called"])
    assert quick.ok


# ---------------------------------------------------------------- with a real ffmpeg
ffmpeg = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(ffmpeg is None, reason="ffmpeg is not installed")


def make_video(path: Path, seconds=3, size="320x180", fmt=None):
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10", "-f", "lavfi", "-i",
           "sine=frequency=440", "-t", str(seconds), "-pix_fmt", "yuv420p"]
    if fmt:
        cmd += ["-f", fmt]
    subprocess.run([*cmd, str(path)], check=True)


@needs_ffmpeg
def test_real_files(tmp_path):
    good = tmp_path / "good.mp4"
    make_video(good)
    info = probe(ffmpeg, good)
    assert (info.width, info.height, info.has_audio) == (320, 180, True) and abs(info.duration - 3.0) < 0.2
    assert verify_file(good, ffmpeg, "full", expected_duration=3.0, expected_height=180).ok
    assert not verify_file(good, ffmpeg, "quick", expected_duration=6.0).ok  # a piece is missing

    cut = tmp_path / "cut.mp4"
    cut.write_bytes(good.read_bytes()[: good.stat().st_size // 2])
    assert not verify_file(cut, ffmpeg, "quick", expected_duration=3.0).ok

    ts = tmp_path / "damaged.ts"
    make_video(ts, seconds=4, fmt="mpegts")
    data = bytearray(ts.read_bytes())
    for i in range(len(data) // 3, len(data) // 3 + 4000):
        data[i] ^= 0xFF
    ts.write_bytes(bytes(data))
    assert decode_errors(ffmpeg, ts)  # the decoder notices the damage
    assert not verify_file(ts, ffmpeg, "full", expected_duration=4.0).ok
