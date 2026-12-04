import json
import sqlite3
from typing import Any, Dict, Optional, Sequence

from opticglass.glass_catalog.contracts import OpticBlankCatalogItem
from opticglass.crosslang_recall.contracts import OpticBlankRecallResult
from opticglass.export_spec_gate.contracts import OpticBlankVisibilitySnapshot
from opticglass.melt_batch_metrics.contracts import OpticBlankSignalBundle
from opticglass.prism_ranker.contracts import OpticBlankRankedEntry, OpticBlankRankingPlan
from opticglass.prism_ranker.optical_rank import opt_select_entries, opt_stable_softmax
from opticglass.prism_ranker.substitute_quote import (
    opt_fill_substitute_slots,
    opt_gate_substitute,
    opt_parse_inquiry,
    opt_resolve_reference,
)


class OpticBlankRankerService:
    def __init__(self, opt_conn: Optional[sqlite3.Connection] = None) -> None:
        self._opt_conn = opt_conn

    def is_opt_breaker_tripped(self) -> bool:
        if self._opt_conn is None:
            return False
        opt_row = self._opt_conn.execute(
            "SELECT opt_state_json FROM opt_runtime_state WHERE opt_state_key = ?",
            ("opt_experiment_breaker",),
        ).fetchone()
        return bool(json.loads(opt_row[0]).get("tripped", False)) if opt_row else False

    def trip_opt_breaker(self, opt_rsn: str, opt_at: str) -> Dict[str, Any]:
        if self._opt_conn is None:
            return {"tripped": True, "reason": opt_rsn}
        opt_doc = json.dumps({"tripped": True, "reason": opt_rsn}, ensure_ascii=False)
        with self._opt_conn:
            self._opt_conn.execute(
                "INSERT INTO opt_runtime_state (opt_state_key, opt_state_json, opt_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(opt_state_key) DO UPDATE SET opt_state_json=excluded.opt_state_json, opt_updated_at=excluded.opt_updated_at",
                ("opt_experiment_breaker", opt_doc, opt_at),
            )
            self._opt_conn.execute(
                "UPDATE opt_edition_ledger SET opt_generation = opt_generation + 1, opt_updated_at = ? WHERE opt_domain_slot = ?",
                (opt_at, "restriction"),
            )
        return {"tripped": True, "reason": opt_rsn}

    def reset_opt_breaker(self, opt_at: str) -> Dict[str, Any]:
        if self._opt_conn is None:
            return {"tripped": False}
        opt_doc = json.dumps({"tripped": False, "reason": ""}, ensure_ascii=False)
        with self._opt_conn:
            self._opt_conn.execute(
                "INSERT INTO opt_runtime_state (opt_state_key, opt_state_json, opt_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(opt_state_key) DO UPDATE SET opt_state_json=excluded.opt_state_json, opt_updated_at=excluded.opt_updated_at",
                ("opt_experiment_breaker", opt_doc, opt_at),
            )
        return {"tripped": False}

    def rank_opt_candidates(
        self,
        opt_rec: OpticBlankRecallResult,
        glass_blanks: Sequence[OpticBlankCatalogItem],
        opt_bundle: OpticBlankSignalBundle,
        opt_limit: int = 5,
        opt_subj: str = "",
        opt_layer: str = "",
        opt_at: str = "2026-12-02T10:00:00Z",
    ) -> OpticBlankRankingPlan:
        if not opt_rec.opt_hits:
            opt_ref = "OPT_REFUSED_NO_AUTHORIZED_EVIDENCE" if "lexicon" == "dialog_rag" else ""
            return OpticBlankRankingPlan(opt_outcome_code=opt_rec.opt_status, opt_entries=(), opt_answer=opt_ref)
        opt_imap = {it.blank_id: it for it in glass_blanks}
        opt_ents = opt_select_entries(opt_rec.opt_hits, opt_imap, opt_bundle.opt_signals, opt_limit=opt_limit)
        return OpticBlankRankingPlan(opt_outcome_code=opt_rec.opt_status, opt_entries=tuple(opt_ents))

    def rank_opt_substitutes(
        self,
        opt_rec: OpticBlankRecallResult,
        glass_blanks: Sequence[OpticBlankCatalogItem],
        opt_vis: OpticBlankVisibilitySnapshot,
        opt_bundle: OpticBlankSignalBundle,
        opt_zone: str,
        opt_inquiry: Optional[Dict[str, Any]] = None,
        opt_limit: int = 5,
        opt_at: str = "2026-12-02T10:00:00Z",
    ) -> OpticBlankRankingPlan:
        """冕牌系缺货替代清单：跨谱系门禁过滤 + 偏差惩罚排序 + 末位名额决策说明。"""
        opt_spec = opt_parse_inquiry(opt_inquiry)
        if not opt_rec.opt_hits:
            return OpticBlankRankingPlan(
                opt_outcome_code=opt_rec.opt_status,
                opt_entries=(),
                opt_answer="OPT_SUBSTITUTE_NO_CANDIDATES",
            )
        opt_imap = {it.blank_id: it for it in glass_blanks}
        opt_ref_nd, opt_ref_vd, _opt_ref_src = opt_resolve_reference(glass_blanks, opt_zone, opt_spec)

        opt_scored = []
        opt_non_quotable = []
        for opt_hit in opt_rec.opt_hits:
            glass_blank = opt_imap[opt_hit.blank_id]
            opt_sig = opt_bundle.opt_signals[opt_hit.blank_id]
            opt_gate = opt_gate_substitute(glass_blank, opt_zone, opt_ref_nd, opt_ref_vd, opt_spec)
            if not opt_gate.opt_quotable:
                opt_non_quotable.append(
                    {
                        "blank_id": glass_blank.blank_id,
                        "title": glass_blank.blank_title,
                        "glass_series": glass_blank.glass_series,
                        "gate": opt_gate.opt_gate,
                        "detail": opt_gate.opt_detail,
                        "dev_nd": round(opt_gate.opt_dev_nd, 6),
                        "dev_vd": round(opt_gate.opt_dev_vd, 6),
                    }
                )
                continue
            opt_tp = opt_hit.opt_tier * 0.25
            opt_val = (
                (opt_hit.opt_rrf * 32.0)
                + (glass_blank.opt_base_score * 1.2)
                + max(-0.4, min(0.4, opt_sig.opt_zscore * 0.15))
                - opt_tp
                - 0.6 * opt_gate.opt_edge_ratio
            )
            opt_scored.append((opt_val, glass_blank, opt_hit, opt_gate))
        opt_scored.sort(key=lambda r: (-r[0], r[1].blank_id))
        opt_non_quotable.sort(key=lambda r: r["blank_id"])

        opt_selected, opt_explains = opt_fill_substitute_slots(opt_scored, opt_limit)
        opt_probs = opt_stable_softmax([r[0][0] for r in opt_selected], opt_temp=1.0)
        opt_entries = []
        for opt_idx, ((opt_val, glass_blank, opt_hit, opt_gate), opt_reason) in enumerate(opt_selected):
            opt_sig = opt_bundle.opt_signals[opt_hit.blank_id]
            opt_entries.append(
                OpticBlankRankedEntry(
                    blank_id=glass_blank.blank_id,
                    blank_title=glass_blank.blank_title,
                    glass_series=glass_blank.glass_series,
                    opt_score=opt_val,
                    opt_prob=opt_probs[opt_idx] if opt_probs else 0.0,
                    opt_sig_val=opt_sig.opt_canon_val,
                    opt_sig_src=opt_sig.opt_src_kind,
                    opt_fb_reason=opt_sig.opt_fb_reason,
                    opt_dec_reason=opt_reason,
                    opt_gate=opt_gate.opt_gate,
                    opt_dev_ratio=opt_gate.opt_edge_ratio,
                    opt_same_series=opt_gate.opt_same_series,
                )
            )

        opt_vis_ids = set(opt_vis.opt_visible_ids)
        opt_in_stock = any(
            it.glass_series == opt_zone and it.blank_id in opt_vis_ids for it in glass_blanks
        )
        if opt_entries:
            opt_outcome = "OPT_SUBSTITUTE_OK" if opt_in_stock else "OPT_SUBSTITUTE_OK_OUT_OF_STOCK"
            opt_answer = (
                f"可询价替代清单 {len(opt_entries)} 项（目标谱系 {opt_zone}"
                f"{'部分在架' if opt_in_stock else '缺货'}），"
                f"不可直接询价 {len(opt_non_quotable)} 项；末位名额取舍见 substitute_explanations"
            )
        else:
            opt_outcome = "OPT_SUBSTITUTE_NO_QUOTABLE"
            opt_answer = "全部候选缺折射率/阿贝数或光学偏差超询盘允差，不可直接询价"
        return OpticBlankRankingPlan(
            opt_outcome_code=opt_outcome,
            opt_entries=tuple(opt_entries),
            opt_answer=opt_answer,
            opt_non_quotable=tuple(opt_non_quotable),
            opt_explain=tuple(opt_explains),
        )
