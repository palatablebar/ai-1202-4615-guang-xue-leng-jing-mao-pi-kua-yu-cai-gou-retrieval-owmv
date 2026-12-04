"""冕牌系缺货替代清单检索测试：属性兜底召回、跨谱系询价门禁、末位名额说明与下架回执失效。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Tuple

from opticglass.db_store import OpticMeltLedger
from opticglass.http_app import create_opt_http_server
from opticglass.pipeline import BlankSourcePipeline
from opticglass.prism_ranker.substitute_quote import (
    OPT_GATE_CROSS_VERIFIED,
    OPT_GATE_MISSING_ND_VD,
    OPT_GATE_NO_REFERENCE,
    OPT_GATE_SAME_SERIES,
    OPT_GATE_TOL_EXCEEDED,
    opt_gate_substitute,
    opt_parse_inquiry,
    opt_resolve_reference,
)
from opticglass.seed_loader import load_opt_baseline_seed
from opticglass.sourcing_receipt.service import OpticBlankStaleReceiptError

INQUIRY = {"nd": 1.5168, "vd": 64.17, "nd_tol": 0.001, "vd_tol": 0.8}
AT = "2026-12-02T10:00:00Z"


class TestOpticBlankSubstituteSourcing(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OpticMeltLedger(Path(self._tmp.name) / "opticglass_sub.sqlite3")
        load_opt_baseline_seed(self.store.connection)
        self.pipe = BlankSourcePipeline(self.store)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _block(self, *item_ids: str) -> None:
        for iid in item_ids:
            self.pipe.set_opt_restriction(
                {
                    "item_id": iid,
                    "reason": "OPT_TEST_OOS",
                    "win_start": "2026-01-01T00:00:00Z",
                    "win_end": "2027-06-01T00:00:00Z",
                    "suspended": True,
                },
                "2026-12-02T09:00:00Z",
            )

    def test_out_of_stock_cross_series_quotable_gate(self) -> None:
        """冕牌系缺货：跨谱系缺 nd/vd 或超询盘允差不可直接询价，小偏差料可询价。"""
        self._block("OPT-1501", "OPT-1502", "OPT-1504", "OPT-1511", "OPT-1515")
        res = self.pipe.execute_opt_substitute_query(
            "N-BK7 棱镜 无铅", at=AT, zone="冕牌系", inquiry=INQUIRY, limit=5
        )
        self.assertFalse(res["series_in_stock"])
        self.assertEqual(res["outcome_code"], "OPT_SUBSTITUTE_OK_OUT_OF_STOCK")
        offer_ids = {o["blank_id"] for o in res["blank_offers"]}
        self.assertIn("OPT-1512", offer_ids)
        offer = next(o for o in res["blank_offers"] if o["blank_id"] == "OPT-1512")
        self.assertEqual(offer["quote_gate"], OPT_GATE_CROSS_VERIFIED)
        self.assertFalse(offer["same_series"])

        nq = {n["blank_id"]: n["gate"] for n in res["non_quotable"]}
        self.assertEqual(nq["OPT-1513"], OPT_GATE_MISSING_ND_VD)  # 缺阿贝数
        self.assertEqual(nq["OPT-1514"], OPT_GATE_TOL_EXCEEDED)  # |Δnd|=0.0017 > 0.001
        self.assertEqual(nq["OPT-1503"], OPT_GATE_TOL_EXCEEDED)  # 石英系偏差过大
        self.assertEqual(nq["OPT-1505"], OPT_GATE_TOL_EXCEEDED)  # 火石系偏差过大
        self.assertFalse(set(nq) & offer_ids)  # 不可询价料号绝不出现在报价清单

    def test_code_prefix_fallback_recalls_in_stock_item(self) -> None:
        """在售料号仅靠编号前缀命中：主路 BM25 无召回，属性兜底通道仍找得到。"""
        res = self.pipe.execute_opt_query("N-BK7 棱镜 无铅", AT, "冕牌系")
        offer_ids = [o["blank_id"] for o in res["blank_offers"]]
        self.assertIn("OPT-1515", offer_ids)
        fb_hits = [h for h in res["recall"]["hits"] if h["channel_note"] == "opt_attribute_fallback"]
        self.assertEqual(len(fb_hits), 1)
        self.assertEqual(fb_hits[0]["blank_id"], "OPT-1515")
        self.assertEqual(fb_hits[0]["relaxation_tier"], 1)
        self.assertTrue(any(m.startswith("code_prefix:") for m in fb_hits[0]["matched_terms"]))
        self.assertIn("opt:tier1_code_prefix_coating_fallback", res["recall"]["relaxation_trace"])

    def test_coating_label_fallback_recalls_item(self) -> None:
        """在售料号仅靠镀膜标签命中：主路零召回时兜底通道仍找得到。"""
        res = self.pipe.execute_opt_query("分光膜", AT, "")
        offer_ids = [o["blank_id"] for o in res["blank_offers"]]
        self.assertEqual(offer_ids, ["OPT-1502"])  # 分光膜仅登记在 OPT-1502 的 coating 元数据
        hit = res["recall"]["hits"][0]
        self.assertEqual(hit["channel_note"], "opt_attribute_fallback")
        self.assertTrue(any(m.startswith("coating:") for m in hit["matched_terms"]))
        self.assertEqual(res["recall"]["status_code"], "OPT_RELAXED_OK")

    def test_final_slot_cross_series_lower_deviation(self) -> None:
        """末位名额：同谱系临允差边缘、跨谱系偏差更小时选跨谱系并说明理由。"""
        self._block("OPT-1501", "OPT-1502", "OPT-1504", "OPT-1515")
        res = self.pipe.execute_opt_substitute_query(
            "N-BK7 棱镜 无铅", at=AT, zone="冕牌系", inquiry=INQUIRY, limit=1
        )
        self.assertEqual(len(res["blank_offers"]), 1)
        offer = res["blank_offers"][0]
        self.assertEqual(offer["blank_id"], "OPT-1512")
        self.assertEqual(offer["decision_reason"], "OPT_FINAL_SLOT_CROSS_SERIES_LOWER_DEVIATION")
        self.assertEqual(len(res["substitute_explanations"]), 1)
        explain = res["substitute_explanations"][0]
        self.assertIn("OPT-1511", explain)  # 同谱系临允差边缘（占比 0.91）
        self.assertIn("OPT-1512", explain)  # 跨谱系偏差更小（占比 0.20）
        self.assertIn("换材复核", explain)

    def test_final_slot_same_series_within_margin(self) -> None:
        """末位名额：同谱系在允差安全区时选同谱系（省去换材复核）并说明理由。"""
        self._block("OPT-1501", "OPT-1502", "OPT-1504", "OPT-1511")
        res = self.pipe.execute_opt_substitute_query(
            "N-BK7 棱镜 无铅", at=AT, zone="冕牌系", inquiry=INQUIRY, limit=1
        )
        self.assertEqual(len(res["blank_offers"]), 1)
        offer = res["blank_offers"][0]
        self.assertEqual(offer["blank_id"], "OPT-1515")
        self.assertEqual(offer["decision_reason"], "OPT_FINAL_SLOT_SAME_SERIES_NO_REQUAL")
        self.assertTrue(offer["same_series"])
        explain = res["substitute_explanations"][0]
        self.assertIn("省去换材复核", explain)
        self.assertIn("OPT-1515", explain)

    def test_same_series_in_stock_outcome_and_gate(self) -> None:
        """冕牌系在架：同谱系料免换材复核直接可询价，跨谱系料仍按门禁过滤。"""
        res = self.pipe.execute_opt_substitute_query(
            "N-BK7 棱镜 无铅", at=AT, zone="冕牌系", inquiry=INQUIRY, limit=8
        )
        self.assertTrue(res["series_in_stock"])
        self.assertEqual(res["outcome_code"], "OPT_SUBSTITUTE_OK")
        offers = {o["blank_id"]: o for o in res["blank_offers"]}
        self.assertEqual(offers["OPT-1501"]["quote_gate"], OPT_GATE_SAME_SERIES)
        self.assertEqual(offers["OPT-1511"]["quote_gate"], OPT_GATE_SAME_SERIES)
        self.assertGreaterEqual(offers["OPT-1511"]["tolerance_edge_ratio"], 0.8)  # 临允差边缘
        nq_ids = {n["blank_id"] for n in res["non_quotable"]}
        self.assertIn("OPT-1513", nq_ids)
        self.assertIn("OPT-1514", nq_ids)

    def test_delisted_item_invalidates_receipt(self) -> None:
        """入选料号下架后，含该料号的旧回执失效，核验与继续询价均被拒绝。"""
        res = self.pipe.execute_opt_substitute_query(
            "N-BK7 棱镜 无铅", at=AT, zone="冕牌系", inquiry=INQUIRY, limit=1
        )
        rid = res["receipt"]["receipt_id"]
        picked = res["receipt"]["item_ids"][0]
        chk_live = self.pipe.verify_opt_receipt(rid)
        self.assertTrue(chk_live["valid"])

        # 运营下架：直接从主目录移除该料号（不变更任何世代号）
        self.store.connection.execute("DELETE FROM opt_active_blanks WHERE blank_id = ?", (picked,))
        self.store.connection.commit()

        chk = self.pipe.verify_opt_receipt(rid)
        self.assertFalse(chk["valid"])
        self.assertEqual(chk["reason_code"], "OPT_RECEIPT_ITEM_DELISTED")
        self.assertIn(picked, chk["delisted_items"])
        with self.assertRaises(OpticBlankStaleReceiptError):
            self.pipe.submit_opt_feedback(rid, "continue-rfq", "2026-12-02T10:30:00Z")

    def test_receipt_valid_when_items_still_listed(self) -> None:
        """入选料号仍在架时回执核验通过，可继续询价反馈。"""
        res = self.pipe.execute_opt_substitute_query(
            "N-BK7 棱镜 无铅", at=AT, zone="冕牌系", inquiry=INQUIRY, limit=2
        )
        rid = res["receipt"]["receipt_id"]
        chk = self.pipe.verify_opt_receipt(rid)
        self.assertTrue(chk["valid"])
        fb = self.pipe.submit_opt_feedback(rid, "confirm-substitute", "2026-12-02T10:05:00Z")
        self.assertTrue(fb["accepted"])

    def test_inquiry_tolerance_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            opt_parse_inquiry({"nd": 1.5168, "vd": 64.17, "nd_tol": 0.0})

    def test_gate_unit_levels(self) -> None:
        """门禁单元级：同谱系放行、跨谱系缺参/无基准/超差/通过四分支。"""
        from opticglass.glass_catalog.service import OpticBlankCatalogService

        cat = OpticBlankCatalogService(self.store.connection)
        items = {it.blank_id: it for it in cat.list_opt_items()}
        spec = opt_parse_inquiry(INQUIRY)
        ref_nd, ref_vd, src = opt_resolve_reference(list(items.values()), "冕牌系", spec)
        self.assertEqual((ref_nd, ref_vd, src), (1.5168, 64.17, "inquiry"))

        g_same = opt_gate_substitute(items["OPT-1511"], "冕牌系", ref_nd, ref_vd, spec)
        self.assertTrue(g_same.opt_quotable)
        self.assertEqual(g_same.opt_gate, OPT_GATE_SAME_SERIES)
        self.assertGreaterEqual(g_same.opt_edge_ratio, 0.8)

        g_miss = opt_gate_substitute(items["OPT-1513"], "冕牌系", ref_nd, ref_vd, spec)
        self.assertFalse(g_miss.opt_quotable)
        self.assertEqual(g_miss.opt_gate, OPT_GATE_MISSING_ND_VD)

        g_over = opt_gate_substitute(items["OPT-1514"], "冕牌系", ref_nd, ref_vd, spec)
        self.assertFalse(g_over.opt_quotable)
        self.assertEqual(g_over.opt_gate, OPT_GATE_TOL_EXCEEDED)

        g_ok = opt_gate_substitute(items["OPT-1512"], "冕牌系", ref_nd, ref_vd, spec)
        self.assertTrue(g_ok.opt_quotable)
        self.assertEqual(g_ok.opt_gate, OPT_GATE_CROSS_VERIFIED)

        spec_no_ref = opt_parse_inquiry({})
        g_noref = opt_gate_substitute(items["OPT-1512"], "石英系", None, None, spec_no_ref)
        self.assertFalse(g_noref.opt_quotable)
        self.assertEqual(g_noref.opt_gate, OPT_GATE_NO_REFERENCE)


class TestOpticBlankSubstituteHttp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OpticMeltLedger(Path(self._tmp.name) / "opticglass_sub_http.sqlite3")
        load_opt_baseline_seed(self.store.connection)
        self.pipe = BlankSourcePipeline(self.store)
        self.server = create_opt_http_server("127.0.0.1", 0, self.pipe)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2.0)
        self.store.close()
        self._tmp.cleanup()

    def _http(self, method: str, path: str, body: Dict[str, Any] | None = None) -> Tuple[int, Dict[str, Any]]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return int(resp.status), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return int(err.code), json.loads(err.read().decode("utf-8"))

    def test_substitute_endpoint_and_delisted_receipt_409(self) -> None:
        st, res = self._http(
            "POST",
            "/api/v1/substitutes",
            {"text": "N-BK7 棱镜 无铅", "zone": "冕牌系", "inquiry": INQUIRY, "limit": 1, "at": AT},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["mode"], "substitute_sourcing")
        self.assertEqual(res["target_series"], "冕牌系")
        self.assertEqual(len(res["blank_offers"]), 1)
        rid = res["receipt"]["receipt_id"]
        picked = res["receipt"]["item_ids"][0]

        st_v, chk_v = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st_v, 200)
        self.assertTrue(chk_v["valid"])

        self.store.connection.execute("DELETE FROM opt_active_blanks WHERE blank_id = ?", (picked,))
        self.store.connection.commit()

        st_d, chk_d = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st_d, 409)
        self.assertEqual(chk_d["reason_code"], "OPT_RECEIPT_ITEM_DELISTED")
        self.assertIn(picked, chk_d["delisted_items"])

        st_f, fb = self._http("POST", f"/api/v1/receipts/{rid}/feedback", {"note": "continue", "at": "2026-12-02T10:30:00Z"})
        self.assertEqual(st_f, 409)
        self.assertEqual(fb["check"]["reason_code"], "OPT_RECEIPT_ITEM_DELISTED")

    def test_substitute_endpoint_rejects_bad_inquiry(self) -> None:
        st, res = self._http(
            "POST",
            "/api/v1/substitutes",
            {"text": "N-BK7 棱镜 无铅", "inquiry": {"nd_tol": -1.0}, "at": AT},
        )
        self.assertEqual(st, 400)
        self.assertIn("OPT_INVALID_INQUIRY_TOLERANCE", res["error"])


if __name__ == "__main__":
    unittest.main()
