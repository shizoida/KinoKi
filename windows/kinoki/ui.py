"""PySide6 desktop UI for KinoKi.

Tabs, genres, search, lazily loaded synopses/posters, expandable seasons and a
player with the same resume/cast behaviour as the Android app.
"""

from __future__ import annotations

import html
import time

from PySide6.QtCore import QThreadPool, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QSlider,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import cast, site
from .player import VlcPlayer
from .site import Details, Episode, Genre, Item, Season, Title
from .storage import State
from .workers import run_in_background

CATEGORIES = (
    ("ფავორიტები", "", False),
    ("ბოლოს ნანახი", "", False),
    ("ფილმები", "/filmebiqartulad/", True),
    ("სერიალები", "/serialebi_qartulad/", True),
    ("თურქული სერიალები", "/turquli-serialebi-qartulad/", False),
    ("ანიმე", "/anime/", True),
)
FAVORITES_TAB, RECENT_TAB, MOVIES_TAB = 0, 1, 2
MIN_SEARCH_LENGTH = 3
PREFETCH_ROWS = 6
CAST_STEP_MS = 30_000
CAST_START_TIMEOUT_MS = 25_000
REWIND_MS = 5_000

STYLESHEET = """
QMainWindow, QWidget { background: #101014; color: #f2f2f5; }
QLineEdit { background: #1d1d24; border: 1px solid #34343e; border-radius: 6px;
            padding: 7px 10px; color: white; selection-background-color: #3b6ea5; }
QPushButton { background: #24242d; border: 1px solid #3a3a45; border-radius: 6px;
              padding: 7px 12px; color: #e8e8ee; }
QPushButton:hover { background: #30303b; }
QPushButton:checked { background: #2f5f96; border-color: #4c8ec9; }
QToolButton { background: #24242d; border: 1px solid #3a3a45; border-radius: 6px;
              padding: 6px 10px; color: #e8e8ee; }
QToolButton:hover { background: #30303b; }
QTreeWidget { background: #16161c; border: 1px solid #2c2c35; border-radius: 6px; }
QTreeWidget::item { padding: 5px; }
QTreeWidget::item:selected { background: #2f5f96; }
QSlider::groove:horizontal { height: 5px; background: #3a3a45; border-radius: 3px; }
QSlider::handle:horizontal { width: 14px; background: #d8d8e0; border-radius: 7px; margin: -4px 0; }
QMenu { background: #24242d; border: 1px solid #3a3a45; }
QMenu::item { padding: 6px 24px; }
QMenu::item:selected { background: #2f5f96; }
QLabel { color: #f2f2f5; }
"""


def format_time(ms: int) -> str:
    seconds = max(0, int(ms)) // 1000
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


