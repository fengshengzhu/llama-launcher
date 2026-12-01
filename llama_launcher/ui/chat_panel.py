"""内置对话测试：向 /v1/chat/completions 发流式请求，验证模型真的能推理。

刻意保持为「测试面板」而不是完整聊天客户端：只验证连通性、首 token 延迟
与大致吞吐，不做多轮会话管理 / 历史持久化。API Key 只进入请求头，不写入
界面文本或日志。
"""

from __future__ import annotations

import json

from PySide6.QtCore import QByteArray, QElapsedTimer, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtNetwork import (
    QNetworkAccessManager, QNetworkReply, QNetworkRequest,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QSpinBox, QTextEdit, QVBoxLayout, QWidget,
)

from .common import card, make_button

REQUEST_TIMEOUT_MS = 90_000
MAX_REPLY_CHARS = 40_000
MAX_MESSAGE_CHARS = 4000
MAX_ERROR_BODY = 500


def parse_sse(buffer: str) -> tuple[list[str], str]:
    """切分 SSE 事件，返回 (data 载荷列表, 未处理余量)。"""
    normalized = buffer.replace("\r\n", "\n")
    blocks = normalized.split("\n\n")
    remainder = blocks.pop()
    payloads: list[str] = []
    for block in blocks:
        lines = [line[5:].lstrip() for line in block.split("\n") if line.startswith("data:")]
        if lines:
            payloads.append("\n".join(lines))
    return payloads, remainder


