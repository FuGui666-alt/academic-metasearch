"""Isolated Windows regression tests; no real socket inspection or process stopping."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "tools/stop_server.ps1"
PS = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(os.name != "nt" or not PS, reason="Windows required")


def env(port=None):
    value = os.environ.copy()
    value.pop("METASEARCH_PORT", None)
    if port is not None:
        value["METASEARCH_PORT"] = port
    return value


def execute(script, cwd, port=None):
    return subprocess.run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-ProjectRoot", str(cwd)], cwd=cwd, env=env(port), capture_output=True, text=True, errors="replace", timeout=20, check=False)


@pytest.mark.parametrize("port,expected", [(None, "8000"), ("8001", "8001"), ("23456", "23456"), ("65535", "65535"), ("0", None), ("65536", None), ("-1", None), ("abc", None), ("8001 ", None), (" 8001", None), ("8001" + chr(10), None)])
def test_port_validation(tmp_path, port, expected):
    script = tmp_path / "validate.ps1"
    source = HELPER.read_text(encoding="utf-8-sig").replace("# Main", "$ValidateOnly = $true" + chr(10) + "# Main")
    script.write_text(source, encoding="utf-8-sig")
    result = execute(script, tmp_path, port)
    assert result.returncode == (0 if expected is not None else 1), result.stderr
    assert expected in result.stdout if expected is not None else "METASEARCH_PORT" in result.stderr


@pytest.mark.parametrize("mode,success", [("own", True), ("options", True), ("portable", True), ("other", False), ("relative", False), ("module", False), ("other_script", False), ("missing", False), ("mixed", False), ("changed", False), ("query_error", False), ("stop_error", False), ("empty", True), ("other_port", True), ("duplicate", True), ("drive_relative", False), ("root_relative", False), ("exe_drive_relative", False), ("exe_root_relative", False), ("forward_absolute", True)])
def test_mocked_process_guard(tmp_path, mode, success):
    p = {"ProcessId": 31415, "CreationDate": "original", "ExecutablePath": str(tmp_path / "python.exe"), "CommandLine": f'python "{tmp_path / "run.py"}"'}
    if mode == "options":
        p["CommandLine"] = f'python -B -u "{tmp_path / "run.py"}" --dev'
    elif mode == "portable":
        p["ExecutablePath"] = str(tmp_path / "dist/学术元搜索/学术元搜索.exe")
    elif mode == "other":
        p["ExecutablePath"] = str(tmp_path / "Rte.exe")
    elif mode == "relative":
        p["CommandLine"] = "python run.py"
    elif mode == "drive_relative":
        p["CommandLine"] = f'python "{tmp_path.drive}run.py"'
    elif mode == "root_relative":
        p["CommandLine"] = f'python "{str(tmp_path / "run.py")[2:]}"'
    elif mode == "exe_drive_relative":
        p["ExecutablePath"] = tmp_path.drive + "python.exe"
    elif mode == "exe_root_relative":
        p["ExecutablePath"] = str(tmp_path / "python.exe")[2:]
    elif mode == "forward_absolute":
        p["ExecutablePath"] = (tmp_path / "python.exe").as_posix()
        p["CommandLine"] = f'python "{(tmp_path / "run.py").as_posix()}"'
    elif mode == "module":
        p["CommandLine"] = "python -m app.main"
    elif mode == "other_script":
        p["CommandLine"] = f'python "{tmp_path / "other.py"}" "{tmp_path / "run.py"}"'
    elif mode == "missing":
        p["ExecutablePath"] = None
    processes = [p]
    sockets = [{"LocalPort": 23456, "OwningProcess": 31415}]
    if mode == "empty":
        sockets = []
    elif mode == "other_port":
        sockets[0]["LocalPort"] = 8001
    elif mode == "duplicate":
        sockets.append(dict(sockets[0]))
    elif mode == "mixed":
        processes.append(dict(p, ProcessId=31416, ExecutablePath=str(tmp_path / "Rte.exe")))
        sockets.append({"LocalPort": 23456, "OwningProcess": 31416})
    fixture = json.dumps({"processes": processes, "sockets": sockets}, ensure_ascii=False)
    quote = lambda x: chr(39) + str(x).replace(chr(39), chr(39) * 2) + chr(39)
    stopped = tmp_path / "stopped.txt"
    mocks = ["$fixture = " + quote(fixture) + " | ConvertFrom-Json", "$script:calls = 0",
        "function Get-NetTCPConnection { param($State, $ErrorAction)",
        ('throw "query denied"' if mode == "query_error" else "$fixture.sockets"), "}",
        "function Get-CimInstance { param($ClassName, $Filter, $ErrorAction)", "$script:calls++",
        "$wanted = [int]($Filter -replace '[^0-9]', '')",
        "$p = @($fixture.processes | Where-Object { $_.ProcessId -eq $wanted }) | Select-Object -First 1",
        "$p = $p | Select-Object *",
        ('if ($script:calls -gt 1) { $p.CreationDate = "changed" }' if mode == "changed" else ""), "$p", "}",
        "function Stop-Process { param($Id, [switch]$Force, $ErrorAction)",
        ('throw "stop denied"' if mode == "stop_error" else "Add-Content -LiteralPath " + quote(stopped) + " -Value $Id"), "}"]
    source = HELPER.read_text(encoding="utf-8-sig")
    source = source.replace('$ErrorActionPreference = "Stop"', '$ErrorActionPreference = "Stop"' + chr(10) + chr(10).join(mocks))
    script = tmp_path / "mock.ps1"
    script.write_text(source, encoding="utf-8-sig")
    result = execute(script, tmp_path, "23456")
    assert result.returncode == (0 if success else 1), result.stderr
    if not success or mode in ("empty", "other_port"):
        assert not stopped.exists()
    else:
        assert stopped.read_text().splitlines() == ["31415"]


@pytest.mark.parametrize("entry", ["stop.bat", "停止.bat"])
@pytest.mark.parametrize("configured,inherited,expected", [(None, None, "8000"), ("8001", None, "8001"), ("23456", None, "23456"), (None, "34567", "34567"), ("8001", "34567", "8001"), ("65536", None, None)])
def test_copied_batch_from_foreign_cwd(tmp_path, entry, configured, inherited, expected):
    root = tmp_path / "copied project"
    (root / "tools").mkdir(parents=True)
    shutil.copyfile(ROOT / entry, root / entry)
    functions = HELPER.read_text(encoding="utf-8-sig").split("# Main", 1)[0]
    stub = chr(10).join([functions, "try {", "$port = Get-ConfiguredPort", "Write-Output ('PORT=' + $port)",
        "Write-Output ('ROOT=' + (Resolve-Path -LiteralPath $ProjectRoot).ProviderPath)",
        "Write-Output ('CWD=' + (Get-Location).Path)", "exit 0", "} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"])
    (root / "tools/stop_server.ps1").write_text(stub, encoding="utf-8-sig")
    if configured is not None:
        (root / ".env.bat").write_text(chr(10).join(["@echo off", "set METASEARCH_PORT=" + configured, ""]), encoding="ascii")
    result = subprocess.run(["cmd.exe", "/d", "/c", str(root / entry)], cwd=tmp_path, env=env(inherited), capture_output=True, text=True, errors="replace", timeout=20, check=False)
    assert result.returncode == (0 if expected else 1), result.stderr
    if expected:
        assert "PORT=" + expected in result.stdout
        assert "ROOT=" + str(root) in result.stdout
        assert "CWD=" + str(root) in result.stdout
    else:
        assert "METASEARCH_PORT" in result.stderr


def test_identical_entries_and_powershell_ascii():
    assert (ROOT / "stop.bat").read_bytes() == (ROOT / "停止.bat").read_bytes()
    assert HELPER.read_bytes().isascii()


@pytest.mark.parametrize("path,expected", [("C:/project/run.py", True), ("C:" + chr(92) + "project" + chr(92) + "run.py", True), ("//server/share/run.py", True), (chr(92) * 2 + "server" + chr(92) + "share" + chr(92) + "run.py", True), ("C:run.py", False), ("/project/run.py", False), (chr(92) + "project" + chr(92) + "run.py", False), ("//server", False), ("//server/", False), ("run.py", False)])
def test_fully_qualified_path_forms(tmp_path, path, expected):
    functions = HELPER.read_text(encoding="utf-8-sig").split("# Main", 1)[0]
    literal = chr(39) + path.replace(chr(39), chr(39) * 2) + chr(39)
    script = tmp_path / "path-validation.ps1"
    script.write_text(functions + chr(10) + "Write-Output (Test-FullyQualifiedPath " + literal + ")", encoding="utf-8-sig")
    result = execute(script, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(expected)
