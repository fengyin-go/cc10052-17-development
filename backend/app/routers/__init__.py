"""业务路由汇总：受控派送固定路由先注册，通用资源路由最后兜底。"""
from __future__ import annotations

from app.routers import controlled_reports, resource

ROUTERS = [controlled_reports, resource]
