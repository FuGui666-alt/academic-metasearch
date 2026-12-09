"""校园网内资源访问（知网 CNKI 等）。

本包只做「单次、单页、由用户显式触发」的访问，不做批量采集。
边界与理由见 cnki.py 文件头。
"""
from __future__ import annotations

__all__ = ["cnki"]
