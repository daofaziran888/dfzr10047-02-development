"""结果投递领域服务：将通过契约的输出结果送达目标位置并记录投递回执，产出投递记录数据集。

分片补投口径：
- 每条投递记录可按产物轮次拆成若干分片，分片以「轮次 + 片号 + 产物版本」为身份；
- 原产物（旧件）固定为 v1 轮次，重解析替换件使用 v2 及以后轮次；
- 实际写入台账按（轮次, 片号）去重，迟到确认与重复补投只记一次实际写入，
  已确认旧片的收件内容在任何后续回执下都保持原样。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 原产物（旧件）轮次；重解析替换件从 v2 开始编号。
OLD_ROUND = "v1"
# 分片生命周期：待写 → 已收；写入结果未知时进入待核对，核对通过再到已收。
FRAGMENT_WRITABLE = "待写"
FRAGMENT_RECEIVED = "已收"
FRAGMENT_TO_VERIFY = "待核对"
FRAGMENT_STATUSES = (FRAGMENT_WRITABLE, FRAGMENT_RECEIVED, FRAGMENT_TO_VERIFY)


class ResultDeliverService(BaseModuleService):
    MODULE = "result_deliver"
    ENTITY = "投递记录"
    OPERATION_TERM = "导出"
    LIST_FIELDS = ["投递记录编号", "关联契约", "目标位置", "投递行数", "投递格式", "重试次数", "投递结论", "投递时间"]
    REQUIRED_FIELDS = ["投递记录编号", "关联契约", "目标位置"]
    STATUS_ORDER = ["待投递", "投递中", "已送达", "部分送达"]
    ACTION_RULES = {"启动投递": "投递中", "确认送达": "已送达", "登记部分送达": "部分送达"}
    NEGATIVE_ACTIONS = ["登记部分送达"]

    MAX_RETRIES = 3

    def _find(self, deliver_no: str) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if row.get("投递记录编号") == deliver_no:
                return row
        return None

    # ------------------------------------------------------------------
    # 分片登记与版本回查
    # ------------------------------------------------------------------
    def fragment_rows(self) -> list[dict[str, Any]]:
        return store.rows("deliver_fragment")

    def _find_fragment(self, deliver_no: str, round_no: str,
                       part_no: int) -> dict[str, Any] | None:
        for row in self.fragment_rows():
            if (row.get("投递记录编号") == deliver_no
                    and row.get("轮次") == round_no
                    and int(row.get("片号", -1)) == part_no):
                return row
        return None

    def ensure_fragments(self, deliver_no: str, part_count: int,
                         version: str, missing_parts: list[int] | None = None,
                         round_no: str = OLD_ROUND) -> tuple[bool, str]:
        """按轮次登记分片清单；缺片初始为待写，其余分片直接登记为已收。"""
        record = self._find(deliver_no)
        if record is None:
            return False, f"投递记录 {deliver_no} 不存在，无法登记分片"
        if part_count <= 0:
            return False, "分片数量必须大于 0"
        missing = set(missing_parts or [])
        unknown = [p for p in missing if p < 1 or p > part_count]
        if unknown:
            return False, f"缺片片号 {sorted(unknown)} 超出 1..{part_count} 范围"
        if any(self._find_fragment(deliver_no, round_no, p) for p in range(1, part_count + 1)):
            return False, f"投递记录 {deliver_no} 轮次 {round_no} 的分片已登记，不得重复初始化"

        now = record.get("投递时间") or ""
        for part_no in range(1, part_count + 1):
            is_missing = part_no in missing
            self.fragment_rows().append({
                "id": max((int(r.get("id", 0)) for r in self.fragment_rows()), default=0) + 1,
                "status": FRAGMENT_WRITABLE if is_missing else FRAGMENT_RECEIVED,
                "pending": is_missing,
                "abnormal": is_missing,
                "投递记录编号": deliver_no,
                "轮次": round_no,
                "片号": str(part_no),
                "产物版本": version,
                "分片状态": FRAGMENT_WRITABLE if is_missing else FRAGMENT_RECEIVED,
                "实际收件内容": "" if is_missing
                else f"{deliver_no}#{round_no}#p{part_no} 原收件内容（版本 {version}）",
                "关联替换件": "",
                "登记时间": now,
            })
        record["分片总数"] = str(part_count)
        record["缺失片号"] = ",".join(str(p) for p in sorted(missing))
        record.setdefault("实际写入台账", [])
        return True, (
            f"投递记录 {deliver_no} 已登记 {part_count} 个分片"
            + (f"，缺片 {sorted(missing)} 待补投" if missing else "，无缺片")
        )

    def register_replacement_fragment(self, deliver_no: str, part_no: int,
                                      version: str, reparse_no: str,
                                      round_no: str = "v2") -> tuple[bool, str, dict[str, Any] | None]:
        """重解析批次生成替换件：为同一目标的同号分片登记新一轮次。"""
        record = self._find(deliver_no)
        if record is None:
            return False, f"投递记录 {deliver_no} 不存在", None
        old = self._find_fragment(deliver_no, OLD_ROUND, part_no)
        if old is None:
            return False, f"投递记录 {deliver_no} 不存在第 {part_no} 片旧件，替换件无处对应", None
        if self._find_fragment(deliver_no, round_no, part_no) is not None:
            return False, f"轮次 {round_no} 第 {part_no} 片替换件已存在，不得重复生成", None

        fragment = {
            "id": max((int(r.get("id", 0)) for r in self.fragment_rows()), default=0) + 1,
            "status": FRAGMENT_WRITABLE,
            "pending": True,
            "abnormal": True,
            "投递记录编号": deliver_no,
            "轮次": round_no,
            "片号": str(part_no),
            "产物版本": version,
            "分片状态": FRAGMENT_WRITABLE,
            "实际收件内容": "",
            "关联替换件": reparse_no,
            "登记时间": "",
        }
        self.fragment_rows().append(fragment)
        record.setdefault("实际写入台账", [])
        return True, (
            f"重解析 {reparse_no} 已生成 {deliver_no} 第 {part_no} 片替换件"
            f"（轮次 {round_no}，版本 {version}）"
        ), dict(fragment)

    def list_fragments(self, deliver_no: str | None = None) -> list[dict[str, Any]]:
        rows = self.fragment_rows()
        if deliver_no:
            rows = [r for r in rows if r.get("投递记录编号") == deliver_no]
        return sorted(rows, key=lambda r: (str(r.get("投递记录编号")),
                                           str(r.get("轮次")), int(r.get("片号", 0))))

    def version_lookup(self, deliver_no: str, round_no: str,
                       part_no: int, version: str) -> tuple[bool, str, dict[str, Any] | None]:
        """产物片号版本回查：回执的轮次/版本必须与登记分片一致，旧回执不能抵扣另一轮缺片。"""
        fragment = self._find_fragment(deliver_no, round_no, part_no)
        if fragment is None:
            return False, (
                f"投递记录 {deliver_no} 轮次 {round_no} 第 {part_no} 片未登记，"
                f"回执无对应分片可抵扣"
            ), None
        if fragment.get("产物版本") != version:
            return False, (
                f"版本回查不一致：回执版本 {version} 与登记版本 "
                f"{fragment.get('产物版本')} 不符，旧回执不能抵扣另一轮缺片"
            ), fragment
        return True, "版本回查通过", fragment

    # ------------------------------------------------------------------
    # 实际写入台账：去重、保内容、可核对
    # ------------------------------------------------------------------
    def ledger(self, deliver_no: str) -> list[dict[str, Any]]:
        record = self._find(deliver_no)
        if record is None:
            return []
        return record.setdefault("实际写入台账", [])

    def ledger_entry(self, deliver_no: str, round_no: str,
                     part_no: int) -> dict[str, Any] | None:
        for entry in self.ledger(deliver_no):
            if entry.get("轮次") == round_no and int(entry.get("片号", -1)) == part_no:
                return entry
        return None

    def record_actual_write(self, deliver_no: str, round_no: str, part_no: int,
                            content: str, receipt_no: str,
                            write_time: str) -> tuple[bool, str, bool]:
        """登记一次实际写入，返回 (是否成功, 说明, 是否为首次写入)。

        同一（轮次, 片号）只允许一次实际写入：迟到确认/重复补投命中已有台账时，
        保留首次收件内容，不再重复记账；对已确认分片的再次写入直接拒绝，
        保证任何已确认旧片都保持原收件内容。
        """
        fragment = self._find_fragment(deliver_no, round_no, part_no)
        if fragment is None:
            return False, f"轮次 {round_no} 第 {part_no} 片未登记，无法写入", False
        if fragment.get("分片状态") == FRAGMENT_TO_VERIFY:
            return False, (
                f"轮次 {round_no} 第 {part_no} 片处于待核对，普通写入回执不再受理，"
                f"请走目标核对流程"
            ), False
        if fragment.get("分片状态") == FRAGMENT_RECEIVED:
            # 已确认收件（含初始登记即已收的分片）拒绝任何再次写入，原内容保持不变。
            return False, (
                f"轮次 {round_no} 第 {part_no} 片已确认收件，"
                f"原收件内容保持不变，迟到/重复回执不得再次写入"
            ), False
        existing = self.ledger_entry(deliver_no, round_no, part_no)
        if existing is not None:
            # 待写态命中台账（如回执落库失败后恢复）：以首次写入为准，补齐确认状态。
            fragment["分片状态"] = FRAGMENT_RECEIVED
            fragment["status"] = FRAGMENT_RECEIVED
            fragment["pending"] = False
            fragment["abnormal"] = False
            fragment["实际收件内容"] = existing.get("实际收件内容", "")
            return True, (
                f"轮次 {round_no} 第 {part_no} 片台账已有实际写入（回执 "
                f"{existing.get('回执号')}），沿用首次收件内容，未重复记账"
            ), False

        self.ledger(deliver_no).append({
            "轮次": round_no,
            "片号": str(part_no),
            "产物版本": fragment.get("产物版本"),
            "回执号": receipt_no,
            "实际收件内容": content,
            "写入时间": write_time,
        })
        fragment["分片状态"] = FRAGMENT_RECEIVED
        fragment["status"] = FRAGMENT_RECEIVED
        fragment["pending"] = False
        fragment["abnormal"] = False
        fragment["实际收件内容"] = content
        return True, f"轮次 {round_no} 第 {part_no} 片首次实际写入已入账", True

    def mark_fragment_to_verify(self, deliver_no: str, round_no: str,
                                part_no: int) -> tuple[bool, str]:
        """写入结果未知的回执到达后，分片改走核对，值班员无需重新领取整批。"""
        fragment = self._find_fragment(deliver_no, round_no, part_no)
        if fragment is None:
            return False, f"轮次 {round_no} 第 {part_no} 片未登记"
        if fragment.get("分片状态") == FRAGMENT_RECEIVED:
            return False, f"轮次 {round_no} 第 {part_no} 片已确认收件，无需再核对"
        fragment["分片状态"] = FRAGMENT_TO_VERIFY
        fragment["status"] = FRAGMENT_TO_VERIFY
        fragment["pending"] = True
        fragment["abnormal"] = True
        return True, f"轮次 {round_no} 第 {part_no} 片已改走目标核对"

    def confirm_by_verification(self, deliver_no: str, round_no: str, part_no: int,
                                content: str, receipt_no: str,
                                verify_time: str) -> tuple[bool, str, bool]:
        """目标核对确认后的写入登记：只允许从待核对/待写态进入，台账仍按片去重。

        返回 (是否成功, 说明, 是否首次写入)；已确认分片的核对结论只做一致性确认。
        """
        fragment = self._find_fragment(deliver_no, round_no, part_no)
        if fragment is None:
            return False, f"轮次 {round_no} 第 {part_no} 片未登记，无法核对", False
        existing = self.ledger_entry(deliver_no, round_no, part_no)
        if existing is not None or fragment.get("分片状态") == FRAGMENT_RECEIVED:
            fragment["分片状态"] = FRAGMENT_RECEIVED
            fragment["status"] = FRAGMENT_RECEIVED
            fragment["pending"] = False
            fragment["abnormal"] = False
            return True, (
                f"轮次 {round_no} 第 {part_no} 片已有实际写入"
                + (f"（回执 {existing.get('回执号')}）" if existing else "")
                + "，核对结论与既有确认一致，未重复记账"
            ), False

        self.ledger(deliver_no).append({
            "轮次": round_no,
            "片号": str(part_no),
            "产物版本": fragment.get("产物版本"),
            "回执号": receipt_no,
            "实际收件内容": content,
            "写入时间": verify_time,
        })
        fragment["分片状态"] = FRAGMENT_RECEIVED
        fragment["status"] = FRAGMENT_RECEIVED
        fragment["pending"] = False
        fragment["abnormal"] = False
        fragment["实际收件内容"] = content
        return True, f"轮次 {round_no} 第 {part_no} 片经目标核对确认实际写入", True

    def reopen_fragment_for_rewrite(self, deliver_no: str, round_no: str,
                                    part_no: int) -> tuple[bool, str]:
        """核对确认目标没有该片时，分片回到待写，沿用原工单继续补写。"""
        fragment = self._find_fragment(deliver_no, round_no, part_no)
        if fragment is None:
            return False, f"轮次 {round_no} 第 {part_no} 片未登记"
        fragment["分片状态"] = FRAGMENT_WRITABLE
        fragment["status"] = FRAGMENT_WRITABLE
        fragment["pending"] = True
        fragment["abnormal"] = True
        return True, f"轮次 {round_no} 第 {part_no} 片核对未发现目标分片，回到待写"

    def missing_view(self, deliver_no: str) -> dict[str, Any]:
        """缺片视图：按片号并排展示旧件与替换件，各自带状态和可执行操作。

        入选项：该片仍有未收口分片（待写/待核对），或存在重解析替换件需要并排核对；
        同号旧件与替换件即使都已收件也保留分组，供两个轮次的片号/收件/下一步回查。
        """
        record = self._find(deliver_no)
        fragments = self.list_fragments(deliver_no)
        part_numbers = sorted({int(r.get("片号", 0)) for r in fragments})
        parts: list[dict[str, Any]] = []
        for part_no in part_numbers:
            old = self._find_fragment(deliver_no, OLD_ROUND, part_no)
            replacements = [
                r for r in fragments
                if int(r.get("片号", 0)) == part_no and r.get("轮次") != OLD_ROUND
            ]
            entry: dict[str, Any] = {"片号": part_no, "旧件": None, "替换件": []}
            if old is not None:
                entry["旧件"] = self._fragment_view(deliver_no, old)
            for rep in replacements:
                entry["替换件"].append(self._fragment_view(deliver_no, rep))
            views = ([entry["旧件"]] if entry["旧件"] else []) + entry["替换件"]
            has_gap = any(item["分片状态"] != FRAGMENT_RECEIVED for item in views)
            if has_gap or replacements:
                parts.append(entry)
        return {
            "投递记录编号": deliver_no,
            "目标位置": record.get("目标位置") if record else "",
            "分片总数": record.get("分片总数") if record else "",
            "缺片分组": parts,
            "实际写入台账": self.ledger(deliver_no),
        }

    def _fragment_view(self, deliver_no: str, fragment: dict[str, Any]) -> dict[str, Any]:
        round_no = str(fragment.get("轮次"))
        part_no = int(fragment.get("片号", 0))
        state = str(fragment.get("分片状态"))
        active_order = self._active_order_no(deliver_no, round_no, part_no)
        ledger_entry = self.ledger_entry(deliver_no, round_no, part_no)
        if state == FRAGMENT_RECEIVED:
            actions = ["查看收件内容"]
        elif state == FRAGMENT_TO_VERIFY:
            actions = ["核对目标实际分片"]
        elif active_order:
            actions = ["登记补投回执", "改走核对"]
        else:
            actions = ["领取缺片"]
        return {
            **fragment,
            "已收": state == FRAGMENT_RECEIVED,
            "工单号": active_order or "",
            "台账回执号": ledger_entry.get("回执号") if ledger_entry else "",
            "可执行操作": actions,
        }

    def _active_order_no(self, deliver_no: str, round_no: str, part_no: int) -> str | None:
        # 待核对工单仍占着该分片：核对是同一条操作的延续，不能被重新领取。
        for order in store.rows("supplement_order"):
            if (order.get("投递记录编号") == deliver_no
                    and order.get("领取轮次") == round_no
                    and int(order.get("领取片号", -1)) == part_no
                    and order.get("status") in ("待处理", "处理中", "待核对")):
                return str(order.get("补投工单号"))
        return None

    def precheck_before_deliver(self, contract_no: str, intake_batch: str) -> tuple[bool, str]:
        """投递前置校验：契约必须已通过，且指纹未判定重复。"""
        contract = next(
            (r for r in store.rows("output_contract") if r.get("契约编号") == contract_no),
            None)
        if contract is None:
            return False, f"契约 {contract_no} 不存在，不得创建投递记录"
        if contract.get("status") != "已通过":
            return False, (
                f"契约 {contract_no} 状态为 {contract.get('status')}，"
                f"未通过契约的批次不得投递"
            )

        for fp in store.rows("dup_fingerprint"):
            if fp.get("关联批次") != intake_batch:
                continue
            disposition = fp.get("去重处置")
            if disposition == "阻断投递":
                return False, (
                    f"批次 {intake_batch} 命中内容重复指纹"
                    f"（重复批次 {fp.get('命中重复批次')}），不再触发投递"
                )
            if disposition == "待人工确认":
                return False, (
                    f"批次 {intake_batch} 结构指纹碰撞待人工确认，暂不投递"
                )
        return True, f"批次 {intake_batch} 允许投递"

    def create_deliver_record(self, deliver_no: str, contract_no: str,
                             target_path: str, row_count: int,
                             output_format: str) -> tuple[bool, str, dict[str, Any] | None]:
        """创建投递记录：同一目标位置已有已送达记录时拒绝覆盖。"""
        rows = store.rows(self.MODULE)
        if any(r.get("投递记录编号") == deliver_no for r in rows):
            return False, f"投递记录 {deliver_no} 已存在，不得重复创建", None

        delivered_same_target = [
            r for r in rows
            if r.get("目标位置") == target_path and r.get("status") == "已送达"
        ]
        if delivered_same_target:
            return False, (
                f"目标位置 {target_path} 已有已送达记录 "
                f"{[r.get('投递记录编号') for r in delivered_same_target]}，"
                f"已确认投递不得被覆盖"
            ), None

        entry_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {
            "id": entry_id, "status": "待投递", "pending": True, "abnormal": False,
            "投递记录编号": deliver_no, "关联契约": contract_no,
            "目标位置": target_path, "投递行数": str(row_count),
            "投递格式": output_format, "重试次数": "0",
            "投递结论": "", "投递时间": "",
            "实际写入台账": [],
        }
        rows.append(entry)
        return True, f"投递记录 {deliver_no} 已创建（{row_count} 行 → {target_path}）", dict(entry)

    def confirm_delivered(self, deliver_no: str, deliver_time: str) -> tuple[bool, str]:
        """确认送达：已送达记录不可再次改写，保证投递回执不可覆盖。"""
        record = self._find(deliver_no)
        if record is None:
            return False, f"投递记录 {deliver_no} 不存在"
        if record.get("status") == "已送达":
            return False, (
                f"投递记录 {deliver_no} 已确认送达，投递结论不得被覆盖"
            )
        record["status"] = "已送达"
        record["pending"] = False
        record["abnormal"] = False
        record["投递结论"] = f"成功送达 {record.get('投递行数')} 行"
        record["投递时间"] = deliver_time
        return True, f"投递记录 {deliver_no} 已确认送达"

    def partial_deliver(self, deliver_no: str, delivered_rows: int,
                        deliver_time: str) -> tuple[bool, str]:
        """登记部分送达：只补投缺失部分，已送达记录不得回退为部分送达。"""
        record = self._find(deliver_no)
        if record is None:
            return False, f"投递记录 {deliver_no} 不存在"
        if record.get("status") == "已送达":
            return False, (
                f"投递记录 {deliver_no} 已确认送达，不能回退为部分送达"
            )

        total_text = str(record.get("投递行数") or "0")
        total = int(total_text) if total_text.isdigit() else 0
        if delivered_rows >= total:
            return self.confirm_delivered(deliver_no, deliver_time)
        if delivered_rows <= 0:
            return False, f"投递记录 {deliver_no} 送达行数为 0，应登记投递失败而非部分送达"

        missing = total - delivered_rows
        record["status"] = "部分送达"
        record["pending"] = True
        record["abnormal"] = True
        record["已送达行数"] = str(delivered_rows)
        record["缺失行数"] = str(missing)
        record["投递结论"] = f"部分送达 {delivered_rows}/{total} 行，缺失 {missing} 行待补投"
        record["投递时间"] = deliver_time
        return True, f"投递记录 {deliver_no} 部分送达，缺失 {missing} 行"

    def retry_missing(self, deliver_no: str, still_missing: int,
                      retry_time: str) -> tuple[bool, str]:
        """重试补投缺失部分：超过重试上限后停止重试并保留缺口结论。"""
        record = self._find(deliver_no)
        if record is None:
            return False, f"投递记录 {deliver_no} 不存在"
        if record.get("status") == "已送达":
            return False, f"投递记录 {deliver_no} 已送达，无需重试"

        retries_text = str(record.get("重试次数") or "0")
        retries = int(retries_text) if retries_text.isdigit() else 0
        if retries >= self.MAX_RETRIES:
            record["投递结论"] = (
                f"重试 {retries} 次仍缺失 {still_missing} 行，已达重试上限 "
                f"{self.MAX_RETRIES}，停止重试"
            )
            record["pending"] = True
            record["abnormal"] = True
            return False, record["投递结论"]

        record["重试次数"] = str(retries + 1)
        if still_missing <= 0:
            total = str(record.get("投递行数") or "0")
            record["status"] = "已送达"
            record["pending"] = False
            record["abnormal"] = False
            record["已送达行数"] = total
            record["缺失行数"] = "0"
            record["投递结论"] = f"第 {retries + 1} 次重试补投成功，全部 {total} 行已送达"
            record["投递时间"] = retry_time
            return True, record["投递结论"]

        record["缺失行数"] = str(still_missing)
        record["投递结论"] = f"第 {retries + 1} 次重试后仍缺失 {still_missing} 行"
        record["投递时间"] = retry_time
        return True, record["投递结论"]

    def delivered_rows_by_target(self) -> dict[str, int]:
        """按目标位置汇总已送达行数，供下游可见性核对。"""
        totals: dict[str, int] = {}
        for row in store.rows(self.MODULE):
            if row.get("status") != "已送达":
                continue
            path = str(row.get("目标位置") or "")
            text = str(row.get("投递行数") or "0")
            totals[path] = totals.get(path, 0) + (int(text) if text.isdigit() else 0)
        return totals
