# 许昌站点告警 → 微信群：后端准备与配置样例

后端每 5 分钟对站点 5 分钟数据做超标判定，站点超标告警和污染原因分析通报的文案
（文字、证据附图、报告附件）生成后进入待发队列，由 worker 自动入队；推送 agent 在一台
Windows 电脑上常驻轮询队列，用 wechatauto 驱动个人微信 4.x 电脑版，把通报发进指定的
个人微信群。仅发不收。

**agent 的源码、部署步骤、配置字段和运行注意事项都在共享目录
[`deploy/rpa_wechat_pusher/`](../../../deploy/rpa_wechat_pusher/README.md)。**
本目录只留许昌专属的两样东西：后端侧准备（下文）和 `config.example.toml`。

```
服务器后端                                  推送机（Windows + 微信 4.x 电脑版）
通报文案/附图/附件 → pending/*.json ◄──────  GET  /api/xuchang-wechat-push/pending?caps=attachments
                                  ────────►  GET  /media/{id}/{序号} → send_image
                                  ────────►  GET  /attachment/{id}/{序号} → send_file
                                  ────────►  POST /api/xuchang-wechat-push/ack
```

## 服务端准备（一次性）

在许昌后端部署机的 `.env` 中追加并重启 web：

```bash
XUCHANG_WECHAT_PUSH_API_PREFIX=/api/xuchang-wechat-push
XUCHANG_WECHAT_PUSH_TOKEN=<随机串>   # python -c "import secrets; print(secrets.token_urlsafe(24))"
```

两个值缺省为空 = 接口整体禁用（安全默认）。告警入队由 worker 自动完成，无需其他配置。
对应代码：配置项在 `backend/config/settings.py`（`xuchang_wechat_push_api_prefix` /
`xuchang_wechat_push_token`），接口在 `backend/app/api/xuchang_wechat_push_routes.py`。

后端侧状态：管理员登录浏览器访问 `/api/xuchang-wechat-push/status`（或带
`Authorization: Bearer <token>`），看 `pending_count`（积压）、`failed_count`、
`agent.last_seen_at`（agent 心跳）。

## 报告附件与升级顺序

- 队列消息里 `media` 只放证据附图；污染原因分析通报等报告文档走并列的 `attachments`
  字段（`{path, filename, mime}`），web 侧由 `GET /attachment/{消息id}/{序号}` 下发
  （扩展名白名单 docx/pdf、仅 data registry 内、单文件 ≤50MB），agent 下载后以文件消息
  发群（微信按文件消息展示，保留原文件名）。
- agent 拉取 `/pending` 时带 `caps=attachments` 上报能力。**旧版 agent 不带该参数，后端会把
  带附件的消息留在 pending 不下发**——文本会晚发但附件不会被静默丢掉；升级新版 agent 后
  自动补发。
- 双端升级顺序：**先升级推送机 agent（新版对旧后端天然兼容，附件字段为空即跳），再升级
  后端 web/worker**，最后重启 agent 与看门狗。顺序反了会出现"后端已产生附件消息、旧
  agent 不能发"的积压窗口（消息不丢，但通报会延迟）。
- @所有人、"快讯先行+详报后补"仍为二期计划。

## 推送机

- 配置照 `config.example.toml` 填。告警每 5 分钟一批，轮询间隔 15 秒足够。
- 线上用的是离线便携包（`runtime/` 随包 Python + 依赖，目标机不用装 Python）。打包时源码
  从 `deploy/rpa_wechat_pusher/` 取，本目录不再放代码。
- **和江苏共用一台推送机时**，把这段 `[[backend]]` 追加到那台机器已有的 `config.toml` 里
  即可：一个 agent 轮询多个后端，由同一个微信账号发送，所以这个账号要同时在两边的群里。
- 从旧版单后端 agent 升级：在部署目录运行
  `runtime\python.exe -I migrate_legacy_config.py --name xuchang --prefix /api/xuchang-wechat-push`，
  步骤见共享 README「从旧版单后端 agent 升级」。

## 排障（许昌专属）

| 现象 | 处理 |
|---|---|
| 401 token 不正确 | 核对 `config.toml` 与后端 `.env` 的 `XUCHANG_WECHAT_PUSH_TOKEN` |
| 403 wechat_push_disabled | 后端 `.env` 未配置 `XUCHANG_WECHAT_PUSH_API_PREFIX` / `XUCHANG_WECHAT_PUSH_TOKEN`，或漏重启 web |
| 群里没有新告警、后端积压为 0 | 后端近期没有产生告警；积压在涨而群里没有才是 agent 侧问题，看 agent 心跳与 `data\agent.log` |

其余见共享 README 的排障表。
