"""缺片补投工作台路由：分片登记、领取缺片、补投回执、目标核对与重解析替换件协同。

路由层只做参数透传，所有业务判断（版本回查、台账去重、状态流转）都在领域服务内。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.schemas import (
    FragmentInitPayload,
    ReplacementPartPayload,
    SupplementClaimPayload,
    SupplementReceiptPayload,
    SupplementVerifyPayload,
)
from app.services.reparse_task import ReparseTaskService
from app.services.result_deliver import ResultDeliverService
from app.services.supplement_workbench import SupplementWorkbenchService

router = APIRouter(prefix="/api/supplement", tags=["缺片补投工作台"])

deliver_svc = ResultDeliverService()
workbench_svc = SupplementWorkbenchService()
reparse_svc = ReparseTaskService()


def _result(ok: bool, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": ok, "message": message}
    payload.update(extra)
    return payload


@router.post("/fragments/init")
def init_fragments(payload: FragmentInitPayload) -> dict[str, Any]:
    ok, message = deliver_svc.ensure_fragments(
        payload.deliver_no, payload.part_count, payload.version,
        missing_parts=payload.missing_parts, round_no=payload.round_no)
    return _result(ok, message)


@router.get("/fragments")
def list_fragments(deliver_no: str | None = None) -> dict[str, Any]:
    return _result(True, "分片清单", items=deliver_svc.list_fragments(deliver_no))


@router.get("/missing-view/{deliver_no}")
def missing_view(deliver_no: str) -> dict[str, Any]:
    if deliver_svc._find(deliver_no) is None:
        return _result(False, f"投递记录 {deliver_no} 不存在")
    return _result(True, "缺片视图（旧件与替换件并排）", view=workbench_svc.missing_view(deliver_no))


@router.post("/orders/claim")
def claim_missing(payload: SupplementClaimPayload) -> dict[str, Any]:
    ok, message, order = workbench_svc.claim_missing(
        payload.deliver_no, payload.round_no, payload.part_no,
        payload.operator, payload.claim_time)
    return _result(ok, message, order=order)


@router.get("/orders")
def list_orders(deliver_no: str | None = None) -> dict[str, Any]:
    return _result(True, "补投工单", items=workbench_svc.list_orders(deliver_no))


@router.post("/orders/{order_no}/receipts")
def submit_receipt(order_no: str, payload: SupplementReceiptPayload) -> dict[str, Any]:
    ok, message, receipt = workbench_svc.submit_receipt(
        order_no, payload.outcome, payload.version,
        payload.content, payload.receipt_time)
    return _result(ok, message, receipt=receipt)


@router.post("/orders/{order_no}/switch-verify")
def switch_to_verify(order_no: str) -> dict[str, Any]:
    ok, message = workbench_svc.switch_to_verify(order_no)
    return _result(ok, message)


@router.post("/orders/{order_no}/verify")
def verify_target(order_no: str, payload: SupplementVerifyPayload) -> dict[str, Any]:
    ok, message, receipt = workbench_svc.verify_target_fragment(
        order_no, payload.target_present, payload.observed_content, payload.verify_time)
    return _result(ok, message, receipt=receipt)


@router.post("/orders/{order_no}/complete")
def complete_order(order_no: str) -> dict[str, Any]:
    ok, message = workbench_svc.complete_order(order_no)
    return _result(ok, message)


@router.get("/receipts")
def list_receipts(order_no: str | None = None) -> dict[str, Any]:
    return _result(True, "补投回执", items=workbench_svc.list_receipts(order_no))


@router.post("/reparse/{task_no}/replacements")
def produce_replacement(task_no: str, payload: ReplacementPartPayload) -> dict[str, Any]:
    ok, message, fragment = reparse_svc.produce_replacement_part(
        task_no, payload.deliver_no, payload.part_no,
        payload.version, round_no=payload.round_no)
    return _result(ok, message, fragment=fragment)


@router.post("/reparse/{task_no}/sync-delivery")
def sync_delivery(task_no: str) -> dict[str, Any]:
    ok, message, detail = reparse_svc.sync_workbench_delivery(task_no)
    return _result(ok, message, detail=detail)


@router.get("/reparse/{task_no}/replacement-status")
def replacement_status(task_no: str) -> dict[str, Any]:
    return _result(True, "替换件协同状态", status=reparse_svc.replacement_status(task_no))
