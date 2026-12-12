"""Full pipeline against a local fake AnimePahe + kwik + CDN server (no internet needed)."""

import json
import os
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from animepahe_dl import downloader as dl_module
from animepahe_dl.animepahe import AnimePahe
from animepahe_dl.config import Settings
from animepahe_dl.downloader import DownloadManager, Status
from animepahe_dl.http import CloudflareChallenge, HttpClient
from packer import pack

ANIME = "0a1b2c3d-1111-2222-3333-444455556666"
KEY = bytes(range(16))
SEGMENTS = [os.urandom(1000 + i * 37) for i in range(12)]


def encrypt(data: bytes, sequence: int) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    enc = Cipher(algorithms.AES(KEY), modes.CBC(sequence.to_bytes(16, "big"))).encryptor()
    return enc.update(padded) + enc.finalize()


class FakeSite(BaseHTTPRequestHandler):
    require_clearance = False

    def log_message(self, *args):  # silence
        pass

    def _send(self, body, status=200, ctype="text/html"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        host = f"http://{self.headers['Host']}"
        path = self.path
        if path.startswith("/api") and self.require_clearance and "cf_clearance=ok" not in (self.headers.get("Cookie") or ""):
            return self._send("<title>Just a moment...</title>", 403)
        if path.startswith("/api?m=search"):
            return self._send(json.dumps({"data": [{"session": ANIME, "title": "Test &amp; Anime", "type": "TV",
                                                     "episodes": 3, "year": 2024, "score": 8.5, "poster": ""}]}),
                              ctype="application/json")
        if path.startswith("/api?m=release"):
            page = int(path.rsplit("page=", 1)[1])
            items = [{"session": f"ep{n}session", "episode": n, "title": "", "duration": "00:24:00",
                      "created_at": "2024-01-01 00:00:00"} for n in ([1, 2] if page == 1 else [3])]
            return self._send(json.dumps({"last_page": 2, "current_page": page, "data": items}),
                              ctype="application/json")
        if path == f"/anime/{ANIME}":
            return self._send("<html><title>Test Anime :: animepahe</title><h1><span>Test Anime</span></h1></html>")
        if path.startswith(f"/play/{ANIME}/"):
            assert self.headers.get("Referer", "").startswith(host)
            return self._send(
                f'<button data-src="{host}/kwik/e/low" data-resolution="360" data-audio="jpn" data-av1="0">x</button>'
                f'<button data-src="{host}/kwik/e/high" data-resolution="720" data-audio="jpn" data-av1="0">x</button>')
        if path in ("/kwik/e/high", "/kwik/e/low"):
            js = f"const source='{host}/cdn/uwu.m3u8';const player=new Plyr(document.querySelector('video'));"
            return self._send(f"<html><script>{pack(js)}</script></html>")
        if path.startswith("/cdn/"):
            assert self.headers.get("Referer") == f"{host}/", "CDN must receive the kwik origin as Referer"
        if path == "/cdn/uwu.m3u8":
            lines = ["#EXTM3U", "#EXT-X-MEDIA-SEQUENCE:0", '#EXT-X-KEY:METHOD=AES-128,URI="mon.key"']
            for i in range(len(SEGMENTS)):
                lines += ["#EXTINF:5.0,", f"seg-{i}-v1-a1.jpg"]
            lines.append("#EXT-X-ENDLIST")
            return self._send("\n".join(lines), ctype="application/vnd.apple.mpegurl")
        if path == "/cdn/mon.key":
            return self._send(KEY, ctype="application/octet-stream")
        if path.startswith("/cdn/seg-"):
            index = int(path.split("-")[1])
            return self._send(encrypt(SEGMENTS[index], index), ctype="image/jpeg")
        return self._send("not found", 404)


@pytest.fixture()
def site(monkeypatch):
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    FakeSite.require_clearance = False
    server.shutdown()


@pytest.mark.parametrize("backend", ["curl_cffi", "requests"])
def test_search_episodes_and_download(site, tmp_path, monkeypatch, backend):
    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    http = HttpClient(backend=backend, retries=1)
    api = AnimePahe(http, site)

    results = api.search("test")
    assert results[0].title == "Test & Anime" and results[0].session == ANIME
    assert api.anime_title(ANIME) == "Test Anime"
    episodes = api.episodes(ANIME)
    assert [e.number for e in episodes] == [1, 2, 3]

    settings = Settings(base_url=site, download_dir=str(tmp_path), quality=1080, max_parallel_episodes=2,
                        segment_workers=4)
    manager = DownloadManager(api, settings)
    manager.add("Test: Anime", ANIME, episodes[:2])
    manager.wait_all(poll=0.1)
    tasks = manager.snapshot()
    assert [t.status for t in tasks] == [Status.DONE, Status.DONE], [t.message for t in tasks]
    for task in tasks:
        assert task.source_label.startswith("720p")
        with open(task.output_path, "rb") as fh:
            assert fh.read() == b"".join(SEGMENTS)
    assert tasks[0].output_path.endswith(os.path.join("Test Anime", "Test Anime - Episode 01.ts"))
    assert not (tmp_path / ".parts").exists()

    # A second request for the same episode is skipped because the file exists.
    again = manager.add("Test: Anime", ANIME, episodes[:1])
    manager.wait_all(poll=0.1)
    assert again[0].status == Status.SKIPPED
    manager.shutdown()


def test_cloudflare_challenge_detected_and_cleared(site):
    FakeSite.require_clearance = True
    http = HttpClient(retries=0)
    api = AnimePahe(http, site)
    with pytest.raises(CloudflareChallenge):
        api.search("test")
    http.set_identity("Mozilla/5.0 Test", {"cf_clearance": "ok"})
    assert api.search("test")[0].session == ANIME


def test_cancel(site, tmp_path, monkeypatch):
    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    api = AnimePahe(HttpClient(retries=0), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path), max_parallel_episodes=1)
    manager = DownloadManager(api, settings)
    ep = api.episodes(ANIME)
    tasks = manager.add("X", ANIME, ep)
    manager.cancel(tasks[-1].id)  # still queued -> cancelled immediately
    manager.wait_all(poll=0.1)
    assert tasks[-1].status == Status.CANCELLED
    assert tasks[0].status == Status.DONE
    manager.shutdown()


