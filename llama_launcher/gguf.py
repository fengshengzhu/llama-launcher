"""GGUF 文件头元数据解析。

只顺序读取文件头（magic → metadata KV → tensor info），不加载任何张量数据，
因此对几十 GB 的模型也很快。所有读取都设有上限，损坏或被篡改的文件不会
导致内存膨胀、死循环或长时间阻塞。
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from typing import Any

from .platform_utils import GGUF_MAGIC

MAX_HEADER_BYTES = 32 * 1024 * 1024
MAX_KEY_CHARS = 256
MAX_STRING_CHARS = 4096
MAX_KV = 8192
MAX_TENSORS = 200_000
MAX_DIMS = 8
MAX_ARRAY_ITEMS = 4096
MAX_SKIP_ITEMS = 2_000_000
MAX_SCAN_FILES = 300
MAX_SCAN_DEPTH = 1

# GGUF value types
_UINT8, _INT8, _UINT16, _INT16 = 0, 1, 2, 3
_UINT32, _INT32, _FLOAT32, _BOOL = 4, 5, 6, 7
_STRING, _ARRAY = 8, 9
_UINT64, _INT64, _FLOAT64 = 10, 11, 12

_FIXED_SIZE = {
    _UINT8: (1, "<B"), _INT8: (1, "<b"), _UINT16: (2, "<H"), _INT16: (2, "<h"),
    _UINT32: (4, "<I"), _INT32: (4, "<i"), _FLOAT32: (4, "<f"), _BOOL: (1, "<?"),
    _UINT64: (8, "<Q"), _INT64: (8, "<q"), _FLOAT64: (8, "<d"),
}

# gguf.h 中 llama_ftype 的常用取值
FILE_TYPE_NAMES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 4: "Q4_1 (部分 F16)", 5: "Q4_2",
    6: "Q4_3", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1", 10: "Q2_K", 11: "Q3_K_S",
    12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q4_K_L",
    17: "Q5_K_S", 18: "Q5_K_M", 19: "Q5_K_L", 20: "Q6_K", 21: "Q8_K",
    22: "IQ2_XXS", 23: "IQ2_XS", 24: "IQ3_XXS", 25: "IQ1_S", 26: "IQ4_NL",
    27: "IQ3_S", 28: "IQ2_S", 29: "IQ4_XS", 30: "IQ1_M", 31: "BF16",
}

_EXACT_KEYS = {
    "general.architecture", "general.name", "general.basename",
    "general.file_type", "general.parameter_count", "general.quantization_version",
    "general.size_label", "tokenizer.chat_template",
}
_SUFFIX_KEYS = (
    ".context_length", ".block_count", ".embedding_length",
    ".feed_forward_length", ".expert_count", ".vocab_size",
)


class GGUFError(Exception):
    """文件不是有效 GGUF，或元数据超出安全上限。"""


class _Reader:
    def __init__(self, handle) -> None:
        self._handle = handle
        self.offset = 0

    def take(self, count: int) -> bytes:
        if count < 0 or count > MAX_HEADER_BYTES or self.offset + count > MAX_HEADER_BYTES:
            raise GGUFError("元数据段超过安全上限")
        data = self._handle.read(count)
        if len(data) != count:
            raise GGUFError("文件在元数据段被截断")
        self.offset += count
        return data

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def string(self, limit: int = MAX_STRING_CHARS) -> str:
        length = self.u64()
        if length > limit:
            raise GGUFError("字符串长度超过安全上限")
        return self.take(length).decode("utf-8", errors="replace")


def _wanted(key: str) -> bool:
    return key in _EXACT_KEYS or any(key.endswith(suffix) for suffix in _SUFFIX_KEYS)


def _read_value(reader: _Reader, vtype: int, depth: int = 0) -> Any:
    if depth > 4:
        raise GGUFError("元数据嵌套过深")
    if vtype == _ARRAY:
        element_type = reader.u32()
        count = reader.u64()
        if count > MAX_ARRAY_ITEMS:
            raise GGUFError("数组元素过多")
        return [_read_value(reader, element_type, depth + 1) for _ in range(count)]
    if vtype == _STRING:
        return reader.string()
    if vtype in _FIXED_SIZE:
        size, fmt = _FIXED_SIZE[vtype]
        return struct.unpack(fmt, reader.take(size))[0]
    raise GGUFError(f"未知元数据值类型 {vtype}")


def _skip_value(reader: _Reader, vtype: int, depth: int = 0) -> None:
    """精确定位到下一个 KV，避免把 tokenizer 词表等大数组读进内存。"""
    if depth > 4:
        raise GGUFError("元数据嵌套过深")
    if vtype == _ARRAY:
        element_type = reader.u32()
        count = reader.u64()
        if count > MAX_SKIP_ITEMS:
            raise GGUFError("数组元素过多")
        for _ in range(count):
            _skip_value(reader, element_type, depth + 1)
        return
    if vtype == _STRING:
        length = reader.u64()
        if length > MAX_STRING_CHARS * 64:
            raise GGUFError("字符串长度超过安全上限")
        reader.take(length)
        return
    if vtype in _FIXED_SIZE:
        reader.take(_FIXED_SIZE[vtype][0])
        return
    raise GGUFError(f"未知元数据值类型 {vtype}")


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    return 0


@dataclass(frozen=True)
class ModelInfo:
    path: str
    name: str
    architecture: str
    quantization: str
    parameter_count: int
    context_length: int
    size_bytes: int
    chat_template: bool
    details: tuple[tuple[str, str], ...]

    @property
    def filename(self) -> str:
        return os.path.basename(self.path)

    @property
    def parameter_label(self) -> str:
        count = self.parameter_count
        if count >= 1_000_000_000:
            return f"{count / 1_000_000_000:.1f}B"
        if count >= 1_000_000:
            return f"{count / 1_000_000:.0f}M"
        return f"{count:,}" if count else "—"

    @property
    def size_label(self) -> str:
        return f"{self.size_bytes / (1024 ** 3):.2f} GB"

    @property
    def context_label(self) -> str:
        if not self.context_length:
            return "—"
        return f"{self.context_length / 1024:.0f}K" if self.context_length >= 1024 else str(self.context_length)

    def summary(self) -> str:
        parts = [self.filename]
        if self.parameter_count:
            parts.append(self.parameter_label)
        if self.quantization and self.quantization != "—":
            parts.append(self.quantization)
        if self.context_length:
            parts.append(f"ctx {self.context_label}")
        parts.append(self.size_label)
        return " · ".join(parts)

    def recommend(self) -> tuple[dict[str, Any], str]:
        """给出基于模型元数据的保守建议，只返回有确定依据的参数。"""
        if self.context_length:
            ctx = max(2048, min(self.context_length, 16384))
        else:
            ctx = 8192
        values: dict[str, Any] = {"ctx_size": ctx}
        gb = self.size_bytes / (1024 ** 3)
        if gb >= 20:
            vram = "建议 24 GB 以上显存再尝试全层卸载；否则把「GPU 卸载层数」设为 0 走纯 CPU"
        elif gb >= 8:
            vram = "建议 12 GB 以上显存可尝试全层卸载；显存不足请降低「GPU 卸载层数」"
        elif gb >= 4:
            vram = "8 GB 显存通常可全层卸载；也可降低上下文进一步省显存"
        else:
            vram = "体积较小，多数独显可全层卸载"
        hint = (f"上下文按模型上限收敛到 {ctx:,} tokens（避免超出训练长度或白白占用 KV 缓存）。"
                f"{vram}。GPU 层数与显存强相关，未做自动猜测，请按实际情况调整。")
        return values, hint


def read_metadata(path: str) -> ModelInfo:
    """解析 GGUF 头部；失败抛出 GGUFError。"""
    if not path or not os.path.isfile(path):
        raise GGUFError("模型文件不存在")
    try:
        size = os.path.getsize(path)
    except OSError as error:
        raise GGUFError(f"无法读取文件：{error}") from error

    try:
        with open(path, "rb") as handle:
            reader = _Reader(handle)
            if reader.take(4) != GGUF_MAGIC:
                raise GGUFError("文件头不是 GGUF 标识")
            version = reader.u32()
            if version >= 2:
                n_tensors, n_kv = reader.u64(), reader.u64()
            else:
                n_tensors, n_kv = reader.u32(), reader.u32()
            if n_kv > MAX_KV or n_tensors > MAX_TENSORS:
                raise GGUFError("元数据条目数量异常")

            metadata: dict[str, Any] = {}
            keys: list[str] = []
            for _ in range(n_kv):
                key = reader.string(MAX_KEY_CHARS)
                keys.append(key)
                vtype = reader.u32()
                if _wanted(key):
                    metadata[key] = _read_value(reader, vtype)
                else:
                    _skip_value(reader, vtype)

            # 参数量：优先读官方字段，否则按 tensor 维度精确求和
            parameter_count = _as_int(metadata.get("general.parameter_count"))
            if not parameter_count:
                for _ in range(n_tensors):
                    reader.string(MAX_KEY_CHARS)
                    n_dims = reader.u32()
                    if n_dims > MAX_DIMS:
                        raise GGUFError("张量维度异常")
                    elements = 1
                    for _ in range(n_dims):
                        elements *= reader.u64()
                    reader.u32()  # dtype
                    reader.u64()  # offset
                    parameter_count += elements
    except (OSError, struct.error, UnicodeError, OverflowError) as error:
        raise GGUFError(f"读取元数据失败：{error}") from error

    architecture = str(metadata.get("general.architecture") or "—")
    name = str(metadata.get("general.name") or metadata.get("general.basename") or os.path.basename(path))
    file_type = _as_int(metadata.get("general.file_type"))
    quantization = FILE_TYPE_NAMES.get(file_type, f"类型 {file_type}" if file_type else "—")
    context_length = 0
    for key, value in metadata.items():
        if key.endswith(".context_length"):
            context_length = max(context_length, _as_int(value))
    chat_template = bool(metadata.get("tokenizer.chat_template")) or any(
        key.startswith("tokenizer.chat_template") for key in keys
    )

    wanted_details = (
        ("架构", architecture), ("名称", name), ("量化", quantization),
        ("参数量", f"{parameter_count:,}" if parameter_count else "—"),
        ("训练上下文", f"{context_length:,}" if context_length else "—"),
        ("文件大小", f"{size / (1024 ** 3):.2f} GB"),
        ("Chat 模板", "内置" if chat_template else "未内置"),
    )
    extra = tuple(
        (key, str(value)[:120])
        for key, value in sorted(metadata.items())
        if key.endswith((".block_count", ".embedding_length", ".expert_count", ".vocab_size"))
        and isinstance(value, (int, float)) and not isinstance(value, bool)
    )
    return ModelInfo(
        path=path, name=name[:120], architecture=architecture[:60],
        quantization=quantization, parameter_count=parameter_count,
        context_length=context_length, size_bytes=size,
        chat_template=chat_template, details=wanted_details + extra[:4],
    )


def scan_models(directories: list[str], limit: int = MAX_SCAN_FILES) -> list[ModelInfo]:
    """扫描目录（含一层子目录）里的 .gguf，返回可解析的模型信息。"""
    found: list[str] = []
    seen: set[str] = set()
    for directory in directories:
        if not directory or not os.path.isdir(directory):
            continue
        try:
            with os.scandir(directory) as entries:
                top = list(entries)
        except OSError:
            continue
        for entry in top:
            if len(found) >= limit:
                break
            try:
                if entry.is_file() and entry.name.lower().endswith(".gguf"):
                    _add(found, seen, entry.path)
                elif entry.is_dir() and MAX_SCAN_DEPTH >= 1:
                    with os.scandir(entry.path) as children:
                        for child in children:
                            if len(found) >= limit:
                                break
                            if child.is_file() and child.name.lower().endswith(".gguf"):
                                _add(found, seen, child.path)
            except OSError:
                continue
        if len(found) >= limit:
            break

    result: list[ModelInfo] = []
    for path in found:
        try:
            result.append(read_metadata(path))
        except GGUFError:
            continue  # 损坏文件不进列表，也不中断扫描
    return result


def _add(found: list[str], seen: set[str], path: str) -> None:
    normalized = os.path.normcase(os.path.abspath(path))
    if normalized not in seen:
        seen.add(normalized)
        found.append(path)
