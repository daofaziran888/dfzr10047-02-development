"""缺片补投工作台链路测试：旧件/替换件并排、版本回查、台账去重、核对恢复、重解析同步。

覆盖的值班场景：
1. 旧产物缺第 2 片，运维领取该片时重解析批次已生成 v2 替换件；
2. 目标端迟到回执可能落到同一个分片，同号旧件与替换件各自列出已收/待写/待核对操作；
3. 写入结果未知的回执改走核对，值班员无需重新领取整批；
4. 原产物片号和替换件片号带版本回查，旧回执不能抵扣另一轮缺片；
5. 已确认旧片保持原收件内容，迟到确认与重复补投只记一次实际写入；
6. 目标已写但回执落库失败时，核对目标实际分片补齐确认依据；
7. 重解析批次同步取得实际送达版本与片号，判断哪些缺片还能被替换。
"""
from __future__ import annotations

import pytest

from app.services.reparse_task import ReparseTaskService
from app.services.result_deliver import (
    FRAGMENT_RECEIVED,
    FRAGMENT_TO_VERIFY,
    FRAGMENT_WRITABLE,
    OLD_ROUND,
    ResultDeliverService,
)
from app.services.supplement_workbench import SupplementWorkbenchService
from app.store import store


@pytest.fixture()
def fresh_store():
    store.reload_seed()
    yield store
    store.reload_seed()


def _svc():
    return (
        ResultDeliverService(),
        SupplementWorkbenchService(),
        ReparseTaskService(),
    )


class TestFragmentRegistrationAndVersionLookup:
    def test_seed_rd003_part2_is_missing(self, fresh_store):
        deliver_svc, _, _ = _svc()
        view = deliver_svc.missing_view("RD-003")
        assert view["分片总数"] == "4"
        assert [g["片号"] for g in view["缺片分组"]] == [2]
        old = view["缺片分组"][0]["旧件"]
        assert old["轮次"] == OLD_ROUND
        assert old["分片状态"] == FRAGMENT_WRITABLE
        assert old["可执行操作"] == ["领取缺片"]

    def test_confirmed_old_fragments_keep_original_content(self, fresh_store):
        deliver_svc, _, _ = _svc()
        p1 = deliver_svc._find_fragment("RD-003", OLD_ROUND, 1)
        content_before = p1["实际收件内容"]
        # 已收分片再走写入登记必须被拒：已确认旧片的原收件内容任何回执都改不动。
        ok, msg, first = deliver_svc.record_actual_write(
            "RD-003", OLD_ROUND, 1, "被篡改的新内容", "SR-RCP-X", "t-late")
        assert ok is False
        assert first is False
        assert "已确认收件" in msg
        assert p1["实际收件内容"] == content_before
        assert deliver_svc.ledger_entry("RD-003", OLD_ROUND, 1) is None

    def test_version_lookup_rejects_cross_round_receipt(self, fresh_store):
        deliver_svc, _, _ = _svc()
        # v1 登记版本是 v2.1.0，拿别的版本来抵扣必须被拒。
        ok, msg, fragment = deliver_svc.version_lookup(
            "RD-003", OLD_ROUND, 2, "v9.9.9")
        assert ok is False
        assert "版本回查不一致" in msg
        assert fragment is not None
        # 未登记的轮次直接无分片可抵扣。
        ok2, msg2, none_fragment = deliver_svc.version_lookup(
            "RD-003", "v2", 2, "v3.0.0")
        assert ok2 is False
        assert none_fragment is None
        assert "未登记" in msg2

    def test_duplicate_fragment_init_rejected(self, fresh_store):
        deliver_svc, _, _ = _svc()
        ok, msg = deliver_svc.ensure_fragments(
            "RD-003", 4, "v2.1.0", missing_parts=[2])
        assert ok is False
        assert "已登记" in msg