def test_segment_failure_is_reported_as_failure(site, tmp_path, monkeypatch):
    """A broken segment must show 'Failed' with a reason, not 'Cancelled'."""
    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    import animepahe_dl.hls as hls

    monkeypatch.setattr(hls.time, "sleep", lambda _s: None)
    original = FakeSite.do_GET

    def broken(self):
        if self.path.startswith("/cdn/seg-3"):
            return self._send("gone", 404)
        return original(self)

    monkeypatch.setattr(FakeSite, "do_GET", broken)
    api = AnimePahe(HttpClient(retries=0), site)
    manager = DownloadManager(api, Settings(base_url=site, download_dir=str(tmp_path)))
    task = manager.add("X", ANIME, api.episodes(ANIME)[:1])[0]
    manager.wait_all(poll=0.1)
    assert task.status == Status.FAILED
    assert "404" in task.message
    manager.shutdown()


def test_pause_and_resume(site, tmp_path, monkeypatch):
    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    api = AnimePahe(HttpClient(retries=0), site)
    manager = DownloadManager(api, Settings(base_url=site, download_dir=str(tmp_path)))
    manager.pause_all()
    assert manager.paused
    tasks = manager.add("X", ANIME, api.episodes(ANIME)[:2])
    import time

    time.sleep(1.0)
    assert all(t.status == Status.QUEUED for t in tasks), "nothing may start while paused"
    manager.resume_all()
    manager.wait_all(poll=0.1)
    assert [t.status for t in tasks] == [Status.DONE, Status.DONE]
    assert tasks[0].speed == 0.0  # idle tasks report no speed
    manager.shutdown()


def test_pause_holds_segment_workers(tmp_path):
    """A paused HlsDownloader must not fetch; cancelling while paused ends it."""
    import threading

    from animepahe_dl.hls import Cancelled, HlsDownloader, Segment

    class NoNetwork:
        def get_bytes(self, *a, **k):
            raise AssertionError("must not fetch while paused")

    gate, cancel = threading.Event(), threading.Event()
    segs = [Segment(index=i, url=f"http://x/{i}", duration=1, sequence=i) for i in range(3)]
    dl = HlsDownloader(NoNetwork(), segs, "r", tmp_path / "w", workers=2, cancel_event=cancel, pause_gate=gate)
    threading.Timer(0.6, cancel.set).start()
    with pytest.raises(Cancelled):
        dl.download(tmp_path / "out.ts")