class TitleRow(QWidget):
    """One title in the list: poster, name, metadata and synopsis."""

    def __init__(self, title: Title):
        super().__init__()
        self.title = title
        # Workers deliver one piece of state at a time; keep the rest so a late
        # poster does not erase a favorite star, watched colour or synopsis.
        self._name = title.name
        self._details: Details | None = None
        self._favorite = False
        self._watched = False
        self._pixmap: QPixmap | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(12)

        self.poster = QLabel()
        self.poster.setFixedSize(54, 78)
        self.poster.setScaledContents(True)
        self.poster.setStyleSheet("background:#23232b; border-radius:3px;")
        layout.addWidget(self.poster)

        text = QVBoxLayout()
        text.setSpacing(2)
        self.name = QLabel()
        self.name.setTextFormat(Qt.RichText)
        self.name.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.meta = QLabel()
        self.meta.setStyleSheet("color:#a8a8b8; font-size:10pt;")
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setStyleSheet("color:#c8c8d4; font-size:10pt;")
        self.description.hide()
        text.addWidget(self.name)
        text.addWidget(self.meta)
        text.addWidget(self.description)
        layout.addLayout(text, 1)
        self.refresh(name=title.name)

    def refresh(
        self,
        name: str | None = None,
        details: Details | None = None,
        favorite: bool | None = None,
        watched: bool | None = None,
        pixmap: QPixmap | None = None,
    ) -> None:
        if name is not None:
            self._name = name
        if details is not None:
            self._details = details
        if favorite is not None:
            self._favorite = favorite
        if watched is not None:
            self._watched = watched
        if pixmap is not None and not pixmap.isNull():
            self._pixmap = pixmap

        color = "#4CAF50" if self._watched else "#f2f2f5"
        star = "<span style='color:#FFC107'>★ </span>" if self._favorite else ""
        self.name.setText(f"{star}<span style='color:{color}'>{html.escape(self._name)}</span>")

        parts = []
        if self.title.year:
            parts.append(self.title.year)
        if self.title.rating:
            parts.append(f"IMDb {self.title.rating}")
        genres = self._details.genres if self._details else ""
        if genres:
            parts.append(f"ჟანრი: {genres}")
        self.meta.setText("  ·  ".join(parts))
        self.meta.setVisible(bool(parts))

        description = self._details.description if self._details else ""
        if description:
            description = description[:220] + ("…" if len(description) > 220 else "")
        self.description.setText(description)
        self.description.setVisible(bool(description))

        if self._pixmap is not None:
            self.poster.setPixmap(
                self._pixmap.scaled(
                    54, 78, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )


class MainWindow(QMainWindow):
    def __init__(self, state: State, host: cast.CastHost):
        super().__init__()
        self.state = state
        self.host = host
        self.setWindowTitle("KinoKi")
        self.resize(1100, 740)
        self.setStyleSheet(STYLESHEET)

        self.generation = 0
        self.current_tab: int | None = None
        self.active_genre: Genre | None = None
        self.category_url: str | None = None
        self.search_query: str | None = None
        self.next_page = 1
        self.has_more = True
        self.loading = False
        self.seen_urls: set[str] = set()
        self.title_items: list[QTreeWidgetItem] = []
        self.genres_by_tab: list[list[Genre] | None] = [None] * len(CATEGORIES)
        self.details_cache: dict[str, Details] = {}
        self.details_pending: set[str] = set()
        self.poster_cache: dict[str, QPixmap] = {}
        # Details and posters must never delay category/title/stream requests.
        self.media_pool = QThreadPool(self)
        self.media_pool.setMaxThreadCount(4)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        top = QHBoxLayout()
        search_field = QLineEdit()
        self.search_field = search_field
        search_field.setPlaceholderText("ძებნა…")
        search_field.returnPressed.connect(self._on_search)
        search_button = QPushButton("ძებნა")
        search_button.clicked.connect(self._on_search)
        top.addWidget(search_field, 1)
        top.addWidget(search_button)
        root.addLayout(top)

        tab_layout = QHBoxLayout()
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)
        self.tab_group.idClicked.connect(self.show_category)
        self.tab_buttons = []
        for index, (label, _, _) in enumerate(CATEGORIES):
            button = QPushButton(label)
            button.setCheckable(True)
            self.tab_group.addButton(button, index)
            tab_layout.addWidget(button)
            self.tab_buttons.append(button)
        root.addLayout(tab_layout)

        filter_layout = QHBoxLayout()
        self.genre_button = QToolButton()
        self.genre_button.setText("ჟანრი")
        self.genre_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.genre_button.clicked.connect(self._show_genres)
        filter_layout.addWidget(self.genre_button)
        filter_layout.addStretch(1)
        root.addLayout(filter_layout)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(1)
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        self.tree.itemActivated.connect(self._on_item_activated)
        self.tree.verticalScrollBar().valueChanged.connect(self._on_scroll)
        root.addWidget(self.tree, 1)

        self.status = QLabel()
        self.status.setStyleSheet("color:#9a9aa8;")
        root.addWidget(self.status)

        self.player_window = PlayerWindow(self.state, self.host, self)

        self.show_category(FAVORITES_TAB if self.state.favorites_all() else MOVIES_TAB)

    # ---- list state -----------------------------------------------------------------------------------------------

    def set_status(self, text: str | None) -> None:
        self.status.setText(text or "")

    @staticmethod
    def _alive(item: QTreeWidgetItem) -> bool:
        """A late worker may arrive after the user switched category and the row was destroyed."""
        try:
            return item.treeWidget() is not None
        except RuntimeError:
            return False

    def reset_list(self) -> None:
        self.generation += 1
        self.tree.clear()
        self.seen_urls.clear()
        self.title_items.clear()
        self.category_url = None
        self.search_query = None
        self.next_page = 1
        self.has_more = True
        self.loading = False

    def show_category(self, index: int) -> None:
        for number, button in enumerate(self.tab_buttons):
            button.setChecked(number == index)
        self.current_tab = index
        self.active_genre = None
        self._update_genre_button()
        self.reset_list()
        if index == FAVORITES_TAB:
            self._show_stored(
                self.state.favorites_all(),
                "ფავორიტები ცარიელია. ფილმზე მარჯვენა ღილაკით დაამატეთ",
            )
            return
        if index == RECENT_TAB:
            self._show_stored(self.state.recent_all(), "ჯერ არაფერი გინახავთ")
            return
        self.category_url = site.BASE_URL + CATEGORIES[index][1]
        self.load_more()

    def _show_stored(self, titles: list[Title], empty_message: str) -> None:
        self.has_more = False
        for title in titles:
            self._add_title(title)
        self.set_status(empty_message if not self.title_items else None)

    def _update_genre_button(self) -> None:
        available = (
            self.current_tab is not None
            and 0 <= self.current_tab < len(CATEGORIES)
            and CATEGORIES[self.current_tab][2]
        )
        self.genre_button.setVisible(available)
        self.genre_button.setText(
            "ჟანრი" if not self.active_genre else f"ჟანრი: {self.active_genre.name}"
        )

    def _show_genres(self) -> None:
        genres = self.genres_by_tab[self.current_tab] if self.current_tab is not None else None
        if not genres:
            self.set_status("ჟანრები ჯერ არ ჩატვირთულა")
            return
        menu = QMenu(self.genre_button)
        menu.addAction("ყველა ჟანრი", lambda: self.show_category(self.current_tab))
        for genre in genres:
            menu.addAction(genre.name, lambda g=genre: self._show_genre(g))
        # Only exec here: assigning the menu as well would open it twice
        # (InstantPopup shows an assigned menu on the same button click).
        menu.exec(self.genre_button.mapToGlobal(self.genre_button.rect().bottomLeft()))

    def _show_genre(self, genre: Genre) -> None:
        for button in self.tab_buttons:
            button.setChecked(False)
        self.current_tab = None
        self.active_genre = genre
        self._update_genre_button()
        self.reset_list()
        self.active_genre = genre
        self._update_genre_button()
        self.category_url = genre.url
        self.load_more()

    def _on_search(self) -> None:
        query = self.search_field.text().strip()
        if len(query) < MIN_SEARCH_LENGTH:
            self.set_status("ჩაწერეთ მინიმუმ 3 სიმბოლო")
            return
        for button in self.tab_buttons:
            button.setChecked(False)
        self.current_tab = None
        self.active_genre = None
        self._update_genre_button()
        self.reset_list()
        self.search_query = query
        self.load_more()

    def load_more(self) -> None:
        if self.loading or not self.has_more:
            return
        self.loading = True
        generation = self.generation
        page = self.next_page
        category = self.category_url
        query = self.search_query
        tab = self.current_tab
        want_genres = bool(
            category and page == 1 and self.active_genre is None and tab is not None and CATEGORIES[tab][2]
        )
        self.set_status("იტვირთება…")

        def work():
            if query is not None:
                url = site.search_url(query)
            else:
                url = category if page == 1 else category + f"page/{page}/"
            markup = site.fetch(url)
            return site.parse_titles(markup), site.parse_genres(markup) if want_genres else None

        run_in_background(
            work,
            lambda value: self._on_page(generation, value[0], tab, value[1]),
            lambda error: self._on_page_failed(generation),
        )

    def _on_page(
        self, generation: int, titles: list[Title], tab: int | None, genres: list[Genre] | None
    ) -> None:
        if generation != self.generation:
            return
        if genres is not None and tab is not None:
            self.genres_by_tab[tab] = genres
        first_page = not self.title_items
        added = 0
        for title in titles:
            if title.url not in self.seen_urls:
                self._add_title(title)
                added += 1
        self.loading = False
        self.next_page += 1
        self.has_more = self.category_url is not None and added > 0
        self.set_status("არაფერი მოიძებნა" if not self.title_items else None)
        if first_page and self.title_items:
            self.tree.setFocus()

    def _on_page_failed(self, generation: int) -> None:
        if generation != self.generation:
            return
        self.loading = False
        self.has_more = False
        self.set_status("ვერ ჩაიტვირთა. შეამოწმეთ ინტერნეტი")

    def _on_scroll(self, value: int) -> None:
        bar = self.tree.verticalScrollBar()
        if bar.maximum() and value >= bar.maximum() - PREFETCH_ROWS * 30:
            self.load_more()

    # ---- title rows ------------------------------------------------------------------------------------------------

    def _add_title(self, title: Title) -> None:
        item = QTreeWidgetItem()
        item.setData(0, Qt.ItemDataRole.UserRole, title)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, False)  # loading
        widget = TitleRow(title)
        self.tree.addTopLevelItem(item)
        self.tree.setItemWidget(item, 0, widget)
        self.seen_urls.add(title.url)
        self.title_items.append(item)
        self._refresh_row(item)
        self._request_details(item, title)
        self._request_poster(item, title, widget)

    def _refresh_row(self, item: QTreeWidgetItem) -> None:
        title: Title = item.data(0, Qt.ItemDataRole.UserRole)
        widget = self.tree.itemWidget(item, 0)
        if isinstance(widget, TitleRow):
            widget.refresh(
                name=title.name,
                details=self.details_cache.get(title.url),
                favorite=self.state.favorites_contains(title.url),
                watched=self.state.is_watched(title.url),
            )

    def _request_details(self, item: QTreeWidgetItem, title: Title) -> None:
        if title.url in self.details_cache or title.url in self.details_pending:
            return
        self.details_pending.add(title.url)

        def done(details: Details) -> None:
            self.details_pending.discard(title.url)
            self.details_cache[title.url] = details
            if self._alive(item):
                self._refresh_row(item)

        run_in_background(
            lambda: site.fetch_details(title.url),
            done,
            lambda error: self.details_pending.discard(title.url),
            pool=self.media_pool,
        )

    def _request_poster(self, item: QTreeWidgetItem, title: Title, widget: TitleRow) -> None:
        url = title.poster
        if not url or url in self.poster_cache:
            if url in self.poster_cache:
                widget.refresh(name=title.name, pixmap=self.poster_cache[url])
            return

        def load() -> bytes:
            # QPixmap may only be created on the GUI thread, so fetch bytes here.
            return site.fetch_bytes(url)

        def done(data: bytes) -> None:
            pixmap = QPixmap()
            pixmap.loadFromData(data)
            if pixmap.isNull():
                return
            self.poster_cache[url] = pixmap
            if self._alive(item) and self.tree.itemWidget(item, 0) is widget:
                widget.refresh(name=title.name, pixmap=pixmap)

        run_in_background(load, done, pool=self.media_pool)

    def _show_context_menu(self, position) -> None:  # noqa: ANN001
        item = self.tree.itemAt(position)
        if item is None or item.parent() is not None:
            return
        title: Title = item.data(0, Qt.ItemDataRole.UserRole)
        label = (
            "ამოიშალა ფავორიტებიდან"
            if self.state.favorites_contains(title.url)
            else "დაემატა ფავორიტებში"
        )
        menu = QMenu(self.tree)
        menu.addAction(label, lambda: self._toggle_favorite(item))
        menu.exec(self.tree.mapToGlobal(position))

    def _toggle_favorite(self, item: QTreeWidgetItem) -> None:
        title: Title = item.data(0, Qt.ItemDataRole.UserRole)
        added = self.state.favorites_toggle(title)
        self.set_status("დაემატა ფავორიტებში" if added else "ამოიშალა ფავორიტებიდან")
        if not added and self.current_tab == FAVORITES_TAB:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
            if item in self.title_items:
                self.title_items.remove(item)
            self.seen_urls.discard(title.url)
            if not self.title_items:
                self.set_status("ფავორიტები ცარიელია")
        else:
            self._refresh_row(item)

    def _on_item_activated(self, item: QTreeWidgetItem, column: int) -> None:
        if item.parent() is None:
            self._open_title(item)  # A title opens its page.
            return
        if item.childCount():
            return  # A season is expanded by the tree itself.
        parent = item.parent()
        title_item = parent if parent.parent() is None else parent.parent()
        if title_item is None or title_item.parent() is not None:
            return
        title: Title = title_item.data(0, Qt.ItemDataRole.UserRole)
        url = item.data(0, Qt.ItemDataRole.UserRole)
        episodes = self._episodes_from_item(title_item)
        index = next((number for number, episode in enumerate(episodes) if episode.url == url), -1)
        self.state.recent_add_first(title)
        self.player_window.open(title, url, item.text(0), url, episodes, index)

    def _open_title(self, item: QTreeWidgetItem) -> None:
        if item.childCount() or item.data(0, Qt.ItemDataRole.UserRole + 1):
            return
        title: Title = item.data(0, Qt.ItemDataRole.UserRole)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, True)
        self.set_status("იტვირთება…")

        def work() -> Item:
            return site.parse_item(site.fetch(title.url))

        def done(value: Item) -> None:
            if not self._alive(item):
                return
            item.setData(0, Qt.ItemDataRole.UserRole + 1, False)
            self.set_status(None)
            if value.movie_url:
                self.state.recent_add_first(title)
                self.player_window.open(title, value.movie_url, title.name, title.url)
                return
            if not value.seasons:
                self.set_status("ამ ფილმის ან სერიალის ნახვა ვერ მოხერხდა")
                return
            self._fill_series(item, value.seasons)
            self.tree.expandItem(item)

        run_in_background(work, done, lambda error: self._on_title_failed(item, error))

    def _on_title_failed(self, item: QTreeWidgetItem, error: str) -> None:
        if self._alive(item):
            item.setData(0, Qt.ItemDataRole.UserRole + 1, False)
        self.set_status("ვერ ჩაიტვირთა. შეამოწმეთ ინტერნეტი")

    def _fill_series(self, item: QTreeWidgetItem, seasons: list[Season]) -> None:
        single = len(seasons) == 1
        for season in seasons:
            parent = item
            if not single:
                season_item = QTreeWidgetItem([f"სეზონი {season.name}"])
                season_item.setForeground(0, QColor("#E0C068"))
                season_item.setFont(0, QFont("Segoe UI", 10, QFont.Weight.Bold))
                item.addChild(season_item)
                parent = season_item
            for episode in season.episodes:
                child = QTreeWidgetItem([episode.title])
                child.setData(0, Qt.ItemDataRole.UserRole, episode.url)
                child.setForeground(0, QColor("#4CAF50") if self.state.is_watched(episode.url) else QColor("#C8C8D8"))
                parent.addChild(child)

    def _episodes_from_item(self, title_item: QTreeWidgetItem) -> list[Episode]:
        episodes: list[Episode] = []
        for season_index in range(title_item.childCount()):
            season = title_item.child(season_index)
            if season.childCount():
                for index in range(season.childCount()):
                    child = season.child(index)
                    episodes.append(Episode(child.text(0), child.data(0, Qt.ItemDataRole.UserRole)))
            else:
                episodes.append(Episode(season.text(0), season.data(0, Qt.ItemDataRole.UserRole)))
        return episodes

    def mark_episode_watched(self, url: str) -> None:
        for item in self.title_items:
            for season_index in range(item.childCount()):
                season = item.child(season_index)
                children = [season.child(i) for i in range(season.childCount())] or [season]
                for child in children:
                    if child.data(0, Qt.ItemDataRole.UserRole) == url:
                        child.setForeground(0, QColor("#4CAF50"))
                        child.setText(0, "✓ " + child.text(0).removeprefix("✓ "))
            self._refresh_row(item)

    # ---- close ----------------------------------------------------------------------------------------------------

    def closeEvent(self, event) -> None:  # noqa: ANN001
        self.player_window.shutdown()
        super().closeEvent(event)


