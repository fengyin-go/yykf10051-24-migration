"""桩号格式迁移服务：v1 自由文本分批迁移到 v2 按米位置，支持切换、回滚与重迁移。

设计要点（对应迁移纪律）：
- 分批上线：``migrate_batch`` 每批只处理指定数量的未迁移路段，阶段停留在
  ``in_progress``，旧部署（原桩号字段、旧评级）全程可查可用；
- 不丢原文：路段保留 ``原始起点桩号/原始终点桩号``，评级保留 ``原始路段编号``
  与原标签快照，业务编号永不改写；
- 临牌不伪装：无法判定距离的临牌米值为 ``NULL`` 并挂 ``待核``，绝不写 0；
- 可退回：``cutover`` 前对路段/评级整模块快照，``rollback`` 原样恢复；
  确认回执与迁移日志独立成表，回滚不清除；
- 重迁移幂等：解析结果确定性，重跑只刷新映射与 v2 字段，不产生重复评级；
- 同业务编号唯一有效评级：评级确认时校验同一路段只允许一份非撤回评级。
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime
from typing import Any

from app.stake import CONFIRMED, PENDING, parse_stake
from app.store import store

SEGMENT_MODULE = "segment"
GRADE_MODULE = "grade"

PHASE_IDLE = "idle"
PHASE_IN_PROGRESS = "in_progress"
PHASE_CUT_OVER = "cut_over"
PHASE_ROLLED_BACK = "rolled_back"
PHASE_REMIGRATED = "remigrated"

ENDPOINTS = [("起点桩号", "起点"), ("终点桩号", "终点")]


class MigrationService:
    def __init__(self) -> None:
        self._ensure_tables()

    # ------------------------------------------------------------------ 基础
    def _connect(self):
        return store.connect()

    def _now(self) -> str:
        return datetime.now().isoformat(timespec="seconds")

    def _ensure_tables(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS migration_state ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), phase TEXT NOT NULL, "
                "updated_at TEXT NOT NULL)"
            )
            db.execute(
                "INSERT OR IGNORE INTO migration_state VALUES (?, ?, ?)",
                (1, PHASE_IDLE, self._now()),
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS stake_mapping ("
                "segment_id INTEGER NOT NULL, endpoint TEXT NOT NULL, "
                "input_text TEXT NOT NULL, status TEXT NOT NULL, "
                "format_version TEXT NOT NULL, meter INTEGER, "
                "kilometer INTEGER, offset INTEGER, canonical_text TEXT, "
                "reason TEXT NOT NULL, batch_no INTEGER, updated_at TEXT NOT NULL, "
                "PRIMARY KEY (segment_id, endpoint))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS migration_journal ("
                "journal_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "batch_no INTEGER, action TEXT NOT NULL, "
                "phase_from TEXT, phase_to TEXT, summary TEXT NOT NULL, "
                "created_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS migration_snapshot ("
                "snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "batch_no INTEGER, module TEXT NOT NULL, records TEXT NOT NULL, "
                "created_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS confirmation_receipt ("
                "receipt_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "module TEXT NOT NULL, entry_id INTEGER NOT NULL, "
                "business_no TEXT NOT NULL, action TEXT NOT NULL, "
                "status TEXT NOT NULL, payload TEXT NOT NULL, "
                "phase TEXT NOT NULL, created_at TEXT NOT NULL)"
            )

    def _get_phase(self, db) -> str:
        row = db.execute("SELECT phase FROM migration_state WHERE id = 1").fetchone()
        return row[0] if row else PHASE_IDLE

    def _set_phase(self, db, phase: str) -> None:
        db.execute(
            "UPDATE migration_state SET phase = ?, updated_at = ? WHERE id = 1",
            (phase, self._now()),
        )

    def _journal(self, db, action: str, phase_from: str, phase_to: str,
                 summary: dict[str, Any], batch_no: int | None = None) -> None:
        import json
        db.execute(
            "INSERT INTO migration_journal "
            "(batch_no, action, phase_from, phase_to, summary, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (batch_no, action, phase_from, phase_to,
             json.dumps(summary, ensure_ascii=False), self._now()),
        )

    def _next_batch_no(self, db) -> int:
        row = db.execute(
            "SELECT COALESCE(MAX(batch_no), 0) + 1 FROM stake_mapping"
        ).fetchone()
        row2 = db.execute(
            "SELECT COALESCE(MAX(batch_no), 0) + 1 FROM migration_snapshot"
        ).fetchone()
        return max(row[0], row2[0], 1)

    # ------------------------------------------------------------------ 查询
    def phase(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT phase, updated_at FROM migration_state WHERE id = 1"
            ).fetchone()
        return {"phase": row[0], "updated_at": row[1]}

    def mappings(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT segment_id, endpoint, input_text, status, format_version, "
                "meter, kilometer, offset, canonical_text, reason, batch_no, updated_at "
                "FROM stake_mapping ORDER BY segment_id, endpoint"
            ).fetchall()
        keys = ["segment_id", "endpoint", "input_text", "status", "format_version",
                "meter", "kilometer", "offset", "canonical_text", "reason",
                "batch_no", "updated_at"]
        return [dict(zip(keys, row)) for row in rows]

    def journal(self) -> list[dict[str, Any]]:
        import json
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT journal_id, batch_no, action, phase_from, phase_to, "
                "summary, created_at FROM migration_journal ORDER BY journal_id"
            ).fetchall()
        result = []
        for row in rows:
            result.append({
                "journal_id": row[0], "batch_no": row[1], "action": row[2],
                "phase_from": row[3], "phase_to": row[4],
                "summary": json.loads(row[5]), "created_at": row[6],
            })
        return result

    # ---------------------------------------------------------- 批次迁移核心
    def _pending_segment_ids(self, segments: list[dict[str, Any]],
                             mapped_keys: set[tuple[int, str]]) -> list[int]:
        pending = []
        for seg in segments:
            seg_id = int(seg["id"])
            keys = {(seg_id, ep) for _, ep in ENDPOINTS}
            # 任一桩号端尚未建立核定/待核映射，即需要迁移（重迁移时全部重算）。
            if not keys.issubset(mapped_keys):
                pending.append(seg_id)
        return pending

    def migrate_batch(self, batch_size: int = 100,
                      *, allow_remigrate: bool = False) -> dict[str, Any]:
        if batch_size <= 0:
            return {"ok": False, "message": "批次大小必须为正整数"}
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            phase = self._get_phase(db)
            allowed = (PHASE_IDLE, PHASE_IN_PROGRESS)
            if allow_remigrate:
                # 首批从回滚态进入，后续批次停留在重迁移态。
                allowed = (PHASE_ROLLED_BACK, PHASE_REMIGRATED)
            if phase not in allowed:
                db.rollback()
                return {"ok": False,
                        "message": f"当前阶段 {phase} 不允许执行批次迁移"}

            segments = store.read(db, SEGMENT_MODULE)
            grades = store.read(db, GRADE_MODULE)
            mapped = {
                (r[0], r[1]) for r in db.execute(
                    "SELECT segment_id, endpoint FROM stake_mapping")
            }
            targets = self._pending_segment_ids(segments, mapped)
            chosen = [sid for sid in targets[:batch_size]]
            chosen_set = set(chosen)
            batch_no = self._next_batch_no(db)

            processed: list[dict[str, Any]] = []
            confirmed_count = 0
            pending_count = 0
            for seg in segments:
                if int(seg["id"]) not in chosen_set:
                    continue
                item = self._migrate_segment(db, seg, batch_no)
                processed.append(item)
                confirmed_count += item["confirmed_endpoints"]
                pending_count += item["pending_endpoints"]

            # 评级同步：挂上原标签快照与可核定的米值引用，原路段编号不动。
            grade_synced = self._sync_grades(db, segments, grades)
            store.write_rows(db, SEGMENT_MODULE, segments)
            store.write_rows(db, GRADE_MODULE, grades)

            new_phase = PHASE_IN_PROGRESS if not allow_remigrate else PHASE_REMIGRATED
            self._set_phase(db, new_phase)
            summary = {
                "batch_no": batch_no,
                "processed_segments": len(chosen),
                "confirmed_endpoints": confirmed_count,
                "pending_endpoints": pending_count,
                "grades_synced": grade_synced,
                "remaining": max(len(targets) - len(chosen), 0),
            }
            self._journal(db, "remigrate_batch" if allow_remigrate else "migrate_batch",
                          phase, new_phase, summary, batch_no)
        return {"ok": True, "message": f"批次 {batch_no} 迁移完成", **summary,
                "processed": processed}

    def _migrate_segment(self, db, seg: dict[str, Any], batch_no: int) -> dict[str, Any]:
        seg_id = int(seg["id"])
        endpoint_results = []
        for field, endpoint in ENDPOINTS:
            original = seg.get(field)
            resolution = parse_stake(original)
            data = resolution.to_dict()
            # 原桩号首次写入后冻结：重迁移或人工核查补录都不得冲掉首次原文；
            # 回滚快照里缺失该字段时，用当前桩号补齐而不是写入空值。
            original_field = f"原始{field}"
            if original_field not in seg or seg.get(original_field) is None:
                seg[original_field] = "" if original is None else str(original)
            if resolution.status == CONFIRMED:
                seg[f"{endpoint}米值"] = resolution.meter
                seg[f"{endpoint}规范桩号"] = resolution.canonical_text
            else:
                # 待核临牌：米值必须为 None，禁止伪装成 0 米。
                seg[f"{endpoint}米值"] = None
                seg[f"{endpoint}规范桩号"] = None
            db.execute(
                "INSERT INTO stake_mapping ("
                "segment_id, endpoint, input_text, status, format_version, meter, "
                "kilometer, offset, canonical_text, reason, batch_no, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(segment_id, endpoint) DO UPDATE SET "
                "input_text=excluded.input_text, status=excluded.status, "
                "format_version=excluded.format_version, meter=excluded.meter, "
                "kilometer=excluded.kilometer, offset=excluded.offset, "
                "canonical_text=excluded.canonical_text, reason=excluded.reason, "
                "batch_no=excluded.batch_no, updated_at=excluded.updated_at",
                (seg_id, endpoint, data["input_text"], data["status"],
                 data["format_version"], data["meter"], data["kilometer"],
                 data["offset"], data["canonical_text"], data["reason"],
                 batch_no, self._now()),
            )
            endpoint_results.append({"endpoint": endpoint, **data})

        statuses = {item["status"] for item in endpoint_results}
        if statuses == {CONFIRMED}:
            seg["桩号迁移状态"] = "已核定"
            seg["桩号格式版本"] = "v2"
        elif statuses == {PENDING}:
            seg["桩号迁移状态"] = "待核"
            seg["桩号格式版本"] = "v1-pending"
        else:
            seg["桩号迁移状态"] = "部分待核"
            seg["桩号格式版本"] = "v1-pending"
        seg["迁移批次"] = batch_no
        return {
            "segment_id": seg_id,
            "路段编号": seg.get("路段编号"),
            "confirmed_endpoints": sum(1 for x in endpoint_results if x["status"] == CONFIRMED),
            "pending_endpoints": sum(1 for x in endpoint_results if x["status"] == PENDING),
            "endpoints": endpoint_results,
        }

    def _sync_grades(self, db, segments, grades) -> int:
        seg_by_no = {str(seg.get("路段编号")): seg for seg in segments}
        synced = 0
        for grade in grades:
            business_no = str(grade.get("路段编号", ""))
            # 原始路段编号显式留档，保证引用不因转换丢失。
            grade["原始路段编号"] = business_no
            seg = seg_by_no.get(business_no)
            if seg is None:
                grade["桩号引用状态"] = "路段缺失"
                continue
            grade["原始起点标签"] = seg.get("原始起点桩号", seg.get("起点桩号", ""))
            grade["原始终点标签"] = seg.get("原始终点桩号", seg.get("终点桩号", ""))
            grade["关联起点米值"] = seg.get("起点米值")
            grade["关联终点米值"] = seg.get("终点米值")
            if seg.get("起点米值") is not None and seg.get("终点米值") is not None:
                grade["桩号引用状态"] = "已核定"
            else:
                grade["桩号引用状态"] = "待核临牌"
            synced += 1
        return synced

    # ------------------------------------------------------------------ 切换
    def cutover(self) -> dict[str, Any]:
        import json
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            phase = self._get_phase(db)
            # 首次切换在分批迁移后；重迁移后允许再次切换，支持多轮上线/退回。
            if phase not in (PHASE_IN_PROGRESS, PHASE_REMIGRATED):
                db.rollback()
                return {"ok": False,
                        "message": f"仅分批迁移/重迁移完成后可切换，当前为 {phase}"}
            mapping_total = db.execute(
                "SELECT COUNT(*) FROM stake_mapping").fetchone()[0]
            if mapping_total == 0:
                db.rollback()
                return {"ok": False, "message": "尚无任何桩号映射，不能切换"}
            batch_no = self._next_batch_no(db)
            for module in (SEGMENT_MODULE, GRADE_MODULE):
                db.execute(
                    "INSERT INTO migration_snapshot (batch_no, module, records, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (batch_no, module,
                     json.dumps(store.read(db, module), ensure_ascii=False), self._now()),
                )
            self._set_phase(db, PHASE_CUT_OVER)
            summary = {"snapshot_modules": [SEGMENT_MODULE, GRADE_MODULE],
                       "mapping_total": mapping_total}
            self._journal(db, "cutover", phase, PHASE_CUT_OVER, summary, batch_no)
        return {"ok": True, "message": "已切换到第 2 版桩号格式，旧部署快照已留存", **summary}

    # ------------------------------------------------------------------ 回滚
    def rollback(self) -> dict[str, Any]:
        import json
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            phase = self._get_phase(db)
            if phase != PHASE_CUT_OVER:
                db.rollback()
                return {"ok": False,
                        "message": f"仅切换后（{PHASE_CUT_OVER}）可回滚，当前为 {phase}"}
            snapshot_row = db.execute(
                "SELECT snapshot_id, batch_no FROM migration_snapshot "
                "ORDER BY snapshot_id DESC LIMIT 1"
            ).fetchone()
            if snapshot_row is None:
                db.rollback()
                return {"ok": False, "message": "未找到切换前快照，无法回滚"}
            snapshot_id, batch_no = snapshot_row
            restored = []
            for module, records in db.execute(
                "SELECT module, records FROM migration_snapshot WHERE snapshot_id=?",
                (snapshot_id,),
            ):
                rows = json.loads(records)
                store.write_rows(db, module, rows)
                restored.append({"module": module, "records": len(rows)})
            # 注意：confirmation_receipt / migration_journal / stake_mapping 不清理，
            # 回滚后成功回执与判定依据仍可查证。
            self._set_phase(db, PHASE_ROLLED_BACK)
            summary = {"snapshot_id": snapshot_id, "restored": restored,
                       "receipts_kept": db.execute(
                           "SELECT COUNT(*) FROM confirmation_receipt").fetchone()[0]}
            self._journal(db, "rollback", phase, PHASE_ROLLED_BACK, summary, batch_no)
        return {"ok": True, "message": "已回滚到切换前旧部署，回执与迁移日志保留", **summary}

    # ------------------------------------------------------------------ 重迁移
    def remigrate(self, batch_size: int = 100) -> dict[str, Any]:
        with closing(self._connect()) as db:
            phase = self._get_phase(db)
            if phase != PHASE_ROLLED_BACK:
                return {"ok": False,
                        "message": f"仅回滚后（{PHASE_ROLLED_BACK}）可重新迁移，当前为 {phase}"}
        # 回滚后映射表仍在，但路段 JSON 已恢复旧版：整表重算保证幂等。
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM stake_mapping")
            db.commit()
        results = []
        while True:
            outcome = self.migrate_batch(batch_size, allow_remigrate=True)
            if not outcome["ok"]:
                return outcome
            results.append({
                "batch_no": outcome["batch_no"],
                "processed_segments": outcome["processed_segments"],
            })
            if outcome["remaining"] == 0:
                break
        verify_report = self.verify()
        return {"ok": True, "message": "重新迁移完成，映射已按旧部署数据幂等重建",
                "batches": results, "verify": verify_report}

    # ------------------------------------------------------------------ 核对
    def verify(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            mapping_rows = db.execute(
                "SELECT segment_id, endpoint, input_text, status, meter "
                "FROM stake_mapping ORDER BY segment_id, endpoint"
            ).fetchall()
            segments = store.read(db, SEGMENT_MODULE)
            grades = store.read(db, GRADE_MODULE)
            phase = self._get_phase(db)

        # 1) 同米值不同输入：K09+025 与 9+025 必须归并到同一米值并各自留输入。
        meter_inputs: dict[int, set[str]] = defaultdict(set)
        for _, _, input_text, status, meter in mapping_rows:
            if status == CONFIRMED and meter is not None:
                meter_inputs[meter].add(input_text.strip())
        merged_meters = [
            {"meter": meter, "input_texts": sorted(texts)}
            for meter, texts in sorted(meter_inputs.items()) if len(texts) > 1
        ]

        # 2) 待核临牌清单：米值必须为空，禁止伪装 0 米。
        pending_labels = [
            {"segment_id": seg_id, "endpoint": ep, "input_text": text}
            for seg_id, ep, text, status, meter in mapping_rows
            if status == PENDING
        ]
        zero_masquerade = [
            {"segment_id": seg_id, "endpoint": ep, "input_text": text, "meter": meter}
            for seg_id, ep, text, status, meter in mapping_rows
            if status == PENDING and meter is not None
        ]

        # 3) 路段 JSON 与映射表一致性：待核端米值必须为 None，核定端必须为整数。
        field_of = {"起点": "起点米值", "终点": "终点米值"}
        inconsistent = []
        for seg_id, ep, text, status, meter in mapping_rows:
            seg = next((s for s in segments if int(s["id"]) == seg_id), None)
            if seg is None:
                inconsistent.append({"segment_id": seg_id, "reason": "路段已不存在"})
                continue
            actual = seg.get(field_of[ep])
            expected = meter if status == CONFIRMED else None
            if actual != expected:
                inconsistent.append({
                    "segment_id": seg_id, "endpoint": ep,
                    "expected_meter": expected, "actual_meter": actual,
                })

        # 4) 同一业务编号只允许一份有效（已确认）评级；在途与撤回分别统计。
        confirmed_counts: dict[str, int] = {
            str(s.get("路段编号")): 0 for s in segments
        }
        in_flight_counts: dict[str, int] = {
            str(s.get("路段编号")): 0 for s in segments
        }
        withdrawn_counts: dict[str, int] = {
            str(s.get("路段编号")): 0 for s in segments
        }
        for grade in grades:
            business_no = str(grade.get("路段编号", ""))
            status = grade.get("status")
            if status == "已确认":
                confirmed_counts[business_no] = confirmed_counts.get(business_no, 0) + 1
            elif status == "已撤回":
                withdrawn_counts[business_no] = withdrawn_counts.get(business_no, 0) + 1
            else:
                in_flight_counts[business_no] = in_flight_counts.get(business_no, 0) + 1
        duplicate_active = [
            {"路段编号": no, "confirmed_grades": count}
            for no, count in sorted(confirmed_counts.items()) if count > 1
        ]
        seg_numbers = {str(s.get("路段编号")) for s in segments}
        orphan_grades = [
            {"评级编号": g.get("评级编号"), "路段编号": g.get("路段编号")}
            for g in grades if str(g.get("路段编号", "")) not in seg_numbers
        ]

        # 5) 原文留存核对：已迁移路段必须带原始桩号，评级必须带原始路段编号。
        missing_originals = []
        for seg in segments:
            if "桩号迁移状态" in seg and (
                    "原始起点桩号" not in seg or "原始终点桩号" not in seg):
                missing_originals.append({"segment_id": seg["id"], "kind": "路段原始桩号"})
        for grade in grades:
            if "原始路段编号" not in grade:
                missing_originals.append(
                    {"评级编号": grade.get("评级编号"), "kind": "评级原始路段编号"})

        with closing(self._connect()) as db:
            receipt_total = db.execute(
                "SELECT COUNT(*) FROM confirmation_receipt").fetchone()[0]

        return {
            "phase": phase,
            "mapping_total": len(mapping_rows),
            "merged_same_meter": merged_meters,
            "pending_labels": pending_labels,
            "zero_masquerade": zero_masquerade,
            "inconsistent_meters": inconsistent,
            "confirmed_grade_counts": dict(sorted(confirmed_counts.items())),
            "in_flight_grade_counts": dict(sorted(in_flight_counts.items())),
            "duplicate_active_grades": duplicate_active,
            "withdrawn_grade_counts": dict(sorted(withdrawn_counts.items())),
            "orphan_grades": orphan_grades,
            "missing_originals": missing_originals,
            "receipt_total": receipt_total,
            "ok": not (zero_masquerade or inconsistent or duplicate_active
                       or orphan_grades or missing_originals),
        }

    # ------------------------------------------------------------------ 回执
    def record_receipt(self, module: str, entry: dict[str, Any], action: str) -> None:
        """评级/桩号确认成功后留回执；回滚不清除，可长期查证。"""
        import json
        business_no = str(entry.get("路段编号", ""))
        payload = json.dumps(entry, ensure_ascii=False, default=str)
        params = (module, int(entry["id"]), business_no, action,
                  entry.get("status", ""), payload)
        sql = (
            "INSERT INTO confirmation_receipt "
            "(module, entry_id, business_no, action, status, payload, phase, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        )
        active = store.active.get()
        if active is not None:
            # 与业务状态流转共用同一事务连接，保证回执与确认原子提交。
            active_db, _, _ = active
            phase = self._get_phase(active_db)
            active_db.execute(sql, (*params, phase, self._now()))
            return
        with closing(self._connect()) as db, db:
            phase = self._get_phase(db)
            db.execute(sql, (*params, phase, self._now()))

    def receipts(self, module: str | None = None,
                 business_no: str | None = None) -> list[dict[str, Any]]:
        import json
        sql = ("SELECT receipt_id, module, entry_id, business_no, action, status, "
               "payload, phase, created_at FROM confirmation_receipt WHERE 1=1")
        params: list[Any] = []
        if module:
            sql += " AND module = ?"
            params.append(module)
        if business_no:
            sql += " AND business_no = ?"
            params.append(business_no)
        sql += " ORDER BY receipt_id"
        with closing(self._connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [{
            "receipt_id": r[0], "module": r[1], "entry_id": r[2],
            "business_no": r[3], "action": r[4], "status": r[5],
            "payload": json.loads(r[6]), "phase": r[7], "created_at": r[8],
        } for r in rows]

    # ---------------------------------------------------------- 米值范围筛选
    def grades_in_meter_range(self, start_meter: int, end_meter: int) -> dict[str, Any]:
        if start_meter < 0 or end_meter < start_meter:
            return {"ok": False, "message": "米值范围非法"}
        with closing(self._connect()) as db:
            segments = store.read(db, SEGMENT_MODULE)
            grades = store.read(db, GRADE_MODULE)
        seg_by_no = {str(s.get("路段编号")): s for s in segments}
        items = []
        skipped_pending = []
        skipped_withdrawn = []
        for grade in grades:
            business_no = str(grade.get("路段编号", ""))
            seg = seg_by_no.get(business_no)
            if seg is None:
                skipped_pending.append({"评级编号": grade.get("评级编号"), "reason": "路段缺失"})
                continue
            seg_start = seg.get("起点米值")
            seg_end = seg.get("终点米值")
            if seg_start is None or seg_end is None:
                # 待核临牌不参与米值筛选，但保留按原编号回查入口。
                skipped_pending.append({
                    "评级编号": grade.get("评级编号"), "路段编号": business_no,
                    "原始起点标签": grade.get("原始起点标签"),
                    "reason": "临牌待核，无米值",
                })
                continue
            if not (seg_start <= end_meter and seg_end >= start_meter):
                continue
            if grade.get("status") == "已撤回":
                # 与范围相交但已撤回的评级不进入新版运营范围，
                # 仍可在路况评级清单按原编号回查。
                skipped_withdrawn.append({
                    "评级编号": grade.get("评级编号"), "路段编号": business_no,
                    "原始起点标签": grade.get("原始起点标签"),
                    "reason": "评级已撤回",
                })
                continue
            items.append({
                "评级编号": grade.get("评级编号"),
                "路段编号": business_no,
                "评定等级": grade.get("评定等级"),
                "status": grade.get("status"),
                "原始路段编号": grade.get("原始路段编号", business_no),
                "原始起点标签": grade.get("原始起点标签"),
                "原始终点标签": grade.get("原始终点标签"),
                "起点米值": seg_start,
                "终点米值": seg_end,
                "起点规范桩号": seg.get("起点规范桩号"),
                "终点规范桩号": seg.get("终点规范桩号"),
            })
        return {"ok": True, "start_meter": start_meter, "end_meter": end_meter,
                "items": items, "pending_excluded": skipped_pending,
                "withdrawn_excluded": skipped_withdrawn}

    # ------------------------------------------------------------------ 测试
    def reset_for_test(self) -> None:
        """清空迁移附属表（仅供测试隔离使用，业务模块数据由测试夹具自行重置）。"""
        with closing(self._connect()) as db, db:
            for table in ("stake_mapping", "migration_journal",
                          "migration_snapshot", "confirmation_receipt"):
                db.execute(f"DELETE FROM {table}")
            db.execute(
                "UPDATE migration_state SET phase = ?, updated_at = ? WHERE id = 1",
                (PHASE_IDLE, self._now()),
            )


migration_service = MigrationService()
