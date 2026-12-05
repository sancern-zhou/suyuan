// 工作台场景包的注册入口。
//
// 这是共享文件：main 保持为空，侧栏不会出现任何工作台，界面与接入前一致。
// 项目分支合并 main 后在此按包名 import 自己的场景包，每个包一行，不写项目判断；
// 场景包在被 import 时调用 registerWorkbench 完成注册。注册必须在应用挂载前
// 同步完成——侧栏只读取启动时的注册表。

import './components/management/jiangsuFaultWorkOrderReviewWorkbench.js'
import './components/management/jiangsuSmartEventWorkbench.js'
