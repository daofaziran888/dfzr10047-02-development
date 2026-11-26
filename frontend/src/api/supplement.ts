/**
 * 缺片补投工作台 API：分片缺片视图、领取、回执、核对与重解析替换件协同。
 * 与后端 /api/supplement 路由一一对应，路由层不做业务判断。
 */
import { request } from './client'

export type FragmentView = {
  id: number
  投递记录编号: string
  轮次: string
  片号: string
  产物版本: string
  分片状态: string
  实际收件内容: string
  关联替换件: string
  工单号: string
  台账回执号: string
  可执行操作: string[]
  已收: boolean
}

export type MissingGroup = {
  片号: number
  旧件: FragmentView | null
  替换件: FragmentView[]
}

export type MissingView = {
  投递记录编号: string
  目标位置: string
  分片总数: string
  缺片分组: MissingGroup[]
  实际写入台账: Record<string, string>[]
}

export type SupplementOrder = {
  补投工单号: string
  投递记录编号: string
  目标位置: string
  领取轮次: string
  领取片号: string
  产物版本: string
  实际补出轮次: string
  实际补出片号: string
  实际补出版本: string
  工单状态: string
  领取人: string
  领取时间: string
  最近回执号: string
  处置结论: string
}

type Envelope<T> = { ok: boolean; message: string } & T

type SimpleResult = { ok: boolean; message: string }

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<Envelope<T>> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return (await response.json()) as Envelope<T>
}

export async function fetchMissingView(deliverNo: string): Promise<MissingView> {
  const response = await request(`/api/supplement/missing-view/${encodeURIComponent(deliverNo)}`)
  const body = (await response.json()) as Envelope<{ view: MissingView }>
  if (!body.ok) throw new Error(body.message)
  return body.view
}

export async function fetchOrders(deliverNo?: string): Promise<SupplementOrder[]> {
  const query = deliverNo ? `?deliver_no=${encodeURIComponent(deliverNo)}` : ''
  const response = await request(`/api/supplement/orders${query}`)
  const body = (await response.json()) as Envelope<{ items: SupplementOrder[] }>
  return body.items
}

export function claimMissing(
  deliverNo: string,
  roundNo: string,
  partNo: number,
  claimTime: string,
): Promise<Envelope<{ order: SupplementOrder }>> {
  return postJson('/api/supplement/orders/claim', {
    deliver_no: deliverNo,
    round_no: roundNo,
    part_no: partNo,
    operator: 'on-call',
    claim_time: claimTime,
  })
}

export function submitReceipt(
  orderNo: string,
  outcome: '写入成功' | '写入未知',
  version: string,
  content: string,
  receiptTime: string,
): Promise<Envelope<{ receipt: Record<string, unknown> }>> {
  return postJson(`/api/supplement/orders/${encodeURIComponent(orderNo)}/receipts`, {
    outcome,
    version,
    content,
    receipt_time: receiptTime,
  })
}

export function switchToVerify(orderNo: string): Promise<SimpleResult> {
  return postJson(`/api/supplement/orders/${encodeURIComponent(orderNo)}/switch-verify`, {})
}

export function verifyTarget(
  orderNo: string,
  targetPresent: boolean,
  observedContent: string,
  verifyTime: string,
): Promise<Envelope<{ receipt: Record<string, unknown> }>> {
  return postJson(`/api/supplement/orders/${encodeURIComponent(orderNo)}/verify`, {
    target_present: targetPresent,
    observed_content: observedContent,
    verify_time: verifyTime,
  })
}

export function completeOrder(orderNo: string): Promise<SimpleResult> {
  return postJson(`/api/supplement/orders/${encodeURIComponent(orderNo)}/complete`, {})
}
