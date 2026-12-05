"""测试隔离：在导入应用之前把 SQLite 指到临时文件，避免污染运行库。"""
import os
import tempfile

_tmp_dir = tempfile.mkdtemp(prefix="workbench-test-")
os.environ.setdefault("WORKBENCH_DB", os.path.join(_tmp_dir, "test-workbench.sqlite3"))

import pytest  # noqa: E402

from app.migration import migration_service  # noqa: E402
from app.seed import SEED_ROWS  # noqa: E402
from app.store import store  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_workbench():
    """每个用例恢复种子数据并清空迁移附属表，保证相互独立。"""
    for module, rows in SEED_ROWS.items():
        store.replace_rows(module, [dict(row) for row in rows])
    migration_service.reset_for_test()
    yield
