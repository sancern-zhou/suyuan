from app.core.routing import RouterSpec

# 前端面板（projects/jiangsu-ops/management.js）按同一 feature 键显隐。
ROUTERS = [RouterSpec('app.api.jiangsu_review_evaluation_routes', description='江苏研判评测',
                      required_feature='jiangsu_review_evaluation')]
