"""江苏业务案例来源：按项目清单注册，worker 与管理命令经同一钩子加载。"""

from app.services.jiangsu_smart_event_cases import register_case_source


def register():
    """只声明有可靠业务信号的来源；来源与任务的绑定写在各来源的 task_ids 上。"""
    register_case_source()
