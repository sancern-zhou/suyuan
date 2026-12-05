// 工作台主工作面的包装组件共用的一小段逻辑。
import { ref, watch } from 'vue'
import { useWorkbenchContext } from '@/components/workbench/useWorkbench.js'

// 人工处置后，证据要按最新状态重新取数。处置后进入下一条时骨架会按工作项重建主工作面，
// 只有处置后仍留在原项（例如正在看"全部"阶段）才需要在这里重建。
// 只对本组件挂载之后才开始的那次处置生效：刷新队列期间骨架可能已经为下一条挂载了新的
// 主工作面，那次处置不是它的，不能让它多取一遍数。
export function useRevisionAfterDecision() {
  const wb = useWorkbenchContext()
  const revision = ref(0)
  let decidingHere = false
  watch(() => wb.deciding, deciding => {
    if (deciding) {
      decidingHere = true
    } else if (decidingHere) {
      decidingHere = false
      revision.value += 1
    }
  })
  return revision
}
