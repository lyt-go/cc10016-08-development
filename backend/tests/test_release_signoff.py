"""分布复核签收业务测试：批量核对、放归佐证同步、撤回与交班口径。

覆盖验收场景：
  - 救护交班批量核对入口：一批救护材料登记为分布复核签收
  - 仍在康复的记录只留作救护凭据，不形成已放归的分布证据
  - 物种登记「更新信息」凭签收同步实际放归地点
  - 同号签收并发送达只增加一次佐证，接口返回原依据
  - 两场独立放归证实的地点保留两份来源；历史人工标注兼容保留
  - 救护对象无法区分两个相近名称的物种时，不写入任何一方
  - 已撤回的放归确认不能继续作为现行档案依据，可按来源撤回
  - 南沟场景：两次放归 + 一只康复，撤回一笔放归并重投另一签收后的交班口径

本测试文件可直接运行：python3 -m pytest backend/tests/test_release_signoff.py -v
或在缺少pytest时用 python3 backend/tests/test_release_signoff.py 运行内嵌的unittest。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

# 将backend加入搜索路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.release_signoff import (
    create_release_signoff,
    get_signoff,
    handover_view,
    retract_distribution_by_source,
    sync_species_distribution,
    withdraw_release_confirmation,
)
from app.services import service_for
from app.store import store


def make_rescue(obj: str, place: str, *, released: bool) -> int:
    """登记一条救护记录；released=True 时推进到已放归，否则保持已康复。"""
    svc = service_for("rescue_record")
    entry, missing = svc.create_entry({
        "救护对象": obj, "发现地点": place, "伤病情況": "测试伤情",
        "康复状态": "康复观察中",
    })
    assert not missing, missing
    rescue_id = int(entry["id"])
    svc.run_action(rescue_id, "开始救护")
    svc.run_action(rescue_id, "记录康复")
    if released:
        svc.run_action(rescue_id, "确认放归")
    return rescue_id


def make_species(name: str, region: str) -> int:
    svc = service_for("species_register")
    entry, missing = svc.create_entry({
        "物种名称": name, "保护等级": "测试保护等级", "分布区域": region,
    })
    assert not missing, missing
    return int(entry["id"])


def species_row(species_id: int) -> dict:
    return store.find("species_register", species_id)


class TestSignoffCreation(unittest.TestCase):
    """救护交班批量核对入口：登记分布复核签收。"""

    def test_batch_signoff_splits_release_and_rehab(self):
        """验证：一批材料中已放归的形成放归分布证据，康复中的只留救护凭据。"""
        rid_released = make_rescue("签收测试物种甲", "北沟", released=True)
        rid_rehab = make_rescue("签收测试物种乙", "北沟", released=False)
        result = create_release_signoff(
            signoff_no="SQ-CREATE-001", batch_no="BATCH-CREATE",
            rescue_ids=[rid_released, rid_rehab], operator="测试登记员",
        )
        self.assertTrue(result["created"])
        lines = {line["rescue_id"]: line for line in result["signoff"]["lines"]}
        self.assertEqual(lines[rid_released]["凭据类型"], "放归分布证据")
        self.assertEqual(lines[rid_released]["实际放归地点"], "北沟")
        self.assertEqual(lines[rid_rehab]["凭据类型"], "救护凭据")
        self.assertIsNone(lines[rid_rehab]["实际放归地点"])

    def test_missing_rescue_rejected(self):
        """验证：批量核对时救护记录缺失则整批不予签收。"""
        result = create_release_signoff(
            signoff_no="SQ-CREATE-002", batch_no="BATCH-CREATE", rescue_ids=[999999],
        )
        self.assertIn("error", result)
        self.assertIsNone(get_signoff("SQ-CREATE-002"))

    def test_actual_location_override(self):
        """验证：签收时可登记实际放归地点，覆盖发现地点。"""
        rid = make_rescue("签收测试物种丙", "发现地", released=True)
        result = create_release_signoff(
            signoff_no="SQ-CREATE-003", batch_no="BATCH-CREATE",
            rescue_ids=[rid], actual_locations={str(rid): "实际放归沟"},
        )
        line = result["signoff"]["lines"][0]
        self.assertEqual(line["实际放归地点"], "实际放归沟")

    def test_duplicate_delivery_returns_original(self):
        """验证：同号签收并发送达只登记一次，接口返回原依据。"""
        rid = make_rescue("签收测试物种丁", "东坡", released=True)
        first = create_release_signoff(
            signoff_no="SQ-DUP-001", batch_no="BATCH-DUP", rescue_ids=[rid])
        second = create_release_signoff(
            signoff_no="SQ-DUP-001", batch_no="BATCH-DUP", rescue_ids=[rid])
        self.assertTrue(first["created"])
        self.assertTrue(second["duplicated"])
        self.assertIn("原依据", second)
        self.assertIs(second["原依据"], first["signoff"])
        self.assertEqual(len(get_signoff("SQ-DUP-001")["lines"]), 1)


class TestDistributionSync(unittest.TestCase):
    """物种登记「更新信息」凭签收同步实际放归地点。"""

    def test_update_info_syncs_two_independent_sources(self):
        """验证：两场独立放归证实的地点在分布区域中保留两份来源。"""
        species_id = make_species("同步测试物种", "原始分布区")
        rid1 = make_rescue("同步测试物种", "南坡", released=True)
        rid2 = make_rescue("同步测试物种", "南坡", released=True)
        create_release_signoff(
            signoff_no="SQ-SYNC-001", batch_no="BATCH-SYNC", rescue_ids=[rid1])
        create_release_signoff(
            signoff_no="SQ-SYNC-002", batch_no="BATCH-SYNC", rescue_ids=[rid2])

        svc = service_for("species_register")
        entry, message = svc.run_action(species_id, "更新信息")
        self.assertIsNotNone(entry)
        self.assertIn("南坡#SQ-SYNC-001", entry["分布区域"])
        self.assertIn("南坡#SQ-SYNC-002", entry["分布区域"])
        self.assertEqual(len(entry["分布佐证"]), 2)
        self.assertIn("南坡", message)
        self.assertTrue(entry["分布区域"].startswith("原始分布区"))

    def test_rehab_record_never_enters_distribution(self):
        """验证：仍在康复的救护记录不形成已放归的分布证据。"""
        species_id = make_species("康复测试物种", "原生境")
        rid = make_rescue("康复测试物种", "康复中地点", released=False)
        create_release_signoff(
            signoff_no="SQ-REHAB-001", batch_no="BATCH-REHAB", rescue_ids=[rid])
        sync = sync_species_distribution(species_id)
        self.assertEqual(sync["分布佐证"], [])
        self.assertNotIn("康复中地点", sync["分布区域"])

    def test_manual_annotation_survives_sync_and_retraction(self):
        """验证：历史人工标注在同步与撤回后都完整保留。"""
        species_id = make_species("标注测试物种", "西南林区 [救护: 旧址救助站]")
        rid = make_rescue("标注测试物种", "新放归点", released=True)
        create_release_signoff(
            signoff_no="SQ-MARK-001", batch_no="BATCH-MARK", rescue_ids=[rid])
        sync = sync_species_distribution(species_id)
        self.assertIn("[救护: 旧址救助站]", sync["分布区域"])
        self.assertIn("[放归佐证:新放归点#SQ-MARK-001]", sync["分布区域"])
        withdraw_release_confirmation("SQ-MARK-001")
        self.assertEqual(species_row(species_id)["分布区域"], "西南林区 [救护: 旧址救助站]")

    def test_ambiguous_species_names_not_written(self):
        """验证：救护对象无法区分两个相近名称的物种时，任何一方都不写入分布。"""
        sid1 = make_species("测试云豹指名亚种", "栖息地一")
        sid2 = make_species("测试云豹喜马拉雅亚种", "栖息地二")
        rid = make_rescue("测试云豹", "云雾沟", released=True)
        create_release_signoff(
            signoff_no="SQ-AMB-001", batch_no="BATCH-AMB", rescue_ids=[rid])
        for sid, region in ((sid1, "栖息地一"), (sid2, "栖息地二")):
            sync = sync_species_distribution(sid)
            self.assertEqual(sync["分布佐证"], [])
            self.assertEqual(sync["分布区域"], region)
            self.assertEqual(len(sync["待核对签收"]), 1)
            self.assertEqual(sync["待核对签收"][0]["rescue_id"], rid)
        view = handover_view("BATCH-AMB")
        self.assertEqual(view["lines"][0]["处置"], "物种待核对")


class TestWithdrawal(unittest.TestCase):
    """撤回与按来源撤回：已撤回的放归确认不能继续作为现行档案依据。"""

    def test_withdraw_removes_current_evidence(self):
        """验证：撤回现场确认后，现行分布区域立即移除对应佐证。"""
        species_id = make_species("撤回测试物种", "原生地")
        rid = make_rescue("撤回测试物种", "西山", released=True)
        create_release_signoff(
            signoff_no="SQ-WD-001", batch_no="BATCH-WD", rescue_ids=[rid])
        sync_species_distribution(species_id)
        self.assertIn("西山#SQ-WD-001", species_row(species_id)["分布区域"])

        result = withdraw_release_confirmation("SQ-WD-001")
        self.assertTrue(result["withdrawn"])
        self.assertEqual(len(result["被撤回的分布佐证"]), 1)
        self.assertEqual(result["被撤回的分布佐证"][0]["species_id"], species_id)
        self.assertNotIn("西山#SQ-WD-001", species_row(species_id)["分布区域"])
        self.assertEqual(get_signoff("SQ-WD-001")["状态"], "已撤回")

    def test_withdrawn_confirmation_not_restored_by_update(self):
        """验证：撤回后再执行更新信息，已撤回的确认也不会回到档案。"""
        species_id = make_species("复更测试物种", "原生地")
        rid = make_rescue("复更测试物种", "北山", released=True)
        create_release_signoff(
            signoff_no="SQ-WD-002", batch_no="BATCH-WD", rescue_ids=[rid])
        svc = service_for("species_register")
        svc.run_action(species_id, "更新信息")
        withdraw_release_confirmation("SQ-WD-002")
        entry, _ = svc.run_action(species_id, "更新信息")
        self.assertNotIn("北山#SQ-WD-002", entry["分布区域"])
        self.assertEqual(entry["分布佐证"], [])

    def test_retract_by_source_marks_actor(self):
        """验证：物种登记可按来源撤回分布佐证，台账记录撤回方。"""
        species_id = make_species("来源撤回测试物种", "原生地")
        rid = make_rescue("来源撤回测试物种", "东沟", released=True)
        create_release_signoff(
            signoff_no="SQ-WD-003", batch_no="BATCH-WD", rescue_ids=[rid])
        sync_species_distribution(species_id)
        result = retract_distribution_by_source("SQ-WD-003")
        self.assertTrue(result["withdrawn"])
        self.assertEqual(len(result["被撤回的分布佐证"]), 1)
        line = get_signoff("SQ-WD-003")["lines"][0]
        self.assertEqual(line["状态"], "已撤回")
        self.assertEqual(line["撤回方"], "物种登记")
        self.assertNotIn("东沟#SQ-WD-003", species_row(species_id)["分布区域"])

    def test_partial_line_withdrawal_keeps_other_lines(self):
        """验证：单笔撤回只影响该笔，同单其他确证放归仍为现行依据。"""
        species_id = make_species("部分撤回测试物种", "原生地")
        rid1 = make_rescue("部分撤回测试物种", "甲地", released=True)
        rid2 = make_rescue("部分撤回测试物种", "乙地", released=True)
        create_release_signoff(
            signoff_no="SQ-WD-004", batch_no="BATCH-WD", rescue_ids=[rid1, rid2])
        sync_species_distribution(species_id)
        result = withdraw_release_confirmation("SQ-WD-004", rescue_id=rid1)
        self.assertEqual(result["signoff"]["状态"], "部分撤回")
        row = species_row(species_id)
        self.assertNotIn("甲地#SQ-WD-004", row["分布区域"])
        self.assertIn("乙地#SQ-WD-004", row["分布区域"])
        self.assertEqual(len(row["分布佐证"]), 1)

    def test_withdraw_unknown_signoff(self):
        """验证：不存在的签收撤回时返回错误。"""
        result = withdraw_release_confirmation("SQ-NOT-EXIST")
        self.assertIn("error", result)


class TestHandoverView(unittest.TestCase):
    """物种登记交班视图：同批签收逐笔给出处置口径。"""

    def test_handover_guides_mixed_batch(self):
        """验证：同批两份签收一份被撤回时，交班知道先办撤回、另一份继续录入。"""
        species_id = make_species("交班测试物种", "原生地")
        rid_ok = make_rescue("交班测试物种", "放归甲", released=True)
        rid_bad = make_rescue("交班测试物种", "放归乙", released=True)
        rid_rehab = make_rescue("交班测试物种", "康复点", released=False)
        create_release_signoff(
            signoff_no="SQ-HO-001", batch_no="BATCH-HO", rescue_ids=[rid_ok, rid_rehab])
        create_release_signoff(
            signoff_no="SQ-HO-002", batch_no="BATCH-HO", rescue_ids=[rid_bad])
        withdraw_release_confirmation("SQ-HO-002")

        view = handover_view("BATCH-HO")
        self.assertEqual(view["签收数"], 2)
        disposition = {line["rescue_id"]: line["处置"] for line in view["lines"]}
        self.assertEqual(disposition[rid_ok], "继续录入")
        self.assertEqual(disposition[rid_bad], "先办理撤回")
        self.assertEqual(disposition[rid_rehab], "留作救护凭据")
        self.assertEqual(view["可继续录入"], [rid_ok])
        self.assertEqual(view["需先办理撤回"], [rid_bad])
        self.assertEqual(view["留作救护凭据"], [rid_rehab])
        # 撤回发生在任何同步之前时，物种档案不应留下被撤回的依据
        sync = sync_species_distribution(species_id)
        self.assertEqual(len(sync["分布佐证"]), 1)
        self.assertIn("放归甲#SQ-HO-001", sync["分布区域"])
        self.assertNotIn("放归乙", sync["分布区域"])

    def test_handover_unknown_batch(self):
        """验证：未知批次返回错误。"""
        self.assertIn("error", handover_view("BATCH-NOT-EXIST"))


class TestNangouScenario(unittest.TestCase):
    """验收场景：同时移交南沟两次实际放归和一只仍康复的救护。

    撤回其中一笔南沟放归并重投另一个签收，检查哪些依据被撤回、
    南沟还能由哪条放归支撑。
    """

    def test_nangou_handover_scenario(self):
        species_id = make_species("南沟测试物种", "西南林区 [救护: 旧址救助站]")
        rid1 = make_rescue("南沟测试物种", "南沟", released=True)
        rid2 = make_rescue("南沟测试物种", "南沟", released=True)
        rid_rehab = make_rescue("南沟测试物种", "南沟", released=False)

        # 同一批材料两份签收：SQ-NG-001 含一笔放归 + 一只康复，SQ-NG-002 为另一笔放归
        create_release_signoff(
            signoff_no="SQ-NG-001", batch_no="BATCH-NG", rescue_ids=[rid1, rid_rehab])
        create_release_signoff(
            signoff_no="SQ-NG-002", batch_no="BATCH-NG", rescue_ids=[rid2])

        # 物种登记执行更新信息：两次独立放归各留一份来源，康复个体不形成分布证据
        svc = service_for("species_register")
        entry, _ = svc.run_action(species_id, "更新信息")
        self.assertEqual(len(entry["分布佐证"]), 2)
        self.assertIn("[放归佐证:南沟#SQ-NG-001]", entry["分布区域"])
        self.assertIn("[放归佐证:南沟#SQ-NG-002]", entry["分布区域"])
        self.assertIn("[救护: 旧址救助站]", entry["分布区域"])
        self.assertNotIn(str(rid_rehab), str(entry["分布佐证"]))

        # 救护组撤回其中一笔南沟放归的现场确认
        withdrawn = withdraw_release_confirmation("SQ-NG-001", rescue_id=rid1)
        self.assertEqual(len(withdrawn["被撤回的分布佐证"]), 1)
        self.assertEqual(withdrawn["被撤回的分布佐证"][0]["救护记录"], rid1)
        self.assertEqual(withdrawn["signoff"]["状态"], "部分撤回")

        # 重投另一张签收：同号只增加一次佐证，接口返回原依据
        redelivered = create_release_signoff(
            signoff_no="SQ-NG-002", batch_no="BATCH-NG", rescue_ids=[rid2])
        self.assertTrue(redelivered["duplicated"])
        self.assertIn("原依据", redelivered)

        # 南沟仍由 SQ-NG-002 对应的放归支撑，被撤回的 SQ-NG-001 不再是现行依据
        row = species_row(species_id)
        self.assertEqual(len(row["分布佐证"]), 1)
        self.assertEqual(row["分布佐证"][0]["来源签收"], "SQ-NG-002")
        self.assertEqual(row["分布佐证"][0]["救护记录"], rid2)
        self.assertIn("[放归佐证:南沟#SQ-NG-002]", row["分布区域"])
        self.assertNotIn("#SQ-NG-001", row["分布区域"])

        # 交班视图：被撤回的先办撤回，确证的继续录入，康复的留作救护凭据
        view = handover_view("BATCH-NG")
        disposition = {line["rescue_id"]: line["处置"] for line in view["lines"]}
        self.assertEqual(disposition[rid1], "先办理撤回")
        self.assertEqual(disposition[rid2], "继续录入")
        self.assertEqual(disposition[rid_rehab], "留作救护凭据")

        # 再次更新信息也不会让已撤回的确认回到档案
        entry, _ = svc.run_action(species_id, "更新信息")
        self.assertEqual(len(entry["分布佐证"]), 1)
        self.assertNotIn("#SQ-NG-001", entry["分布区域"])


def run_unittest():
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for cls in [
        TestSignoffCreation,
        TestDistributionSync,
        TestWithdrawal,
        TestHandoverView,
        TestNangouScenario,
    ]:
        suite.addTests(loader.loadTestsFromTestCase(cls))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(run_unittest())
