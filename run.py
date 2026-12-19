# -*- coding: utf-8 -*-
"""平台启动入口：依赖自检 → 初始化存储 → 启动 HTTP 服务 → 打开浏览器。

用法：
  python run.py                 # 默认 127.0.0.1:8848
  python run.py --port 9000     # 指定端口
  python run.py --no-browser    # 不自动打开浏览器
"""

import argparse
import os
import sys
import threading
import time
import webbrowser

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from config import APP_NAME, BUILD, CFG, HOST, LLM_MODEL, PG_DSN, PORT, VERSION  # noqa: E402


def _check_environment():
    checks = []
    try:
        import pymupdf  # noqa: F401
        checks.append(("PDF 解析/导出", "PyMuPDF 可用"))
    except ImportError:
        try:
            import fitz  # noqa: F401
            checks.append(("PDF 解析/导出", "PyMuPDF 可用"))
        except ImportError:
            checks.append(("PDF 解析/导出", "未安装 PyMuPDF，PDF 上传/导出不可用"))
    try:
        import openpyxl  # noqa: F401
        checks.append(("Excel 导出", "openpyxl 可用（带样式）"))
    except ImportError:
        checks.append(("Excel 导出", "使用内置 OOXML 写入器（无样式）"))
    try:
        import psycopg2  # noqa: F401
        checks.append(("PostgreSQL 适配", "psycopg2 可用" if PG_DSN else "psycopg2 可用（未配置 DSN，使用 SQLite）"))
    except ImportError:
        checks.append(("PostgreSQL 适配", "未安装 psycopg2，仅支持 SQLite"))
    checks.append(("推理接入", "vLLM：" + LLM_MODEL if CFG.llm_mode == "vllm" else "本地确定性引擎（未配置 LLM_BASE_URL）"))
    return checks


def main():
    parser = argparse.ArgumentParser(description="%s 启动入口" % APP_NAME)
    parser.add_argument("--port", type=int, default=PORT, help="监听端口")
    parser.add_argument("--host", default=HOST, help="监听地址")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    print("=" * 64)
    print(" %s  v%s（%s）" % (APP_NAME, VERSION, BUILD))
    print("=" * 64)
    for name, status in _check_environment():
        print(" [依赖] %-18s %s" % (name, status))
    print("-" * 64)

    from app.server import create_server
    server = create_server(port=args.port)
    url = "http://%s:%d" % (args.host if args.host != "0.0.0.0" else "127.0.0.1", server.server_address[1])
    print(" 服务地址：%s" % url)
    print(" 存储后端：%s" % ("PostgreSQL" if PG_DSN else "SQLite"))
    print(" 推理模式：%s" % ("vLLM / " + LLM_MODEL if CFG.llm_mode == "vllm" else "本地确定性引擎"))
    print(" 按 Ctrl+C 停止服务")
    print("=" * 64)

    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(0.8), webbrowser.open(url)), daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务……")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
