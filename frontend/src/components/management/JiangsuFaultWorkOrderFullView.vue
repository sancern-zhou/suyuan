<template>
  <!-- 版式与运维平台故障工单详情页（FaultOrder.vue）一致：步骤条 → 工单类型 → 工单信息 →
       故障设备 → 步骤处理（故障处理/运维单位复核）→ 日志表；工单标题只在"工单信息"里出现一次。
       工单审核页左栏与智能事件工作台「关联故障工单」共用，派生逻辑在 jiangsuFaultWorkOrderView.js -->
  <div class="wor-wo">
    <ol v-if="view.steps.length" class="wor-wo-step" aria-label="工单步骤">
      <li v-for="(step, index) in view.steps" :key="index" class="wor-wo-step-item" :class="{ 'is-done': step.statusKey !== 'pending' }">
        <div class="wor-wo-step-inner">
          <span class="wor-wo-step-icon" :class="`is-icon${step.icon}`" aria-hidden="true"></span>
          <span class="wor-wo-step-title">{{ step.name }}</span>
          <span v-if="step.user" class="wor-wo-step-sub">{{ step.user }}</span>
          <span v-if="step.time" class="wor-wo-step-sub is-date">{{ shortStepDate(step.time) }}</span>
          <span v-else-if="step.statusText === '进行中'" class="wor-wo-step-sub is-doing">{{ step.statusText }}</span>
        </div>
      </li>
    </ol>
    <p v-if="view.infoType" class="wor-wo-maintitle">{{ view.infoType }}</p>
    <template v-if="view.infoFacts.length">
      <h5 class="wor-wo-heading">工单信息</h5>
      <dl class="wor-order-facts is-rows">
        <div v-for="field in view.infoFacts" :key="field.key" class="wor-order-fact">
          <dt>{{ field.label }}</dt>
          <dd>{{ field.value }}</dd>
        </div>
      </dl>
    </template>
    <!-- 故障设备：平台详情页只展示设备类型/品牌/编号/型号四项，故障现象取工单补充内容 -->
    <template v-if="view.faultDeviceFacts.length || view.symptomFact">
      <h5 class="wor-wo-heading">故障设备</h5>
      <dl class="wor-order-facts is-rows">
        <div v-for="field in view.faultDeviceFacts" :key="field.key" class="wor-order-fact">
          <dt>{{ field.label }}</dt>
          <dd>{{ field.value }}</dd>
        </div>
        <div v-if="view.symptomFact" class="wor-order-fact">
          <dt>{{ view.symptomFact.label }}</dt>
          <dd>{{ view.symptomFact.value }}</dd>
        </div>
      </dl>
    </template>
    <!-- 步骤处理：平台 FaultStepList 的只读版——故障处理看 是否作废/远程处理/处理方式/处理说明，
         运维单位审核/审批看 是否通过/审核说明，处理人/时间在提交后展示，附件按步骤挂 -->
    <template v-for="section in view.stepSections" :key="section.key">
      <h5 class="wor-wo-heading">{{ section.title }}</h5>
      <dl v-if="section.rows.length" class="wor-order-facts is-rows">
        <div v-for="field in section.rows" :key="field.key" class="wor-order-fact">
          <dt>{{ field.label }}</dt>
          <dd>{{ field.value }}</dd>
        </div>
      </dl>
      <JiangsuWorkOrderAttachments v-if="section.attachments.length" :attachments="section.attachments" @preview="emit('preview', $event)" />
    </template>
    <!-- 日志表：平台 OrderLogs 的 8 列只读表格；窄栏放不下时横向滑动 -->
    <template v-if="view.logs.length">
      <h5 class="wor-wo-heading">日志表</h5>
      <div class="wor-wo-table-wrap">
        <table class="wor-wo-table">
          <thead>
            <tr>
              <th>序号</th>
              <th>步骤</th>
              <th>处理人</th>
              <th>开始时间</th>
              <th>结束时间</th>
              <th>说明</th>
              <th>处理状态</th>
              <th>超时信息</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="log in view.logs" :key="log.index">
              <td>{{ log.index }}</td>
              <td>{{ log.step }}</td>
              <td>{{ log.user }}</td>
              <td>{{ log.start ? factValue(log.start) : '' }}</td>
              <td>{{ log.end ? factValue(log.end) : '' }}</td>
              <td class="is-text">{{ log.remark }}</td>
              <td>{{ log.status }}</td>
              <td>{{ log.over }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import JiangsuWorkOrderAttachments from './JiangsuWorkOrderAttachments.vue'
import { factValue, faultWorkOrderView, shortStepDate } from '@/services/jiangsuFaultWorkOrderView.js'

const props = defineProps({
  // 工单审核页 work_order 来源同构：order（清单字段）+ wo/details/workFlowInfo/faultDevice/changeDevice/attachments
  data: { type: Object, required: true },
  // attachmentItems() 整理好的附件条目（带 url 与加载状态）；附件由调用方取文件
  attachments: { type: Array, default: () => [] },
  // 清单与主表都没有站点、标题时的兜底
  siteName: { type: String, default: '' },
  title: { type: String, default: '' },
})
const emit = defineEmits(['preview'])

const view = computed(() => faultWorkOrderView(props.data, {
  siteName: props.siteName, title: props.title, attachments: props.attachments,
}))
</script>

<style scoped>
.wor-wo { min-width: 0; }
.wor-order-facts { margin: 0; }
.wor-order-facts dt {
  margin-top: 8px;
  color: var(--text-3);
  font-size: 12px;
}
.wor-order-facts dd {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 19px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
/* —— 运维平台故障工单详情版式（FaultOrder.vue 1000px 版适配 330px 窄栏）—— */
/* 步骤条：平台 working-order-step 的节点圆标与连接线；已处理/进行中彩色，未处理灰显 */
.wor-wo-step {
  display: flex;
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
  user-select: none;
}
.wor-wo-step-item {
  position: relative;
  display: flex;
  flex: 1;
  justify-content: center;
  text-align: center;
  opacity: 0.4;
  filter: grayscale(100%);
}
.wor-wo-step-item.is-done { opacity: 1; filter: grayscale(0); }
.wor-wo-step-item::before,
.wor-wo-step-item::after {
  content: '';
  position: absolute;
  top: 16px;
  width: calc(50% - 33px);
  height: 2px;
  background-color: #3d95f2;
}
.wor-wo-step-item::before { left: 0; }
.wor-wo-step-item::after { right: 0; }
.wor-wo-step-item:first-child::before,
.wor-wo-step-item:last-child::after { display: none; }
.wor-wo-step-inner {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 66px;
}
.wor-wo-step-icon {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background-color: #3d95f2;
  background-size: cover;
}
.wor-wo-step-icon.is-icon1 { background-image: url('../../assets/workorder/work-icon1.png'); }
.wor-wo-step-icon.is-icon2 { background-image: url('../../assets/workorder/work-icon2.png'); }
.wor-wo-step-icon.is-icon3 { background-image: url('../../assets/workorder/work-icon3.png'); }
.wor-wo-step-icon.is-icon4 { background-image: url('../../assets/workorder/work-icon4.png'); }
.wor-wo-step-title {
  margin-top: 2px;
  font-size: 11px;
  font-weight: bold;
  line-height: 15px;
  color: var(--text-1);
  white-space: nowrap;
}
.wor-wo-step-sub {
  max-width: 66px;
  font-size: 10px;
  line-height: 13px;
  color: var(--text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wor-wo-step-sub.is-date { color: var(--text-3); }
.wor-wo-step-sub.is-doing { color: #3d95f2; }
/* 平台详情页顶部的大标题（工单类型）在窄栏缩为居中小标题 */
.wor-wo-maintitle { margin: 8px 0 0; text-align: center; font-size: 13px; color: var(--text-2); }
/* 分区标题：平台 working-order-title 的蓝色左竖条样式 */
.wor-wo-heading {
  height: 16px;
  margin: 14px 0 8px;
  padding-left: 12px;
  font-size: 13px;
  line-height: 16px;
  font-weight: bold;
  color: var(--text-1);
  border-left: 5px solid #488fff;
}
/* 字段行：平台 working-order-content 的「标签两端对齐＋：」同行行式 */
.wor-order-facts.is-rows { padding-left: 2px; }
.wor-order-fact {
  display: flex;
  align-items: flex-start;
  margin-top: 6px;
  font-size: 12px;
  line-height: 18px;
}
.wor-order-fact dt {
  /* 64px 放得下 4 字标签＋全角冒号不折行；两端对齐是平台 order-text 的行式 */
  flex: 0 0 64px;
  margin-top: 0;
  color: var(--text-2);
  text-align: justify;
  text-align-last: justify;
}
.wor-order-fact dt::after { content: '：'; }
.wor-order-fact dd {
  flex: 1;
  min-width: 0;
  margin: 0;
  color: var(--text-1);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
/* 日志表：平台 working-order-table（表头 #e3effc、边框 #becad7）；窄栏放不下时横向滑动 */
.wor-wo-table-wrap {
  margin-top: 2px;
  overflow-x: auto;
}
.wor-wo-table {
  width: 100%;
  min-width: 620px;
  border-collapse: collapse;
  font-size: 12px;
  line-height: 18px;
  color: var(--text-1);
}
.wor-wo-table th,
.wor-wo-table td {
  padding: 4px 6px;
  border: 1px solid #becad7;
  text-align: center;
  vertical-align: top;
}
.wor-wo-table th {
  background: #e3effc;
  font-weight: bold;
  white-space: nowrap;
}
/* 单元格不换行：列宽由内容撑开，超出部分交给外层横向滑条 */
.wor-wo-table td { white-space: nowrap; }
.wor-wo-table td.is-text { min-width: 120px; text-align: left; white-space: normal; word-break: break-all; }
</style>
