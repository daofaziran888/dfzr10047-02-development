<template>
  <section class="supplement-panel" data-testid="supplement-panel">
    <header class="supplement-head">
      <div>
        <h3>缺片补投工作台</h3>
        <p class="page-desc">
          按目标位置与产物轮次领取缺片，服务端核定本次实际补出的轮次/片号/版本；
          旧件与重解析替换件并排展示，同号分片各自跟踪已收、待写、待核对。
        </p>
      </div>
      <button class="btn ghost" type="button" data-testid="supplement-refresh" @click="reload">
        刷新缺片视图
      </button>
    </header>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
    <p v-if="!loading && !view?.缺片分组.length" class="empty-state">
      该投递记录暂无待处理缺片，或尚未登记分片清单。
    </p>

    <div v-for="group in view?.缺片分组 ?? []" :key="group.片号" class="shard-group" data-testid="shard-group">
      <div class="shard-title">第 {{ group.片号 }} 片 · 旧件与替换件并排</div>
      <div class="shard-columns">
        <article v-if="group.旧件" class="shard-card old" data-testid="shard-old">
          <div class="shard-card-head">
            <span class="shard-badge">旧件</span>
            <span :class="['shard-state', stateClass(group.旧件.分片状态)]">{{ group.旧件.分片状态 }}</span>
          </div>
          <dl class="shard-meta">
            <dt>轮次 / 版本</dt>
            <dd>{{ group.旧件.轮次 }} / {{ group.旧件.产物版本 }}</dd>
            <dt>实际收件</dt>
            <dd>{{ group.旧件.实际收件内容 || '—' }}</dd>
            <dt>处理工单</dt>
            <dd>{{ group.旧件.工单号 || '未领取' }}</dd>
            <dt>台账回执</dt>
            <dd>{{ group.旧件.台账回执号 || '—' }}</dd>
          </dl>
          <div class="shard-actions">
            <button
              v-for="action in group.旧件.可执行操作"
              :key="action"
              class="link"
              type="button"
              :data-testid="`act-old-${group.片号}-${action}`"
              @click="onAction(group.旧件, action)"
            >
              {{ action }}
            </button>
          </div>
        </article>

        <article
          v-for="rep in group.替换件"
          :key="`${rep.轮次}-${rep.片号}`"
          class="shard-card replacement"
          data-testid="shard-replacement"
        >
          <div class="shard-card-head">
            <span class="shard-badge alt">替换件 · {{ rep.关联替换件 }}</span>
            <span :class="['shard-state', stateClass(rep.分片状态)]">{{ rep.分片状态 }}</span>
          </div>
          <dl class="shard-meta">
            <dt>轮次 / 版本</dt>
            <dd>{{ rep.轮次 }} / {{ rep.产物版本 }}</dd>
            <dt>实际收件</dt>
            <dd>{{ rep.实际收件内容 || '—' }}</dd>
            <dt>处理工单</dt>
            <dd>{{ rep.工单号 || '未领取' }}</dd>
            <dt>台账回执</dt>
            <dd>{{ rep.台账回执号 || '—' }}</dd>
          </dl>
          <div class="shard-actions">
            <button
              v-for="action in rep.可执行操作"
              :key="action"
              class="link"
              type="button"
              :data-testid="`act-rep-${group.片号}-${action}`"
              @click="onAction(rep, action)"
            >
              {{ action }}
            </button>
          </div>
        </article>
      </div>
    </div>

    <div v-if="view?.实际写入台账?.length" class="ledger-box" data-testid="write-ledger">
      <h4>实际写入台账（按轮次+片号去重，迟到/重复回执只记一次）</h4>
      <table class="data-table">
        <thead>
          <tr>
            <th>轮次</th><th>片号</th><th>产物版本</th><th>回执号</th><th>实际收件内容</th><th>写入时间</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(entry, idx) in view.实际写入台账" :key="idx">
            <td>{{ entry.轮次 }}</td>
            <td>{{ entry.片号 }}</td>
            <td>{{ entry.产物版本 }}</td>
            <td>{{ entry.回执号 }}</td>
            <td>{{ entry.实际收件内容 }}</td>
            <td>{{ entry.写入时间 }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="activeFragment" class="modal-backdrop" data-testid="shard-modal">
      <form class="modal" @submit.prevent="confirmModal">
        <h3>{{ modalTitle }}</h3>
        <p class="page-desc">
          {{ activeFragment.轮次 }} 轮次 · 第 {{ activeFragment.片号 }} 片 ·
          登记版本 {{ activeFragment.产物版本 }}
        </p>

        <template v-if="modalKind === 'receipt'">
          <label class="create-field">
            <span>回执结论</span>
            <select v-model="form.outcome" data-testid="field-outcome">
              <option value="写入成功">写入成功</option>
              <option value="写入未知">写入未知（改走目标核对）</option>
            </select>
          </label>
          <label class="create-field">
            <span>回执产物版本（服务端将做版本回查）</span>
            <input v-model="form.version" data-testid="field-version" required />
          </label>
          <label class="create-field">
            <span>实际收件内容</span>
            <input v-model="form.content" data-testid="field-content" />
          </label>
        </template>

        <template v-else-if="modalKind === 'verify'">
          <label class="create-field">
            <span>目标端核对结果</span>
            <select v-model="form.targetPresent" data-testid="field-target-present">
              <option value="true">目标已写（补齐确认依据）</option>
              <option value="false">目标缺失（重回待写，沿本工单补写）</option>
            </select>
          </label>
          <label class="create-field">
            <span>核对到的实际分片内容</span>
            <input v-model="form.observedContent" data-testid="field-observed" />
          </label>
        </template>

        <template v-else>
          <p class="read-only-content">{{ activeFragment.实际收件内容 || '暂无收件内容' }}</p>
          <p class="page-desc">已确认分片的收件内容只读，迟到/重复回执不会改写。</p>
        </template>

        <div class="page-actions">
          <button class="btn" type="button" @click="activeFragment = null">
            {{ modalKind === 'view' ? '关闭' : '取消' }}
          </button>
          <button
            v-if="modalKind !== 'view'"
            class="btn primary"
            type="submit"
            :disabled="submitting"
            data-testid="shard-modal-submit"
          >
            {{ submitting ? '提交中…' : '确认提交' }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { ref } from 'vue'

import {
  claimMissing,
  completeOrder,
  fetchMissingView,
  submitReceipt,
  switchToVerify,
  verifyTarget,
  type FragmentView,
  type MissingView,
} from '@/api/supplement'

const props = defineProps<{ deliverNo: string }>()

const view = ref<MissingView | null>(null)
const loading = ref(false)
const errorMessage = ref('')
const submitting = ref(false)
const activeFragment = ref<FragmentView | null>(null)
const modalKind = ref<'claim' | 'receipt' | 'verify' | 'view'>('claim')
const form = ref({
  outcome: '写入成功',
  version: '',
  content: '',
  targetPresent: 'true',
  observedContent: '',
})

function nowText(): string {
  return new Date().toISOString().slice(0, 19)
}

function stateClass(state: string): string {
  if (state === '已收') return 'state-received'
  if (state === '待核对') return 'state-verify'
  return 'state-writable'
}

const modalTitle = ref('')

async function reload() {
  loading.value = true
  errorMessage.value = ''
  try {
    view.value = await fetchMissingView(props.deliverNo)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '缺片视图读取失败'
  } finally {
    loading.value = false
  }
}

function openModal(fragment: FragmentView, kind: typeof modalKind.value, title: string) {
  activeFragment.value = fragment
  modalKind.value = kind
  modalTitle.value = title
  form.value = {
    outcome: '写入成功',
    version: fragment.产物版本,
    content: '',
    targetPresent: 'true',
    observedContent: '',
  }
}

function onAction(fragment: FragmentView, action: string) {
  errorMessage.value = ''
  switch (action) {
    case '领取缺片':
      void doClaim(fragment)
      break
    case '登记补投回执':
      openModal(fragment, 'receipt', '登记补投回执')
      break
    case '改走核对':
      void doSwitchVerify(fragment)
      break
    case '核对目标实际分片':
      openModal(fragment, 'verify', '核对目标实际分片')
      break
    case '查看收件内容':
      openModal(fragment, 'view', '已确认收件内容（只读）')
      break
    default:
      errorMessage.value = `未识别的操作：${action}`
  }
}

async function doClaim(fragment: FragmentView) {
  submitting.value = true
  try {
    const result = await claimMissing(
      props.deliverNo,
      fragment.轮次,
      Number(fragment.片号),
      nowText(),
    )
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '领取失败'
  } finally {
    submitting.value = false
  }
}

async function doSwitchVerify(fragment: FragmentView) {
  if (!fragment.工单号) {
    errorMessage.value = '该分片没有处理中工单，不能改走核对'
    return
  }
  submitting.value = true
  try {
    const result = await switchToVerify(fragment.工单号)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '改走核对失败'
  } finally {
    submitting.value = false
  }
}

async function confirmModal() {
  const fragment = activeFragment.value
  if (!fragment || modalKind.value === 'view') {
    activeFragment.value = null
    return
  }
  if (!fragment.工单号) {
    activeFragment.value = null
    return
  }
  submitting.value = true
  try {
    if (modalKind.value === 'receipt') {
      const result = await submitReceipt(
        fragment.工单号,
        form.value.outcome as '写入成功' | '写入未知',
        form.value.version,
        form.value.content,
        nowText(),
      )
      if (!result.ok) throw new Error(result.message)
    } else if (modalKind.value === 'verify') {
      const result = await verifyTarget(
        fragment.工单号,
        form.value.targetPresent === 'true',
        form.value.observedContent,
        nowText(),
      )
      if (!result.ok) throw new Error(result.message)
    }
    // 分片确认收件后顺手尝试办结工单；未到终态时服务端会返回提示，忽略即可。
    await completeOrder(fragment.工单号).catch(() => undefined)
    activeFragment.value = null
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    submitting.value = false
  }
}

void reload()
</script>
