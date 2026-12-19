# -*- coding: utf-8 -*-
"""测试公共初始化：在导入业务模块前指定独立测试数据库。"""

import atexit
import os
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TEST_DB = os.path.join(tempfile.gettempdir(), "compliance_test_%s.db" % os.getpid())
os.environ["COMPLIANCE_DB"] = TEST_DB
os.environ.pop("COMPLIANCE_PG_DSN", None)
os.environ["LOCAL_ENGINE_LATENCY"] = "0"


def _cleanup():
    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


atexit.register(_cleanup)


def context(tenant_id="TENANT-A", user_id="tester"):
    from app.security import RequestContext
    return RequestContext(tenant_id, tenant_id, user_id, "127.0.0.1", False)
