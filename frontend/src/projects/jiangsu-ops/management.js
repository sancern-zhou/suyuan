import { defineAsyncComponent } from 'vue'

export default [{
  id: 'jiangsu-review-evaluation', name: '研判评测', abbr: '评测', badge: '管理',
  component: defineAsyncComponent(() => import('./JiangsuReviewEvaluationPanel.vue')),
  settingsGroup: true, isAction: true, adminOnly: true, requiredModule: 'legacy',
  requiredFeature: 'jiangsu_review_evaluation',
  evaluationCenter: { label: '研判评测' },
}]