def test_lookalike_site_gives_clear_error(monkeypatch):
    """A site that answers /api with its homepage (e.g. a WordPress look-alike) must say so clearly."""
    from animepahe_dl.animepahe import NotAnimePahe

    class LookAlike(FakeSite):
        def do_GET(self):  # every path returns the same HTML homepage
            return self._send("<!DOCTYPE html><html><head><title>Animepahe | Watch Free Anime Online</title>"
                              "</head><body>wp-content</body></html>")

    for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    server = ThreadingHTTPServer(("127.0.0.1", 0), LookAlike)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        api = AnimePahe(HttpClient(retries=0), f"http://127.0.0.1:{server.server_address[1]}")
        with pytest.raises(NotAnimePahe) as info:
            api.search("one piece")
        message = str(info.value)
        assert "Animepahe | Watch Free Anime Online" in message
        assert "not the real AnimePahe" in message and "Site address" in message
    finally:
        server.shutdown()


def test_check_site_on_real_layout(site):
    assert AnimePahe(HttpClient(retries=0), site).check_site() == 1


def test_download_renamed_to_japanese_title(site, tmp_path, monkeypatch):
    from animepahe_dl.mal import MalTitle

    class FakeMal:
        def japanese_title(self, title):
            return MalTitle(mal_id=1, title="Sousou no Test")

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path), max_parallel_episodes=2,
                        segment_workers=4, rename_japanese=True)
    manager = DownloadManager(api, settings, mal=FakeMal())
    manager.add("Test: Anime", ANIME, api.episodes(ANIME)[:2])
    manager.wait_all(poll=0.1)
    tasks = manager.snapshot()
    assert [t.status for t in tasks] == [Status.DONE, Status.DONE], [t.message for t in tasks]
    assert tasks[0].output_path.endswith(os.path.join("Sousou no Test", "Sousou no Test - Episode 01.ts"))
    assert all(os.path.exists(t.output_path) for t in tasks)
    assert not (tmp_path / "Test Anime").exists()
    manager.shutdown()


def test_batch_policy_downloads_the_smaller_copy_or_skips(site, tmp_path, monkeypatch):
    from animepahe_dl.batch import QualityPolicy

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path), max_parallel_episodes=2, segment_workers=4)
    manager = DownloadManager(api, settings)
    episodes = api.episodes(ANIME)
    smaller = manager.add("Smaller", ANIME, episodes[:1], policy=QualityPolicy("below"), existing_resolution=720)
    nothing = manager.add("Nothing", ANIME, episodes[1:2], policy=QualityPolicy("below"), existing_resolution=360)
    manager.wait_all(poll=0.1)
    assert smaller[0].status == Status.DONE and smaller[0].source_label.startswith("360p"), smaller[0].message
    assert nothing[0].status == Status.SKIPPED and "No smaller version" in nothing[0].message
    assert "you have 360p" in nothing[0].message
    manager.shutdown()


