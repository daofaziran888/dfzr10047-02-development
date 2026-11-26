"""缺片补投工作台领域服务：按目标和产物轮次领取缺片并产出补投回执数据集。

状态机口径：
- 领取时由服务端确定本次实际补出的轮次/片号/版本，值班员不能自行指定；
- 补投回执写入结果未知时可改走核对，核对目标实际分片后再决定确认或重回待写；
- 所有写入都经结果投递服务的版本回查与实际写入台账去重，
  旧回执不能抵扣另一轮缺片，迟到确认和重复补投只记一次实际写入。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.result_deliver import (
    FRAGMENT_RECEIVED,
    FRAGMENT_TO_VERIFY,
    FRAGMENT_WRITABLE,
    OLD_ROUND,
    ResultDeliverService,
)
from app.store import store

ORDER_ACTIVE_STATUSES = ("待处理", "处理中")


class SupplementWorkbenchService(BaseModuleService):
    MODULE = "supplement_order"
    ENTITY = "补投工单"

    def __init__(self) -> None:
        # 工作台自身不进通用模块注册表，仅复用 store 与服务骨架。
        self.deliver_service = ResultDeliverService()

    # ------------------------------------------------------------------
    def order_rows(self) -> list[dict[str, Any]]:
        return store.rows(self.MODULE)

    def receipt_rows(self) -> list[dict[str, Any]]:
        return store.rows("supplement_receipt")

    def _find_order(self, order_no: str) -> dict[str, Any] | None:
        for row in self.order_rows():
            if row.get("补投工单号") == order_no:
                return row
        return None

    def _next_order_no(self) -> str:
        return f"SO-{max((int(r.get('id', 0)) for r in self.order_rows()), default=0) + 1:04d}"

    def _next_receipt_no(self) -> str:
        return f"SR-RCP-{max((int(r.get('id', 0)) for r in self.receipt_rows()), default=0) + 1:04d}"

    # ------------------------------------------------------------------
    # 领取：服务端确定本次实际补出内容
    # ------------------------------------------------------------------
    def claim_missing(self, deliver_no: str, round_no: str, part_no: int,
                      operator: str, claim_time: str) -> tuple[bool, str, dict[str, Any] | None]:
        """按目标 + 产物轮次领取缺片；同一分片同时只允许一个处理中工单。"""
        record = self.deliver_service._find(deliver_no)
        if record is None:
            return False, f"投递记录 {deliver_no} 不存在", None

        ok, msg, fragment = self.deliver_service.version_lookup(
            deliver_no, round_no, part_no,
            self._required_version(deliver_no, round_no, part_no))
        if not ok:
            return False, msg, None
        assert fragment is not None

        state = fragment.get("分片状态")
        if state == FRAGMENT_RECEIVED:
            return False, (
                f"{deliver_no} 轮次 {round_no} 第 {part_no} 片已确认收件，"
                f"无需领取补投"
            ), None
        active = self.deliver_service._active_order_no(deliver_no, round_no, part_no)
        if active:
            return False, (
                f"该缺片已被工单 {active} 领出且尚未办结，值班员无需重新领取整批"
            ), None

        order_no = self._next_order_no()
        order = {
            "id": max((int(r.get("id", 0)) for r in self.order_rows()), default=0) + 1,
            "status": "待处理",
            "pending": True,
            "abnormal": False,
            "补投工单号": order_no,
            "投递记录编号": deliver_no,
            "目标位置": record.get("目标位置"),
            "领取轮次": round_no,
            "领取片号": str(part_no),
            "产物版本": fragment.get("产物版本"),
            "实际补出轮次": round_no,
            "实际补出片号": str(part_no),
            "实际补出版本": fragment.get("产物版本"),
            "工单状态": "待处理",
            "领取人": operator,
            "领取时间": claim_time,
            "最近回执号": "",
            "处置结论": "",
        }
        self.order_rows().append(order)
        return True, (
            f"工单 {order_no} 已领取 {deliver_no} 轮次 {round_no} 第 {part_no} 片"
            f"（服务端核定版本 {fragment.get('产物版本')}），待补投回执回填"
        ), dict(order)

    def _required_version(self, deliver_no: str, round_no: str, part_no: int) -> str:
        fragment = self.deliver_service._find_fragment(deliver_no, round_no, part_no)
        return str(fragment.get("产物版本")) if fragment else ""

    # ------------------------------------------------------------------
    # 回执：版本回查 + 台账去重，返回能打开重解析替换件的补投回执
    # ------------------------------------------------------------------
    def submit_receipt(self, order_no: str, outcome: str, version: str,
                       content: str, receipt_time: str
                       ) -> tuple[bool, str, dict[str, Any] | None]:
        """登记补投回执。

        outcome:
        - 写入成功：执行版本回查并登记实际写入，已写入则只记账一次；
        - 写入未知：分片改走核对，不动目标内容与台账。
        """
        order = self._find_order(order_no)
        if order is None:
            return False, f"补投工单 {order_no} 不存在", None
        if order.get("工单状态") in ("已完成",):
            return False, f"工单 {order_no} 已完成，不能重复登记回执", None

        deliver_no = str(order.get("投递记录编号"))
        round_no = str(order.get("实际补出轮次"))
        part_no = int(order.get("实际补出片号"))

        if outcome not in ("写入成功", "写入未知"):
            return False, f"回执结论「{outcome}」不在允许范围（写入成功/写入未知）", None

        receipt_no = self._next_receipt_no()
        receipt: dict[str, Any] = {
            "id": max((int(r.get("id", 0)) for r in self.receipt_rows()), default=0) + 1,
            "status": "待核查" if outcome == "写入未知" else "已记录",
            "pending": outcome == "写入未知",
            "abnormal": outcome == "写入未知",
            "补投回执号": receipt_no,
            "补投工单号": order_no,
            "投递记录编号": deliver_no,
            "目标位置": order.get("目标位置"),
            "回执轮次": round_no,
            "回执片号": str(part_no),
            "回执版本": version,
            "回执结论": outcome,
            "实际收件内容": content,
            "回执时间": receipt_time,
            "可打开替换件": "",
        }

        if outcome == "写入未知":
            ok, msg = self.deliver_service.mark_fragment_to_verify(
                deliver_no, round_no, part_no)
            if not ok:
                return False, msg, None
            order["工单状态"] = "待核对"
            order["status"] = "待核对"
            order["pending"] = True
            order["abnormal"] = True
            order["最近回执号"] = receipt_no
            order["处置结论"] = "写入结果未知，已改走目标核对"
            receipt["处置提示"] = "可从本工单继续核对目标实际分片，无需重新领取整批"
            self.receipt_rows().append(receipt)
            return True, f"回执 {receipt_no} 标记写入未知，{msg}", dict(receipt)

        # 写入成功：先做轮次/版本回查，旧回执不能抵扣另一轮缺片。
        ok, msg, fragment = self.deliver_service.version_lookup(
            deliver_no, round_no, part_no, version)
        if not ok:
            receipt["回执结论"] = "版本回查失败"
            receipt["status"] = "待核查"
            receipt["pending"] = True
            receipt["abnormal"] = True
            receipt["处置提示"] = msg
            self.receipt_rows().append(receipt)
            order["最近回执号"] = receipt_no
            return False, msg, dict(receipt)
        assert fragment is not None

        final_content = content or (
            f"{deliver_no}#{round_no}#p{part_no} 补投写入（版本 {version}）"
        )
        ok, msg, first_write = self.deliver_service.record_actual_write(
            deliver_no, round_no, part_no, final_content, receipt_no, receipt_time)
        if not ok:
            # 已确认/待核对分片拒绝再次写入：回执留痕为待核查，
            # 待核对分片沿用原核对链路，其余转核对由值班员裁决。
            receipt["回执结论"] = "重复写入被拒"
            receipt["status"] = "待核查"
            receipt["pending"] = True
            receipt["abnormal"] = True
            receipt["处置提示"] = msg
            self.receipt_rows().append(receipt)
            order["最近回执号"] = receipt_no
            if fragment.get("分片状态") != FRAGMENT_TO_VERIFY:
                self.deliver_service.mark_fragment_to_verify(
                    deliver_no, round_no, part_no)
                order["工单状态"] = "待核对"
                order["status"] = "待核对"
                order["pending"] = True
                order["abnormal"] = True
                order["处置结论"] = "迟到/重复回执命中已确认分片，已转核对"
            else:
                order["处置结论"] = "待核对期间收到重复写入回执，沿用核对链路"
            return False, msg, dict(receipt)

        # 替换件回执要能打开对应重解析替换件。
        if round_no != OLD_ROUND:
            receipt["可打开替换件"] = str(fragment.get("关联替换件") or "")

        receipt["实际收件内容"] = (
            self.deliver_service.ledger_entry(deliver_no, round_no, part_no)
            .get("实际收件内容", final_content)
        )
        receipt["首次写入"] = "是" if first_write else "否"
        receipt["处置提示"] = msg
        self.receipt_rows().append(receipt)

        order["最近回执号"] = receipt_no
        order["工单状态"] = "处理中"
        order["status"] = "处理中"
        order["处置结论"] = (
            f"回执 {receipt_no} 已登记实际写入"
            if first_write else
            f"回执 {receipt_no} 为迟到/重复回执，沿用首次写入，未重复记账"
        )
        return True, f"回执 {receipt_no}：{msg}", dict(receipt)

    # ------------------------------------------------------------------
    # 核对：目标已写但回执落库失败后的恢复路径
    # ------------------------------------------------------------------
    def switch_to_verify(self, order_no: str) -> tuple[bool, str]:
        """把处理中工单直接改走核对（回执迟迟未回时的人工切换）。"""
        order = self._find_order(order_no)
        if order is None:
            return False, f"补投工单 {order_no} 不存在"
        if order.get("工单状态") == "已完成":
            return False, f"工单 {order_no} 已完成，不能再改走核对"
        deliver_no = str(order.get("投递记录编号"))
        round_no = str(order.get("实际补出轮次"))
        part_no = int(order.get("实际补出片号"))
        ok, msg = self.deliver_service.mark_fragment_to_verify(
            deliver_no, round_no, part_no)
        if not ok:
            return False, msg
        order["工单状态"] = "待核对"
        order["status"] = "待核对"
        order["pending"] = True
        order["abnormal"] = True
        order["处置结论"] = "人工改走目标核对"
        return True, f"工单 {order_no} 已改走核对：{msg}"

    def verify_target_fragment(self, order_no: str, target_present: bool,
                               observed_content: str, verify_time: str
                               ) -> tuple[bool, str, dict[str, Any] | None]:
        """核对目标实际分片：目标已写则补确认依据，目标缺失则重回待写。"""
        order = self._find_order(order_no)
        if order is None:
            return False, f"补投工单 {order_no} 不存在", None
        if order.get("工单状态") not in ("待核对", "处理中", "待处理"):
            return False, f"工单 {order_no} 当前状态 {order.get('工单状态')} 不允许核对", None

        deliver_no = str(order.get("投递记录编号"))
        round_no = str(order.get("实际补出轮次"))
        part_no = int(order.get("实际补出片号"))
        fragment = self.deliver_service._find_fragment(deliver_no, round_no, part_no)
        if fragment is None:
            return False, f"轮次 {round_no} 第 {part_no} 片未登记", None

        receipt_no = self._next_receipt_no()
        receipt = {
            "id": max((int(r.get("id", 0)) for r in self.receipt_rows()), default=0) + 1,
            "status": "已记录",
            "pending": False,
            "abnormal": False,
            "补投回执号": receipt_no,
            "补投工单号": order_no,
            "投递记录编号": deliver_no,
            "目标位置": order.get("目标位置"),
            "回执轮次": round_no,
            "回执片号": str(part_no),
            "回执版本": fragment.get("产物版本"),
            "回执结论": "核对确认目标已写" if target_present else "核对确认目标缺失",
            "实际收件内容": observed_content,
            "回执时间": verify_time,
            "可打开替换件": str(fragment.get("关联替换件") or "")
            if round_no != OLD_ROUND else "",
        }

        if target_present:
            content = observed_content or (
                f"{deliver_no}#{round_no}#p{part_no} 核对确认的目标分片内容"
            )
            ok, msg, first_write = self.deliver_service.confirm_by_verification(
                deliver_no, round_no, part_no, content, receipt_no, verify_time)
            if not ok:
                return False, msg, None
            ledger_entry = self.deliver_service.ledger_entry(
                deliver_no, round_no, part_no)
            receipt["实际收件内容"] = str(
                ledger_entry.get("实际收件内容", content)
            ) if ledger_entry else content
            receipt["首次写入"] = "是" if first_write else "否"
            receipt["处置提示"] = (
                "目标已写但回执落库失败，已按核对结果补齐确认依据"
                if first_write else msg
            )
            self.receipt_rows().append(receipt)
            order["工单状态"] = "已完成"
            order["status"] = "已完成"
            order["pending"] = False
            order["abnormal"] = False
            order["最近回执号"] = receipt_no
            order["处置结论"] = receipt["处置提示"]
            return True, f"工单 {order_no} 核对确认目标已写：{msg}", dict(receipt)

        # 目标确实没有分片：回到待写，恢复补投不丢确认链路。
        ok, msg = self.deliver_service.reopen_fragment_for_rewrite(
            deliver_no, round_no, part_no)
        receipt["处置提示"] = "目标核对无此分片，已回到待写，可沿本工单继续补写"
        self.receipt_rows().append(receipt)
        order["工单状态"] = "待处理"
        order["status"] = "待处理"
        order["pending"] = True
        order["abnormal"] = True
        order["最近回执号"] = receipt_no
        order["处置结论"] = receipt["处置提示"]
        return True, f"工单 {order_no} 核对确认目标缺失：{msg}", dict(receipt)

    def complete_order(self, order_no: str) -> tuple[bool, str]:
        """分片已写入且无需再核对时，办结工单（从同一条操作继续的收口动作）。"""
        order = self._find_order(order_no)
        if order is None:
            return False, f"补投工单 {order_no} 不存在"
        deliver_no = str(order.get("投递记录编号"))
        round_no = str(order.get("实际补出轮次"))
        part_no = int(order.get("实际补出片号"))
        fragment = self.deliver_service._find_fragment(deliver_no, round_no, part_no)
        if fragment is None or fragment.get("分片状态") != FRAGMENT_RECEIVED:
            return False, (
                f"工单 {order_no} 对应分片尚未确认收件，不能办结；"
                f"可先登记回执或核对目标分片"
            )
        order["工单状态"] = "已完成"
        order["status"] = "已完成"
        order["pending"] = False
        order["abnormal"] = False
        if not order.get("处置结论"):
            order["处置结论"] = "缺片补投确认完成"
        return True, f"工单 {order_no} 已办结"

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def list_orders(self, deliver_no: str | None = None) -> list[dict[str, Any]]:
        rows = self.order_rows()
        if deliver_no:
            rows = [r for r in rows if r.get("投递记录编号") == deliver_no]
        return sorted(rows, key=lambda r: int(r.get("id", 0)))

    def list_receipts(self, order_no: str | None = None) -> list[dict[str, Any]]:
        rows = self.receipt_rows()
        if order_no:
            rows = [r for r in rows if r.get("补投工单号") == order_no]
        return sorted(rows, key=lambda r: int(r.get("id", 0)))

    def missing_view(self, deliver_no: str) -> dict[str, Any]:
        """缺片视图：并排展示旧件与替换件，同号分片各自列出已收/待写/待核对操作。"""
        return self.deliver_service.missing_view(deliver_no)
