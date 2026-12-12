"""'Batch': paste a list of names or pick a folder; every show is looked up on the site and smaller copies are queued."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..batch import (
    BatchItem, Destination, QualityPolicy, alt_names_from_anilist, items_from_library, items_from_names,
    numbering_note, parse_name_list, queue_items, resolve_items, scan_library, select_episode_numbers,
)
from ..config import SITE_LABELS, SITES
from ..transfer import preview_target
from .theme import emphasize

if TYPE_CHECKING:
    from .main_window import MainWindow

QUALITY_CHOICES = [
    ("One step below my files", ("below", 480)),
    ("Smallest available", ("smallest", 480)),
    ("Up to 720p", ("fixed", 720)),
    ("Up to 480p", ("fixed", 480)),
    ("Up to 360p", ("fixed", 360)),
]
EPISODE_CHOICES = [
    ("The episodes I already have (folder) / all episodes (list)", "same"),
    ("Only the episodes I am missing", "missing"),
    ("All episodes", "all"),
]
DESTINATION_CHOICES = [
    ("Leave them in the download folder", "none"),
    ("Into the folder I scanned: each show's own folder, files named like mine", "source"),
    ("Into my library folder: picks the show's folder and Season folder, names like the files there", "folder"),
]
COLUMNS = ["", "Your show", "Found on the site", "Episodes to get", "Note"]


class _Signals(QObject):
    progress = Signal(int, int)  # emitted from the worker thread


class BatchPage(QWidget):
    def __init__(self, ctx: "MainWindow") -> None:
        super().__init__()
        self.ctx = ctx
        self.setObjectName("page")
        self.items: list[BatchItem] = []
        self.counts: dict[int, int] = {}  # id(item) -> episodes that would be queued
        self.site = ""
        self.mode = "same"
        self._busy = False
        self._signals = _Signals()
        self._signals.progress.connect(self._show_progress)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 16)
        layout.setSpacing(12)
        title = QLabel("Batch")
        title.setObjectName("pageTitle")
        hint = QLabel("Give a list of show names, or a folder you already have. Each show is looked up on the site "
                      "and smaller copies are queued.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(hint)

        # --- where the shows come from
        panel = QFrame()
        panel.setObjectName("panel")
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.setSpacing(10)
        switch = QHBoxLayout()
        self.names_btn = QPushButton("A list of names")
        self.folder_btn = QPushButton("A folder I have")
        for btn in (self.names_btn, self.folder_btn):
            btn.setCheckable(True)
            btn.setObjectName("toggle")
            switch.addWidget(btn)
        switch.addStretch(1)
        self.names_btn.clicked.connect(lambda: self._source(0))
        self.folder_btn.clicked.connect(lambda: self._source(1))
        pl.addLayout(switch)
        self.sources = QStackedWidget()
        names_page = QWidget()
        nl = QVBoxLayout(names_page)
        nl.setContentsMargins(0, 0, 0, 0)
        self.names = QPlainTextEdit()
        self.names.setPlaceholderText("One show per line, e.g.\nSousou no Frieren\nDandadan\nSmoking Behind the Supermarket with You")
        self.names.setFixedHeight(110)
        load = QPushButton("Load from a text file…")
        load.clicked.connect(self._load_file)
        nl.addWidget(self.names)
        nl.addWidget(load, 0, Qt.AlignmentFlag.AlignLeft)
        self.sources.addWidget(names_page)
        folder_page = QWidget()
        fl = QVBoxLayout(folder_page)
        fl.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.folder = QLineEdit()
        self.folder.setPlaceholderText("Folder with one sub-folder per show (or loose episode files)")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        note = QLabel("Episode numbers and resolutions are read from the file and folder names, "
                      "e.g. “Show - 03 [1080p].mkv”.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        fl.addLayout(row)
        fl.addWidget(note)
        fl.addStretch(1)
        self.sources.addWidget(folder_page)
        pl.addWidget(self.sources)

        # --- options
        form = QFormLayout()
        form.setVerticalSpacing(8)
        self.site_box = QComboBox()
        for key in SITES:
            self.site_box.addItem(SITE_LABELS[key], key)
        self.quality = QComboBox()
        for label, value in QUALITY_CHOICES:
            self.quality.addItem(label, value)
        self.episodes = QComboBox()
        for label, value in EPISODE_CHOICES:
            self.episodes.addItem(label, value)
        self.av1 = QCheckBox("Also allow AV1 files (smaller, but they play on fewer devices)")
        self.dest = QComboBox()
        for label, value in DESTINATION_CHOICES:
            self.dest.addItem(label, value)
        self.dest.setToolTip("The show's folder and Season folder are chosen from the names of the folders and files "
                             "already there (also under its English or romaji spelling); a new show gets a folder "
                             "named like the rest. Nothing is overwritten.")
        self.dest.currentIndexChanged.connect(self._dest_changed)
        self.dest_folder = QLineEdit(ctx.settings.transfer_dir)
        self.dest_folder.setPlaceholderText("Your anime library folder")
        self.dest_browse = QPushButton("Browse…")
        self.dest_browse.clicked.connect(self._browse_dest)
        dest_row = QWidget()
        dr = QHBoxLayout(dest_row)
        dr.setContentsMargins(0, 0, 0, 0)
        dr.addWidget(self.dest_folder, 1)
        dr.addWidget(self.dest_browse)
        self.dest_copy = QCheckBox("Copy instead of move (keep the downloaded file too)")
        self.dest_copy.setChecked(ctx.settings.transfer_copy)
        form.addRow("Site", self.site_box)
        form.addRow("Size", self.quality)
        form.addRow("Episodes", self.episodes)
        form.addRow("", self.av1)
        form.addRow("Finished episodes", self.dest)
        form.addRow("", dest_row)
        form.addRow("", self.dest_copy)
        pl.addLayout(form)
        self.find_btn = emphasize(QPushButton("Find shows"))
        self.find_btn.setObjectName("primary")
        self.find_btn.clicked.connect(self.find)
        pl.addWidget(self.find_btn, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(panel)

        # --- review
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for col in (1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(lambda _i: self._update_add())
        self.table.itemDoubleClicked.connect(lambda _i: self._change_match())
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.change_btn = QPushButton("Change match…")
        self.change_btn.clicked.connect(self._change_match)
        self.all_btn = QPushButton("Select all")
        self.all_btn.clicked.connect(lambda: self._check_all(True))
        self.none_btn = QPushButton("Select none")
        self.none_btn.clicked.connect(lambda: self._check_all(False))
        self.add_btn = emphasize(QPushButton("Add to queue"))
        self.add_btn.setObjectName("primary")
        self.add_btn.clicked.connect(self._add_to_queue)
        footer.addWidget(self.change_btn)
        footer.addWidget(self.all_btn)
        footer.addWidget(self.none_btn)
        footer.addStretch(1)
        footer.addWidget(self.add_btn)
        layout.addLayout(footer)
        self._source(0)
        self._set_review_enabled(False)
        self.firsts: dict[int, float | None] = {}  # id(item) -> first episode it would get (for the example name)

    # ------------------------------------------------------------------ inputs
    def _source(self, index: int) -> None:
        self.sources.setCurrentIndex(index)
        self._source_changed(index)
        for i in range(self.sources.count()):  # the stack is only as tall as the page that is showing
            page = self.sources.widget(i)
            page.setSizePolicy(QSizePolicy.Policy.Preferred,
                               QSizePolicy.Policy.Preferred if i == index else QSizePolicy.Policy.Ignored)
        self.names_btn.setChecked(index == 0)
        self.folder_btn.setChecked(index == 1)

    def _source_changed(self, index: int) -> None:
        """A scanned folder can be written back into; a plain list has no folder, so it uses the library."""
        if not hasattr(self, "dest"):
            return
        folder_mode = index == 1
        self.dest.model().item(1).setEnabled(folder_mode)
        kind = self.dest.currentData()
        if folder_mode and kind == "none":
            self.dest.setCurrentIndex(1)  # where your anime already is, named like it
        elif not folder_mode and kind == "source":
            self.dest.setCurrentIndex(2 if self.dest_folder.text().strip() else 0)
        self._dest_changed()

    def _dest_changed(self, *_args) -> None:  # type: ignore[no-untyped-def]
        kind = self.dest.currentData()
        self.dest_folder.setEnabled(kind == "folder")
        self.dest_browse.setEnabled(kind == "folder")
        self.dest_copy.setEnabled(kind != "none")
        if self.items:
            self._fill_table()  # the example names change with the destination

    def _browse_dest(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Your anime library", self.dest_folder.text())
        if path:
            self.dest_folder.setText(path)

    def _destination(self) -> Destination:
        kind = self.dest.currentData()
        return Destination(kind, self.dest_folder.text().strip() if kind == "folder" else "", self.dest_copy.isChecked())

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Folder with your anime", self.folder.text())
        if path:
            self.folder.setText(path)

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Text file with show names", "", "Text files (*.txt);;All files (*)")
        if path:
            try:
                self.names.setPlainText(open(path, encoding="utf-8-sig").read())
            except OSError as exc:
                QMessageBox.warning(self, "Could not read the file", str(exc))

    def _policy(self) -> QualityPolicy:
        kind, value = self.quality.currentData()
        return QualityPolicy(kind, value, self.av1.isChecked())

    # ------------------------------------------------------------------ step 1: find the shows
    def find(self) -> None:
        if self._busy:
            return
        folder_mode = self.sources.currentIndex() == 1
        if folder_mode:
            path = self.folder.text().strip()
            if not path:
                QMessageBox.information(self, "Batch", "Choose a folder first.")
                return
        else:
            names = parse_name_list(self.names.toPlainText())
            if not names:
                QMessageBox.information(self, "Batch", "Type or paste at least one show name.")
                return
        self.site = self.site_box.currentData()
        self.mode = self.episodes.currentData()
        provider = self.ctx.provider(self.site)
        details = self.ctx.details
        self._set_busy(True, "Looking at your folder…" if folder_mode else "Looking up the shows…")

        def work() -> list[BatchItem]:
            items = items_from_library(scan_library(path)) if folder_mode else items_from_names(names)
            resolve_items(items, provider.search, alt_names_from_anilist(details),
                          progress=lambda d, t: self._signals.progress.emit(d, t))
            for item in items:  # how many episodes each match would give
                if item.match is not None:
                    self._count(provider, item)
            return items

        def done(items: list[BatchItem]) -> None:
            self.items = items
            self._set_busy(False)
            if not items:
                self.status.setText("No video files were found in that folder.")
            self._fill_table()

        def failed(exc: Exception) -> None:
            self._set_busy(False)
            self.status.setText(f"Something went wrong: {exc}")

        self.ctx.jobs.submit(work, done, failed)

    def _count(self, provider, item: BatchItem) -> None:  # type: ignore[no-untyped-def]
        try:
            episodes = provider.episodes(item.match.session)
            numbers = [e.number for e in episodes]
            wanted = select_episode_numbers(item, numbers, self.mode)
            self.counts[id(item)] = len(wanted)
            self.firsts[id(item)] = wanted[0] if wanted else None
            item.note = numbering_note(item, numbers) if self.mode == "same" else ""
        except Exception as exc:  # noqa: BLE001
            item.note = f"Could not list episodes: {exc}"
            item.match = None

    def _show_progress(self, done: int, total: int) -> None:
        self.status.setText(f"Looking up the shows… {done} of {total}")

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self.find_btn.setEnabled(not busy)
        self.find_btn.setText("Working…" if busy else "Find shows")
        if message:
            self.status.setText(message)

    # ------------------------------------------------------------------ step 2: review
    def _fill_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.items))
        policy = self._policy()
        destination = self._destination()
        for row, item in enumerate(self.items):
            check = QTableWidgetItem()
            count = self.counts.get(id(item), 0)
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            check.setCheckState(Qt.CheckState.Checked if item.match and count else Qt.CheckState.Unchecked)
            if not item.match:
                check.setFlags(Qt.ItemFlag.ItemIsSelectable)  # nothing to download
            shown = item.name + (f"  ({len(item.have)} ep, {item.existing_resolution or '?'}p)" if item.have else "")
            matched = f"{item.match.title}  ({item.score:.0%})" if item.match else "—"
            note = item.note
            if item.match and self.site == "animepahe":
                note = (note + "  " if note else "") + f"Size: {policy.describe(item.existing_resolution)}"
            elif item.match:
                note = (note + "  " if note else "") + "AnimeHeaven has one quality"
            first = self.firsts.get(id(item))
            if item.match and first is not None:
                example = preview_target(item, destination, policy, first, self.ctx.settings.transfer_dir
                                         if destination.kind != "none" else "")
                if example:
                    note = (note + "  " if note else "") + f"→ e.g. {example}"
            cells = [check, QTableWidgetItem(shown), QTableWidgetItem(matched),
                     QTableWidgetItem(str(count) if item.match else ""), QTableWidgetItem(note)]
            for col, cell in enumerate(cells):
                cell.setToolTip(item.note or cell.text())
                self.table.setItem(row, col, cell)
        self.table.blockSignals(False)
        found = sum(1 for i in self.items if i.match)
        self.status.setText(f"{found} of {len(self.items)} shows found on {SITE_LABELS[self.site]}. "
                            "Untick what you do not want; double-click a row to pick a different match.")
        self._set_review_enabled(bool(self.items))
        self._update_add()

    def _set_review_enabled(self, enabled: bool) -> None:
        for widget in (self.table, self.change_btn, self.all_btn, self.none_btn, self.add_btn):
            widget.setEnabled(enabled)
        self._update_add()

    def _checked_items(self) -> list[BatchItem]:
        chosen = []
        for row, item in enumerate(self.items):
            cell = self.table.item(row, 0)
            if cell is not None and cell.checkState() == Qt.CheckState.Checked and item.match is not None:
                chosen.append(item)
        return chosen

    def _update_add(self) -> None:
        chosen = self._checked_items() if self.items else []
        episodes = sum(self.counts.get(id(i), 0) for i in chosen)
        self.add_btn.setEnabled(bool(chosen) and not self._busy)
        self.add_btn.setText(f"Add {episodes} episode{'s' if episodes != 1 else ''} to queue" if chosen else "Add to queue")

    def _check_all(self, on: bool) -> None:
        self.table.blockSignals(True)
        for row, item in enumerate(self.items):
            cell = self.table.item(row, 0)
            if cell is not None and item.match is not None:
                cell.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._update_add()

    def _change_match(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.items) or self._busy:
            return
        item = self.items[row]
        if not item.candidates:
            QMessageBox.information(self, "Batch", "The site returned no other titles for this name.")
            return
        titles = [c.title for c in item.candidates]
        current = titles.index(item.match.title) if item.match and item.match.title in titles else 0
        title, ok = QInputDialog.getItem(self, "Pick the right show", f"Which show is “{item.name}”?", titles, current, False)
        if not ok:
            return
        item.match = item.candidates[titles.index(title)]
        item.note = ""
        provider = self.ctx.provider(self.site)
        self._set_busy(True, "Counting episodes…")

        def done(_r) -> None:  # type: ignore[no-untyped-def]
            self._set_busy(False)
            self._fill_table()

        self.ctx.jobs.submit(lambda: self._count(provider, item), done, lambda _e: self._set_busy(False))

    # ------------------------------------------------------------------ step 3: queue
    def _add_to_queue(self) -> None:
        chosen = self._checked_items()
        if not chosen or self._busy:
            return
        provider = self.ctx.provider(self.site)
        policy, mode, site = self._policy(), self.mode, self.site
        destination = self._destination()
        if destination.kind == "folder" and not Path(destination.folder).is_dir():
            QMessageBox.warning(self, "Batch", "The library folder you chose does not exist. Pick it with Browse…, "
                                               "or choose another place for the finished episodes.")
            return
        self._set_busy(True, "Adding to the queue…")

        def done(results) -> None:  # type: ignore[no-untyped-def]
            self._set_busy(False)
            queued = sum(r.queued for r in results)
            problems = [f"{r.item.name}: {r.note}" for r in results if r.note]
            self.status.setText(f"Queued {queued} episode(s)." + ("  " + "  ·  ".join(problems[:3]) if problems else ""))
            self.ctx.notify(f"Queued {queued} episode(s) from {len(results)} show(s).")
            if queued:
                self.ctx.show_queue()

        self.ctx.jobs.submit(lambda: queue_items(chosen, provider, self.ctx.manager, site, mode, policy,
                                                destination=destination), done,
                             lambda exc: (self._set_busy(False), self.status.setText(f"Could not queue: {exc}")))
