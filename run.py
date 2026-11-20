"""启动学术元搜索服务。

脚本模式（源码运行）：
    python run.py            生产模式：单进程、无热重载
    python run.py --dev      开发模式：uvicorn reloader 双进程热重载
                             （任何 .py 改动自动重启，缓存与 SSE 会断）
    set METASEARCH_DEV=1     与 --dev 等价
    set METASEARCH_PORT=8001 自定义端口（默认 8000；被其他软件占用时用它）
    set METASEARCH_HOST=...  自定义监听地址（默认 127.0.0.1）

便携模式（PyInstaller 打包的 exe，sys.frozen=True）：
    双击 学术元搜索.exe → 启动服务并自动打开浏览器。
"""
import os
import sys
import threading
import webbrowser

import uvicorn

if __name__ == "__main__":
    frozen = getattr(sys, "frozen", False)
    dev = (not frozen) and (
        "--dev" in sys.argv
        or os.environ.get("METASEARCH_DEV", "").strip() not in ("", "0")
    )
    host = os.environ.get("METASEARCH_HOST", "127.0.0.1") or "127.0.0.1"
    try:
        port = int(os.environ.get("METASEARCH_PORT", "8000") or "8000")
    except ValueError:
        print("[ERROR] METASEARCH_PORT 必须是数字，例如 8001")
        sys.exit(1)
    if not (1 <= port <= 65535):
        print("[ERROR] METASEARCH_PORT 必须在 1-65535 之间")
        sys.exit(1)
    url = f"http://{host}:{port}"
    if frozen:
        # 便携版：直接引入 app 对象（避免依赖冻结环境里的字符串导入），
        # 启动后自动打开浏览器
        from app.main import app

        threading.Timer(
            2.0, lambda: webbrowser.open(url)
        ).start()
        uvicorn.run(app, host=host, port=port, log_level="info")
    else:
        uvicorn.run(
            "app.main:app",
            host=host,
            port=port,
            reload=dev,
        )