class ChatClient(QObject):
    chunk = Signal(str)
    metrics = Signal(str)
    finished = Signal(bool, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._manager = QNetworkAccessManager(self)
        self._reply: QNetworkReply | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._buffer = ""
        self._elapsed = QElapsedTimer()
        self._first_ms: int | None = None
        self._chunks = 0
        self._cancelled = False
        self.busy = False

    def send(
        self, base_url: str, api_key: str, message: str,
        model: str = "", max_tokens: int = 256,
    ) -> bool:
        self.cancel()
        url = QUrl(base_url.rstrip("/") + "/v1/chat/completions")
        if url.scheme() not in {"http", "https"} or not url.host():
            self.finished.emit(False, "API 地址无效")
            return False
        body: dict = {
            "messages": [{"role": "user", "content": message[:MAX_MESSAGE_CHARS]}],
            "stream": True,
            "max_tokens": max(16, min(4096, int(max_tokens))),
        }
        if model.strip():
            body["model"] = model.strip()[:120]

        request = QNetworkRequest(url)
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        if api_key:
            request.setRawHeader(b"Authorization", f"Bearer {api_key}".encode("utf-8"))
        request.setTransferTimeout(REQUEST_TIMEOUT_MS)

        self._buffer = ""
        self._first_ms = None
        self._chunks = 0
        self._cancelled = False
        self.busy = True
        self._elapsed.start()
        self._reply = self._manager.post(request, QByteArray(json.dumps(body, ensure_ascii=False).encode("utf-8")))
        self._reply.readyRead.connect(self._on_ready)
        self._reply.finished.connect(self._on_finished)
        self._timer.start(REQUEST_TIMEOUT_MS)
        self.metrics.emit("已发送请求，等待首个 token…")
        return True

    def cancel(self) -> None:
        self._timer.stop()
        self._cancelled = True
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self.busy = False

    def _on_ready(self) -> None:
        reply = self._reply
        if reply is None:
            return
        data = bytes(reply.readAll()).decode("utf-8", errors="replace")
        self._buffer = (self._buffer + data)[-MAX_REPLY_CHARS * 2:]
        payloads, self._buffer = parse_sse(self._buffer)
        for payload in payloads:
            self._handle_payload(payload)

    def _handle_payload(self, payload: str) -> None:
        text = payload.strip()
        if text == "[DONE]":
            return
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return
        if not isinstance(obj, dict):
            return
        if isinstance(obj.get("error"), (str, dict)):
            self.finished.emit(False, f"服务端返回错误：{str(obj['error'])[:MAX_ERROR_BODY]}")
            return
        choices = obj.get("choices")
        if not isinstance(choices, list) or not choices:
            return
        delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
        content = delta.get("content") if isinstance(delta, dict) else None
        if not isinstance(content, str) or not content:
            return
        if self._first_ms is None:
            self._first_ms = self._elapsed.elapsed()
        self._chunks += 1
        self.chunk.emit(content)
        elapsed = max(1, self._elapsed.elapsed() - (self._first_ms or 0))
        speed = self._chunks / (elapsed / 1000)
        self.metrics.emit(
            f"首 token {self._first_ms} ms　·　约 {self._chunks} 分片　·　≈ {speed:.1f} tok/s"
        )

    def _on_finished(self) -> None:
        self._timer.stop()
        reply, self._reply = self._reply, None
        if reply is None:
            return
        if self._buffer.strip():
            payloads, _remainder = parse_sse(self._buffer + "\n\n")
            for payload in payloads:
                self._handle_payload(payload)
        self._buffer = ""
        error = reply.error()
        error_text = reply.errorString()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        body = bytes(reply.readAll()).decode("utf-8", errors="replace")[:MAX_ERROR_BODY]
        reply.deleteLater()
        self.busy = False
        if self._cancelled:
            self.finished.emit(True, "已停止生成")
            return
        if error != QNetworkReply.NetworkError.NoError and not self._chunks:
            detail = f"（HTTP {status}）" if status else ""
            self.finished.emit(False, f"请求失败{detail}：{error_text} {body}".strip())
            return
        self.finished.emit(True, "生成完成")

    def _on_timeout(self) -> None:
        self.cancel()
        self.finished.emit(False, "请求超时（90 秒）")


class ChatDialog(QDialog):
    def __init__(self, parent: QWidget | None, theme) -> None:
        super().__init__(parent)
        self.setWindowTitle("对话测试 · OpenAI 兼容 API")
        self.resize(720, 560)
        self.setMinimumSize(560, 420)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self._theme = theme
        self._running = False
        self._url = ""
        self._api_key = ""
        self._model = ""
        self._reply_chars = 0
        self.client = ChatClient(self)
        self.client.chunk.connect(self._on_chunk)
        self.client.finished.connect(self._on_finished)
        theme.palette_changed.connect(self._on_palette_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 13, 14, 13)
        layout.setSpacing(11)
        frame, inner = card("对话测试", "验证模型能否真正推理")
        layout.addWidget(frame, 1)
        inner.setSpacing(9)

        info = QHBoxLayout()
        self.url_label = QLabel("服务未运行")
        self.url_label.setObjectName("UrlLabel")
        info.addWidget(self.url_label, 1)
        copy = make_button("复制 curl 示例", "flat")
        copy.clicked.connect(self._copy_curl)
        info.addWidget(copy)
        inner.addLayout(info)

        self.transcript = QTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.transcript.setPlaceholderText("启动服务后，在这里问一句话即可验证推理是否正常。")
        inner.addWidget(self.transcript, 1)
        self._rebuild_formats()

        metrics_row = QHBoxLayout()
        self._metrics_label = QLabel("等待发送")
        self._metrics_label.setObjectName("Hint")
        self.client.metrics.connect(self._metrics_label.setText)
        metrics_row.addWidget(self._metrics_label, 1)
        metrics_row.addWidget(QLabel("max_tokens"))
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(16, 4096)
        self.max_tokens.setValue(256)
        self.max_tokens.setFixedWidth(90)
        metrics_row.addWidget(self.max_tokens)
        inner.addLayout(metrics_row)

        self.input = QPlainTextEdit()
        self.input.setFixedHeight(72)
        self.input.setPlaceholderText("输入测试消息，Ctrl+Enter 或点「发送」")
        inner.addWidget(self.input)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        clear = make_button("清空", "flat")
        clear.clicked.connect(self._clear)
        buttons.addWidget(clear)
        self.stop_button = make_button("停止生成")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._stop)
        buttons.addWidget(self.stop_button)
        self.send_button = make_button("发送", "primary")
        self.send_button.clicked.connect(self._send)
        buttons.addWidget(self.send_button)
        inner.addLayout(buttons)

        self.set_service(False, "", "", "")

    # ---------------------------------------------------------------- 状态
    def set_service(self, running: bool, url: str, api_key: str, model: str = "") -> None:
        self._running = running
        self._url = url
        self._api_key = api_key
        self._model = model
        # 只显示 base URL，完整端点放在 tooltip / curl 示例里，避免被按钮挤断
        self.url_label.setText(f"API：{url}" if running else "服务未运行 · 请先启动服务")
        self.url_label.setToolTip(f"{url}/v1/chat/completions" if running else "")
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.send_button.setEnabled(self._running and not self.client.busy)
        self.stop_button.setEnabled(self.client.busy)
        self.input.setEnabled(self._running)

    # ---------------------------------------------------------------- 格式
    def _on_palette_changed(self, _dark: bool) -> None:
        self._rebuild_formats()

    def closeEvent(self, event) -> None:
        try:
            self._theme.palette_changed.disconnect(self._on_palette_changed)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(event)

    def _rebuild_formats(self) -> None:
        colors = self._theme.colors
        self._user_fmt = QTextCharFormat()
        self._user_fmt.setForeground(QColor(colors["accent"]))
        self._model_fmt = QTextCharFormat()
        self._model_fmt.setForeground(QColor(colors["text"]))
        self._hint_fmt = QTextCharFormat()
        self._hint_fmt.setForeground(QColor(colors["faint"]))

    def _append(self, text: str, fmt: QTextCharFormat) -> None:
        cursor = self.transcript.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.setCharFormat(fmt)
        cursor.insertText(text)
        self.transcript.setTextCursor(cursor)
        self.transcript.ensureCursorVisible()

    def _clear(self) -> None:
        self.client.cancel()
        self.transcript.clear()
        self._reply_chars = 0
        self._metrics_label.setText("等待发送")
        self._sync_buttons()

    # ---------------------------------------------------------------- 交互
    def keyPressEvent(self, event) -> None:
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and event.key() in (
            Qt.Key.Key_Return, Qt.Key.Key_Enter
        ):
            self._send()
            return
        super().keyPressEvent(event)

    def _send(self) -> None:
        if not self._running:
            QMessageBox.information(self, "对话测试", "请先在主窗口启动服务。")
            return
        message = self.input.toPlainText().strip()
        if not message:
            return
        if self.client.busy:
            return
        self._append(f"\n你：{message}\n", self._user_fmt)
        self._append("模型：", self._hint_fmt)
        self.input.clear()
        self._reply_chars = 0
        self._metrics_label.setText("已发送请求，等待首个 token…")
        if not self.client.send(self._url, self._api_key, message, self._model,
                                self.max_tokens.value()):
            self._on_finished(False, "请求未发出")
        self._sync_buttons()

    def _on_chunk(self, text: str) -> None:
        if self._reply_chars >= MAX_REPLY_CHARS:
            return
        remaining = MAX_REPLY_CHARS - self._reply_chars
        self._append(text[:remaining], self._model_fmt)
        self._reply_chars += min(len(text), remaining)

    def _on_finished(self, ok: bool, message: str) -> None:
        self._append(f"\n[{message}]\n", self._hint_fmt)
        if not ok:
            self._metrics_label.setText(message)
        self._sync_buttons()

    def _stop(self) -> None:
        self.client.cancel()
        self._append("\n[已停止生成]\n", self._hint_fmt)
        self._sync_buttons()

    def _copy_curl(self) -> None:
        if not self._url:
            QMessageBox.information(self, "对话测试", "请先启动服务。")
            return
        auth = '  -H "Authorization: Bearer <API_KEY>" \\\n' if self._api_key else ""
        example = (
            f'curl {self._url}/v1/chat/completions \\\n'
            '  -H "Content-Type: application/json" \\\n'
            f'{auth}'
            '  -d \'{"messages":[{"role":"user","content":"你好"}],"stream":true}\''
        )
        QApplication.clipboard().setText(example)
        QMessageBox.information(self, "已复制", "curl 示例已复制（密钥以占位符表示，未写入真实值）。")
