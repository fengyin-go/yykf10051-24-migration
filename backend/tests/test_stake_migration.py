# 桩号格式 v1 -> v2 迁移端到端测试
# 覆盖：多来源同米值归并、临牌待核不伪装 0 米、原文与原评级留存、
# 分批上线、切换前确认回执、回滚可查证、重迁移幂等、唯一有效评级、米值范围筛选。
import pytest

from app.migration import (
    PHASE_CUT_OVER,
    PHASE_IDLE,
    PHASE_IN_PROGRESS,
    PHASE_REMIGRATED,
    PHASE_ROLLED_BACK,
    migration_service,
)
from app.services import SERVICES
from app.stake import CONFIRMED, PENDING, format_v2, parse_stake
from app.store import store

segment_svc = SERVICES["segment"]
grade_svc = SERVICES["grade"]


def seg_by_no(no):
    return next(r for r in store.rows("segment") if r["路段编号"] == no)


def grade_by_no(no):
    return next(r for r in store.rows("grade") if r["评级编号"] == no)


class TestStakeParser:
    def test_two_sources_same_meter(self):
        a = parse_stake("K09+025")
        b = parse_stake("9+025")
        assert a.status == CONFIRMED and b.status == CONFIRMED
        # 两种来源必须取得同一个 9,025 米位置值。
        assert a.meter == b.meter == 9025
        assert a.canonical_text == b.canonical_text == "K9+025"
        # 输入分别保留在判定结果里。
        assert a.input_text == "K09+025" and b.input_text == "9+025"

    def test_temporary_label_pending_not_zero(self):
        r = parse_stake("北段临牌-BD07")
        assert r.status == PENDING
        assert r.meter is None  # 绝不伪装成 0 米
        assert r.format_version == "v1-pending"

    def test_real_zero_still_distinguishable(self):
        r = parse_stake("K0+000")
        assert r.status == CONFIRMED and r.meter == 0
        # 真正的 0 米桩号与待核（None）严格可区分。
        assert parse_stake("北段临牌-BD07").meter is None

    def test_format_roundtrip(self):
        assert format_v2(9025) == "K9+025"
        assert format_v2(0) == "K0+000"
        assert format_v2(12500) == "K12+500"


