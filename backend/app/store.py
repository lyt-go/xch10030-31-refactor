"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            # 通用键值台账：持久化修复证据交接等跨模块快照，独立于模块记录表。
            db.execute(
                "CREATE TABLE IF NOT EXISTS kv_store (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    # ── 通用键值台账（修复证据交接等跨模块快照）──────────────────────

    def kv_get(self, key: str):
        """读取一个台账值；处于写事务中时复用事务连接，保证与模块写入同一轮可见。"""
        active = self.active.get()
        if active:
            db, _module, _records = active
            row = db.execute("SELECT value FROM kv_store WHERE key=?", (key,)).fetchone()
        else:
            with closing(self.connect()) as db:
                row = db.execute("SELECT value FROM kv_store WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def kv_put(self, key: str, value) -> None:
        """写入一个台账值；仅允许在 edit 事务中调用，随模块事务一起提交或回滚。"""
        active = self.active.get()
        if active is None:
            raise RuntimeError("kv_put 必须在 store.edit 事务内调用")
        db, _module, _records = active
        db.execute(
            "INSERT INTO kv_store(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def kv_list(self, prefix: str) -> list:
        """按 key 前缀列出台账值，按 key 排序。"""
        active = self.active.get()
        if active:
            db, _module, _records = active
            rows = db.execute(
                "SELECT value FROM kv_store WHERE key LIKE ? ORDER BY key",
                (prefix.replace("\\", "\\\\").replace("%", "\\%") + "%",),
            ).fetchall()
        else:
            with closing(self.connect()) as db:
                rows = db.execute(
                    "SELECT value FROM kv_store WHERE key LIKE ? ORDER BY key",
                    (prefix.replace("\\", "\\\\").replace("%", "\\%") + "%",),
                ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def kv_next_seq(self, prefix: str) -> int:
        """在事务内分配台账自增序号（基于当前已持久化的同前缀 key 计数）。"""
        active = self.active.get()
        if active is None:
            raise RuntimeError("kv_next_seq 必须在 store.edit 事务内调用")
        db, _module, _records = active
        count = db.execute(
            "SELECT COUNT(*) FROM kv_store WHERE key LIKE ?",
            (prefix.replace("\\", "\\\\").replace("%", "\\%") + "%",),
        ).fetchone()[0]
        return count + 1

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
