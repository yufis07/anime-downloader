# Anime Downloader (AnimePahe) for Windows 11

<img src="docs/icon.png" alt="App icon: a blade across a rising sun" width="96" align="right">

A desktop app that searches [AnimePahe](https://animepahe.pw), lists every episode of a show and
downloads the episodes you pick, several at a time, as `.mp4` files.

![Search & Discover: result cards with cover art, release info and a View Episodes button](docs/search.png)

## Features

- **First-run setup.** The first start opens a three-step wizard: download folder, ffmpeg (one click downloads
  the official Windows build, checks its SHA-256 and keeps it in the app's data folder), and your preferences.
  Run it again any time with **Settings → Run setup again…**.
- **Portable mode.** Create an empty file called `portable.txt` next to `AnimePaheDL.exe`. Settings, the watchlist,
  the verification browser, ffmpeg and the default download folder (`Anime`) then live inside that folder, so you
  can carry it on a USB stick. (`ANIMEPAHEDL_DATA=<folder>` also moves the data folder.)
- **App icon.** An original orange-and-black blade icon (`docs/icon.png`) is the default, also used for the exe
  (`assets/AnimePaheDL.ico`, regenerate with `python tools/make_icon.py`). **Settings → Tray & notifications → App
  icon** switches back to the classic purple one.
- **Your own icon.** Put `AnimePaheDL.ico` (or `.png`, or `icon.ico` / `icon.png`) next to the exe or in the data
  folder and the window, taskbar and tray use it. Pick any picture you like; the repository ships no third-party art.
- **Tray icon and notifications.** A tray icon shows the download status in its tooltip and has *Open*, *Pause
  all / Resume all* and *Quit*. When you are in another app, Windows tells you when the queue finishes (one
  line for one episode, a count for many; failures are named) and when the start-up check finds new episodes of
  followed shows; clicking the notification opens the right page. *Closing the window keeps downloading in the
  tray* is optional. Everything is switchable in **Settings → Tray & notifications**.
- **Update banner.** The exe knows which commit it was built from and, a few seconds after start (at most every
  six hours), compares it with the latest GitHub release. A banner offers **Download** (opens the release page) or
  **Not now**; **Settings → Updates** has a switch and a *Check now* button. While the repository is private GitHub
  hides the release from anonymous requests, so paste a read-only token (fine-grained, *Contents: read*) there.
- **Discover home.** Before you search, Search & Discover shows *Trending now*, *This season* and *Top rated*
  rows with cover art (from AniList, cached for six hours, works offline from the cache). Click a title and the
  app finds it on the selected site, trying the English name first and the romaji name second.
- **Show page.** Opening a show gives a banner header with the cover, romaji and English title, score, year,
  studio, genres and a collapsible synopsis (from AniList, works for both sites). The search bar steps aside so the
  episode list has the whole window.
- **Verified downloads.** Each finished file is compared with what the source announced: total length (the sum of
  the playlist's pieces), video and audio streams, picture size for the chosen quality and, in *Full* mode, a decode of
  every frame. A file that fails is set aside as `... (unverified)` and never reaches your library. `cli verify`
  checks any file. Needs ffmpeg.
- **Batch destination.** On the Batch page, finished episodes can go back into the folder you scanned (each show's
  own folder or `Season N` folder, files named like yours) or into another library folder; the review table shows an
  example name first. The show's folder and season folder are picked from the names already there, under any spelling
  of the title.
- **Auto-transfer to your library.** Set *Move finished episodes to* in Settings (or `--transfer-to` on the
  command line). Finished episodes go into the show's folder there (and its `Season N` folder) and take the
  naming of the files already in it, e.g. `Show - S02E03 [480p].mp4`; a new show gets a folder named like the rest.
  Episodes the library already has are skipped and nothing is ever overwritten.
- **Batch.** Give a list of names or a folder you already have; each show is looked up and smaller copies are
  queued (one step below your files, the smallest available, or a fixed cap), never bigger than what you have.
  Seasons are kept apart (`Show/Season 2`, `Show S2`, `S02E03`) and a title for the wrong season is never taken as
  the match. Review the matches first and change any that are wrong. `cli batch` does the same from the command line.
- **Watchlist.** Click **☆ Follow** on a show. The **Watchlist** page checks all followed shows when the app
  starts (and on demand), shows a **N new** badge, and downloads the new episodes in one click. Episode lists mark
  what you already have with ✓, and **Select missing** picks the rest.
- **Two sites.** Pick **AnimePahe** or **AnimeHeaven** next to the search box. AnimeHeaven serves plain `.mp4`
  files (one quality per episode, no Cloudflare check window needed), downloads resume, and its own romaji
  title is used for the *Rename to Japanese* option.
- **Search** by title, or paste an anime link (`https://animepahe.pw/anime/<id>` or `https://animeheaven.me/anime.php?<id>`).
- **Episode list** with checkboxes, *Select all*, and range selection such as `1-12, 15, 20-`.
- **Quality and audio** preferences: 1080p / 720p / 480p / 360p, Japanese (sub) or English (dub).
  The best source at or below your quality is picked, and the app falls back to sub when no dub exists.
- **Fast downloads.** Several episodes run in parallel, and each episode uses several connections.
- **Resume.** Finished pieces are kept, so an interrupted download continues where it stopped.
- **MP4 output** through ffmpeg. Without ffmpeg the video is saved as `.ts`, which VLC and MPV play.
- **Cloudflare handling.** A built-in browser window lets you pass the "Verify you are human" check.
  The app then reuses that browser's cookie and User-Agent.
- **Japanese title lookup.** Type an English title and click **Japanese title** (or run `cli japanese "…"`)
  to get its Japanese (romaji) name from MyAnimeList, e.g. "Sousou no Frieren", through the free Jikan API.
- **Rename to Japanese.** Turn on *Rename file and folder to the Japanese title* in Settings (or pass
  `--japanese-names` to `cli download`). You still search AnimePahe in English; once an episode finishes,
  its file and folder are renamed to the Japanese (romaji) title. The lookup uses MyAnimeList (Jikan) and falls
  back to AniList when Jikan is down. If neither finds a match, the English name is kept.
- Light and dark mode that follows Windows. There is also a command-line mode for scripting.

## Install

### Option 1: download the ready-made .exe

1. On GitHub, open **Actions → Build Anime Downloader (Windows)** and pick the latest green run.
   You can also start one with **Run workflow**.
2. Download the **AnimePaheDL-windows-x64** artifact and unzip it anywhere.
3. Run `AnimePaheDL.exe`. Windows SmartScreen may warn because the app is unsigned.
   Choose **More info → Run anyway**.

### Option 2: build it yourself

Install Python 3.10 or newer (`winget install Python.Python.3.12`), then double-click `build.bat`,
or run it from a terminal:

```bat
build.bat
```

The app ends up in `dist\AnimePaheDL\AnimePaheDL.exe`. To run from source without building,
use `run.bat` or `python run.py`.

### Recommended: ffmpeg for .mp4 files

The setup wizard (and **Settings → FFmpeg → Install ffmpeg**) can install it for you. By hand:

```bat
winget install Gyan.FFmpeg
```

The app finds ffmpeg on `PATH`, in the winget install folder, or next to `AnimePaheDL.exe`.
You can also point to `ffmpeg.exe` in **Settings**.

## How to use

The sidebar on the left has four sections: **Search & Discover**, **Watchlist**, **Download Queue** and **Settings**.

1. **Search & Discover.** Type a title and press **Enter** or **Search**. Results appear as cards with
   cover art, title, release season, episode count and score.
2. Click **View Episodes** on a card. The episode panel lists every episode with a checkbox.
   Use **Select All**, click individual rows, or type a range and press **Select range**.
3. Pick quality and audio, then click **Add N to Queue**. The app switches to the queue.
4. **Download Queue.** Each episode has a cover thumbnail, a smoothly moving progress bar, live speed in MB/s,
   the time left and a status:
   Queued, Resolving, Downloading, Stitching via FFmpeg, Completed or Failed.
   **Pause All** holds every download and turns into **Resume All**. Waiting episodes have **Top**, **▲** and **▼**
   buttons to change the order they start in. Rows also offer Cancel, Retry and Show in folder.
5. **Settings.** Set the download folder, file-name pattern, default quality and audio, how many
   episodes run at once, the ffmpeg location, and the site address.

![Episode selection with checkboxes, Select All and Add to Queue](docs/episodes.png)

![Download queue with per-episode progress, speed and status](docs/queue.png)

Files are saved to `Videos\Anime\<Anime title>\<Anime title> - Episode 01.mp4` by default.
The file-name pattern accepts `{anime}`, `{episode}`, `{quality}`, `{audio}` and `{title}`.

### The "Verify in browser" window

AnimePahe sits behind Cloudflare. When the site asks for a check, the app opens a browser
window on its own. Complete the check and the window closes by itself. Downloads that were
blocked are then retried. You can open this window at any time with **Cloudflare check** in the
sidebar or **Verify in browser** in Settings.

If the check keeps failing, use **Enter cookie manually…**. In Chrome or Edge, open the site,
press F12, go to Application → Cookies, and copy `cf_clearance`. Then copy the browser's
User-Agent by typing `navigator.userAgent` in the Console. Both values must come from the same
browser on the same network.

### When the site changes its address

AnimePahe moves between domains from time to time (`.pw`, `.si`, `.ru`, `.com`, …).
Put the current address in **Settings → Site address**.

## Command line

The same `.exe` has a command-line mode:

```bat
AnimePaheDL.exe cli search "frieren"
AnimePaheDL.exe cli download "https://animepahe.pw/anime/<id>" -e 1-12 -q 1080 -a jpn -o D:\Anime
AnimePaheDL.exe cli search "frieren" --site animeheaven
AnimePaheDL.exe cli download "https://animeheaven.me/anime.php?ak2gr" -e 1-3
AnimePaheDL.exe cli batch --folder D:\Anime --dry-run
AnimePaheDL.exe cli batch --list shows.txt --policy smallest --yes
AnimePaheDL.exe cli download "frieren" -e 5- -q 720 --cookie cf_clearance=... --user-agent "Mozilla/5.0 ..."
```

## How it works

1. The app calls `/api?m=search` to search and `/api?m=release` to list episodes.
   The episode list comes back in pages, and the app fetches all of them.
2. The episode page (`/play/<anime>/<episode>`) lists the available sources as kwik player
   links, each with a resolution, an audio language and an AV1 flag.
3. The kwik page hides the stream address inside packed JavaScript
   (`eval(function(p,a,c,k,e,d)…)`). The app unpacks it in Python, without running any
   JavaScript, and finds the `.m3u8` playlist.
4. The HLS segments are downloaded in parallel and decrypted with AES-128. They are joined
   into one file, then remuxed to `.mp4` with ffmpeg without re-encoding.

Settings and the browser profile live in `%APPDATA%\AnimePaheDL`.

## Project layout

| Path | What it does |
| --- | --- |
| `animepahe_dl/animepahe.py` | Site API client: search, episodes, source scraping and selection |
| `animepahe_dl/mal.py` | English title → Japanese (romaji) title lookup on MyAnimeList (Jikan API) |
| `animepahe_dl/animeheaven.py` | AnimeHeaven client: search, episode list, direct video link |
| `animepahe_dl/ffmpeg_install.py` | One-click ffmpeg download with SHA-256 check (setup wizard, Settings) |
| `animepahe_dl/notifications.py` | Decides when to notify: queue finished summary, new watchlist episodes |
| `animepahe_dl/updates.py` | Update check against the rolling `latest` release (compares build commits) |
| `animepahe_dl/discover.py` | Trending / this season / top rated lists for the Discover home (AniList, cached) |
| `animepahe_dl/details.py` | Synopsis, genres, score and banner for the show page (AniList) |
| `animepahe_dl/verify.py` | Checks a finished file against what the source announced (length, streams, picture, decode) |
| `animepahe_dl/transfer.py` | Reads your library folder and places / names finished episodes like the files already there |
| `animepahe_dl/batch.py` | Batch import: name lists, folder scan, show matching, "smaller copy" source choice |
| `animepahe_dl/library.py` | Watchlist and download history (`library.json`) |
| `animepahe_dl/kwik.py` | JavaScript unpacker and playlist extraction |
| `animepahe_dl/hls.py` | HLS parser and parallel AES-128 segment downloader with resume |
| `animepahe_dl/downloader.py` | Download queue, parallel episodes, ffmpeg remux |
| `animepahe_dl/http.py` | HTTP client with Chrome TLS impersonation, retries and challenge detection |
| `animepahe_dl/config.py` | Settings (JSON), data-folder logic incl. portable mode, site and audio constants |
| `animepahe_dl/utils.py` | File-name safety, episode ranges, formatting, ffmpeg lookup |
| `animepahe_dl/gui/` | PySide6 (Qt 6) interface: sidebar window, search / Discover, watchlist, queue and settings pages, show header, setup wizard, tray, theme, verification browser |
| `animepahe_dl/cli.py` | Command-line interface |
| `tests/` | Unit tests plus an offline end-to-end test against a fake local site |

Run the tests with `python -m pytest -q`. CI also lints with `python -m flake8 --select=F animepahe_dl tests tools run.py`
(unused imports and names).

## Troubleshooting

- **The Cloudflare check keeps repeating.** In the check window, click **Reset browser data** and pass
  the check again. Turn off any VPN or proxy. If it still loops, click **Enter cookie manually** and copy
  `cf_clearance` and the User-Agent from Chrome or Edge. If the check also loops in your normal browser,
  the site is under heavy protection at the moment, so wait and try later.
- **"… answered with a web page … instead of AnimePahe search data."** The Site address points to a
  look-alike site that uses the AnimePahe name, for example animepahe.ch. Set it to the real address,
  currently `https://animepahe.pw`, and use **Test** next to Site address in Settings to confirm it works.
- **"The site is asking for a Cloudflare/DDoS-Guard browser check."** Click **Cloudflare check** in the sidebar.
  Cloudflare cookies expire, and they also stop working when your IP changes.
- **"No video sources found."** The site layout or address has probably changed.
  Check the address in Settings.
- **Files end in `.ts`.** ffmpeg was not found. Install it as shown above.
- **Downloads are slow or fail with HTTP 429.** Lower *Episodes at once* and
  *Connections per episode* in Settings.

## Support the project

If this app saves you time, you can support its development:

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-Kenshee-FFDD00?logo=buymeacoffee&logoColor=black)](https://www.buymeacoffee.com/Kenshee)

Donations are optional and the app stays free. The repository's **Sponsor** button links to the same page.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for what changed in each version.

## Disclaimer

This tool is meant for personal use. Only download content you have the right to access, and
follow the laws of your country and the site's terms of service.