class TestClaimAndReplacementSideBySide:
    def test_claim_then_replacement_appears_side_by_side(self, fresh_store):
        deliver_svc, workbench, reparse = _svc()

        # 运维先领取旧件第 2 片（服务端核定轮次/版本）。
        ok, msg, order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "2026-09-02T09:00:00")
        assert ok is True
        assert order["实际补出轮次"] == OLD_ROUND
        assert order["产物版本"] == "v2.1.0"
        order_no = order["补投工单号"]

        # 同一分片不能被重复领取，值班员无需重新领取整批。
        ok2, msg2, dup = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-02", "2026-09-02T09:01:00")
        assert ok2 is False
        assert dup is None
        assert order_no in msg2

        # 领取期间重解析批次生成同号替换件（v2, v3.0.0）。
        ok3, msg3, replacement = reparse.produce_replacement_part(
            "RT-002", "RD-003", 2, "v3.0.0")
        assert ok3 is True
        assert replacement["关联替换件"] == "RT-002"

        view = workbench.missing_view("RD-003")
        group = next(g for g in view["缺片分组"] if g["片号"] == 2)
        assert group["旧件"]["工单号"] == order_no
        assert group["旧件"]["分片状态"] == FRAGMENT_WRITABLE
        assert "登记补投回执" in group["旧件"]["可执行操作"]
        rep = group["替换件"][0]
        assert rep["轮次"] == "v2"
        assert rep["产物版本"] == "v3.0.0"
        assert rep["分片状态"] == FRAGMENT_WRITABLE
        assert rep["可执行操作"] == ["领取缺片"]

        # 替换件也能被另一个工单领取，两个轮次互不干扰。
        ok4, _msg4, order2 = workbench.claim_missing(
            "RD-003", "v2", 2, "oncall-02", "2026-09-02T09:05:00")
        assert ok4 is True
        assert order2["实际补出版本"] == "v3.0.0"

    def test_duplicate_replacement_part_rejected(self, fresh_store):
        _, _, reparse = _svc()
        ok, _, _ = reparse.produce_replacement_part("RT-002", "RD-003", 2, "v3.0.0")
        assert ok is True
        ok2, msg2, none = reparse.produce_replacement_part(
            "RT-002", "RD-003", 2, "v3.0.0")
        assert ok2 is False
        assert none is None
        assert "已存在" in msg2


