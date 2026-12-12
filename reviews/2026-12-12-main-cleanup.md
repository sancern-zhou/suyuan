# main 共享层代码精简评审

2026-12-12 · 基线 `19c36778` · 当前代码版本 `13c16825`

## 结论

共享目录源码从 343,885 行减至 326,087 行，累计减少 17,798 行（5.18%），包含项目迁移。计入本轮移入风清气智的 2,299 行后，相同范围的生产代码合计 328,386 行，累计净减 15,499 行（4.51%）。第三轮根据各项目的实际配置、注册表和仓库内调用关系净减 2,782 行，第四轮精简会商报表净减 745 行。若要使共享目录减半，还需减少至少 154,145 行。现有证据不足以支持按此数量删除代码并保留所有功能。

| 范围 | 初始版本 | 第一轮 | 第二轮 | 第三轮 | 第四轮 | 第五轮 | 累计移出及净减 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 后端 | 283,741 | 278,076 | 271,979 | 269,197 | 268,452 | 266,185 | 17,556 |
| 前端 | 60,144 | 60,144 | 59,902 | 59,902 | 59,902 | 59,902 | 242 |
| 总计 | 343,885 | 338,220 | 331,881 | 329,099 | 328,354 | 326,087 | 17,798 |

口径为 Git 快照中 `backend/app`、`backend/config`、`frontend/src` 下的源码物理行，包含空行、注释和文档字符串。计入 Python、JS/TS、Vue、样式、SQL 和 Shell，排除测试目录、端到端测试、文件名含测试标识的文件、`_spec.py` 和 `_checks.py`。文档、YAML、图像、构建产物、其他应用和项目分支不计入。计入测试时，两个版本之间 Git 共记录 74 个文件变动、增加 722 行、删除 18,221 行（该口径不含项目目录）。

## 改动和保留的行为

| 提交 | 范围 | 验证重点 |
| --- | --- | --- |
| `607a48ad` | 旧图表转换、数据映射、HYSPLIT 辅助类、未调用方法、重复 PMF 质控 | PM 与 VOCs 原有质控导入路径仍可用。PDF 保留百炼依赖和阿里云分发路径 |
| `edd2ad2c` | 旧适配器、未引用的数据模型与校验器、遗留图表和消息辅助代码 | 保留地图载荷、分离的轨迹图、在用颗粒物图表、工具结果修复逻辑。保留函数的语法树逐项比对 |
| `33eae661` | 颗粒物与 VOCs 共用计算、质控和结果截断 | VOCs 优先取物种数据，正常分解后仅返回质控摘要。颗粒物保留时间序列与 H 矩阵。两者在算法不可用或失败时保持原有简化分解行为 |
| `28539fde` | 散点、曲面、轨迹、柱状、体素五类 3D 图表 | 共用坐标轴、光照和视角。完整 ECharts 配置优先，简化数据按图表类型处理 |
| `0383089a` | 合并工单审核流程，清理重复附件函数和不可达代码 | 文件输入与在线取数各自的覆盖率、审核窗口和报告路径保持原样。原来停用的 O3 量值传递检查仍停用 |
| `6d5c9f48` | 流式和普通查询共用实例选择，64 处可选工具注册共用加载逻辑，统一项目工具配置异常处理 | 保留五个独立 Agent 及各自记忆上限、模式优先级、项目门控、显式空工具集、注册表刷新。非导入错误继续抛出 |
| `c9978d5a` | 清理工单引擎中未调用的量程表和检查、被模块化实现覆盖的评分、未使用的单条工单描述评审 | 保留现行规则、批量语义审核及评分入口。表单版本选择行为未变 |
| `9399227c` | 删除旧报告解析、匹配、文档构建服务，未注册的社交图表图片渲染器和无引用的配置辅助类 | 保留报告包、HTML 转 DOCX、公文排版、当前图表工具及资源交付链路 |
| `3b724911` | 全国和全省十张会商表共用配置生成、分范围预查询和写入逻辑，移除无调用的区县、城市日报转换类 | 批量失败仍按表取数，保留广东审核数据替换、全国排名缓存、全省 PM10 特殊表头与江西引用的站点转换类 |

## 第五轮项目归属与验证