class PlayerWindow(QWidget):
    """Video screen, local controls and the remote used while casting to a TV."""

    def __init__(self, state: State, host: cast.CastHost, main_window: MainWindow):
        super().__init__()
        self.state = state
        self.host = host
        self.main_window = main_window
        self.setWindowTitle("KinoKi — დამკვრელი")
        self.resize(1024, 700)
        self.setStyleSheet(STYLESHEET)

        self.player = VlcPlayer(self)
        self.url = ""
        self.watch_key = ""
        self.episodes: list[Episode] = []
        self.episode_index = -1
        self.duration_ms = 0
        self.position_ms = 0

        self.cast_device: cast.Device | None = None
        self.cast_devices: list[cast.Device] = []
        self.cast_connected = False
        self.cast_position = 0
        self.cast_duration = 0
        self.cast_playing = False
        self.cast_started = 0.0
        self.cast_timeout = CAST_START_TIMEOUT_MS
        self.discovering = False
        self._mini = False
        self._setting_volume = False
        # Slider handling: clicks and arrow keys do not emit sliderMoved, so all
        # user changes go through valueChanged.  A short "pending seek" window
        # keeps stale VLC time events from snapping the handle back.
        self._seek_dragging = False
        self._slider_updating = False
        self._pending_seek_ms = 0
        self._pending_seek_at = 0.0
        self._stop_worker = None
        self._player_pool = QThreadPool(self)
        self._player_pool.setMaxThreadCount(1)
        self._pending_open: dict | None = None
        self._shutdown_done = False

        self._build_ui()
        self._connect_player()
        self._connect_host()

        self.save_timer = QTimer(self)
        self.save_timer.timeout.connect(self.save_progress)
        self.publish_timer = QTimer(self)
        self.publish_timer.timeout.connect(self._publish_status)
        self.cast_check_timer = QTimer(self)
        self.cast_check_timer.setInterval(6000)
        self.cast_check_timer.timeout.connect(self._check_cast_hosts)
        self.cast_poll_timer = QTimer(self)
        self.cast_poll_timer.setSingleShot(True)
        self.cast_poll_timer.timeout.connect(self._poll_cast)

    # ---- widgets --------------------------------------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 10)
        root.setSpacing(6)

        self.video = QWidget()
        self.video.setStyleSheet("background:#000;")
        self.video.setMinimumSize(320, 240)
        root.addWidget(self.video, 1)

        self.message = QLabel()
        self.message.setStyleSheet("color:#ffc107; padding:0 12px;")
        root.addWidget(self.message)

        controls = QHBoxLayout()
        controls.setContentsMargins(10, 0, 10, 0)
        self.back_button = QPushButton("◀ უკან")
        self.play_button = QPushButton("❚❚")
        self.rewind_button = QPushButton("−30 წმ")
        self.forward_button = QPushButton("+30 წმ")
        self.cast_button = QPushButton("ტელევიზორზე ▸")
        self.pip_button = QPushButton("პატარა ფანჯარა")
        self.fullscreen_button = QPushButton("სრული ეკრანი")
        for button in (
            self.back_button,
            self.play_button,
            self.rewind_button,
            self.forward_button,
            self.cast_button,
            self.pip_button,
            self.fullscreen_button,
        ):
            controls.addWidget(button)
        self.cast_button.hide()
        root.addLayout(controls)

        seek_layout = QHBoxLayout()
        seek_layout.setContentsMargins(10, 0, 10, 0)
        self.time_label = QLabel("0:00 / 0:00")
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setEnabled(False)  # enabled once VLC reports a length
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setFixedWidth(100)
        seek_layout.addWidget(self.time_label)
        seek_layout.addWidget(self.seek_slider, 1)
        seek_layout.addWidget(QLabel("ხმა"))
        seek_layout.addWidget(self.volume_slider)
        root.addLayout(seek_layout)

        self.cast_panel = QWidget()
        panel = QVBoxLayout(self.cast_panel)
        panel.setContentsMargins(14, 10, 14, 10)
        self.cast_state = QLabel("ვუკავშირდები ტელევიზორს…")
        self.cast_title = QLabel()
        self.cast_time = QLabel()
        self.cast_volume = QLabel()
        self.cast_state.setStyleSheet("color:#4CAF50; font-weight:bold;")
        panel.addWidget(self.cast_state)
        panel.addWidget(self.cast_title)
        panel.addWidget(self.cast_time)
        panel.addWidget(self.cast_volume)
        remote = QHBoxLayout()
        self.cast_play_button = QPushButton("პაუზა")
        self.cast_rewind_button = QPushButton("−30 წმ")
        self.cast_forward_button = QPushButton("+30 წმ")
        self.cast_volume_down = QPushButton("ხმა −")
        self.cast_volume_up = QPushButton("ხმა +")
        self.cast_mute_button = QPushButton("დადუმება")
        self.cast_disconnect_button = QPushButton("გათიშვა")
        for button in (
            self.cast_play_button,
            self.cast_rewind_button,
            self.cast_forward_button,
            self.cast_volume_down,
            self.cast_volume_up,
            self.cast_mute_button,
            self.cast_disconnect_button,
        ):
            remote.addWidget(button)
        panel.addLayout(remote)
        self.cast_panel.hide()
        root.addWidget(self.cast_panel)

        self.back_button.clicked.connect(self.close)
        self.play_button.clicked.connect(self._toggle_playback)
        self.rewind_button.clicked.connect(lambda: self._seek_local(-30_000))
        self.forward_button.clicked.connect(lambda: self._seek_local(30_000))
        self.seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self.seek_slider.sliderReleased.connect(self._on_seek_released)
        self.seek_slider.valueChanged.connect(self._on_seek_value_changed)
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        self.cast_button.clicked.connect(self._choose_cast_target)
        self.pip_button.clicked.connect(self._toggle_pip)
        self.fullscreen_button.clicked.connect(self._toggle_fullscreen)
        self.cast_play_button.clicked.connect(self._toggle_cast_playback)
        self.cast_rewind_button.clicked.connect(lambda: self._seek_cast(-CAST_STEP_MS))
        self.cast_forward_button.clicked.connect(lambda: self._seek_cast(CAST_STEP_MS))
        self.cast_volume_down.clicked.connect(lambda: self._change_cast_volume("down"))
        self.cast_volume_up.clicked.connect(lambda: self._change_cast_volume("up"))
        self.cast_mute_button.clicked.connect(lambda: self._change_cast_volume("mute"))
        self.cast_disconnect_button.clicked.connect(lambda: self._finish_cast(resume=True))

    def _connect_player(self) -> None:
        self.player.timeChanged.connect(self._on_time)
        self.player.lengthChanged.connect(self._on_length)
        self.player.playingChanged.connect(
            lambda playing: self.play_button.setText("❚❚" if playing else "▶")
        )
        self.player.ended.connect(self._on_ended)
        self.player.failed.connect(lambda text: self.message.setText(text))

    def _connect_host(self) -> None:
        self.host.playRequested.connect(self._host_play)
        self.host.pauseRequested.connect(lambda: self.player.set_paused(True))
        self.host.resumeRequested.connect(lambda: self.player.set_paused(False))
        self.host.seekRequested.connect(lambda ms: self.player.seek_ms(ms))
        self.host.stopRequested.connect(self.close)
        self.host.volumeChanged.connect(self._apply_host_volume)

    # ---- local playback -------------------------------------------------------------------------------------------

    def open(
        self,
        title: Title,
        url: str,
        label: str,
        watch_key: str,
        episodes: list[Episode] | None = None,
        index: int = -1,
        start_ms: int = -1,
    ) -> None:
        if self._stop_worker is not None:
            # X stopped VLC in the background; start this title once it is done.
            self._pending_open = dict(
                title=title, url=url, label=label, watch_key=watch_key,
                episodes=episodes, index=index, start_ms=start_ms,
            )
            return
        if self.cast_device:
            self._finish_cast(resume=False)
        self.url = url
        self.watch_key = watch_key or url
        self.episodes = list(episodes or [])
        self.episode_index = index if index >= 0 else next(
            (number for number, episode in enumerate(self.episodes) if episode.url == url), -1
        )
        self.duration_ms = 0
        self.position_ms = 0
        self._pending_seek_ms = 0
        self._seek_dragging = False
        self._slider_updating = True
        self.seek_slider.setValue(0)
        self._slider_updating = False
        self.seek_slider.setEnabled(False)
        self.setWindowTitle(f"KinoKi — {label}")
        self.cast_panel.hide()
        self.video.show()
        self.show()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(0, lambda: self.player.attach_window(self.video))
        self._start_playback(start_ms)

    def _start_playback(self, start_ms: int) -> None:
        saved = self.state.progress_get(self.url)
        start = start_ms if start_ms >= 0 else max(0, saved - REWIND_MS) if saved else 0
        self.player.play(self.url, start)
        self.position_ms = start
        self.message.setText(f"გრძელდება {format_time(start)}-დან" if start > 0 else "")
        self.save_timer.start(15_000)
        self.publish_timer.start(500)
        if not self.cast_device:
            self.cast_check_timer.start()

    def _toggle_playback(self) -> None:
        self.player.set_paused(self.player.is_playing())

    def _seek_local(self, delta_ms: int) -> None:
        if self.cast_device:
            self._seek_cast(delta_ms)
            return
        target = min(max(0, self.player.position_ms() + delta_ms), max(0, self.duration_ms))
        self._perform_seek(target)

    # ---- seeking -------------------------------------------------------------------------------------------------

    def _on_seek_pressed(self) -> None:
        self._seek_dragging = True

    def _on_seek_released(self) -> None:
        self._seek_dragging = False
        self._perform_seek(int(self.duration_ms * self.seek_slider.value() / 1000))

    def _on_seek_value_changed(self, value: int) -> None:
        if self.cast_device or self._slider_updating:
            return
        target = int(self.duration_ms * value / 1000)
        self.time_label.setText(f"{format_time(target)} / {format_time(self.duration_ms)}")
        # Dragging is committed on release; clicking the groove or pressing an
        # arrow key changes the value without a press/release pair.
        if not self._seek_dragging:
            self._perform_seek(target)

    def _perform_seek(self, target_ms: int) -> None:
        if self.cast_device or self.duration_ms <= 0:
            return
        target = max(0, min(int(target_ms), self.duration_ms))
        self._pending_seek_ms = target
        self._pending_seek_at = time.monotonic()
        self.player.seek_ms(target)
        self.position_ms = target
        self.time_label.setText(f"{format_time(target)} / {format_time(self.duration_ms)}")
        self._slider_updating = True
        self.seek_slider.setValue(int(min(1000, target * 1000 / self.duration_ms)))
        self._slider_updating = False

    def _on_volume_changed(self, value: int) -> None:
        if not self._setting_volume:
            self.player.set_volume(value)

    def _apply_host_volume(self, percent: int, muted: bool) -> None:
        self._setting_volume = True
        self.volume_slider.setValue(0 if muted else percent)
        self.player.set_volume(0 if muted else percent)
        self._setting_volume = False

    def _on_time(self, position: int) -> None:
        if self.cast_device or self._seek_dragging:
            return
        # HLS seeks are asynchronous.  Ignore old time events briefly so the
        # handle does not jump back before VLC reports the new position.
        if self._pending_seek_ms:
            if abs(position - self._pending_seek_ms) < 2_000:
                self._pending_seek_ms = 0
            elif time.monotonic() - self._pending_seek_at < 5.0:
                return
            else:
                self._pending_seek_ms = 0
        self.position_ms = position
        self.time_label.setText(f"{format_time(position)} / {format_time(self.duration_ms)}")
        if self.duration_ms > 0:
            self._slider_updating = True
            self.seek_slider.setValue(int(min(1000, position * 1000 / self.duration_ms)))
            self._slider_updating = False

    def _on_length(self, length: int) -> None:
        self.duration_ms = length
        self.seek_slider.setEnabled(length > 0)
        self.time_label.setText(f"{format_time(self.position_ms)} / {format_time(length)}")
        if length > 0 and self.position_ms:
            self._slider_updating = True
            self.seek_slider.setValue(int(min(1000, self.position_ms * 1000 / length)))
            self._slider_updating = False

    def _on_ended(self) -> None:
        self.save_progress()
        self.main_window.mark_episode_watched(self.watch_key)
        if self.episode_index < 0 or self.episode_index + 1 >= len(self.episodes):
            return
        if self.cast_device:
            return
        next_index = self.episode_index + 1
        episode = self.episodes[next_index]
        self.episode_index = next_index
        self.url = episode.url
        self.watch_key = episode.url
        label = episode.title
        self.setWindowTitle(f"KinoKi — {label}")
        self.message.setText(f"შემდეგი სერია: {label}")
        self._start_playback(-1)

    def save_progress(self) -> None:
        if not self.url:
            return
        if self.cast_device:
            position, duration = self.cast_position, self.cast_duration
        else:
            position, duration = self.player.position_ms(), self.player.length_ms()
        self.state.progress_save(self.url, position, duration)
        self.state.mark_watched_if_done(self.watch_key, position, duration)
        if duration > 0 and position >= duration * 0.9:
            self.main_window.mark_episode_watched(self.watch_key)

    def _publish_status(self) -> None:
        if self.cast_device:
            self.host.clear()
        else:
            self.host.publish(
                self.url,
                self.windowTitle().removeprefix("KinoKi — "),
                self.watch_key,
                self.player.position_ms(),
                self.player.length_ms(),
                self.player.is_playing(),
            )

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        QTimer.singleShot(100, lambda: self.player.attach_window(self.video))

    def _toggle_pip(self) -> None:
        if self._mini:
            self.setWindowFlags(Qt.WindowType.Window)
            self.resize(1024, 700)
            self._mini = False
        else:
            self.setWindowFlags(
                Qt.WindowType.Window
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.FramelessWindowHint
            )
            self.resize(480, 270)
            screen = self.screen().availableGeometry()
            self.move(screen.right() - 500, screen.bottom() - 300)
            self._mini = True
        self.show()
        QTimer.singleShot(100, lambda: self.player.attach_window(self.video))

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        if self.video.winId():
            self.player.attach_window(self.video)

    def closeEvent(self, event) -> None:  # noqa: ANN001
        # X means "back to the catalogue".  libvlc's stop() can block for seconds
        # while HLS/vout threads unwind, so never call it on the GUI thread.
        event.ignore()
        if self._stop_worker is not None:
            self.hide()
            return
        self.save_progress()
        self._stop_timers()
        self.host.clear()
        if self.cast_device:
            device = self.cast_device
            run_in_background(lambda: cast.stop(device))
            self.cast_device = None
        self.hide()
        self._stop_worker = run_in_background(
            self._stop_player, self._on_playback_stopped, pool=self._player_pool
        )

    def _stop_player(self) -> None:
        self.player.detach_window()
        self.player.stop()

    def _on_playback_stopped(self, _result=None) -> None:
        self._stop_worker = None
        pending = self._pending_open
        self._pending_open = None
        # stop() has already discarded the media; keep stale positions from
        # overwriting the progress that was saved when X was pressed.
        self.url = ""
        self.watch_key = ""
        if pending is not None:
            self.open(**pending)

    def _stop_timers(self) -> None:
        self.save_timer.stop()
        self.publish_timer.stop()
        self.cast_check_timer.stop()
        self.cast_poll_timer.stop()

    def shutdown(self) -> None:
        """Called when the whole application exits: no async work may survive."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        # If X was already pressed the progress was saved then; do not overwrite
        # it with the zero position reported by a stopped libvlc player.
        if self.isVisible() and self._stop_worker is None:
            self.save_progress()
        self._stop_timers()
        self.host.clear()
        self._player_pool.waitForDone()
        self._stop_worker = None
        self.player.shutdown()

    # ---- casting --------------------------------------------------------------------------------------------------

    def _host_play(self, payload: dict) -> None:
        """A phone sent /play to this Windows machine: open the stream at its position."""
        url = payload.get("url") or ""
        if not url:
            return
        label = payload.get("title") or url
        watch_key = payload.get("watchKey") or url
        urls = [str(value) for value in payload.get("episodeUrls") or []]
        labels = [str(value) for value in payload.get("episodeTitles") or []]
        episodes = [
            Episode(labels[number] if number < len(labels) else str(number + 1), stream)
            for number, stream in enumerate(urls)
        ]
        self.open(
            site.Title(label, url),
            url,
            label,
            watch_key,
            episodes,
            int(payload.get("episodeIndex", -1)),
            int(payload.get("positionMs", -1)),
        )

    def _check_cast_hosts(self) -> None:
        if self.cast_device or self.discovering:
            return
        self.discovering = True

        def done(devices: list[cast.Device]) -> None:
            self.discovering = False
            self.cast_devices = devices
            self.cast_button.setVisible(bool(devices))

        run_in_background(lambda: cast.find_devices(1200), done, lambda error: setattr(self, "discovering", False))

    def _choose_cast_target(self) -> None:
        if self.cast_device:
            return
        if not self.cast_devices:
            self._check_cast_hosts()
            text, accepted = QInputDialog.getText(
                self,
                "ტელევიზორი ვერ მოიძებნა",
                "შეამოწმეთ, რომ ტელეფონი და ტელევიზორი ერთსა და იმავე Wi-Fi ქსელში არიან, "
                "ტელევიზორზე გახსნილია KinoKi და ჩაწერეთ მისი IP მისამართი.\nმაგ.: 192.168.1.100",
                text="192.168.1.100",
            )
            if not accepted or not text.strip():
                return
            host = text.strip()
            self._cast_to(cast.Device(host, host))
            return
        if len(self.cast_devices) == 1:
            self._cast_to(self.cast_devices[0])
            return
        menu = QMenu(self.cast_button)
        for device in self.cast_devices:
            menu.addAction(f"{device.name} ({device.host})", lambda d=device: self._cast_to(d))
        menu.exec(self.cast_button.mapToGlobal(self.cast_button.rect().bottomLeft()))

    def _cast_to(self, device: cast.Device) -> None:
        position = self.player.position_ms()
        self.player.set_paused(True)
        self.message.setText("ვუკავშირდები ტელევიზორს…")

        def work() -> bool:
            return cast.play(
                device,
                self.url,
                self.windowTitle().removeprefix("KinoKi — "),
                self.watch_key,
                position,
                [episode.url for episode in self.episodes],
                [episode.title for episode in self.episodes],
                self.episode_index,
            )

        def done(ok: bool) -> None:
            if ok:
                self._enter_cast_mode(device, position, CAST_START_TIMEOUT_MS)
            else:
                self.message.setText("ტელევიზორთან დაკავშირება ვერ მოხერხდა")
                self.player.set_paused(False)

        run_in_background(work, done)

    def _enter_cast_mode(self, device: cast.Device, position: int, timeout_ms: int) -> None:
        self.cast_device = device
        self.cast_connected = False
        self.cast_position = position
        self.cast_duration = self.duration_ms
        self.cast_started = time.monotonic()
        self.cast_timeout = timeout_ms / 1000
        self.player.stop()
        self.video.hide()
        self.cast_panel.show()
        self.cast_button.hide()
        self.cast_check_timer.stop()
        self.cast_state.setText("ვუკავშირდები ტელევიზორს…")
        self.cast_title.setText(self.windowTitle().removeprefix("KinoKi — "))
        self.cast_time.setText("")
        self.cast_volume.setText("")
        self.cast_play_button.setEnabled(False)
        self.cast_play_button.setText("პაუზა")
        self.cast_mute_button.setText("დადუმება")
        self.message.setText("")
        self._poll_cast()

    def _poll_cast(self) -> None:
        device = self.cast_device
        if not device:
            return
        run_in_background(
            lambda: cast.status(device),
            self._on_cast_status,
            lambda error: self._on_cast_status(None),
        )

    def _on_cast_status(self, status: dict | None) -> None:
        if not self.cast_device:
            return
        playing_url = (status or {}).get("url", "") or ""
        belongs = playing_url == self.url or any(episode.url == playing_url for episode in self.episodes)
        if status and not status.get("idle", True) and belongs:
            if playing_url != self.url:
                self.save_progress()
                self.episode_index = next(
                    (number for number, episode in enumerate(self.episodes) if episode.url == playing_url),
                    self.episode_index,
                )
                self.url = playing_url
                self.watch_key = playing_url
                if 0 <= self.episode_index < len(self.episodes):
                    label = self.episodes[self.episode_index].title
                    self.setWindowTitle(f"KinoKi — {label}")
                    self.cast_title.setText(label)
            self.cast_connected = True
            self.cast_position = int(status.get("positionMs", 0))
            self.cast_duration = int(status.get("durationMs", 0))
            self.cast_playing = bool(status.get("playing", False))
            self.cast_state.setText("ტელევიზორზე მიმდინარეობს" if self.cast_playing else "ტელევიზორზე დაპაუზებულია")
            self.cast_play_button.setEnabled(True)
            self.cast_play_button.setText("პაუზა" if self.cast_playing else "გაგრძელება")
            self.cast_time.setText(
                f"{format_time(self.cast_position)} / {format_time(self.cast_duration)}"
                if self.cast_duration
                else format_time(self.cast_position)
            )
            self._update_cast_volume(status)
            self.cast_poll_timer.start(2000)
            return

        if self.cast_connected:
            self.message.setText("ტელევიზორზე დასრულდა")
            self._finish_cast(resume=True)
            return
        if time.monotonic() - self.cast_started > self.cast_timeout:
            self.message.setText("ტელევიზორზე გახსენით KinoKi და თავიდან სცადეთ")
            self._finish_cast(resume=True)
            return
        self.cast_poll_timer.start(2000)

    def _finish_cast(self, resume: bool) -> None:
        device = self.cast_device
        fallback = self.cast_position
        self.cast_poll_timer.stop()
        self.cast_device = None
        self.cast_connected = False
        self.cast_panel.hide()
        self.video.show()
        self.cast_button.hide()
        self.host.clear()
        if not device:
            if resume:
                self._start_playback(fallback if fallback > 0 else -1)
            return

        def work() -> int:
            current = cast.status(device)
            position = fallback
            if current and not current.get("idle", True):
                position = int(current.get("positionMs", fallback))
            cast.stop(device)
            return position

        def done(position: int) -> None:
            # This callback is already on the GUI thread; the local player was
            # stopped when cast mode started, so resuming here is safe.
            if resume:
                self._start_playback(position if position > 0 else -1)

        run_in_background(work, done)

    def _toggle_cast_playback(self) -> None:
        if not self.cast_device or not self.cast_connected:
            return
        play = not self.cast_playing
        self.cast_playing = play
        self.cast_state.setText("ტელევიზორზე მიმდინარეობს" if play else "ტელევიზორზე დაპაუზებულია")
        self.cast_play_button.setText("პაუზა" if play else "გაგრძელება")
        device = self.cast_device
        run_in_background(lambda: cast.resume(device) if play else cast.pause(device))

    def _seek_cast(self, delta_ms: int) -> None:
        if not self.cast_device or not self.cast_connected:
            return
        self.cast_position = max(0, self.cast_position + delta_ms)
        if self.cast_duration > 0:
            self.cast_position = min(self.cast_position, self.cast_duration)
        self.cast_time.setText(
            f"{format_time(self.cast_position)} / {format_time(self.cast_duration)}"
            if self.cast_duration
            else format_time(self.cast_position)
        )
        device, position = self.cast_device, self.cast_position
        run_in_background(lambda: cast.seek(device, position))

    def _change_cast_volume(self, action: str) -> None:
        if not self.cast_device or not self.cast_connected:
            return
        device = self.cast_device
        run_in_background(lambda: cast.volume(device, action), self._update_cast_volume)

    def _update_cast_volume(self, data: dict | None) -> None:
        if not data:
            return
        if data.get("muted"):
            self.cast_volume.setText("ხმა გამორთულია")
            self.cast_mute_button.setText("ხმის ჩართვა")
            return
        percent = round(100 * int(data.get("level", 0)) / max(1, int(data.get("max", 100))))
        self.cast_volume.setText(f"ხმა {percent}%")
        self.cast_mute_button.setText("დადუმება")
