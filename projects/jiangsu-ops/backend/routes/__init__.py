"""江苏运维的专属接口：经项目 routes 扩展接入共享路由之后、系统兜底路由之前。

项目专属路由只在这里登记，不进共享的 app.core.routing.ROUTER_REGISTRY——
共享层只放跨项目共用的能力。
"""

from app.core.routing import RouterSpec

ROUTERS = [
    RouterSpec('app.api.jiangsu_work_order_routes', optional=True, owner='legacy',
               description='Jiangsu fault work-order confirmation'),
    RouterSpec('app.api.jiangsu_smart_event_routes', optional=True, owner='legacy',
               description='Jiangsu smart event center contract'),
    RouterSpec('app.api.jiangsu_work_order_review_routes', optional=True, owner='legacy',
               description='Jiangsu fault work-order review workspace'),
    RouterSpec('app.api.jiangsu_data_audit_routes', optional=True, owner='legacy',
               description='Jiangsu data-audit AI conclusions'),
    RouterSpec('app.api.jiangsu_wechat_push_routes', optional=True, owner='legacy',
               description='Jiangsu WeChat-group RPA push queue (agent pull/ack)'),
    # 前端面板（projects/jiangsu-ops/management.js）按同一 feature 键显隐。
    RouterSpec('app.api.jiangsu_review_evaluation_routes', description='江苏研判评测',
               required_feature='jiangsu_review_evaluation'),
]
