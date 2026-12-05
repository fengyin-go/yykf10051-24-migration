"""路况评级领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.migration import migration_service
from app.services.base import BaseModuleService
from app.store import store


class GradeService(BaseModuleService):
    def compute_grade(self, segment_id: str):
        penalty = 0
        for row in store.rows("crack"):
            if segment_id in row.get("裂缝编号", ""):
                penalty += 2
        for row in store.rows("pothole"):
            if segment_id in row.get("坑槽编号", ""):
                penalty += 3
        for row in store.rows("rut"):
            if segment_id in row.get("车辙编号", ""):
                penalty += 2
        g = "A" if penalty <= 5 else "B" if penalty <= 12 else "C" if penalty <= 20 else "D"
        return {"penalty": penalty, "grade": g}

    MODULE = "grade"
    ENTITY = "路况评级"
    OPERATION_TERM = "评级确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "评级编号", "路段编号", "评定等级", "评定日期", "负责人", "附注",
        # 迁移留档字段：原编号与原标签永久保留，米值引用随路段核定结果更新。
        "原始路段编号", "原始起点标签", "原始终点标签",
        "关联起点米值", "关联终点米值", "桩号引用状态",
    ]
    REQUIRED_FIELDS = ["评级编号", "路段编号", "评定等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"评级确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id: int, action: str):
        if action == "评级确认":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None:
                business_no = str(entry.get("路段编号", ""))
                # 同一业务编号只允许一份有效（已确认）评级；
                # 草稿/待确认属在途记录、已撤回属失效记录，均不占用有效名额。
                duplicate = next(
                    (row for row in store.rows(self.MODULE)
                     if int(row["id"]) != int(entry_id)
                     and str(row.get("路段编号", "")) == business_no
                     and row.get("status") == "已确认"),
                    None,
                )
                if duplicate is not None:
                    return None, (
                        f"路段 {business_no} 已存在有效评级 {duplicate.get('评级编号')}，"
                        "同一业务编号只允许一份有效评级"
                    )
        return super()._run_action(entry_id, action)

    def after_create(self, entry):
        # 新建评级先留档原路段编号（基类已按 LIST_FIELDS 预置空值，需显式回填），
        # 迁移同步时再补原标签与米值引用。
        entry["原始路段编号"] = str(entry.get("路段编号", ""))

    def after_action(self, entry, action):
        if action == "评级确认":
            migration_service.record_receipt(self.MODULE, entry, action)
