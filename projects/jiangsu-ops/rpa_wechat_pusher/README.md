# 江苏智能事件告警 → 运维单位微信群：后端准备与配置样例

按[告警通知规则](../docs/智能事件告警通知与APP工单关联.md)启用通知后，后端按站点将告警写入运维单位群队列。管理人员在网页派单时，派单通知仍按原派单流程（`smart_event_dispatch`）推送到运维单位群。推送
agent 在一台 Windows 电脑上常驻轮询队列，用 wechatauto 驱动个人微信 4.x 电脑版，把
告警消息发进对应运维单位的微信群。仅发不收。

**agent 的源码、部署步骤、配置字段和运行注意事项都在共享目录
[`deploy/rpa_wechat_pusher/`](../../../deploy/rpa_wechat_pusher/README.md)。**
本目录只留江苏专属的两样东西：后端侧准备（下文）和 `config.example.toml`。

```
服务器后端                                        推送机（Windows + 微信 4.x 电脑版）
告警文案 → pending/*.json（含 target_group）◄────  GET  {prefix}/pending?caps=attachments
                                        ──────►  GET  {prefix}/media/{id}/{序号} → send_image
                                        ──────►  GET  {prefix}/attachment/{id}/{序号} → send_file
                                        ──────►  POST {prefix}/ack
```

## 多群路由

不同站点归属不同运维单位、按运维单位建微信群：

1. 站点→运维单位：本地 ODS 同步表解析
   （`jiangsu_ods.bsd_usergroup_station.stationcode` →
   `bsd_usergroup.groupcode/institutionname`，班组归属单位）。
2. 运维单位→微信群：线下运营配置，存后端 data registry 的
   `jiangsu_wechat_push/config.json`（不入库）：

   ```json
   {
     "enabled": true,
     "unit_groups": {
       "江苏苏力": {"group_name": "江苏苏力运维群"},
       "武汉天虹": {"group_name": "武汉天虹运维群"}
     }
   }
   ```

3. 解析链上任一环缺失（未启用 / 站点查不到单位 / 单位未配群 / 多单位歧义），
   后端明确跳过并在自动任务结果 `alarm_push.outcomes` 里给原因，不兜底乱发。
4. 队列消息顶层 `target_group` 为目标群名；agent 未读到时回落 `config.toml` 的
   `group_name`（默认群）。wechatauto 的会话切换按群名动态执行（搜索框定位），
   **群名必须全库唯一**并建议置顶。

## 服务端准备（一次性）

1. 后端 `backend/.env.jiangsu-ops` 追加并重启 web：

   ```bash
   MACHINE_API_PREFIX=/api/jiangsu-wechat-push
   MACHINE_ACCESS_TOKEN=<随机串>   # python -c "import secrets; print(secrets.token_urlsafe(24))"
   ```

   两个值缺省为空 = 接口整体禁用（安全默认）。这是共享层的部署级配置，
   每个部署只放行一个前缀。
2. data registry 下建 `jiangsu_wechat_push/config.json`（见上文多群路由），
   `enabled: false` 或缺文件 = 不推送（派单正常、推送跳过）。
3. nginx 转发：把 `projects/jiangsu-ops/deploy/nginx-locations.conf` 里的
   `/api/jiangsu-wechat-push/` 转发块并入 server {}。共享模板没有这条前缀，
   不转发的话请求会落到前端页面。验证：不带令牌 401、带令牌 200。
   外网入口（8183 的 `/suyuan/`）2026-12-24 已并入
   `/suyuan/api/jiangsu-wechat-push/` 转发块（备份
   `conf/site/bak/8183.conf.bak-20261224-pre-wechat-ext`）。
4. 线下运营：按运维单位建群、拉推送账号入群、群名唯一并置顶。

## 推送机

- 江苏实例的 `base_url` 二选一：内网 `http://11.54.200.200:5175`（推送机要先连 VPN），或
  外网入口 `http://sdwan.suncereltd.cn:26013/suyuan/`（12-24 起外网 8183 已放行
  `/suyuan/api/jiangsu-wechat-push/`，无需 VPN）。后端不可达时 agent 会报
  「后端不可达：timed out」并每 30~60 秒重试，不影响同一 agent 轮询的其他后端。
- 配置照 `config.example.toml` 填。**和许昌共用一台推送机时**，把这段 `[[backend]]`
  追加到那台机器已有的 `config.toml` 里即可：一个 agent 轮询两个后端，由同一个
  微信账号发送，所以这个账号要同时在两边的目标群里。
- 江苏原设计是专用小号入群。与其他项目共用推送机就做不到账号隔离；需要隔离时
  给江苏单独一台推送机或一个虚拟机。

## 报告附件与升级顺序

- 队列消息里 `media` 只放证据附图；报告等文档走并列的 `attachments` 字段
  （`{path, filename, mime}`），web 侧由 `GET /attachment/{消息id}/{序号}` 下发
  （扩展名白名单 docx/pdf、仅 data registry 内、单文件 ≤50MB），agent 下载后用
  `PersonalWeChatGUI.send_file` 以文件消息发群。
- agent 拉取 `/pending` 时带 `caps=attachments` 上报能力。**旧版 agent 不带该参数，
  后端会把带附件的消息留在 pending 不下发**——文本会晚发但附件不会被静默丢掉；
  升级新版 agent 后自动补发。
- 双端升级顺序：**先升级推送机 agent（新版对旧后端天然兼容，附件字段为空即跳过），
  再升级后端 web/worker**，最后重启 agent 与看门狗。顺序反了会出现"后端已产生
  附件消息、旧 agent 不能发"的积压窗口（消息不丢，但通报会延迟）。

## 排障（江苏专属）

| 现象 | 处理 |
|---|---|
| 告警通知 `skipped: operation_unit_not_found` | 站点在 ODS 无班组责任记录，核对 `bsd_usergroup_station` 同步 |
| 告警通知 `skipped: wechat_group_not_configured` | 运维单位未配群名，补 `jiangsu_wechat_push/config.json` |
| 告警通知 `skipped: operation_unit_ambiguous` | 站点命中多个运维单位（配置歧义），人工核对班组责任数据 |
| 401 token 不正确 | 核对 `config.toml` 与后端 `MACHINE_ACCESS_TOKEN` |
| 403 wechat_push_disabled | 后端未配置 `MACHINE_API_PREFIX` / `MACHINE_ACCESS_TOKEN`，或漏重启 web |
| 请求落到前端页面（非 JSON） | nginx 没并入 `/api/jiangsu-wechat-push/` 转发块 |
| 后端不可达：timed out | 内网地址没连 VPN；外网地址查公网网络（26013 偶发抖动 agent 会自动重试） |

通知侧先看自动任务结果的 `alarm_push.outcomes` 字段（`queued` / `skipped` + 原因 / `failed`）；
后端侧看 `/api/jiangsu-wechat-push/status` 的积压与 agent 心跳。其余见共享 README 的排障表。
