# Changelog

Newest first. The version number is shown in the sidebar next to the build (commit) the exe was made from.

## 1.6.0 - 2026-12-12

### Added
- **Batch destination.** The Batch page has *Finished episodes*: leave them in the download folder, put them
  **into the folder you scanned** (each show goes back into its own folder, or its `Season N` folder, with the file
  named like your files there), or into **another library folder**. *Copy instead of move* is an option. The review
  table shows an example (`→ e.g. Season 2/Dandadan - S02E01 [720p].mp4`) before anything is queued. On the command
  line: `cli batch --folder D:\Anime --into-source` or `--transfer-to LIBRARY` (and `--copy`).
- **The sub-folder is picked from the names already in the library**, in all cases that use a library folder:
  the show's folder is found under any of its spellings (site title, romaji, English, synonyms - looked up when the
  first name matches nothing), also inside group folders (`A/Attack on Titan`, `Ongoing/Show`); season folders named
  `Season 2`, `S02`, `Series 2` or `2nd Season` are recognised and a new season gets one in the same style.

### Changed
- A batch can send its episodes somewhere other than the Settings destination (a per-download destination).

## 1.5.0 - 2026-12-12

### Added
- **Every finished download is checked** against what the source announced (needs ffmpeg; *Settings → Check
  finished files*: Off / Quick / Full):
  - the **length** must match the sum of the playlist's pieces (a missing or cut-off piece fails it);
  - there must be a **video and an audio stream**, and the picture must fit the **quality that was chosen**
    (a 480p copy must not be 1080p); the site's **listed episode length** catches a clearly wrong video;
  - **Full** also decodes every frame and fails on any decoder error.
  A file that fails is kept as `... (unverified).mp4`, marked failed with the reason and **never moved into your
  library**; *Retry* downloads it again. What was checked shows on the finished row ("Verified: 23:41, 1280x720").
- `cli verify FILE... [--duration 24:00] [--height 720] [--full]` checks any video files, and `--verify off|quick|full`
  works on `cli download` and `cli batch`.

## 1.4.0 - 2026-12-12

### Added
- **Auto-transfer to your library.** Set *Move finished episodes to* in Settings (or `--transfer-to LIBRARY` on
  `cli download` / `cli batch`). When an episode is done it is moved there and named the way that library
  already names things:
  - the show's folder is found by name (also under its romaji / English spelling) and `Season N` / `S02`
    sub-folders are used when the show has them; a flat folder for one season only takes that season;
  - the file name convention is read from the files already there (`Show - 03 [1080p].mkv`, `Show - S02E03 (720p)`,
    `Show Episode 03`, `Some.Show.S01E07.720p` ...): separator, episode and season padding, resolution tag style,
    and the show's own spelling. Release-group and hash tags are not copied;
  - a new show gets a folder and names in the convention most of the library uses (or `Show - 01` if it is empty);
  - an episode the library already has is not downloaded again; a smaller copy (batch) of an episode you have
    in another resolution is placed next to it;
  - nothing is overwritten, and if the library folder is missing (drive unplugged) the file stays in the
    download folder with a message. *Copy instead of move* keeps both.

## 1.3.1 - 2026-12-12

### Fixed
- **Batch now follows the season.** Before, "Show Season 2" (or a `Show S2` folder) was searched as plain "Show"
  and could be matched to season 1; `Show/Season 1` and `Show/Season 2` sub-folders were merged into one show,
  so episode numbers of different seasons overwrote each other. Now:
  - seasons are read from folder names (`Season 2`, `S2`, `2nd Season`, `II`) and file names (`S02E03`) and kept
    apart, each looked up on its own;
  - for season 2 and later the usual spellings ("Show Season 2", "Show 2nd Season", "Show 2") are searched;
  - a title for another season is never taken as the match: you get "Only 'Show' (season 1) was found, but you
    asked for season 2" instead of the wrong download;
  - when none of your episode numbers exist on the site (a different numbering), the row says so.

## 1.3.0 - 2026-12-12

### Added
- **Batch page and `cli batch`:** give a list of show names (typed, pasted or from a text file) or a folder you
  already have. Every show is looked up on the selected site (AniList supplies the other-language titles when a
  name finds nothing), you review the matches, and the episodes are queued as **smaller copies**:
  *one step below my files*, *smallest available* or *up to 720 / 480 / 360p*, never bigger than the file you have.
  For a folder the app reads episode numbers and resolutions from the file and folder names and can fetch the
  episodes you have, only the ones you miss, or everything.
- Sizes from the play page's download list are used to pick the lightest file; AV1 (smaller, fewer devices) is
  opt-in.
- `cli batch --folder D:\Anime --dry-run` shows the plan without downloading; `--yes` skips the question so it
  can run unattended.

## 1.2.0 - 2026-10-10

### Added
- **AnimeHeaven** as a second download site: pick it next to the search box (`--site animeheaven` on the command
  line). Plain `.mp4` files with resume.
- **Rename to romaji.** After a download finishes, the file and folder are renamed to the Japanese (romaji) title,
  e.g. "Sousou no Frieren". MyAnimeList (Jikan) first, AniList as the fallback; AnimeHeaven's own title is used
  directly. The queue says why a name was kept.
- **Watchlist.** Follow shows, see *N new* badges, download the new episodes in one click. Episode lists mark
  what you already have with a check and have a *Select missing* button.
- **Show page** with banner, cover, other-language title, score, studio, genres and a collapsible synopsis (AniList).
- **Discover home** with *Trending now*, *This season* and *Top rated* rows; click a title to find it on the
  selected site.
- **Queue polish:** cover thumbnails, time left per download and overall, smoother progress, *Top / up / down*
  buttons to change the start order.
- **Update banner** that compares the build with the latest GitHub release (needs a read-only token in Settings
  while the repository is private).
- **Tray icon and notifications:** queue finished, new watchlist episodes, optional close-to-tray.
- **First-run setup** wizard (download folder, one-click ffmpeg with checksum check, preferences) and
  **portable mode** (`portable.txt` next to the exe).
- **App icon:** an original blade icon (also for the exe), a switch back to the classic purple one, and support
  for your own `AnimePaheDL.ico` / `icon.png`.
- **Japanese title** button and `cli japanese "<title>"` for looking up a romaji title.
- A **Support** section and a Sponsor button (Buy Me a Coffee).

### Changed
- Every push to `main` publishes the Windows build as the rolling **latest** GitHub release.
- CI lints (unused imports and names) and runs the tests before building.

### Fixed
- Windows builds failed after the update banner was added (the build stamp was written before the tests ran).

## 1.1.2
- Previous release: AnimePahe search, episode selection, parallel resumable downloads, MP4 output through ffmpeg,
  Cloudflare verification window, command-line mode.
