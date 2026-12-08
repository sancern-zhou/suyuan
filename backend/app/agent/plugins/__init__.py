"""插件机制：助手的最小能力包（设计见 backend/docs/plugin-capability-design.md）。

- ``models``：清单模型与目录类型；
- ``loader``：加载共享与项目清单、校验不变式、判定可用性；
- ``runtime``：启用解析、工具注入、单工具超时与 ``publish`` 确认。

项目未在 ``project.yaml`` 声明 ``backend.plugins`` 时机制不介入（零行为变化）。
"""
