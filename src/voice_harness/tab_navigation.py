"""Two rows of desktop tabs above a scrollable page layout."""

from PyQt6.QtCore import QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import QStackedWidget, QTabBar, QVBoxLayout, QWidget


class TabNavigation(QWidget):
    page_changed = pyqtSignal()

    def __init__(self, groups, pages):
        super().__init__()
        self.current_page = None
        self._page_layout = pages
        self._bars = {}
        self._page_bars = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 6, 9, 0)
        layout.setSpacing(2)

        self.groups = QTabBar()
        self.groups.setAccessibleName("Voice Harness sections")
        self.groups.setExpanding(False)
        font = self.groups.font()
        font.setBold(True)
        self.groups.setFont(font)
        layout.addWidget(self.groups)

        self.subtabs = QStackedWidget()
        layout.addWidget(self.subtabs)
        for group in groups:
            self.groups.addTab(group)
            bar = QTabBar()
            bar.setAccessibleName(f"{group} pages")
            bar.setExpanding(False)
            bar.currentChanged.connect(self._show_current_page)
            self.subtabs.addWidget(bar)
            self._bars[group] = bar
        self.groups.currentChanged.connect(self._switch_group)

    def add_page(self, group, label, page, *, first=False):
        bar = self._bars[group]
        self._page_bars[page] = bar
        page.hide()
        self._page_layout.addWidget(page)
        with QSignalBlocker(bar):
            index = bar.insertTab(0 if first else bar.count(), label)
            bar.setTabData(index, page)
            if first:
                bar.setCurrentIndex(index)
        self._show_current_page()

    def show_page(self, page):
        bar = self._page_bars[page]
        index = next(i for i in range(bar.count()) if bar.tabData(i) is page)
        bar.setCurrentIndex(index)
        self.groups.setCurrentIndex(self.subtabs.indexOf(bar))

    def _switch_group(self, index):
        self.subtabs.setCurrentIndex(index)
        self._show_current_page()

    def _show_current_page(self):
        bar = self.subtabs.currentWidget()
        page = bar.tabData(bar.currentIndex()) if bar.currentIndex() >= 0 else None
        if page is self.current_page:
            return
        if self.current_page is not None:
            self.current_page.hide()
        self.current_page = page
        if page is not None:
            page.show()
        self.page_changed.emit()
