"""核心功能 + 安全 / 性能回归：python tests/smoke_test.py"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="llama-launcher-test-")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from llama_launcher import params as P  # noqa: E402
from llama_launcher.config import ConfigManager, _read_json  # noqa: E402
from llama_launcher.gguf import GGUFError, read_metadata, scan_models  # noqa: E402
from llama_launcher.help_sync import (  # noqa: E402
    HelpCache, SPEC_ALIASES, diff_report, parse_help,
)
from llama_launcher.params import (  # noqa: E402
    build_command, default_values, normalize_values, parse_extra_args,
    redact_command, shell_join,
)
from llama_launcher.platform_utils import (  # noqa: E402
    inspect_model, port_available, validate_host,
)
from llama_launcher.runner import (  # noqa: E402
    MAX_BUFFER_CHARS, MAX_LOG_LINE, HealthChecker, ServerRunner, server_url,
)
from llama_launcher.theme import ThemeManager  # noqa: E402
from llama_launcher.ui import main_window as MW  # noqa: E402
from llama_launcher.ui.chat_panel import ChatClient, parse_sse  # noqa: E402
from llama_launcher.ui.main_window import MainWindow  # noqa: E402

_SAMPLE_HELP = """usage: llama-server [options]

general options:
  -h, --help                  show this help message and exit
  --version                   show version and build info
  -t, --threads N             number of threads (default: 4)
  -c, --ctx-size N            size of the prompt context (default: 4096)
  --host HOST                 ip address to listen on (default: 127.0.0.1)
  --port PORT                 port to listen on (default: 8080)
  --api-key KEY               API key for authentication (default: none)
  -ngl, --n-gpu-layers N      number of layers to store in VRAM (default: 99)
  -fa, --flash-attn on|off|auto  enable flash attention
  --jinja                     enable jinja templating
  --brand-new-flag VALUE      a flag added by a newer upstream version
  --metrics                   enable prometheus metrics endpoint