class TestBatchMigration:
    def test_batch_partial_rollout_keeps_phase(self):
        r1 = migration_service.migrate_batch(batch_size=2)
        assert r1["ok"] and r1["processed_segments"] == 2
        assert migration_service.phase()["phase"] == PHASE_IN_PROGRESS
        r2 = migration_service.migrate_batch(batch_size=10)
        assert r2["processed_segments"] == 3
        assert r2["remaining"] == 0

    def test_confirmed_and_pending_endpoints(self):
        migration_service.migrate_batch(batch_size=10)
        mappings = {(m["segment_id"], m["endpoint"]): m
                    for m in migration_service.mappings()}
        seg1 = seg_by_no("SEGM-0001")
        key = (int(seg1["id"]), "起点")
        assert mappings[key]["meter"] == 9025
        seg3 = seg_by_no("SEGM-0003")
        for ep in ("起点", "终点"):
            m = mappings[(int(seg3["id"]), ep)]
            assert m["status"] == PENDING and m["meter"] is None

    def test_same_meter_merge_keeps_two_inputs(self):
        migration_service.migrate_batch(batch_size=10)
        report = migration_service.verify()
        merged = {item["meter"]: item["input_texts"]
                  for item in report["merged_same_meter"]}
        assert 9025 in merged
        assert set(merged[9025]) == {"K09+025", "9+025"}

    def test_pending_label_never_zero(self):
        migration_service.migrate_batch(batch_size=10)
        seg3 = seg_by_no("SEGM-0003")
        assert seg3["桩号迁移状态"] == "待核"
        assert seg3["起点米值"] is None and seg3["终点米值"] is None
        assert seg3["起点桩号"] == "北段临牌-BD07"  # 原标签未被覆盖
        report = migration_service.verify()
        assert report["zero_masquerade"] == []
        assert {m["input_text"] for m in report["pending_labels"]} == {
            "北段临牌-BD07", "北段临牌-BD09"}

    def test_originals_preserved_on_segment(self):
        migration_service.migrate_batch(batch_size=10)
        seg1 = seg_by_no("SEGM-0001")
        assert seg1["原始起点桩号"] == "K09+025"
        assert seg1["原始终点桩号"] == "K09+200"
        assert seg1["起点米值"] == 9025 and seg1["终点米值"] == 9200
        assert seg1["桩号迁移状态"] == "已核定" and seg1["桩号格式版本"] == "v2"
        assert seg1["路段编号"] == "SEGM-0001"  # 业务编号不改写

    def test_grade_lookup_keeps_submission_no_and_label(self):
        # 从路况评级清单能查到原有提交编号及原临牌标签。
        migration_service.migrate_batch(batch_size=10)
        g2 = grade_by_no("GRAD-0002")
        assert g2["评级编号"] == "GRAD-0002"          # 原提交编号保留
        assert g2["原始路段编号"] == "SEGM-0003"
        assert g2["原始起点标签"] == "北段临牌-BD07"
        assert g2["原始终点标签"] == "北段临牌-BD09"
        assert g2["关联起点米值"] is None               # 待核不伪造米值
        assert g2["桩号引用状态"] == "待核临牌"
        g1 = grade_by_no("GRAD-0001")
        assert g1["原始路段编号"] == "SEGM-0001"
        assert g1["关联起点米值"] == 9025

    def test_grade_filter_by_original_label_via_resource(self):
        # 评级员凭可确认桩号对照记录核实，存量评级可按原桩号回查。
        migration_service.migrate_batch(batch_size=10)
        items, total = grade_svc.list_entries(
            filters={"原始起点标签": "北段临牌-BD07"})
        assert total == 1 and items[0]["评级编号"] == "GRAD-0002"

    def test_rating_synced_to_grade_checklist(self):
        # 可查证的测段判定结果同步到路况评级清单。
        migration_service.migrate_batch(batch_size=10)
        report = migration_service.verify()
        assert report["ok"] is True
        g1 = grade_by_no("GRAD-0001")
        assert g1["桩号引用状态"] == "已核定"


