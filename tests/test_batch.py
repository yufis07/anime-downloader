from pathlib import Path

from animepahe_dl.animepahe import Anime, Source, parse_download_sizes, parse_sources
from animepahe_dl.batch import (
    BatchItem, QualityPolicy, clean_show_name, find_match, items_from_library, items_from_names,
    parse_episode_filename, parse_name_list, pick_source, resolve_items, scan_library, select_episode_numbers,
)


# ---------------------------------------------------------------- reading names and files
def test_parse_name_list():
    text = "﻿# my list\nSousou no Frieren\n\n  1. Dandadan  \n- Frieren: Beyond Journey's End\nsousou no frieren\n"
    assert parse_name_list(text) == ["Sousou no Frieren", "Dandadan", "Frieren: Beyond Journey's End"]


def test_clean_show_name():
    assert clean_show_name("[SubsPlease] Sousou no Frieren (2023) [1080p]") == "Sousou no Frieren"
    assert clean_show_name("Dandadan.S02.1080p") == "Dandadan 1080p"  # a bare tag stays; real files carry it in brackets
    assert clean_show_name("Re_Zero_kara") == "Re Zero kara"


def test_parse_episode_filename():
    p = parse_episode_filename("[SubsPlease] Sousou no Frieren - 03 (1080p) [ABCD1234].mkv")
    assert (p.show, p.number, p.resolution) == ("Sousou no Frieren", 3.0, 1080)
    p = parse_episode_filename("Dandadan - Episode 12.mp4")
    assert (p.show, p.number, p.resolution) == ("Dandadan", 12.0, None)
    p = parse_episode_filename("Some.Show.S02E07.720p.WEB.mkv")
    assert (p.show, p.number, p.resolution) == ("Some Show", 7.0, 720)
    p = parse_episode_filename("Show Name EP05 [480p].mkv")
    assert (p.show, p.number, p.resolution) == ("Show Name", 5.0, 480)
    p = parse_episode_filename("[Group] Series - 11.5v2 [1280x720].mkv")
    assert (p.number, p.resolution) == (11.5, 720)
    p = parse_episode_filename("Movie Title.mkv")
    assert (p.show, p.number) == ("Movie Title", None)


