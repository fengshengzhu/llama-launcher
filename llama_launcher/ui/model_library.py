"""模型库：扫描本地 GGUF、展示元数据并一键选用 / 应用建议参数。"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..gguf import MAX_SCAN_FILES, ModelInfo, scan_models
from .common import card, make_button

_COLUMNS = ("文件名", "参数量", "量化", "训练上下文", "文件大小")


class ModelLibraryDialog(QDialog):
    model_selected = Signal(str)
    apply_recommended = Signal(dict)

    def __init__(
        self, parent: QWidget | None, directories: list[str], current_path: str = ""
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("模型库 · 本地 GGUF")
        self.resize(880, 560)
        self.setMinimumSize(700, 440)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self._models: list[ModelInfo] = []
        self._current_path = current_path

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 13, 14, 13)
        layout.setSpacing(11)

        frame, inner = card("模型库", "扫描本地 GGUF 元数据")
        layout.addWidget(frame, 1)
        inner.setSpacing(10)

        chooser = QHBoxLayout()
        chooser.setSpacing(8)
        self.dir_combo = QComboBox()
        self.dir_combo.setEditable(True)
        self.dir_combo.setMinimumWidth(280)
        for directory in dict.fromkeys(directories):
            if directory:
                self.dir_combo.addItem(directory)
        self.dir_combo.currentTextChanged.connect(lambda _text: self.scan())
        chooser.addWidget(QLabel("扫描目录"))
        chooser.addWidget(self.dir_combo, 1)
        browse = make_button("浏览", "flat")
        browse.clicked.connect(self._browse_dir)
        chooser.addWidget(browse)
        rescan = make_button("重新扫描", "flat")
        rescan.clicked.connect(self.scan)
        chooser.addWidget(rescan)
        inner.addLayout(chooser)

        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("按文件名、架构或量化类型过滤…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        search_row.addWidget(self.search, 1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Hint")
        search_row.addWidget(self.count_label)
        inner.addLayout(search_row)

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(_COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.currentCellChanged.connect(lambda *_: self._update_detail())
        self.table.itemDoubleClicked.connect(lambda *_: self._select_current())
        inner.addWidget(self.table, 1)

        self.detail = QLabel("选择模型查看详情")
        self.detail.setObjectName("Hint")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(62)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inner.addWidget(self.detail)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        recommended = make_button("应用建议参数")
        recommended.clicked.connect(self._emit_recommended)
        buttons.addWidget(recommended)
        close = make_button("关闭")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        select = make_button("选用此模型", "primary")
        select.clicked.connect(self._select_current)
        buttons.addWidget(select)
        inner.addLayout(buttons)

        self.scan()

    def set_current_path(self, path: str) -> None:
        self._current_path = path
        self._apply_filter()

    # ---------------------------------------------------------------- 扫描
    def _browse_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "选择模型目录", self.dir_combo.currentText() or os.path.expanduser("~")
        )
        if path:
            index = self.dir_combo.findText(path)
            if index < 0:
                self.dir_combo.addItem(path)
            self.dir_combo.setCurrentText(path)
            self.scan()

    def scan(self) -> None:
        directory = self.dir_combo.currentText().strip()
        if not directory:
            self._models = []
            self._apply_filter()
            return
        self._models = scan_models([directory], limit=MAX_SCAN_FILES)
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self.search.text().strip().lower()
        rows = [
            info for info in self._models
            if not query or query in " ".join(
                (info.filename, info.architecture, info.quantization, info.path)
            ).lower()
        ]
        self.table.setRowCount(len(rows))
        for row, info in enumerate(rows):
            values = (info.filename, info.parameter_label, info.quantization,
                      info.context_label, info.size_label)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(info.path)
                if column == 0 and os.path.normcase(info.path) == os.path.normcase(self._current_path):
                    item.setText("● " + value)
                self.table.setItem(row, column, item)
        self.count_label.setText(f"共 {len(rows)} 个可用模型")
        if rows and self.table.currentRow() < 0:
            self.table.selectRow(0)
        self._update_detail()

    def _current_info(self) -> ModelInfo | None:
        row = self.table.currentRow()
        if row < 0 or row >= self.table.rowCount():
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        path = item.toolTip()
        return next((info for info in self._models if info.path == path), None)

    def _update_detail(self) -> None:
        info = self._current_info()
        if info is None:
            self.detail.setText("选择模型查看详情。扫描只读取文件头，不会加载模型权重。")
            return
        pairs = "　".join(f"{key}: {value}" for key, value in info.details)
        _values, hint = info.recommend()
        self.detail.setText(f"{info.summary()}\n{pairs}\n\n建议：{hint}")

    # ---------------------------------------------------------------- 操作
    def _select_current(self) -> None:
        info = self._current_info()
        if info is None:
            QMessageBox.information(self, "模型库", "请先选择一个模型。")
            return
        self.model_selected.emit(info.path)
        self.accept()

    def _emit_recommended(self) -> None:
        info = self._current_info()
        if info is None:
            QMessageBox.information(self, "模型库", "请先选择一个模型。")
            return
        values, hint = info.recommend()
        self.apply_recommended.emit(values)
        QMessageBox.information(self, "已应用", hint)
