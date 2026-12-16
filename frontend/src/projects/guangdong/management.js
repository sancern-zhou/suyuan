import OpsAuditEvaluationPanel from './OpsAuditEvaluationPanel.vue'

export default [
  {
    id: 'ops-audit-evaluation',
    component: OpsAuditEvaluationPanel,
    icon: `
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M4 6.5h9M4 12h6M4 17.5h7" />
        <path d="m14.5 15.5 2.2 2.2 4.3-4.3" />
      </svg>
    `,
    settingsGroup: true,
    name: '评测标注',
    abbr: '评测',
    desc: '按待标注清单复核工单审核结果',
    adminOnly: true,
    badge: '管理',
    isAction: true,
    requiredModule: 'legacy',
    requiredFeature: 'ops_audit_evaluation',
    evaluationCenter: { label: '工单审核' }
  }
]
