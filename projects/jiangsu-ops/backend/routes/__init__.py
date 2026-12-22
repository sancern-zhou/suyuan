from app.core.routing import RouterSpec

# 项目路由接在共享路由之后、系统兜底路由之前。
# 前端面板（projects/jiangsu-ops/management.js）按同一 feature 键显隐。
ROUTERS = [
    RouterSpec('app.api.jiangsu_review_evaluation_routes', description='江苏研判评测',
               required_feature='jiangsu_review_evaluation'),
    # 2026-12-22 从共享 ROUTER_REGISTRY 迁入的江苏路由
    RouterSpec('app.api.jiangsu_work_order_routes', optional=True,
               description='Jiangsu fault work-order confirmation'),
    RouterSpec('app.api.jiangsu_smart_event_routes', optional=True,
               description='Jiangsu smart event center contract'),
    RouterSpec('app.api.jiangsu_work_order_review_routes', optional=True,
               description='Jiangsu fault work-order review workspace'),
    RouterSpec('app.api.jiangsu_data_audit_routes', optional=True,
               description='Jiangsu data-audit AI conclusions'),
    RouterSpec('app.api.jiangsu_wechat_push_routes', optional=True,
               description='Jiangsu WeChat-group RPA push queue (agent pull/ack)'),
]