def test_cli_batch_from_a_folder(site, tmp_path, monkeypatch, capsys):
    from animepahe_dl import cli

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    library = tmp_path / "mine"
    for n in (1, 2):
        (library / "Test Anime").mkdir(parents=True, exist_ok=True)
        (library / "Test Anime" / f"Test Anime - {n:02d} [720p].mkv").write_bytes(b"x")
    (library / "Unknown Show").mkdir()
    (library / "Unknown Show" / "Unknown Show - 01 [1080p].mkv").write_bytes(b"x")
    out = tmp_path / "small"
    common = ["--base-url", site, "batch", "--folder", str(library), "-o", str(out)]

    assert cli.main([*common, "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert "Test Anime" in text and "2 episode(s)" in text and "below 720p" in text
    assert "Unknown Show" in text and "Nothing similar enough" in text and "dry run" in text
    assert not out.exists()

    assert cli.main([*common, "--yes"]) == 0
    assert sorted(p.name for p in out.rglob("*.ts")) == ["Test & Anime - Episode 01.ts", "Test & Anime - Episode 02.ts"]
    assert "Queued 2 episode(s)" in capsys.readouterr().out


def test_cli_batch_does_not_download_the_wrong_season(site, tmp_path, monkeypatch, capsys):
    from animepahe_dl import cli

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    library = tmp_path / "mine"
    for season in (1, 2):
        folder = library / "Test Anime" / f"Season {season}"
        folder.mkdir(parents=True)
        (folder / f"Test Anime - S0{season}E01 [720p].mkv").write_bytes(b"x")
    out = tmp_path / "small"
    code = cli.main(["--base-url", site, "batch", "--folder", str(library), "-o", str(out), "--yes"])
    text = capsys.readouterr().out
    assert code == 0
    assert "Test Anime Season 2" in text and "season 1" in text and "you asked for season 2" in text
    # only the first season is on the (fake) site, so only that one is queued
    assert "Queued 1 episode(s)" in text and len(list(out.rglob("*.ts"))) == 1


def test_finished_downloads_are_moved_into_the_library_with_its_naming(site, tmp_path, monkeypatch):
    from animepahe_dl.batch import QualityPolicy

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    library = tmp_path / "library"
    (library / "Test Anime").mkdir(parents=True)
    (library / "Test Anime" / "Test Anime - 01 [720p].mkv").write_bytes(b"x")  # you already have episode 1
    downloads = tmp_path / "downloads"
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(downloads), transfer_dir=str(library), max_parallel_episodes=2,
                        segment_workers=4)
    manager = DownloadManager(api, settings)
    episodes = api.episodes(ANIME)

    # a normal download of an episode the library already has is not even downloaded
    skipped = manager.add("Test & Anime", ANIME, episodes[:1])
    manager.wait_all(poll=0.1)
    assert skipped[0].status == Status.SKIPPED and skipped[0].message == "Already in your library"

    # a batch "smaller copy" of episodes 1 and 2 lands next to the original, named like it
    small = manager.add("Test & Anime", ANIME, episodes[:2], policy=QualityPolicy("below"), existing_resolution=720)
    manager.wait_all(poll=0.1)
    assert [t.status for t in small] == [Status.DONE, Status.DONE], [t.message for t in small]
    names = sorted(p.name for p in (library / "Test Anime").iterdir())
    assert names == ["Test Anime - 01 [360p].ts", "Test Anime - 01 [720p].mkv", "Test Anime - 02 [360p].ts"]
    assert small[0].output_path == str(library / "Test Anime" / "Test Anime - 01 [360p].ts")
    assert "Moved to" in small[0].message
    assert not [p for p in downloads.rglob("*") if p.is_file()]  # nothing left behind
    manager.shutdown()


def test_missing_library_folder_keeps_the_download(site, tmp_path, monkeypatch):
    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path / "dl"), transfer_dir=str(tmp_path / "unplugged"),
                        segment_workers=4)
    manager = DownloadManager(api, settings)
    task = manager.add("Test & Anime", ANIME, api.episodes(ANIME)[:1])[0]
    manager.wait_all(poll=0.1)
    assert task.status == Status.DONE and "was not found" in task.message
    assert Path(task.output_path).exists() and str(tmp_path / "dl") in task.output_path
    assert not (tmp_path / "unplugged").exists()  # a missing drive is not created
    manager.shutdown()


def _verify_setup(site, tmp_path, monkeypatch, result, **settings_kw):
    from animepahe_dl.verify import VerifyResult  # noqa: F401 - the tests build results

    calls = []

    def fake_verify(path, ffmpeg, mode="quick", expected_duration=None, expected_height=None, **kw):
        calls.append({"path": Path(path), "mode": mode, "duration": expected_duration, "height": expected_height,
                      "listed": kw.get("listed_duration")})
        return result

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    monkeypatch.setattr(dl_module, "verify_file", fake_verify)
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path / "dl"), segment_workers=4, **settings_kw)
    manager = DownloadManager(api, settings)
    task = manager.add("Test & Anime", ANIME, api.episodes(ANIME)[:1])[0]
    manager.wait_all(poll=0.1)
    manager.shutdown()
    return task, calls


def test_a_verified_download_reports_what_was_checked(site, tmp_path, monkeypatch):
    from animepahe_dl.verify import MediaInfo, VerifyResult

    ok = VerifyResult(verified=True, info=MediaInfo(duration=100.0, width=1280, height=720, video_codec="h", audio_codec="a"))
    task, calls = _verify_setup(site, tmp_path, monkeypatch, ok)
    assert task.status == Status.DONE and task.verified == "Verified: 1:40, 1280x720"
    assert len(calls) == 1 and calls[0]["mode"] == "quick"
    assert calls[0]["duration"] == 5.0 * len(SEGMENTS)  # the sum of the playlist's piece durations
    assert calls[0]["height"] == 720 and calls[0]["listed"] == 24 * 60  # the chosen quality, the site's listed length