class TestReceiptVersionCheckAndLedgerDedup:
    def test_old_receipt_cannot_cover_other_round(self, fresh_store):
        _, workbench, reparse = _svc()
        reparse.produce_replacement_part("RT-002", "RD-003", 2, "v3.0.0")
        _ok, _msg, order = workbench.claim_missing(
            "RD-003", "v2", 2, "oncall-01", "t1")
        # 拿旧轮次版本 v2.1.0 去抵扣 v2 替换件缺片。
        ok, msg, receipt = workbench.submit_receipt(
            order["补投工单号"], "写入成功", "v2.1.0", "旧内容", "t2")
        assert ok is False
        assert "版本回查不一致" in msg
        assert receipt["回执结论"] == "版本回查失败"
        # 台账没有任何写入，替换件仍是待写。
        _, workbench2, _ = _svc()
        view = workbench2.missing_view("RD-003")
        rep = next(g for g in view["缺片分组"] if g["片号"] == 2)["替换件"][0]
        assert rep["分片状态"] == FRAGMENT_WRITABLE

    def test_late_and_duplicate_receipts_record_single_write(self, fresh_store):
        deliver_svc, workbench, _ = _svc()
        _ok, _msg, order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        order_no = order["补投工单号"]

        ok, msg, receipt = workbench.submit_receipt(
            order_no, "写入成功", "v2.1.0", "第2片首次补投内容", "t2")
        assert ok is True
        assert receipt["首次写入"] == "是"
        ledger = deliver_svc.ledger("RD-003")
        assert len(ledger) == 1
        assert ledger[0]["实际收件内容"] == "第2片首次补投内容"

        # 迟到确认：分片已确认收件，重复补投回执被拒并转核对，台账仍只有一次写入。
        ok2, msg2, receipt2 = workbench.submit_receipt(
            order_no, "写入成功", "v2.1.0", "迟到回执的另一份内容", "t3")
        assert ok2 is False
        assert "已确认收件" in msg2
        assert receipt2["回执结论"] == "重复写入被拒"
        assert len(deliver_svc.ledger("RD-003")) == 1
        assert deliver_svc.ledger_entry("RD-003", OLD_ROUND, 2)[
            "实际收件内容"] == "第2片首次补投内容"
        # 工单转核对后，值班员核对目标确认与既有写入一致即可办结，不新增台账。
        ok3, _msg3, verify_receipt = workbench.verify_target_fragment(
            order_no, True, "第2片首次补投内容", "t4")
        assert ok3 is True
        assert verify_receipt["首次写入"] == "否"
        assert len(deliver_svc.ledger("RD-003")) == 1

        fragment = deliver_svc._find_fragment("RD-003", OLD_ROUND, 2)
        assert fragment["分片状态"] == FRAGMENT_RECEIVED
        assert fragment["实际收件内容"] == "第2片首次补投内容"

    def test_unknown_write_outcome_switches_to_verify_without_new_claim(self, fresh_store):
        _, workbench, _ = _svc()
        _ok, _msg, order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        order_no = order["补投工单号"]

        ok, msg, receipt = workbench.submit_receipt(
            order_no, "写入未知", "v2.1.0", "", "t2")
        assert ok is True
        assert "改走目标核对" in msg
        view = workbench.missing_view("RD-003")
        old = view["缺片分组"][0]["旧件"]
        assert old["分片状态"] == FRAGMENT_TO_VERIFY
        assert old["可执行操作"] == ["核对目标实际分片"]
        # 同一条工单继续，不允许重新领取。
        ok2, msg2, _ = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-02", "t3")
        assert ok2 is False
        assert "无需重新领取整批" in msg2

    def test_verify_target_present_recovers_lost_receipt(self, fresh_store):
        """目标已写但回执落库失败：核对目标实际分片，补齐确认依据。"""
        deliver_svc, workbench, _ = _svc()
        _ok, _msg, order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        order_no = order["补投工单号"]
        workbench.submit_receipt(order_no, "写入未知", "v2.1.0", "", "t2")
        assert deliver_svc.ledger_entry("RD-003", OLD_ROUND, 2) is None

        ok, msg, receipt = workbench.verify_target_fragment(
            order_no, True, "目标上核对到的第2片实际内容", "t3")
        assert ok is True
        assert "补齐确认依据" in receipt["处置提示"]
        ledger_entry = deliver_svc.ledger_entry("RD-003", OLD_ROUND, 2)
        assert ledger_entry is not None
        assert ledger_entry["实际收件内容"] == "目标上核对到的第2片实际内容"
        done = workbench._find_order(order_no)
        assert done["工单状态"] == "已完成"

    def test_verify_target_absent_reopens_for_rewrite(self, fresh_store):
        deliver_svc, workbench, _ = _svc()
        _ok, _msg, order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        order_no = order["补投工单号"]
        workbench.switch_to_verify(order_no)

        ok, msg, receipt = workbench.verify_target_fragment(
            order_no, False, "", "t2")
        assert ok is True
        assert "回到待写" in receipt["处置提示"]
        fragment = deliver_svc._find_fragment("RD-003", OLD_ROUND, 2)
        assert fragment["分片状态"] == FRAGMENT_WRITABLE
        # 台账仍为空，确认依据没有丢失也没有虚增。
        assert deliver_svc.ledger_entry("RD-003", OLD_ROUND, 2) is None
        # 沿同一工单继续补写并成功。
        ok2, _msg2, receipt2 = workbench.submit_receipt(
            order_no, "写入成功", "v2.1.0", "恢复补投写入内容", "t3")
        assert ok2 is True
        assert receipt2["首次写入"] == "是"
        assert deliver_svc.ledger_entry("RD-003", OLD_ROUND, 2)[
            "实际收件内容"] == "恢复补投写入内容"