class TestCutoverRollbackRemigrate:
    def _register_on_old_page(self):
        # 切换前一刻：按旧页面登记新路段（自由文本桩号）并确认评级。
        entry, missing = segment_svc.create_entry({
            "路段编号": "SEGM-0006",
            "起点桩号": "K15+100",
            "终点桩号": "K15+300",
            "车道数量": 4,
            "负责人": "周工",
            "附注": "切换前一刻旧页面登记",
        })
        assert not missing and entry is not None
        grade, missing = grade_svc.create_entry({
            "评级编号": "GRAD-0004",
            "路段编号": "SEGM-0006",
            "评定等级": "B",
            "评定日期": "2026-12-05",
            "负责人": "评级员甲",
            "附注": "切换前一刻确认",
        })
        assert not missing and grade is not None
        ok, msg = grade_svc.run_action(grade["id"], "评级确认")
        assert ok is not None, msg
        return entry, grade

    def test_receipts_survive_rollback(self):
        migration_service.migrate_batch(batch_size=10)
        _, grade = self._register_on_old_page()
        # 切换前一刻的成功回执已落库。
        receipts = migration_service.receipts(module="grade")
        assert any(r["entry_id"] == grade["id"] and r["action"] == "评级确认"
                   for r in receipts)

        cut = migration_service.cutover()
        assert cut["ok"] and migration_service.phase()["phase"] == PHASE_CUT_OVER

        rb = migration_service.rollback()
        assert rb["ok"] and migration_service.phase()["phase"] == PHASE_ROLLED_BACK
        # 回滚后成功回执仍可查证。
        receipts_after = migration_service.receipts(module="grade")
        hit = next(r for r in receipts_after if r["entry_id"] == grade["id"])
        assert hit["action"] == "评级确认"
        assert hit["payload"]["评级编号"] == "GRAD-0004"
        # 回滚把路段 JSON 恢复成切换前快照：原桩号字段与原标签完整可查。
        seg6 = seg_by_no("SEGM-0006")
        assert seg6["起点桩号"] == "K15+100" and seg6["终点桩号"] == "K15+300"
        assert seg6["路段编号"] == "SEGM-0006"
        g4 = grade_by_no("GRAD-0004")
        assert g4["原始路段编号"] == "SEGM-0006"
        assert migration_service.mappings(), "回滚不应清除桩号映射依据"

    def test_remigrate_idempotent_and_single_valid_grade(self):
        migration_service.migrate_batch(batch_size=10)
        self._register_on_old_page()
        migration_service.cutover()
        migration_service.rollback()

        result = migration_service.remigrate(batch_size=2)
        assert result["ok"]
        assert migration_service.phase()["phase"] == PHASE_REMIGRATED
        # 重迁移后新路段也被纳入，且旧路段映射结果与首次一致（幂等）。
        seg1 = seg_by_no("SEGM-0001")
        assert seg1["起点米值"] == 9025
        seg6 = seg_by_no("SEGM-0006")
        assert seg6["起点米值"] == 15100 and seg6["终点米值"] == 15300
        assert seg6["原始起点桩号"] == "K15+100"

        report = result["verify"]
        assert report["ok"] is True
        # 同一业务编号只有一份有效（已确认）评级（已撤回的 GRAD-0003 不计入）。
        assert report["duplicate_active_grades"] == []
        assert report["confirmed_grade_counts"]["SEGM-0002"] == 0
        assert report["withdrawn_grade_counts"]["SEGM-0002"] == 1
        g4 = grade_by_no("GRAD-0004")
        assert g4["status"] == "已确认"
        assert g4["原始路段编号"] == "SEGM-0006"
        # 重迁移没有制造重复评级。
        all_grades = store.rows("grade")
        assert len([g for g in all_grades if g["评级编号"] == "GRAD-0004"]) == 1

    def test_remigrate_only_after_rollback(self):
        assert migration_service.remigrate()["ok"] is False
        migration_service.migrate_batch(batch_size=10)
        assert migration_service.remigrate()["ok"] is False

    def test_repeated_cutover_rollback_remigrate_cycle(self):
        # 支持多轮「迁移 -> 切换 -> 回滚 -> 重迁移 -> 再切换」循环。
        migration_service.migrate_batch(batch_size=10)
        assert migration_service.cutover()["ok"]
        assert migration_service.rollback()["ok"]
        assert migration_service.remigrate(batch_size=10)["ok"]
        assert migration_service.phase()["phase"] == PHASE_REMIGRATED
        second_cut = migration_service.cutover()
        assert second_cut["ok"]
        assert migration_service.phase()["phase"] == PHASE_CUT_OVER
        assert migration_service.rollback()["ok"]
        # 第二轮重迁移仍然幂等，9025 米判定不变。
        assert migration_service.remigrate(batch_size=10)["ok"]
        seg1 = seg_by_no("SEGM-0001")
        assert seg1["起点米值"] == 9025 and seg1["原始起点桩号"] == "K09+025"
        # 日志完整记录两轮操作。
        actions = [j["action"] for j in migration_service.journal()]
        assert actions.count("cutover") == 2
        assert actions.count("rollback") == 2
        # 阶段时间戳来自真实存储而非每次调用临时生成。
        p1 = migration_service.phase()
        p2 = migration_service.phase()
        assert p1["updated_at"] == p2["updated_at"]

    def test_cutover_requires_migration(self):
        assert migration_service.cutover()["ok"] is False

    def test_rollback_requires_cutover(self):
        assert migration_service.rollback()["ok"] is False


