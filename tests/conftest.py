"""Pytest 会话全局隔离：在模块加载阶段即重定向 checkpoint 数据库，避免污染 Git 跟踪的 data/checkpoints.db。"""

from __future__ import annotations

import atexit
import os
from pathlib import Path
import shutil
import tempfile

_DEFAULT_CKPT = Path("data/checkpoints.db").resolve()
_configured = os.environ.get("PHM_CHECKPOINT_DB", "").strip()
if not _configured or Path(_configured).resolve() == _DEFAULT_CKPT:
    _TMP_CKPT_DIR = tempfile.mkdtemp(prefix="phm-pytest-ckpt-")
    os.environ["PHM_CHECKPOINT_DB"] = str(Path(_TMP_CKPT_DIR) / "checkpoints.db")
    atexit.register(shutil.rmtree, _TMP_CKPT_DIR, True)