class TestReparseReplacementSync:
    def test_sync_actual_delivery_and_replaceability(self, fresh_store):
        deliver_svc, workbench, reparse = _svc()

        # 旧件第 2 片补投先确认（在替换件生成之后补到旧回执也允许）。
        _ok, _msg, old_order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        reparse.produce_replacement_part("RT-002", "RD-003", 2, "v3.0.0")
        ok, msg, old_receipt = workbench.submit_receipt(
            old_order["补投工单号"], "写入成功", "v2.1.0",
            "旧件第2片实际写入", "t2")
        assert ok is True
        assert old_receipt["可打开替换件"] == ""  # 旧件回执不挂替换件

        # 替换件也完成补投，回执要能打开对应重解析替换件。
        _ok, _msg, rep_order = workbench.claim_missing(
            "RD-003", "v2", 2, "oncall-02", "t3")
        ok2, msg2, rep_receipt = workbench.submit_receipt(
            rep_order["补投工单号"], "写入成功", "v3.0.0",
            "替换件第2片实际写入", "t4")
        assert ok2 is True
        assert rep_receipt["可打开替换件"] == "RT-002"

        # 重解析批次同步工作台结果，拿到实际送达版本与片号。
        ok3, msg3, detail = reparse.sync_workbench_delivery("RT-002")
        assert ok3 is True
        actual = detail["实际送达"][0]
        assert actual["实际送达版本"] == "v3.0.0"
        assert actual["实际送达片号"] == "2"
        assert actual["回执号"] == rep_receipt["补投回执号"]
        # 旧件已确认实际写入 → 该缺片不能再被替换，只能保留旧件。
        assert detail["保留旧件缺片"][0]["片号"] == "2"
        assert detail["可替换缺片"] == []

        status = reparse.replacement_status("RT-002")
        assert status["替换件清单"][0]["产物版本"] == "v3.0.0"
        assert "保留 1 片" in status["替换件同步状态"]

    def test_sync_marks_replaceable_when_old_still_missing(self, fresh_store):
        _, workbench, reparse = _svc()
        reparse.produce_replacement_part("RT-002", "RD-003", 2, "v3.0.0")
        # 旧件保持待写，只把替换件补投成功。
        _ok, _msg, rep_order = workbench.claim_missing(
            "RD-003", "v2", 2, "oncall-02", "t1")
        workbench.submit_receipt(
            rep_order["补投工单号"], "写入成功", "v3.0.0", "替换件内容", "t2")
        _ok, _msg, detail = reparse.sync_workbench_delivery("RT-002")
        assert detail["可替换缺片"][0]["片号"] == "2"
        assert detail["保留旧件缺片"] == []

    def test_sync_without_replacement_refused(self, fresh_store):
        _, _, reparse = _svc()
        ok, msg, detail = reparse.sync_workbench_delivery("RT-003")
        assert ok is False
        assert detail is None
        assert "尚未生成替换件" in msg

    def test_aborted_reparse_cannot_produce_replacement(self, fresh_store):
        _, _, reparse = _svc()
        ok, msg, fragment = reparse.produce_replacement_part(
            "RT-004", "RD-003", 2, "v3.0.0")
        assert ok is False
        assert fragment is None
        assert "已中止" in msg


class TestWorkbenchReopenContinuity:
    def test_reopen_page_continues_same_order(self, fresh_store):
        """重开结果投递页：从同一条操作继续，两个轮次片号/收件/下一步都可核对。"""
        _, workbench, reparse = _svc()
        _ok, _msg, old_order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        reparse.produce_replacement_part("RT-002", "RD-003", 2, "v3.0.0")
        _ok, _msg, rep_order = workbench.claim_missing(
            "RD-003", "v2", 2, "oncall-02", "t2")

        # 模拟重开页面：重新拉取缺片视图与工单列表，状态必须完整保留。
        view = workbench.missing_view("RD-003")
        group = next(g for g in view["缺片分组"] if g["片号"] == 2)
        assert group["旧件"]["工单号"] == old_order["补投工单号"]
        assert group["替换件"][0]["工单号"] == rep_order["补投工单号"]
        orders = {o["补投工单号"]: o for o in workbench.list_orders("RD-003")}
        assert orders[old_order["补投工单号"]]["领取轮次"] == OLD_ROUND
        assert orders[rep_order["补投工单号"]]["领取轮次"] == "v2"

        # 旧件回执写入未知 → 核对确认目标已写 → 工单办结。
        workbench.submit_receipt(
            old_order["补投工单号"], "写入未知", "v2.1.0", "", "t3")
        ok, _msg, _ = workbench.verify_target_fragment(
            old_order["补投工单号"], True, "核对到的旧件内容", "t4")
        assert ok is True
        # 替换件仍可从自己的工单继续，互不影响。
        view2 = workbench.missing_view("RD-003")
        group2 = next(g for g in view2["缺片分组"] if g["片号"] == 2)
        assert group2["旧件"]["分片状态"] == FRAGMENT_RECEIVED
        assert group2["替换件"][0]["分片状态"] == FRAGMENT_WRITABLE
        assert group2["替换件"][0]["可执行操作"] == ["登记补投回执", "改走核对"]

        receipts = workbench.list_receipts(old_order["补投工单号"])
        conclusions = [r["回执结论"] for r in receipts]
        assert "写入未知" in conclusions
        assert "核对确认目标已写" in conclusions

    def test_complete_order_blocked_before_received(self, fresh_store):
        _, workbench, _ = _svc()
        _ok, _msg, order = workbench.claim_missing(
            "RD-003", OLD_ROUND, 2, "oncall-01", "t1")
        ok, msg = workbench.complete_order(order["补投工单号"])
        assert ok is False
        assert "尚未确认收件" in msg
