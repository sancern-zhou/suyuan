# 许昌单点登录接入记录（2026-11-27）

历史变更见 5b28ad7f、03251af0 和 e1662feb。记录只用于定位兼容性问题，部署现状需另行核实。

- 门户支持 getThirdUrl、directAuthorize 和 dockingThirdUrl。后端入口见 backend/app/auth/，前端凭证提取与地址清理见 frontend/src/auth/。
- getThirdUrl 的业务字典项按 JSON 解析。directAuthorize 的回调地址须与平台登记值一致，注意兼容 303 重定向。
- 当时已验证模拟 JWT 回调及用户信息读取。门户菜单全链路与 DES 入口仍需在对应环境核实。
- 凭证由部署环境管理。文档、测试和日志禁止保存真实凭证。
