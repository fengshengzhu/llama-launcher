"""解析 llama-server --help 并与本地精选参数表做差异检测。

设计取舍：不把界面完全替换成 help 生成的参数（会丢失中文说明、分组、
取值范围与专用控件），而是保留人工维护的 SPECS 作为基线，通过上游 help
检测两类风险：
  * 本地已配置、但当前版本不再支持的 flag —— 勾选后会导致启动失败；
  * 上游新增、本地尚未收录的 flag —— 可搜索并一键采纳到「额外参数」。

结果缓存到配置目录，重启后无需再次执行二进制。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from .params import ParamSpec, SPECS

MAX_HELP_BYTES = 512 * 1024
MAX_HELP_LINES = 4000
MAX_OPTIONS = 600
MAX_TEXT = 600
PROBE_TIMEOUT_MS = 8000

_FLAG_RE = re.compile(r"(?<![\w-])--?[A-Za-z][A-Za-z0-9_-]*")
_SPLIT_RE = re.compile(r"\s{2,}")
_DEFAULT_RE = re.compile(r"\(default\s*[:=]\s*([^)]{0,80})\)", re.IGNORECASE)

# 本地 SPECS 使用的短/长别名。上游改名时只要任一别名命中即视为仍受支持。
SPEC_ALIASES: dict[str, tuple[str, ...]] = {
    "-c": ("--ctx-size", "--n-ctx"),
    "-n": ("--predict", "--n-predict"),
    "-np": ("--parallel", "--n-parallel"),
    "-ngl": ("--n-gpu-layers", "--gpu-layers"),
    "-t": ("--threads",),
    "-tb": ("--threads-batch",),
    "-b": ("--batch-size",),
    "-ub": ("--ubatch-size",),
    "-fa": ("--flash-attn",),
    "-v": ("--verbose",),
    "-co": ("--color",),
}

_INT_HINTS = {"N", "INT", "NUM", "SIZE", "COUNT", "LENGTH", "LEN", "PORT",
              "SEED", "TOKENS", "BATCH", "LAYERS", "SLOTS", "MAX"}
_FLOAT_HINTS = {"FLOAT", "F", "TEMP", "P", "SCALE", "RATIO", "FREQ", "PROB", "THRESHOLD"}
_IGNORED_FLAGS = {"-h", "--help", "--version", "-V"}


@dataclass(frozen=True)
class HelpOption:
    flags: tuple[str, ...]
    primary: str
    value_hint: str
    description: str
    default: str
    kind: str  # flag | int | float | choice | str

    def to_dict(self) -> dict[str, Any]:
        return {
            "flags": list(self.flags), "primary": self.primary,
            "value_hint": self.value_hint, "description": self.description,
            "default": self.default, "kind": self.kind,
        }

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "HelpOption":
        flags = tuple(str(x)[:60] for x in (raw.get("flags") or [])[:8])
        return HelpOption(
            flags=flags, primary=str(raw.get("primary") or "")[:60],
            value_hint=str(raw.get("value_hint") or "")[:80],
            description=str(raw.get("description") or "")[:MAX_TEXT],
            default=str(raw.get("default") or "")[:120],
            kind=str(raw.get("kind") or "str")[:20],
        )


@dataclass
class SyncReport:
    ok: bool = False
    error: str = ""
    binary: str = ""
    version: str = ""
    checked_at: str = ""
    options: list[HelpOption] = field(default_factory=list)
    added: list[HelpOption] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.options)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "error": self.error, "binary": self.binary,
            "version": self.version, "checked_at": self.checked_at,
            "options": [item.to_dict() for item in self.options[:MAX_OPTIONS]],
            "added": [item.to_dict() for item in self.added[:MAX_OPTIONS]],
            "missing": self.missing[:MAX_OPTIONS],
        }

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "SyncReport":
        return SyncReport(
            ok=bool(raw.get("ok")), error=str(raw.get("error") or "")[:300],
            binary=str(raw.get("binary") or "")[:500],
            version=str(raw.get("version") or "")[:200],
            checked_at=str(raw.get("checked_at") or "")[:60],
            options=_options_from(raw.get("options")),
            added=_options_from(raw.get("added")),
            missing=[str(x)[:80] for x in (raw.get("missing") or [])[:MAX_OPTIONS]],
        )


def _options_from(raw: Any) -> list[HelpOption]:
    if not isinstance(raw, list):
        return []
    return [HelpOption.from_dict(item) for item in raw[:MAX_OPTIONS] if isinstance(item, dict)]


def _guess_kind(hint: str) -> str:
    upper = hint.upper().strip("[]<> ")
    if not upper:
        return "flag"
    if "|" in upper:
        return "choice"
    tokens = {re.sub(r"[^A-Z]", "", part) for part in re.split(r"[|,/\s]+", upper)}
    if tokens & _INT_HINTS:
        return "int"
    if tokens & _FLOAT_HINTS:
        return "float"
    return "str"


def parse_help(text: str) -> list[HelpOption]:
    """把 --help 输出解析成结构化选项，容忍不同版本的对齐与换行。"""
    options: list[HelpOption] = []
    seen: set[str] = set()
    for line in text.splitlines()[:MAX_HELP_LINES]:
        if not line.startswith((" ", "\t")):
            continue  # 跳过 usage / 分组标题
        parts = _SPLIT_RE.split(line.strip(), maxsplit=1)
        option_text = parts[0].strip()
        description = parts[1].strip() if len(parts) > 1 else ""
        flags = tuple(
            flag for flag in dict.fromkeys(_FLAG_RE.findall(option_text))
            if flag not in _IGNORED_FLAGS
        )
        if not flags:
            continue

        rest = option_text
        for flag in flags:
            rest = rest.replace(flag, "", 1)
        hint = rest.replace(",", " ").replace("=", " ").strip().strip("[]<> ").strip()[:80]

        primary = next((flag for flag in flags if flag.startswith("--")), flags[0])
        if primary in seen:
            continue
        seen.add(primary)
        match = _DEFAULT_RE.search(description)
        options.append(HelpOption(
            flags=flags, primary=primary, value_hint=hint,
            description=description[:MAX_TEXT],
            default=(match.group(1).strip() if match else "")[:120],
            kind=_guess_kind(hint),
        ))
        if len(options) >= MAX_OPTIONS:
            break
    return options


def diff_report(options: list[HelpOption], binary: str = "", version: str = "") -> SyncReport:
    upstream: set[str] = set()
    for option in options:
        upstream.update(option.flags)
        upstream.add(option.primary)

    specs: Iterable[ParamSpec] = SPECS
    local_flags = {spec.flag for spec in specs}
    local_aliases: set[str] = set(local_flags)
    for aliases in SPEC_ALIASES.values():
        local_aliases.update(aliases)

    missing = sorted(
        spec.flag for spec in specs
        if not ({spec.flag} | set(SPEC_ALIASES.get(spec.flag, ()))) & upstream
    )
    added = [
        option for option in options
        if not (set(option.flags) | {option.primary}) & local_aliases
    ]
    return SyncReport(
        ok=True, binary=binary, version=version,
        checked_at=datetime.now().isoformat(timespec="seconds"),
        options=options, added=added, missing=missing,
    )


class HelpProbe(QObject):
    """异步执行 `llama-server --help`，避免在 UI 线程同步阻塞。"""

    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._process: QProcess | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    def start(self, binary: str) -> bool:
        self.cancel()
        if not binary or not os.path.isfile(binary):
            self.failed.emit("请先选择有效的 llama-server 可执行文件")
            return False
        process = QProcess(self)
        process.setProgram(binary)
        process.setArguments(["--help"])
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._process = process
        self._accumulated = bytearray()
        process.readyReadStandardOutput.connect(self._read)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_error)
        process.start()
        self._timer.start(PROBE_TIMEOUT_MS)
        return True

    def _read(self) -> None:
        process = self._process
        if process is None:
            return
        chunk = bytes(process.readAllStandardOutput())
        if len(self._accumulated) < MAX_HELP_BYTES:
            self._accumulated.extend(chunk[: MAX_HELP_BYTES - len(self._accumulated)])

    def _on_finished(self) -> None:
        self._timer.stop()
        process = self._process
        if process is None:
            return
        self._read()
        self._process = None
        text = bytes(self._accumulated).decode("utf-8", errors="replace")
        process.deleteLater()
        if not text.strip():
            self.failed.emit("--help 没有返回任何内容，请确认该文件是 llama-server")
        else:
            self.finished.emit(text)

    def _on_error(self, error: QProcess.ProcessError) -> None:
        self._timer.stop()
        self.failed.emit(f"无法执行 --help：{error}")

    def _on_timeout(self) -> None:
        self.cancel()
        self.failed.emit("读取 --help 超时（8 秒），已停止探测")

    def cancel(self) -> None:
        self._timer.stop()
        process, self._process = self._process, None
        if process is not None:
            process.kill()
            process.deleteLater()


class HelpCache:
    """把差异检测结果持久化到配置目录。"""

    def __init__(self, directory: str) -> None:
        self.path = os.path.join(directory, "upstream_params.json")

    def load(self) -> SyncReport | None:
        try:
            if os.path.getsize(self.path) > 2 * 1024 * 1024:
                return None
            with open(self.path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            return None
        if not isinstance(raw, dict) or raw.get("format") != "llama-launcher-help":
            return None
        return SyncReport.from_dict(raw)

    def save(self, report: SyncReport) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        payload = {"format": "llama-launcher-help", "version": 1, **report.to_dict()}
        fd, tmp = tempfile.mkstemp(prefix=".llama-help-", suffix=".json",
                                   dir=os.path.dirname(self.path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