"""


def _write_sample_gguf(directory: str) -> str:
    import struct

    def s(text: str) -> bytes:
        raw = text.encode()
        return struct.pack("<Q", len(raw)) + raw

    def u32(value: int) -> bytes:
        return struct.pack("<I", value)

    def u64(value: int) -> bytes:
        return struct.pack("<Q", value)

    data = b"GGUF" + u32(3) + u64(1) + u64(4)
    data += s("general.architecture") + u32(8) + s("llama")
    data += s("llama.context_length") + u32(4) + u32(32768)
    data += s("general.file_type") + u32(4) + u32(15)
    # 二十万元素的字符串数组：验证大数组被安全跳过而不是读进内存
    data += s("tokenizer.ggml.tokens") + u32(9) + u32(8) + u64(200000)
    data += b"".join(s("tok") for _ in range(200000))
    data += s("blk.0.weight") + u32(2) + u64(4096) + u64(4096) + u32(2) + u64(0)
    path = os.path.join(directory, "tiny.gguf")
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def test_command() -> None:
    values = default_values()
    command = build_command("llama-server", "/models/model.gguf", values, "--no-mmap")
    assert command[0] == "llama-server"
    assert command[1:3] == ["-m", "/models/model.gguf"]
    assert "-c" in command and "8192" in command
    assert "--host" in command and "127.0.0.1" in command
    assert command[-1] == "--no-mmap"
    assert "model.gguf" in shell_join(command)
    assert "--public" not in command
    assert all(spec.flag != "--public" for spec in P.SPECS)
    assert "-np" in command and "-fa" not in command  # 默认不启用 FA


def test_number_format_and_quoting() -> None:
    values = default_values()
    values["rope_freq_base"] = 1e12
    values["rope_freq_base__enabled"] = True
    command = build_command("llama-server", "m.gguf", values)
    assert "1000000000000" in command, command
    assert not any("e+" in part for part in command)
    assert shell_join(["prog", "C:\\Program Files\\app.exe"]).startswith("prog")


def test_normalize_values_is_defensive() -> None:
    broken = {"port": "abc", "ctx_size": 999999999, "temp": "not-a-float",
              "flash_attn": "invalid", "api_key": 12345, "port__enabled": "yes"}
    values = normalize_values(broken)
    assert values["port"] == 8080
    assert values["ctx_size"] == 1048576
    assert values["temp"] == 0.8
    assert values["flash_attn"] == ""
    assert values["api_key"] == "12345"
    assert values["port__enabled"] is True
    # 恶意导入的超长字符串必须被截断
    assert len(normalize_values({"alias": "A" * 100000})["alias"]) == P.MAX_TEXT_LENGTH


def test_extra_args_errors() -> None:
    assert parse_extra_args("--no-mmap --foo bar")[0] == ["--no-mmap", "--foo", "bar"]
    assert parse_extra_args('--path "unterminated')[1]
    assert parse_extra_args("--foo " * 3000)[1]  # 长度上限
    assert parse_extra_args("--x " * 200)[1]  # token 数上限


def test_gguf_and_port() -> None:
    directory = tempfile.mkdtemp(prefix="llama-gguf-")
    good = os.path.join(directory, "model.gguf")
    with open(good, "wb") as handle:
        handle.write(b"GGUF" + b"\x00" * 64)
    assert inspect_model(good)[0] is True

    bad = os.path.join(directory, "broken.gguf")
    with open(bad, "wb") as handle:
        handle.write(b"NOT!" + b"\x00" * 64)
    assert inspect_model(bad)[0] is False
    assert inspect_model(os.path.join(directory, "missing.gguf"))[0] is False

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        assert port_available("127.0.0.1", port)[0] is False
    assert port_available("127.0.0.1", 0)[0] is True


def test_config_and_presets() -> None:
    manager = ConfigManager()
    settings = manager.load_settings()
    assert settings["theme"] == "system"
    assert len(settings["values"]) > 40
    presets = manager.load_presets()
    assert len(presets) == 5
    assert presets["builtin_longctx"]["values"]["ctx_size"] == 65536
    assert presets["builtin_api"]["values"]["api_key"] == ""  # 不再内置硬编码密钥

    presets["custom_test"] = {
        "name": "测试预设", "description": "导出用", "builtin": False,
        "values": default_values(), "extra_args": "--no-mmap",
    }
    export_path = os.path.join(tempfile.mkdtemp(prefix="llama-export-"), "presets.json")
    assert manager.export_presets(presets, export_path) == 1
    imported = manager.import_presets(export_path)
    assert len(imported) == 1 and imported[0][1]["extra_args"] == "--no-mmap"
    with open(os.path.join(ROOT, "tests", "_broken.json"), "w", encoding="utf-8") as handle:
        json.dump({"bad": True}, handle)
    try:
        manager.import_presets(os.path.join(ROOT, "tests", "_broken.json"))
    except ValueError:
        pass
    else:
        raise AssertionError("损坏的预设文件应被拒绝")
    finally:
        os.unlink(os.path.join(ROOT, "tests", "_broken.json"))


def test_redaction() -> None:
    values = default_values()
    values["api_key"] = "sk-super-secret-123"
    values["api_key__enabled"] = True
    command = build_command("llama-server", "m.gguf", values,
                            "--api-key sk-extra-secret --no-mmap")
    # 实际启动命令仍包含明文（llama-server 需要）
    assert "sk-super-secret-123" in command and "sk-extra-secret" in command
    shown = shell_join(redact_command(command))
    assert "******" in shown
    assert "sk-super-secret-123" not in shown
    assert "sk-extra-secret" not in shown
    assert "--no-mmap" in shown
    assert "sk-super-secret-123" in command  # 脱敏不得改动原始 argv
    assert redact_command(["prog", "--api-key=abc"]) == ["prog", "--api-key=******"]


def test_host_validation() -> None:
    assert validate_host("127.0.0.1") == "127.0.0.1"
    assert validate_host("0.0.0.0") == "0.0.0.0"
    assert validate_host("::1") == "::1"
    for evil in ("evil.com/x", "a@b.com", "host?x", "host#x", "a b",
                 "ho\x00st", "x" * 300):
        assert validate_host(evil) == "127.0.0.1", evil
    assert server_url("evil.com/x", 8080) == "http://127.0.0.1:8080"
    assert server_url("0.0.0.0", 99999) == "http://127.0.0.1:65535"


def test_json_hardening() -> None:
    directory = tempfile.mkdtemp(prefix="llama-deep-")
    deep = os.path.join(directory, "deep.json")
    with open(deep, "w", encoding="utf-8") as handle:
        handle.write("[" * 2000 + "]" * 2000)
    # 各版本 Python 的 json 解析器行为不同，关键是读取过程不得抛未捕获异常
    assert isinstance(_read_json(deep, {"ok": True}), (list, dict))

    huge = os.path.join(directory, "huge.json")
    with open(huge, "w", encoding="utf-8") as handle:
        handle.write("x" * (6 * 1024 * 1024))
    assert _read_json(huge, {"ok": True}) == {"ok": True}  # 超过大小上限

    # 复合结构进入参数值时必须安全回退，不能触发递归崩溃
    values = normalize_values({"alias": [[[[["x"]]]]], "host": {"a": 1}})
    assert values["alias"] == "" and values["host"] == ""


def test_export_excludes_secrets() -> None:
    manager = ConfigManager()
    values = default_values()
    values["api_key"] = "sk-secret-should-not-export"
    values["api_key__enabled"] = True
    presets = {"custom_x": {"name": "x", "builtin": False,
                            "values": values,
                            "extra_args": "--api-key sk-extra-leak --no-mmap"}}
    path = os.path.join(tempfile.mkdtemp(prefix="llama-secret-export-"), "p.json")
    assert manager.export_presets(presets, path) == 1
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    exported = payload["presets"][0]["values"]
    assert not any(key.startswith("api_key") for key in exported)
    assert "sk-secret-should-not-export" not in json.dumps(payload)
    assert "sk-extra-leak" not in json.dumps(payload)


def test_log_bounds(window: MainWindow) -> None:
    """日志超限后不得再触发全量重绘（原实现每条日志重绘 3000 行）。"""
    window._clear_log()
    original_limit = MW.MAX_LOG_LINES
    original_recolor = window._recolor_log
    calls = {"n": 0}

    def counted() -> None:
        calls["n"] += 1
        return original_recolor()

    MW.MAX_LOG_LINES = 60
    window._recolor_log = counted  # type: ignore[method-assign]
    try:
        for index in range(100):
            window._append_log(f"line {index}", "text")
    finally:
        MW.MAX_LOG_LINES = original_limit
        window._recolor_log = original_recolor  # type: ignore[method-assign]
    assert calls["n"] == 0, calls
    assert len(window._log_entries) <= 60
    assert window.log_edit.maximumBlockCount() == original_limit


def test_log_sanitization(window: MainWindow) -> None:
    window._clear_log()
    window._append_log("a\x00b\x1b[31m" + "c" * 5000, "text")
    text = window.log_edit.toPlainText()
    assert "\x00" not in text and "\x1b" not in text
    assert len(window._log_entries[-1][2]) <= MAX_LOG_LINE


def test_runner_buffer_bounded() -> None:
    runner = ServerRunner()
    lines: list[str] = []
    runner.output_received.connect(lines.append)
    runner._drain(b"x" * 50000)  # 完全不含换行的大块输出
    assert len(runner._buffer) <= MAX_BUFFER_CHARS
    assert lines and all(len(line) <= MAX_LOG_LINE for line in lines)


def test_gguf_metadata() -> None:
    directory = tempfile.mkdtemp(prefix="llama-gguf-meta-")
    path = _write_sample_gguf(directory)
    info = read_metadata(path)
    assert info.architecture == "llama"
    assert info.context_length == 32768
    assert info.quantization == "Q4_K_M"
    assert info.parameter_count == 4096 * 4096  # 从 tensor 维度求和
    assert info.recommend()[0] == {"ctx_size": 16384}
    assert "32K" in info.context_label and info.parameter_label.endswith("M")
    assert scan_models([directory])[0].path == path

    bad = os.path.join(directory, "broken.gguf")
    with open(bad, "wb") as handle:
        handle.write(b"NOPE" + b"\x00" * 64)
    try:
        read_metadata(bad)
    except GGUFError:
        pass
    else:
        raise AssertionError("损坏 GGUF 必须被拒绝")

    huge_string = os.path.join(directory, "huge.gguf")
    with open(huge_string, "wb") as handle:
        handle.write(b"GGUF" + (3).to_bytes(4, "little")
                     + (0).to_bytes(8, "little") + (1).to_bytes(8, "little"))
        handle.write((999999999).to_bytes(8, "little"))  # 超长 key
    try:
        read_metadata(huge_string)
    except GGUFError:
        pass
    else:
        raise AssertionError("异常长度必须被拒绝")


def test_help_sync() -> None:
    options = parse_help(_SAMPLE_HELP)
    assert len(options) >= 8
    assert not any(option.primary in {"--help", "--version"} for option in options)
    by_flag = {option.primary: option for option in options}
    assert by_flag["--threads"].kind == "int" and by_flag["--threads"].default == "4"
    assert by_flag["--flash-attn"].kind == "choice"
    assert by_flag["--metrics"].kind == "flag"
    assert by_flag["--host"].kind == "str"

    report = diff_report(options, binary="llama-server")
    assert report.ok and report.count == len(options)
    assert "--brand-new-flag" in {option.primary for option in report.added}
    # 上游样例里出现过的别名不应被误判为失效
    assert "--port" not in report.missing and "-c" not in report.missing
    assert all(flag.startswith("-") for flag in SPEC_ALIASES)

    cache = HelpCache(tempfile.mkdtemp(prefix="llama-help-cache-"))
    cache.save(report)
    loaded = cache.load()
    assert loaded is not None and loaded.ok and loaded.binary == "llama-server"
    assert [o.primary for o in loaded.added] == [o.primary for o in report.added]
    assert loaded.missing == report.missing


def test_sse_parsing() -> None:
    events, remainder = parse_sse("data: a\n\ndata: b\n")
    assert events == ["a"] and remainder == "data: b\n"
    events, remainder = parse_sse('data: {"x":1}\r\n\r\n')
    assert events == ['{"x":1}'] and remainder == ""
    events, _ = parse_sse("data: l1\ndata: l2\n\ndata: [DONE]\n\n")
    assert events == ["l1\nl2", "[DONE]"]


def test_chat_streaming_roundtrip() -> None:
    """用本地 HTTP 服务器发真实 SSE 流，验证 QNetworkAccessManager 增量解析。"""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            assert self.headers.get("Authorization") == "Bearer sk-test-key"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for text in ("你好", "，世界"):
                payload = json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                time.sleep(0.02)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    client = ChatClient()
    chunks: list[str] = []
    results: list[tuple[bool, str]] = []
    loop = QEventLoop()
    client.chunk.connect(chunks.append)
    client.finished.connect(lambda ok, message: (results.append((ok, message)), loop.quit()))
    try:
        assert client.send(f"http://127.0.0.1:{port}", "sk-test-key", "hi")
        QTimer.singleShot(8000, loop.quit)
        loop.exec()
        assert chunks == ["你好", "，世界"], chunks
        assert results and results[0][0], results
    finally:
        client.cancel()
        server.shutdown()
        server.server_close()


def main() -> None:
    test_command()
    test_number_format_and_quoting()
    test_normalize_values_is_defensive()
    test_extra_args_errors()
    test_gguf_and_port()
    test_config_and_presets()
    test_redaction()
    test_host_validation()
    test_json_hardening()
    test_export_excludes_secrets()
    test_gguf_metadata()
    test_help_sync()
    test_sse_parsing()
    assert server_url("0.0.0.0", 8080) == "http://127.0.0.1:8080"

    app = QApplication([])
    theme = ThemeManager(app)
    theme.apply("dark")
    assert theme.is_dark
    theme.apply("light")
    assert not theme.is_dark

    window = MainWindow(ConfigManager())
    window.show()
    assert window.param_panel.values()["port"] == 8080
    assert window.param_panel.enabled_count() > 0
    window.param_panel.apply_values({"ctx_size": 32768, "ctx_size__enabled": True})
    assert window.param_panel.values()["ctx_size"] == 32768
    window.param_panel.reset()
    assert window.param_panel.values()["ctx_size"] == 8192

    window._apply_preset("builtin_longctx")
    assert window.param_panel.values()["ctx_size"] == 65536
    assert "--public" not in window.current_command()
    assert window._url() == "http://127.0.0.1:8080"

    # 命令预览 / 启动日志不得出现 API Key
    window.param_panel.apply_values({"api_key": "sk-preview-leak",
                                    "api_key__enabled": True})
    assert "sk-preview-leak" not in window.command_edit.toPlainText()
    assert "******" in window.command_edit.toPlainText()

    window._append_log("hello error", "bad")
    window._append_log("[启动器] 启动 --api-key sk-log-leak", "accent")
    assert "sk-log-leak" not in window.log_edit.toPlainText()
    before = len(window._log_entries)
    window.theme.apply("dark")
    assert len(window._log_entries) == before
    assert window.log_edit.toPlainText().strip()
    window.theme.apply("light")
    test_log_bounds(window)
    test_log_sanitization(window)
    test_runner_buffer_bounded()
    test_chat_streaming_roundtrip()

    # ---------- 新增功能：模型库 / 参数同步 / 对话测试 ----------
    from llama_launcher.ui.chat_panel import ChatDialog  # noqa: PLC0415
    from llama_launcher.ui.model_library import ModelLibraryDialog  # noqa: PLC0415
    from llama_launcher.ui.sync_dialog import SyncDialog  # noqa: PLC0415

    gguf_dir = tempfile.mkdtemp(prefix="llama-library-")
    gguf_path = _write_sample_gguf(gguf_dir)
    library = ModelLibraryDialog(window, [gguf_dir], "")
    assert library.table.rowCount() == 1
    info = library._current_info()
    assert info is not None and info.parameter_count == 4096 * 4096
    assert "Q4_K_M" in library.detail.text()
    library.close()

    window._on_model_selected(gguf_path)
    assert window.model_edit.text() == gguf_path
    assert "Q4_K_M" in window.model_status.text()  # 状态栏直接显示元数据

    window._apply_recommended({"ctx_size": 16384})
    assert window.param_panel.values()["ctx_size"] == 16384
    assert window.param_panel.values()["ctx_size__enabled"] is True

    window.extra_edit.setText("--no-mmap")
    window._append_to_extra("--metrics")
    assert "--metrics" in window.extra_edit.text()
    window._append_to_extra("--metrics")  # 不重复追加
    assert window.extra_edit.text().split().count("--metrics") == 1
    window.extra_edit.setText("")

    report = diff_report(parse_help(_SAMPLE_HELP), binary="llama-server")
    window._apply_sync_report(report, persist=False)
    assert window._last_sync_report is not None
    assert window.param_panel.rows["port"].warn.isHidden() is True
    window.param_panel.set_unsupported_flags({"-c"})
    assert window.param_panel.rows["ctx_size"].warn.isHidden() is False
    window.param_panel.set_unsupported_flags(set())

    sync_dialog = SyncDialog(window, report)
    assert sync_dialog.added_table.rowCount() == len(report.added)
    sync_dialog.tabs.setCurrentIndex(1)
    sync_dialog.added_table.selectRow(0)
    assert sync_dialog._selected_flag().startswith("--")
    sync_dialog.close()

    chat_dialog = ChatDialog(window, window.theme)
    chat_dialog.set_service(True, "http://127.0.0.1:8080", "sk-secret", "my-model")
    assert chat_dialog.send_button.isEnabled()
    assert "sk-secret" not in chat_dialog.transcript.toPlainText()
    chat_dialog.set_service(False, "", "", "")
    assert not chat_dialog.send_button.isEnabled()
    chat_dialog.close()

    runner = ServerRunner()
    output: list[str] = []
    runner.output_received.connect(output.append)
    loop = QEventLoop()
    runner.process_finished.connect(lambda *_: loop.quit())
    runner.process_error.connect(lambda *_: loop.quit())
    runner.start([sys.executable, "-c", "print('hello-from-server')"])
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    assert any("hello-from-server" in line for line in output), output
    assert not runner.is_running

    health = HealthChecker()
    health_result: list[tuple[bool, str]] = []
    health.result.connect(lambda ok, message: health_result.append((ok, message)))
    health_loop = QEventLoop()
    health.result.connect(lambda *_: health_loop.quit())
    health.check("http://127.0.0.1:1/health")
    QTimer.singleShot(5000, health_loop.quit)
    health_loop.exec()
    assert len(health_result) == 1, health_result

    app.quit()
    print("SMOKE_TEST_OK")


if __name__ == "__main__":
    main()
