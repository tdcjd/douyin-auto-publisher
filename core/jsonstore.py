# -*- coding: utf-8 -*-
"""
统一的 JSON 文件读写 —— 原子写 + 读失败兜底。

为什么要这个：项目里一堆 data/*.json（accounts / settings / faq / links /
templates / media_tags ...），原来都是直接 write_text 覆盖。并行发布时
多个任务同时改，或者写到一半断电/崩溃，就可能留下半个文件，下次读直接炸。

做法：先写同目录的临时文件，再 os.replace 原子替换。
Windows 上 os.replace 对同盘同目录是原子的 —— 要么是旧内容，要么是新内容，
不会出现"写了一半"的文件。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

# 同一进程内的写锁（多线程/多任务同时写同一个文件时排队）
_LOCKS: Dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def lock_for(path) -> threading.RLock:
    key = str(path)
    with _LOCKS_GUARD:
        if key not in _LOCKS:
            _LOCKS[key] = threading.RLock()
        return _LOCKS[key]


def write_json(path, data: Any, indent: int = 2, backup: bool = False) -> bool:
    """原子写 JSON。返回是否成功。"""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        return False

    with lock_for(path):
        tmp = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                            dir=str(path.parent))
            tmp = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=indent)
                fh.flush()
                try:
                    os.fsync(fh.fileno())        # 落到磁盘再替换
                except Exception:
                    pass
            if backup and path.is_file():
                # 2026-11-15：滚动保留 3 份备份（.bak 最新，.bak.1/.bak.2 更旧）
                try:
                    _base = path.with_suffix(path.suffix + ".bak")
                    _oldest = path.with_suffix(path.suffix + ".bak.2")
                    if _oldest.is_file():
                        try:
                            _oldest.unlink()
                        except Exception:
                            pass
                    _b1 = path.with_suffix(path.suffix + ".bak.1")
                    if _b1.is_file():
                        try:
                            _b1.rename(_oldest)
                        except Exception:
                            pass
                    if _base.is_file():
                        try:
                            _base.rename(_b1)
                        except Exception:
                            pass
                    shutil.copy2(path, _base)
                except Exception:
                    pass
            os.replace(str(tmp), str(path))       # 原子替换
            return True
        except Exception:
            if tmp is not None:
                try:
                    tmp.unlink()
                except Exception:
                    pass
            return False


def read_json(path, default: Any = None, repair: bool = True) -> Any:
    """
    读 JSON。文件坏了（半个文件 / 空文件）时：
      repair=True -> 尝试从 .bak 恢复；实在不行返回 default 并把坏文件改名留证
    """
    path = Path(path)
    if not path.is_file():
        return default
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            raise ValueError("空文件")
        return json.loads(raw)
    except Exception:
        if not repair:
            return default
        bak = path.with_suffix(path.suffix + ".bak")
        if bak.is_file():
            try:
                data = json.loads(bak.read_text(encoding="utf-8"))
                write_json(path, data)
                return data
            except Exception:
                pass
        try:
            path.replace(path.with_suffix(path.suffix + ".broken_%d" % int(time.time())))
        except Exception:
            pass
        return default


def update_json(path, mutate: Callable[[Any], Any], default: Any = None) -> Any:
    """
    读-改-写 一气呵成（加锁），避免并行任务丢更新。

    mutate 收到当前数据，返回新数据。
    """
    path = Path(path)
    with lock_for(path):
        cur = read_json(path, default)
        new = mutate(cur)
        write_json(path, new)
        return new
