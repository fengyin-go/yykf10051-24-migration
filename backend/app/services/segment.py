"""路段划分领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.migration import migration_service
from app.services.base import BaseModuleService


class SegmentService(BaseModuleService):
    MODULE = "segment"
    ENTITY = "路段"
    OPERATION_TERM = "路段确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "路段编号", "起点桩号", "终点桩号", "车道数量", "负责人", "附注",
        # 第 2 版位置字段与迁移留档，供筛选与回查使用，原桩号字段始终保留。
        "原始起点桩号", "原始终点桩号", "起点规范桩号", "终点规范桩号",
        "起点米值", "终点米值", "桩号迁移状态", "桩号格式版本", "迁移批次",
    ]
    REQUIRED_FIELDS = ["路段编号", "起点桩号", "终点桩号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"路段确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_action(self, entry, action):
        if action == "路段确认":
            migration_service.record_receipt(self.MODULE, entry, action)
