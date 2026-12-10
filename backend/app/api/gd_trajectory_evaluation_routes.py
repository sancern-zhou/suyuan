"""广东旧路径兼容入口：调用轨迹接口已上收共享层。

实现对共享模块 `app.api.evaluation_trajectory_routes` 的薄别名，保留
`/api/gd/ops-audit-evaluation/trajectory/*` 前缀给旧前端构建与已收藏链接；
行为、管理员守卫、作业与评分逻辑全部以共享模块为准，不再维护广东副本。
新页面统一走 `/api/evaluation/trajectory/*`（前端 `api/evaluationTrajectory.js`）。
"""
from __future__ import annotations

from app.api.evaluation_trajectory_routes import router

__all__ = ["router"]