- `main` 的 `d452eb10`、`13c16825` 将日会商、完整月报、年度累计从共享抓取器迁入 `projects/default/backend/fetchers/`。风清气智随 main 维护，仍是这三项任务的默认调度方。共享目录净少 2,267 行，计入项目包后生产代码增加 32 行。未将迁移量当成删除量。
- 调度器只查看当前项目的 `projects/<project>/backend/fetchers/__init__.py`。包以 `FETCHERS` 声明名称到工厂的映射，清单中的 `backend.fetchers` 选择任务并确定顺序。缺少白名单时，只有明确声明 `REGISTER_BY_DEFAULT = True` 的项目包随共享任务启用。空清单不注册任务，重名和未知名称报错。手动触发后按实例的 `manual_followups` 执行已注册的后续任务，定时执行不级联。部署需一并提供项目 Python 文件。
- 本地 `project/guangdong` 合并到 `1de52b27`，保留广东标准报表取数依赖和原有四项抓取任务，未启用会商。江苏 `project/jiangsu-ops` 在 `e0f19d0f` 将七项专属注册移入本分支的 `projects/jiangsu-ops/backend/fetchers/`，共享调度代码与 main 一致，明确选择的八项任务顺序保留。合并保留江苏原有报告工具。两个分支均已纳入 main 前几轮本地提交。江西和许昌仅预检，冲突文件仍为 19 和 2 个。
- Python 3.12 独立快照分别验证项目任务实例化、会商填表、项目隔离和管理路由。默认 13、广东 21、江苏 16 项通过，含三份临时清单核验。另行对照的 `app/core/fetcher_worker_proxy_test.py` 一项用例预期 200，基线和拆分后都返回 401。未验证生产调度、模板和真实数据源，旧 Python 模块导入方需迁移到新包。仅本地提交，未发布或重启服务。

## 第四轮会商报表验证

- 与 `9ecef71a` 对照十张表的配置及顺序。使用 openpyxl 内存工作簿和模拟查询，按全国、全省、两者同时存在三种模板，组合批量查询成功或失败、地区数据缺失和广东审核值有无。48 组共 320 张表的单元格值、公式、查询参数和周期缓存均一致。
- 两个独立 Git 快照均用 Python 3.12 运行新增的 `tests/fetchers/test_consultation_pollutant_sheets.py` 与原有的 `tests/fetchers/test_consultation_supplement_fetchers.py`。新增 3 例均通过。补充抓取器的两个原有失败均保留，分别是调度器中找不到预期任务、初始化时没有运行中的事件循环。
- 广东、江苏、江西、许昌的模拟合并未新增冲突，两个修改的生产模块在各合并树编译通过。未接入真实数据源或执行部署机上的定时任务。仓库外若直接引用 `DistrictFieldNormalizer`、`CityDayFieldNormalizer` 或原有的私有填表方法，需要同步调整。

## 第三轮跨项目验证

以 `afde26f8` 为本轮基线。下表的模式数为共享模式与项目在工具清单中声明的模式去重后的可解析组合数，包括子模式和内部模式。工具数为独立测试进程中成功加载的全局注册表大小。项目间会重复计数，同一项目内的模式可共享工具。

| 项目与本地快照 | 清单声明工具数 | 核对模式数 | 按需工具项数 | 注册工具数（前后相同） |
| --- | ---: | ---: | ---: | ---: |
| 默认 `main` | 0 | 22 | 0 | 106 |
| 广东 `cfc1d5c7` | 22 | 36 | 45 | 128 |
| 江苏 `0e37e36a` | 37 | 40 | 70 | 144 |
| 江西 `7feb86ff` | 11 | 26 | 32 | 109 |
| 许昌 `966f33ad` | 8 | 22 | 8 | 106 |

- 用 `git merge-tree` 分别把两份共享代码与同一项目快照组合，仅在临时验证树对存量冲突使用 `-Xours` 保留项目侧冲突片段。真实项目分支、配置和部署实例均未修改。常规合并预检相对本轮基线无新增冲突文件，广东 0、江苏 1、江西 19、许昌 2。合并时仍需单独处理已有冲突。
- 代入各自 `project.yaml` 比较 146 个模式组合的有序工具清单、按需候选集合和异常路径，逐项一致。另核对了本地的 `origin/xuchang` 快照 `26d44d4d`。工具注册调用按源码顺序比较语法树，注册参数一致。
- 在独立临时目录中通过 `PROJECT` 指定各项目，分别加载全局注册表，合计 593 个注册项的名称、优先级、函数参数、返回定义及元数据一致。这项验证可发现静态清单以外的注册变化，未执行真实业务请求。
- 使用 Python 3.12.10，按仓库测试设置兼容 Windows 的 `fcntl`，隔离外部网络和数据目录。对照测试覆盖 Agent 路由、插件、工具、报告、知识库和工单审核。清理前 664 通过、33 失败、9 跳过，清理后 670 通过、33 失败、9 跳过。原 706 个用例逐项状态相同，新增 6 个用例全部通过。为兼容江西的旧合并冲突，最后将 `get_weather_data` 的加载块保留为原写法，复跑相关测试 133 通过、4 跳过，并用最终版本完成上表的注册验证。
- 三个本地统计文件各覆盖 4、19、1 个工具，共 23 个不同工具。缺少部署实例的完整调用记录，未据此认定工具闲置。保留许昌插件声明的 `aggregate_data`、广东组分模式、污染事件取证直接调用的 PMF、济宁试点和江西仍引用的考试组卷模块。
- 兼容边界包括仓库外 Python 直接导入或调用。清理了 `ReportTemplateParser`、`ReportDataMatcher`、`ReportDocxBuilder`、`ChartImageRenderer`、`ConfigCrypto`、`create_test_executor`、`with_test_tools` 参数及未调用的 Agent/执行器便捷方法。现有 HTTP 查询入口、全局工具管理接口与显式 `tool_registry` 注入保留。

