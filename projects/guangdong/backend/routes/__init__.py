"""广东项目在共享系统路由之前接入的接口。"""

from app.core.routing import RouterSpec

ROUTERS = [
    RouterSpec(
        "app.api.gd_ops_audit_evaluation_routes",
        optional=True,
        description="Guangdong work-order audit evaluation labeling",
        required_feature="ops_audit_evaluation",
    ),
]