def test_a_failed_check_keeps_the_file_aside_and_never_transfers_it(site, tmp_path, monkeypatch):
    from animepahe_dl.verify import VerifyResult

    library = tmp_path / "library"
    library.mkdir()
    bad = VerifyResult(verified=True, problems=["it lasts 0:03 but the pieces add up to 0:10"])
    task, _ = _verify_setup(site, tmp_path, monkeypatch, bad, transfer_dir=str(library))
    assert task.status == Status.FAILED and task.message.startswith("Check failed: it lasts")
    assert "(unverified)" in task.output_path and Path(task.output_path).exists()
    assert not list(library.rglob("*"))  # nothing reached the library


def test_checking_can_be_switched_off(site, tmp_path, monkeypatch):
    from animepahe_dl.verify import VerifyResult

    task, calls = _verify_setup(site, tmp_path, monkeypatch, VerifyResult(), verify_mode="off")
    assert task.status == Status.DONE and calls == [] and task.verified == ""


def test_cli_batch_puts_smaller_copies_back_where_your_files_are(site, tmp_path, monkeypatch, capsys):
    from animepahe_dl import cli

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    library = tmp_path / "anime"
    show = library / "Test Anime"
    for n in (1, 2):
        show.mkdir(parents=True, exist_ok=True)
        (show / f"[Group] Test Anime - {n:02d} (720p) [ABCD123{n}].mkv").write_bytes(b"x")
    downloads = tmp_path / "downloads"
    common = ["--base-url", site, "batch", "--folder", str(library), "-o", str(downloads), "--into-source"]

    assert cli.main([*common, "--dry-run"]) == 0
    assert "e.g. Test Anime/Test Anime - 01 (480p).mp4" in capsys.readouterr().out  # the resolution is an estimate
    assert cli.main([*common, "--yes"]) == 0
    names = sorted(p.name for p in show.iterdir())
    # the originals stay; the copies follow their naming (no release group or hash), at the new resolution
    assert names == ["Test Anime - 01 (360p).ts", "Test Anime - 02 (360p).ts",
                     "[Group] Test Anime - 01 (720p) [ABCD1231].mkv", "[Group] Test Anime - 02 (720p) [ABCD1232].mkv"]
    assert not [p for p in downloads.rglob("*") if p.is_file()]


def test_explicit_no_transfer_overrides_the_setting(site, tmp_path, monkeypatch):
    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    library = tmp_path / "library"
    library.mkdir()
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path / "dl"), transfer_dir=str(library), segment_workers=4)
    manager = DownloadManager(api, settings)
    episodes = api.episodes(ANIME)
    kept = manager.add("Test & Anime", ANIME, episodes[:1], transfer_dir="")
    moved = manager.add("Test & Anime", ANIME, episodes[1:2])
    manager.wait_all(poll=0.1)
    assert str(tmp_path / "dl") in kept[0].output_path and "Moved to" not in kept[0].message
    assert str(library) in moved[0].output_path
    manager.shutdown()


def test_other_spellings_find_the_existing_show_folder(site, tmp_path, monkeypatch):
    from animepahe_dl.mal import MalTitle

    class FakeMal:  # the site calls the show "Test & Anime"; the library folder uses the romaji name
        def japanese_title(self, title):
            return MalTitle(mal_id=1, title="Tesuto Anime", title_english="Test & Anime", synonyms=["Test Show"])

    monkeypatch.setattr(dl_module, "find_ffmpeg", lambda _p="": None)
    library = tmp_path / "library"
    (library / "Ongoing" / "Tesuto Anime").mkdir(parents=True)
    (library / "Ongoing" / "Tesuto Anime" / "Tesuto Anime - Episode 1.mkv").write_bytes(b"x")
    api = AnimePahe(HttpClient(retries=1), site)
    settings = Settings(base_url=site, download_dir=str(tmp_path / "dl"), transfer_dir=str(library), segment_workers=4)
    manager = DownloadManager(api, settings, mal=FakeMal())
    task = manager.add("Test & Anime", ANIME, api.episodes(ANIME)[1:2])[0]  # episode 2
    manager.wait_all(poll=0.1)
    assert task.status == Status.DONE, task.message
    assert task.output_path == str(library / "Ongoing" / "Tesuto Anime" / "Tesuto Anime - Episode 2.ts")
    manager.shutdown()
