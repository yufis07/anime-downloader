from pathlib import Path

import pytest

from animepahe_dl.transfer import (
    NameStyle, Placement, find_show_dir, infer_style, library_style, plan_placement, season_dir_style,
    transfer_file,
)


def touch(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


# ---------------------------------------------------------------- conventions
def test_infer_style_from_typical_file_names():
    s = infer_style(["[SubsPlease] Sousou no Frieren - 03 (1080p) [ABCD1234].mkv"])
    assert s.render(1, 4, 480, ".mp4") == "Sousou no Frieren - 04 (480p).mp4"  # group and hash dropped
    s = infer_style(["Dandadan - S02E03 [720p].mp4"])
    assert s.render(2, 12, 360, ".mp4") == "Dandadan - S02E12 [360p].mp4" and s.has_season
    assert infer_style(["Show Episode 03.mp4"]).render(1, 5, 480, ".mp4") == "Show Episode 05.mp4"
    assert infer_style(["Some.Show.S01E07.720p.mkv"]).render(2, 4, 480, ".mp4") == "Some.Show.S02E04.480p.mp4"
    assert infer_style(["Blue Lock - 5 [480p].mkv"]).render(1, 10, 360, ".mp4") == "Blue Lock - 10 [360p].mp4"  # unpadded
    assert infer_style(["Show - 011.mkv"]).render(1, 5, 480, ".mp4") == "Show - 005.mp4"  # three digits
    assert infer_style(["Show - 03 [1080p].mkv"]).render(1, 4.5, 480, ".mp4") == "Show - 04.5 [480p].mp4"
    assert infer_style(["Movie.mkv", "notes.mkv"]) is None


def test_infer_style_takes_the_most_common():
    names = ["A - 01 [1080p].mkv", "A - 02 [1080p].mkv", "A - 03 [1080p].mkv", "A - Episode 4.mkv"]
    assert infer_style(names).render(1, 5, 720, ".mp4") == "A - 05 [720p].mp4"


# ---------------------------------------------------------------- finding the show
def make_library(root: Path):
    for n in (1, 2):
        touch(root / "Sousou no Frieren" / f"Sousou no Frieren - {n:02d} [1080p].mkv")
    touch(root / "Dandadan" / "Season 1" / "Dandadan - S01E01.mkv")
    touch(root / "Dandadan" / "Season 2" / "Dandadan - S02E01 [720p].mkv")
    touch(root / "Blue Lock S2" / "Blue Lock - S02E01.mp4")
    touch(root / "Vinland Saga" / "Vinland Saga - 01.mp4")


def test_find_show_dir(tmp_path):
    make_library(tmp_path)
    assert find_show_dir(tmp_path, ["Frieren: Beyond Journey's End", "Sousou no Frieren"], None).name == "Sousou no Frieren"
    assert find_show_dir(tmp_path, ["Dandadan"], 2).name == "Dandadan"  # has Season sub-folders
    assert find_show_dir(tmp_path, ["Blue Lock 2nd Season"], 2).name == "Blue Lock S2"
    assert find_show_dir(tmp_path, ["Blue Lock"], None) is None  # that folder is season 2 only
    assert find_show_dir(tmp_path, ["Vinland Saga"], 2) is None  # a flat season 1 folder: no home for season 2
    assert find_show_dir(tmp_path, ["Unknown Show"], None) is None
    assert find_show_dir(tmp_path, ["Dandadan Quest"], None) is None  # similar is not the same show
    assert season_dir_style(tmp_path / "Dandadan") == ("Season", " ", 1)


# ---------------------------------------------------------------- planning
def place(root, titles, folder, season, ep, res=480, ext=".mp4"):
    return plan_placement(root, titles, folder, season, ep, res, ext)


def rel(root, placement):
    return placement.path.relative_to(root).as_posix()


def test_existing_flat_folder_follows_its_names(tmp_path):
    make_library(tmp_path)
    p = place(tmp_path, ["Frieren: Beyond Journey's End", "Sousou no Frieren"], "Frieren: Beyond Journey's End", None, 3)
    assert rel(tmp_path, p) == "Sousou no Frieren/Sousou no Frieren - 03 [480p].mp4"  # their folder, their spelling


def test_season_folders(tmp_path):
    make_library(tmp_path)
    assert rel(tmp_path, place(tmp_path, ["Dandadan"], "Dandadan", 2, 2)) == "Dandadan/Season 2/Dandadan - S02E02 [480p].mp4"
    # a season that has no folder yet is created next to the others, in the same style
    assert rel(tmp_path, place(tmp_path, ["Dandadan"], "Dandadan", 3, 1)) == "Dandadan/Season 3/Dandadan - S03E01 [480p].mp4"
    assert rel(tmp_path, place(tmp_path, ["Blue Lock"], "Blue Lock 2nd Season", 2, 2)) == "Blue Lock S2/Blue Lock - S02E02.mp4"


def test_new_show_uses_the_library_convention(tmp_path):
    flat = tmp_path / "flat"
    for n in (1, 2):
        touch(flat / "Vinland Saga" / f"Vinland Saga - {n:02d} [1080p].mkv")
    p = place(flat, ["Dandadan"], "Dandadan", None, 1)
    assert rel(flat, p) == "Dandadan/Dandadan - 01 [480p].mp4"
    later = place(flat, ["Dandadan"], "Dandadan 2nd Season", 2, 1)
    assert rel(flat, later) == "Dandadan Season 2/Dandadan - 01 [480p].mp4"  # no season folders here: a sibling folder
    seasons = tmp_path / "seasons"
    make_library(seasons)
    assert rel(seasons, place(seasons, ["Spy x Family"], "Spy x Family", None, 1)).startswith("Spy x Family/Season 1/")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert rel(empty, place(empty, ["X"], "X", None, 7, res=None)) == "X/X - 07.mp4"  # nothing to learn from


def test_existing_episode_is_not_replaced(tmp_path):
    make_library(tmp_path)
    p = place(tmp_path, ["Sousou no Frieren"], "Sousou no Frieren", None, 2)
    assert p.skip and "already" in p.skip


def test_library_style_is_the_common_one(tmp_path):
    make_library(tmp_path)
    assert library_style(tmp_path).res_open in ("[", None)


# ---------------------------------------------------------------- moving
def test_transfer_moves_cleans_up_and_never_overwrites(tmp_path):
    downloads, library = tmp_path / "dl", tmp_path / "lib"
    src = downloads / "Show" / "Show - Episode 01.mp4"
    touch(src)
    target = library / "Show" / "Show - 01 [480p].mp4"
    assert transfer_file(src, Placement(target)) == target
    assert target.exists() and not src.exists() and not (downloads / "Show").exists()  # emptied folder removed

    src2 = downloads / "Show" / "Show - Episode 02.mp4"
    touch(src2)
    touch(library / "Show" / "Show - 02 [480p].mp4")
    with pytest.raises(FileExistsError):
        transfer_file(src2, Placement(library / "Show" / "Show - 02 [480p].mp4"))
    assert src2.exists()  # untouched
    with pytest.raises(FileExistsError, match="already"):
        transfer_file(src2, Placement(library, skip="that episode is already in the destination folder"))

    copied = transfer_file(src2, Placement(library / "Show" / "Show - 03 [480p].mp4"), copy=True)
    assert copied.exists() and src2.exists()


def test_name_style_is_a_plain_value():
    style = NameStyle(name="X", token=" - {e}")
    assert style.render(None, 3, 480, ".ts") == "X - 03.ts"


# ---------------------------------------------------------------- a folder that is already known (batch from a scan)
def test_plan_in_folder_follows_the_samples(tmp_path):
    from animepahe_dl.transfer import plan_in_folder

    folder = tmp_path / "Dandadan" / "Season 2"
    touch(folder / "Dandadan - S02E01 [1080p].mkv")
    touch(folder / "Dandadan - S02E02 [1080p].mkv")
    mine = ["Dandadan - S02E01 [1080p].mkv", "Dandadan - S02E02 [1080p].mkv"]
    placed = plan_in_folder(folder, mine, "Dandadan 2nd Season", 2, 3, 480, ".mp4", allow_other_versions=True)
    assert placed.path == folder / "Dandadan - S02E03 [480p].mp4" and not placed.skip
    # a smaller copy of an episode you have sits next to it; the same resolution would be a duplicate
    assert plan_in_folder(folder, mine, "Dandadan", 2, 1, 480, ".mp4", allow_other_versions=True).path.name == \
        "Dandadan - S02E01 [480p].mp4"
    assert plan_in_folder(folder, mine, "Dandadan", 2, 1, 1080, ".mp4", allow_other_versions=True).skip
    assert plan_in_folder(folder, mine, "Dandadan", 2, 1, 480, ".mp4").skip  # a normal download: already there
    # loose files of several shows in one folder: only the samples of this show give the convention
    root = tmp_path / "loose"
    touch(root / "[Grp] Blue Lock - 05 [480p].mkv")
    touch(root / "Other Show Episode 3.mp4")
    p = plan_in_folder(root, ["[Grp] Blue Lock - 05 [480p].mkv"], "Blue Lock", None, 6, 360, ".mp4")
    assert p.path == root / "Blue Lock - 06 [360p].mp4"
    # nothing to learn from: a plain default
    assert plan_in_folder(tmp_path / "new", [], "Show 2nd Season", 2, 4, None, ".mp4").path.name == "Show - S02E04.mp4"


def test_preview_target(tmp_path):
    from animepahe_dl.batch import BatchItem, Destination, QualityPolicy, items_from_library, scan_library
    from animepahe_dl.transfer import example_resolution, preview_target

    assert [example_resolution(QualityPolicy("below"), r) for r in (1080, 720, 480, 360, None)] == [720, 480, 360, 360, 480]
    assert example_resolution(QualityPolicy("smallest"), 1080) == 360 and example_resolution(QualityPolicy("fixed", 700), 1080) == 480
    touch(tmp_path / "mine" / "Dandadan" / "Season 2" / "Dandadan - S02E01 [1080p].mkv")
    item = items_from_library(scan_library(tmp_path / "mine"))[0]
    assert item.directory.endswith("Season 2") and item.samples == ["Dandadan - S02E01 [1080p].mkv"]
    text = preview_target(item, Destination("source"), QualityPolicy("below"), 2.0)
    assert text == "Season 2/Dandadan - S02E02 [720p].mp4"
    assert preview_target(item, Destination("none"), QualityPolicy(), 2.0) == ""
    assert preview_target(BatchItem(name="x"), Destination("source"), QualityPolicy(), 1.0) == ""


# ---------------------------------------------------------------- picking the sub-folder from the names
def test_show_folders_inside_group_folders_are_found(tmp_path):
    touch(tmp_path / "A" / "Attack on Titan" / "Attack on Titan - 01 [1080p].mkv")
    touch(tmp_path / "Ongoing" / "Dandadan" / "Dandadan - 01 [720p].mkv")
    assert find_show_dir(tmp_path, ["Attack on Titan"], None) == tmp_path / "A" / "Attack on Titan"
    assert find_show_dir(tmp_path, ["Dandadan"], None) == tmp_path / "Ongoing" / "Dandadan"
    p = plan_placement(tmp_path, ["Dandadan"], "Dandadan", None, 2, 480, ".mp4")
    assert p.path == tmp_path / "Ongoing" / "Dandadan" / "Dandadan - 02 [480p].mp4"


def test_season_folder_styles(tmp_path):
    touch(tmp_path / "Mushoku Tensei" / "1st Season" / "Mushoku Tensei - 01.mkv")
    touch(tmp_path / "Mushoku Tensei" / "2nd Season" / "Mushoku Tensei - 01.mkv")
    touch(tmp_path / "Overlord" / "Series 1" / "Overlord - S01E01.mkv")
    touch(tmp_path / "Kaguya" / "S01" / "Kaguya - S01E01.mkv")
    assert plan_placement(tmp_path, ["Mushoku Tensei"], "Mushoku Tensei", 3, 1, 480, ".mp4").path.parent.name == "3rd Season"
    assert plan_placement(tmp_path, ["Mushoku Tensei"], "Mushoku Tensei", 2, 2, 480, ".mp4").path.parent.name == "2nd Season"
    assert plan_placement(tmp_path, ["Overlord"], "Overlord", 2, 1, 480, ".mp4").path.parent.name == "Series 2"
    p = plan_placement(tmp_path, ["Kaguya"], "Kaguya", 2, 1, 480, ".mp4")
    assert p.path.parent.name == "S02" and p.path.name == "Kaguya - S02E01 [480p].mp4".replace(" [480p]", "")