def make(path: Path, size=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_scan_library_folders_and_loose_files(tmp_path):
    make(tmp_path / "Sousou no Frieren" / "Sousou no Frieren - 01 [1080p].mkv", 100)
    make(tmp_path / "Sousou no Frieren" / "Sousou no Frieren - 02 [1080p].mkv", 100)
    make(tmp_path / "Sousou no Frieren" / "notes.txt")
    make(tmp_path / "Dandadan [720p]" / "Dandadan - 01.mp4", 50)  # tag only on the folder
    make(tmp_path / "[Group] Blue Lock - 05 [480p].mkv", 30)
    make(tmp_path / "[Group] Blue Lock - 06 [480p].mkv", 30)
    make(tmp_path / ".hidden" / "x - 01.mkv")
    shows = {s.name: s for s in scan_library(tmp_path)}
    assert sorted(shows) == ["Blue Lock", "Dandadan", "Sousou no Frieren"]
    frieren = shows["Sousou no Frieren"]
    assert sorted(frieren.episodes) == [1.0, 2.0] and frieren.resolution == 1080 and frieren.bytes == 200
    assert shows["Dandadan"].resolution == 720
    assert sorted(shows["Blue Lock"].episodes) == [5.0, 6.0] and shows["Blue Lock"].resolution == 480
    assert scan_library(tmp_path / "missing") == []


# ---------------------------------------------------------------- matching
def anime(title, session="s"):
    return Anime(session=session, title=title)


def test_find_match():
    results = [anime("Frieren Recap", "a"), anime("Sousou no Frieren", "b")]
    match, score = find_match("sousou no frieren", results)
    assert match.session == "b" and score == 1.0
    assert find_match("Totally Different", results)[0] is None
    # an alternative (romaji) title makes an English name findable
    match, _ = find_match("Frieren: Beyond Journey's End", [anime("Sousou no Frieren", "b")],
                          extra_names=["Sousou no Frieren"])
    assert match.session == "b"


def test_resolve_items_with_alternative_names_and_failures():
    catalogue = {"frieren: beyond journey's end": [], "sousou no frieren": [anime("Sousou no Frieren", "b")],
                 "ghost": [], "other": [anime("Unrelated Thing", "z")]}

    def search(name):
        if name == "boom":
            raise RuntimeError("site down")
        return catalogue.get(name.lower(), [])

    items = items_from_names(["Frieren: Beyond Journey's End", "ghost", "other", "boom"])
    seen = []
    resolve_items(items, search, alt_names=lambda n: ["Sousou no Frieren"] if "Frieren" in n else [],
                  progress=lambda d, t: seen.append((d, t)))
    assert items[0].match.session == "b" and items[0].note == ""
    assert items[1].match is None and items[1].note == "No match found."
    assert items[2].match is None and "similar" in items[2].note
    assert items[3].match is None and "site down" in items[3].note
    assert seen[-1] == (4, 4)


# ---------------------------------------------------------------- episodes
def test_select_episode_numbers(tmp_path):
    make(tmp_path / "Show" / "Show - 01.mkv")
    make(tmp_path / "Show" / "Show - 03.mkv")
    item = items_from_library(scan_library(tmp_path))[0]
    available = [1, 2, 3, 4]
    assert select_episode_numbers(item, available, "same") == [1, 3]
    assert select_episode_numbers(item, available, "missing") == [2, 4]
    assert select_episode_numbers(item, available, "all") == [1, 2, 3, 4]
    listed = BatchItem(name="From a list")
    assert select_episode_numbers(listed, available, "same") == available  # nothing to compare with


# ---------------------------------------------------------------- quality
def src(res, audio="jpn", av1=False, size=0, fansub="SubsPlease"):
    return Source(url=f"k{res}{audio}{av1}", resolution=res, audio=audio, av1=av1, size_mb=size, fansub=fansub)


LADDER = [src(360, size=45), src(720, size=91), src(1080, size=200), src(1080, av1=True, size=120), src(1080, "eng", size=210)]


def test_below_policy_goes_one_step_down():
    policy = QualityPolicy("below")
    assert pick_source(LADDER, policy, "jpn", existing_resolution=1080).resolution == 720
    assert pick_source(LADDER, policy, "jpn", existing_resolution=720).resolution == 360
    assert pick_source(LADDER, policy, "jpn", existing_resolution=360) is None  # nothing smaller exists
    assert pick_source(LADDER, policy, "jpn", existing_resolution=None).resolution == 360  # unknown: 480 cap


def test_smallest_policy_uses_sizes_when_known():
    assert pick_source(LADDER, QualityPolicy("smallest"), "jpn").resolution == 360
    both = QualityPolicy("smallest", allow_av1=True)
    assert pick_source(LADDER, both, "jpn").resolution == 360
    no_sizes = [src(1080, av1=True), src(1080)]
    assert pick_source(no_sizes, both, "jpn").av1 is True  # AV1 is smaller at the same resolution
    assert pick_source(no_sizes, QualityPolicy("smallest"), "jpn").av1 is False


def test_fixed_policy_and_never_bigger_than_what_you_have():
    assert pick_source(LADDER, QualityPolicy("fixed", 720), "jpn").resolution == 720
    assert pick_source(LADDER, QualityPolicy("fixed", 720), "jpn", existing_resolution=720).resolution == 360
    assert pick_source(LADDER, QualityPolicy("fixed", 1080), "jpn", existing_resolution=360) is None
    assert pick_source([], QualityPolicy(), "jpn") is None


def test_audio_preference_and_av1_filter():
    assert pick_source(LADDER, QualityPolicy("fixed", 1080), "eng").audio == "eng"
    only_av1 = [src(720, av1=True)]
    assert pick_source(only_av1, QualityPolicy("fixed", 720), "jpn").av1 is True  # better than nothing
    twin = [src(1080, av1=True, size=100), src(1080, size=200)]
    assert pick_source(twin, QualityPolicy("fixed", 1080), "jpn").av1 is False
    assert pick_source(twin, QualityPolicy("fixed", 1080, allow_av1=True), "jpn").size_mb == 100


# ---------------------------------------------------------------- sizes on the play page
PAGE = """
<button data-src="https://kwik.cx/e/A" data-fansub="SubsPlease" data-resolution="720" data-audio="jpn" data-av1="0"></button>
<button data-src="https://kwik.cx/e/B" data-fansub="SubsPlease" data-resolution="1080" data-audio="jpn" data-av1="0"></button>
<button data-src="https://kwik.cx/e/C" data-fansub="SubsPlease" data-resolution="1080" data-audio="jpn" data-av1="1"></button>
<button data-src="https://kwik.cx/e/D" data-fansub="Yameii" data-resolution="1080" data-audio="eng" data-av1="0"></button>
<div id="pickDownload">
<a href="https://pahe.win/1" class="dropdown-item">SubsPlease &middot; 720p (91MB)</a>
<a href="https://pahe.win/2" class="dropdown-item">SubsPlease &middot; 1080p (1.2GB)</a>
<a href="https://pahe.win/3" class="dropdown-item">Yameii &middot; 1080p (210MB) <span class="badge">eng</span></a>
</div>"""


def test_download_sizes_are_matched_to_sources():
    assert parse_download_sizes(PAGE)[("subsplease", 720, "jpn")] == 91
    sources = {s.url[-1]: s for s in parse_sources(PAGE)}
    assert sources["A"].size_mb == 91
    assert sources["D"].size_mb == 210  # the "eng" badge picks the dub
    assert sources["B"].size_mb == 0 and sources["C"].size_mb == 0  # 1080p H.264 / AV1 twins: ambiguous, left unknown
