"""全局测试隔离：证据包与检索历史只允许写进临时目录。

背景：证据包功能（runs.save_run）在真实 Aggregator.search / search_stream
里落盘。早于该功能编写的测试（test_round5、test_review_fixes 等）直接调用
真实检索路径，若不隔离会把夹具数据（q/library/fake 源）写进用户真实的
data/runs，污染 /api/runs 清单。这里用 autouse 夹具统一兜底，单个测试文件
仍可用自己的夹具覆盖同一路径。
"""
import pytest

from app import history, runs


@pytest.fixture(autouse=True)
def _isolate_local_data(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(history, "DATA_DIR", tmp_path)
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "history.json")