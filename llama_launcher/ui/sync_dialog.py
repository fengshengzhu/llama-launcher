"""参数同步对话框：展示本地失效 flag 与上游新增参数。"""

from __future__ import annotations

import json
import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..help_sync import HelpOption, SyncReport
from ..params import SPECS
from .common import card, make_button

_FLAG_TO_LABEL = {spec.flag: spec.label for spec in SPECS}


class SyncDialog(QDialog):
    rescan_requested = Signal()
    append_extra = Signal(str)

    def __init__(self, parent: QWidget | None, report: SyncReport | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("同步上游参数 · llama-server --help")
        self.resize(860, 560)
        self.setMinimumSize(680, 420)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self._report = report
        self._added: list[HelpOption] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 13, 14, 13)
        layout.setSpacing(11)

        frame, inner = card("参数同步", "对比当前版本 --help")
        layout.addWidget(frame, 1)
        inner.setSpacing(10)

        self.summary = QLabel("")
        self.summary.setObjectName("Hint")
        self.summary.setWordWrap(True)
        inner.addWidget(self.summary)

        self.tabs = QTabWidget()
        inner.addWidget(self.tabs, 1)

        self.missing_table = self._make_table(("本地 flag", "参数名称", "说明"))
        self.tabs.addTab(self.missing_table, "可能失效")

        added_page = QWidget()
        added_layout = QVBoxLayout(added_page)
        added_layout.setContentsMargins(0, 8, 0, 0)
        added_layout.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索上游新增参数名或说明…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        added_layout.addWidget(self.search)
        self.added_table = self._make_table(("命令行标志", "取值", "说明"))
        added_layout.addWidget(self.added_table, 1)
        self.tabs.addTab(added_page, "上游新增")

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        rescan = make_button("重新检测")
        rescan.clicked.connect(self.rescan_requested.emit)
        buttons.addWidget(rescan)
        buttons.addStretch(1)
        copy = make_button("复制 flag", "flat")
        copy.clicked.connect(self._copy_flag)
        buttons.addWidget(copy)
        append = make_button("追加到额外参数", "flat")
        append.clicked.connect(self._append_selected)
        buttons.addWidget(append)
        export = make_button("导出快照", "flat")
        export.clicked.connect(self._export_snapshot)
        buttons.addWidget(export)
        close = make_button("关闭")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)  # 放在卡片外，避免与表格底部挤在一起

        self.set_report(report)

    @staticmethod
    def _make_table(columns: tuple[str, ...]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for column in range(1, len(columns)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        return table

    # ---------------------------------------------------------------- 数据
    def set_report(self, report: SyncReport | None) -> None:
        self._report = report
        if report is None:
            self.summary.setText("尚未检测。点击「重新检测」读取当前 llama-server 的 --help。")
            self.missing_table.setRowCount(0)
            self.added_table.setRowCount(0)
            self._added = []
            return

        if not report.ok:
            self.summary.setText(f"检测失败：{report.error or '未知原因'}。\n"
                                 "请确认已选择有效的 llama-server 可执行文件。")
        else:
            self.summary.setText(
                f"检测时间：{report.checked_at or '—'}　·　"
                f"上游选项 {report.count} 项　·　新增 {len(report.added)} 项　·　"
                f"可能失效 {len(report.missing)} 项"
                + (f"　·　{report.version}" if report.version else "")
                + "\n「可能失效」表示本地参数未出现在当前版本的 --help 中，"
                  "勾选后可能导致启动失败（也可能只是该构建未编译此功能）。"
            )
        self.tabs.setTabText(0, f"可能失效 ({len(report.missing)})")
        self.tabs.setTabText(1, f"上游新增 ({len(report.added)})")

        self.missing_table.setRowCount(len(report.missing))
        for row, flag in enumerate(report.missing):
            for column, value in enumerate((
                flag, _FLAG_TO_LABEL.get(flag, "—"),
                "当前 --help 中未找到此标志，建议取消勾选或改用「上游新增」里的对应参数",
            )):
                self.missing_table.setItem(row, column, QTableWidgetItem(value))
        self._added = list(report.added)
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self.search.text().strip().lower()
        rows = [
            option for option in self._added
            if not query or query in " ".join(
                (option.primary, " ".join(option.flags), option.description)
            ).lower()
        ]
        self.added_table.setRowCount(len(rows))
        for row, option in enumerate(rows):
            aliases = ", ".join(flag for flag in option.flags if flag != option.primary)
            flag_text = option.primary + (f"（别名 {aliases}）" if aliases else "")
            hint = option.value_hint or "开关（无值）"
            description = option.description
            if option.default:
                description += f"　[默认 {option.default}]"
            for column, value in enumerate((flag_text, hint, description)):
                item = QTableWidgetItem(value)
                item.setToolTip(option.primary)
                self.added_table.setItem(row, column, item)

    def _selected_flag(self) -> str:
        table = self.added_table if self.tabs.currentIndex() == 1 else self.missing_table
        row = table.currentRow()
        if row < 0:
            return ""
        item = table.item(row, 0)
        return item.toolTip() or item.text() if item else ""

    def _copy_flag(self) -> None:
        flag = self._selected_flag()
        if not flag:
            QMessageBox.information(self, "参数同步", "请先选择一行。")
            return
        QApplication.clipboard().setText(flag)
        QMessageBox.information(self, "已复制", f"已复制：{flag}")

    def _append_selected(self) -> None:
        if self.tabs.currentIndex() != 1:
            QMessageBox.information(self, "参数同步",
                                    "请切换到「上游新增」标签页选择要采纳的参数。")
            return
        flag = self._selected_flag()
        if not flag:
            QMessageBox.information(self, "参数同步", "请先选择一行。")
            return
        self.append_extra.emit(flag)

    def _export_snapshot(self) -> None:
        if self._report is None:
            QMessageBox.information(self, "参数同步", "暂无可导出的检测结果。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出参数快照", "llama-server-params.json", "JSON 文件 (*.json)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(self._report.to_dict(), handle, ensure_ascii=False, indent=2)
            QMessageBox.information(self, "已导出", f"快照已保存到：\n{os.path.basename(path)}")
        except OSError as error:
            QMessageBox.warning(self, "导出失败", str(error))