class TestUniqueActiveGrade:
    def test_second_active_grade_rejected(self):
        migration_service.migrate_batch(batch_size=10)
        # SEGM-0001 已有一份已确认评级 GRAD-0001，再确认第二份必须被拦截。
        g, missing = grade_svc.create_entry({
            "评级编号": "GRAD-0005",
            "路段编号": "SEGM-0001",
            "评定等级": "D",
            "评定日期": "2026-12-05",
            "负责人": "评级员乙",
            "附注": "重复有效评级尝试",
        })
        assert not missing
        result, msg = grade_svc.run_action(g["id"], "评级确认")
        assert result is None and "只允许一份有效评级" in msg

    def test_withdrawn_grade_does_not_block(self):
        # SEGM-0002 上的 GRAD-0003 已撤回，新评级可以确认。
        migration_service.migrate_batch(batch_size=10)
        g, missing = grade_svc.create_entry({
            "评级编号": "GRAD-0006",
            "路段编号": "SEGM-0002",
            "评定等级": "A",
            "评定日期": "2026-12-05",
            "负责人": "评级员丙",
            "附注": "撤回后重新评定",
        })
        assert not missing
        result, msg = grade_svc.run_action(g["id"], "评级确认")
        assert result is not None, msg
        report = migration_service.verify()
        assert report["duplicate_active_grades"] == []


class TestMeterRangeFilter:
    def test_filter_new_grade_range_after_remigration(self):
        migration_service.migrate_batch(batch_size=10)
        migration_service.cutover()
        migration_service.rollback()
        migration_service.remigrate(batch_size=10)
        # 用已核定桩号筛选新评级范围：9,000 ~ 9,300 米覆盖 SEGM-0001/0002。
        outcome = migration_service.grades_in_meter_range(9000, 9300)
        assert outcome["ok"]
        numbers = {item["评级编号"] for item in outcome["items"]}
        # 仅已确认的 GRAD-0001 进入新版运营范围；已撤回的 GRAD-0003 被排除。
        assert numbers == {"GRAD-0001"}
        withdrawn_nos = {x.get("评级编号") for x in outcome["withdrawn_excluded"]}
        assert "GRAD-0003" in withdrawn_nos
        # 临牌评级被排除并显式列出，可按原编号回查。
        excluded_nos = {x.get("评级编号") for x in outcome["pending_excluded"]}
        assert "GRAD-0002" in excluded_nos
        hit = next(x for x in outcome["pending_excluded"]
                   if x.get("评级编号") == "GRAD-0002")
        assert hit["原始起点标签"] == "北段临牌-BD07"

    def test_old_label_record_still_queryable_by_original_no(self):
        migration_service.migrate_batch(batch_size=10)
        items, total = grade_svc.list_entries(
            filters={"路段编号": "SEGM-0003"})
        assert total == 1
        row = items[0]
        assert row["评级编号"] == "GRAD-0002"
        assert row["原始起点标签"] == "北段临牌-BD07"


class TestHttpApi:
    def test_endpoints_through_fastapi(self):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        assert client.get("/api/migration/phase").json()["phase"] == PHASE_IDLE
        r = client.post("/api/migration/batches", json={"batch_size": 2})
        assert r.status_code == 200 and r.json()["ok"]
        mappings = client.get("/api/migration/mappings").json()["items"]
        assert len(mappings) == 4  # 2 个路段 × 2 个桩号端
        client.post("/api/migration/batches", json={"batch_size": 10})
        report = client.get("/api/migration/verify").json()
        assert report["zero_masquerade"] == []
        assert client.post("/api/migration/cutover").json()["ok"]
        assert client.post("/api/migration/rollback").json()["ok"]
        again = client.post("/api/migration/remigrate", json={"batch_size": 10}).json()
        assert again["ok"] and again["verify"]["ok"]
        ranged = client.get(
            "/api/migration/grade-range",
            params={"start_meter": 9000, "end_meter": 9300},
        ).json()
        assert ranged["ok"]
        journal = client.get("/api/migration/journal").json()["items"]
        actions = [j["action"] for j in journal]
        assert "migrate_batch" in actions and "rollback" in actions
        assert "remigrate_batch" in actions
