"""上游 XML 的安全解析入口。

数据源返回的 XML 属于不可信输入。stdlib 的 ElementTree 不解析外部实体，
但会接受内部实体声明，攻击者（或上游被篡改）可以用实体递归把内存吃光
（billion laughs / 实体膨胀）。这里统一做两道闸：

  1. 响应体大小上限（默认 8 MiB，arXiv/OpenAIRE 单页结果远小于此）；
  2. 出现 `<!DOCTYPE` / `<!ENTITY` 直接拒绝——这两个声明对我们的数据结构
     毫无必要，拒掉即消除实体注入面。

需要更强保证时可安装 defusedxml，本模块会自动优先使用。
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

MAX_XML_BYTES = 8 * 1024 * 1024

try:  # pragma: no cover - 有 defusedxml 时走更严格的实现
    from defusedxml import ElementTree as _SafeET  # type: ignore
except Exception:  # pragma: no cover
    _SafeET = None


class UnsafeXmlError(ValueError):
    """上游返回的 XML 超出安全边界。"""


def response_bytes(response) -> bytes:
    """取响应体的原始字节；兼容只提供 text 的轻量响应对象（测试/代理）。"""
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    text = getattr(response, "text", "") or ""
    return text.encode("utf-8", "replace")


def parse_xml(content: bytes, max_bytes: int = MAX_XML_BYTES):
    """把上游响应体解析成 Element，拒绝超限与带 DTD 的文档。"""
    if len(content) > max_bytes:
        raise UnsafeXmlError(f"XML 响应体过大：{len(content)} 字节")
    # 必须扫全文：只查前 4 KB 时，`<!-- 5 KB 注释 --><!DOCTYPE ...>` 这类
    # 前置填充可以直接绕过（实测绕过成功后实体被展开）。小写化后再查，
    # 同时覆盖 `<!doctype` 与 `<!DOCTYPE` 两种写法。
    lowered = content.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise UnsafeXmlError("XML 含 DTD/实体声明，已拒绝解析")
    if _SafeET is not None:  # pragma: no cover
        return _SafeET.fromstring(content)
    # 已拒绝带 DTD/实体声明的文档并限制体积，等价于 defusedxml 的主要防线
    return ET.fromstring(content)  # noqa: S314
