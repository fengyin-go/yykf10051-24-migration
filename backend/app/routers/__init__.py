"""业务路由汇总：迁移固定路径先注册，模块动态资源路由后注册。"""
from __future__ import annotations

from app.routers import migration, resource

ROUTERS = [migration, resource]