### 第三轮存量失败分布

| 文件（相对 backend） | 失败 |
| --- | ---: |
| `tests/test_llm_service_api_modes.py` | 11 |
| `tests/test_ops_audit_phase2_modularization.py` | 4 |
| `tests/api/test_sse_route_responses.py` | 3 |
| `tests/test_ops_flowchart_tool_registry.py`、`tests/test_social_tool_registry.py`、`tests/tools/analysis/test_ops_work_order_audit_tool.py`、`tests/test_ops_audit_semantic_timeout.py` | 各 2 |
| `tests/test_expert_mode_tool_scope.py`、`tests/test_report_package_tool_exposure.py`、`tests/services/report/test_html_docx_bridge.py`、`tests/tools/gisctl/test_registry.py`、`tests/browser/test_profiles.py`、`app/agent/context/client_channel_spec.py`、`app/agent/prompts/session_resource_tool_registry_test.py` | 各 1 |

## 前两轮验证边界

- 用 Python 3.12.10 将两份 Git 快照中的 `backend`、`config`、`modules`、`projects` 分别解包到独立临时目录，使用独立数据目录、相同依赖和固定哈希种子。项目指定的 M 盘 Python 3.11 不可用。Windows 测试依赖仓库现有的 `fcntl` 替身。
- 选择覆盖改动路径的后端测试，清理前 325 通过、49 失败、11 跳过，清理后 330 通过、49 失败、11 跳过。原有 385 个用例按 pytest 节点逐个比对，状态无变化。新增的 4 个 PMF 和 1 个工单审核测试通过。
- 默认项目的 106 个注册工具逐项比对名称、优先级、函数参数和返回定义，结果一致。PMF 新旧代码的 94 组对照覆盖截断、样本校验、矩阵和模拟的分解成功及回退路径。
- 前端 37 个图表相关测试通过。40 组新旧 3D 配置与提示框文本比对一致。在 main 的 `frontend` 执行 `npm run build:standalone` 成功。构建产物包含统一文档资源入口，两种旧资源路径均未检出。
- 只验证了仓库内可见调用、选定测试与默认项目配置。未覆盖生产服务、外部脚本、真实模型和所有项目端到端流程。依赖已删除模块的仓库外导入方存在兼容风险。

### 存量失败分布

| 文件（相对 backend） | 失败 |
| --- | ---: |
| `tests/test_visualization_spec.py` | 18 |
| `tests/test_llm_service_api_modes.py` | 11 |
| `tests/test_udf_v2_full_chain.py` | 4 |
| `tests/test_ops_audit_phase2_modularization.py` | 4 |
| `tests/test_execute_echarts_python_tool.py` | 3 |
| `tests/test_analysis_data_resource_refs.py` | 3 |
| `tests/tools/analysis/test_ops_work_order_audit_tool.py` | 2 |
| `tests/test_parse_pdf_tool.py` | 1 |
| `tests/tools/test_execute_python_error_suggestions.py` | 1 |
| `tests/test_expert_mode_tool_scope.py` | 1 |
| `app/agent/context/client_channel_spec.py` | 1 |

## 前两轮合并预检与剩余工作

使用 `git merge-tree` 预检本地分支，未变更项目分支或部署实例。

- 广东 `cfc1d5c7` 可自动合并。旧的内联 `RULE_CATALOG` 会被模块化配置覆盖。广东分支也改过旧表，本次保留 210 行以避免合并冲突。两边同步后可一并移除。
- 江苏及许昌已有冲突，本次没有新增。江西 `7feb86ff` 较基线新增一处删除与修改冲突。江西仅将 `backend/app/utils/data_format_converter.py` 从 100644 改为 100755，文件内容未变。按目前引用情况，合并时可保留 main 的删除。
- 剩余代码中，按去掉首尾空白后连续 10 行以上相同的片段粗筛，重复副本约 6,320 行。该数字包含不同业务场景共享的局部结构，不能全部直接删除。未从 Web、worker、嵌入服务三个入口连通的模块还包括命令行、迁移、测试和项目动态加载的代码。
- 继续精简应先覆盖现有测试缺口。高收益候选为会商报表的缓存与非缓存填表逻辑、工具与技能管理页相同样式、知识库新建与编辑表单。广东组件查询迁移、待定的后台抓取链、济宁试点及动态搜索提供方均保留。
