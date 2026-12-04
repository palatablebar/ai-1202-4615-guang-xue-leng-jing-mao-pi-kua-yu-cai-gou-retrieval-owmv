import math
import re
from typing import Dict, List, Sequence, Tuple

from opticglass.glass_catalog.contracts import OpticBlankCatalogItem
from opticglass.crosslang_recall.contracts import OpticBlankRecallHit, OpticBlankRecallResult

_OPT_DOC_TOK_RE = re.compile(r"[0-9a-zA-Z\u4e00-\u9fff]+")


def opt_doc_tokens(glass_blank: OpticBlankCatalogItem) -> List[str]:
    opt_pass = str(glass_blank.opt_meta.get("passage", ""))
    opt_comb = f"{glass_blank.blank_title} {glass_blank.blank_code} {' '.join(glass_blank.opt_tags)} {opt_pass}".lower()
    opt_base = _OPT_DOC_TOK_RE.findall(opt_comb)
    opt_pcs = list(opt_base)
    for opt_tk in opt_base:
        if any("\u4e00" <= ch <= "\u9fff" for ch in opt_tk) and len(opt_tk) >= 2:
            for opt_bi in range(len(opt_tk) - 1):
                opt_pcs.append(opt_tk[opt_bi:opt_bi + 2])
    return opt_pcs


def opt_query_subterms(opt_terms: Sequence[str]) -> List[str]:
    opt_out: List[str] = []
    opt_seen = set()
    for opt_tm in opt_terms:
        opt_cl = opt_tm.lower().strip()
        if opt_cl and opt_cl not in opt_seen:
            opt_seen.add(opt_cl)
            opt_out.append(opt_cl)
        if any("\u4e00" <= ch <= "\u9fff" for ch in opt_cl) and len(opt_cl) >= 2:
            for opt_bi in range(len(opt_cl) - 1):
                opt_bg = opt_cl[opt_bi:opt_bi + 2]
                if opt_bg not in opt_seen:
                    opt_seen.add(opt_bg)
                    opt_out.append(opt_bg)
    return opt_out


def opt_bm25_scores(
    glass_blanks: Sequence[OpticBlankCatalogItem],
    opt_qterms: Sequence[str],
    opt_bscale: float = 1.0,
) -> Tuple[Dict[str, float], Dict[str, Tuple[str, ...]]]:
    opt_ndocs = len(glass_blanks)
    if opt_ndocs == 0:
        return {}, {}
    opt_exp_q = opt_query_subterms(opt_qterms)
    opt_tok_map = {it.blank_id: opt_doc_tokens(it) for it in glass_blanks}
    opt_avg = sum(len(t) for t in opt_tok_map.values()) / float(opt_ndocs)
    if opt_avg <= 0.0:
        return {}, {}
    opt_df: Dict[str, int] = {}
    for opt_tlist in opt_tok_map.values():
        for opt_ut in set(opt_tlist):
            opt_df[opt_ut] = opt_df.get(opt_ut, 0) + 1

    opt_scores: Dict[str, float] = {}
    opt_m_map: Dict[str, Tuple[str, ...]] = {}
    for glass_blank in glass_blanks:
        opt_dtoks = opt_tok_map[glass_blank.blank_id]
        opt_dlen = len(opt_dtoks)
        opt_tf: Dict[str, int] = {}
        for opt_t in opt_dtoks:
            opt_tf[opt_t] = opt_tf.get(opt_t, 0) + 1
        opt_tot = 0.0
        opt_matched: List[str] = []
        opt_blob = f"{glass_blank.blank_title} {glass_blank.blank_code} {' '.join(glass_blank.opt_tags)} {glass_blank.opt_meta.get('passage', '')}".lower()
        for opt_qt in opt_exp_q:
            opt_fr = opt_tf.get(opt_qt, 0)
            if opt_fr == 0 and opt_qt in opt_blob:
                opt_fr = 1
            if opt_fr > 0:
                opt_matched.append(opt_qt)
                opt_dfv = opt_df.get(opt_qt, 1)
                opt_idf = math.log(1.0 + (opt_ndocs - opt_dfv + 0.5) / (opt_dfv + 0.5))
                opt_den = opt_fr + 1.5 * (0.25 + 0.75 * (opt_dlen / opt_avg))
                opt_tot += opt_idf * (opt_fr * 2.5) / opt_den
        if opt_tot > 0.0:
            opt_scores[glass_blank.blank_id] = opt_tot * opt_bscale
            opt_m_map[glass_blank.blank_id] = tuple(sorted(set(opt_matched)))
    return opt_scores, opt_m_map


def opt_secondary_channel_score(
    glass_blank: OpticBlankCatalogItem,
    opt_qterms: Sequence[str],
    opt_tzone: str,
    opt_sscale: float = 1.0,
) -> Tuple[float, str]:
    opt_cl = glass_blank.blank_code.lower()
    opt_tt = " ".join(glass_blank.opt_tags).lower()
    opt_ph = 0.50 if any(t and (t in opt_cl or opt_cl.startswith(t)) for t in opt_qterms) else 0.0
    opt_th = sum(1 for t in opt_qterms if t and t in opt_tt)
    opt_co = opt_th / float(max(1, len(opt_qterms)))
    opt_zb = 0.35 if (opt_tzone and glass_blank.glass_series == opt_tzone) else 0.0
    return (opt_ph + 0.5 * opt_co + opt_zb) * opt_sscale, "opt_lexicon_channel"


def opt_ips_weight(opt_exp_pos: int) -> float:
    opt_p = max(1, int(opt_exp_pos))
    opt_prop = 1.0 / math.log2(opt_p + 1.0)
    return min(2.0, 1.0 / opt_prop)


_OPT_PART_NUM_RE = re.compile(r"[^0-9a-z]+")


def _opt_normalize_part_number(opt_text: str) -> str:
    """剥离非字母数字字符，得到可前缀比较的编号归一形（如 H-K9L → hk9l）。"""
    return _OPT_PART_NUM_RE.sub("", opt_text.lower())


def _opt_item_coating_text(glass_blank: OpticBlankCatalogItem) -> str:
    opt_raw = glass_blank.opt_meta.get("coating", "")
    if isinstance(opt_raw, (list, tuple)):
        return " ".join(str(c) for c in opt_raw).strip().lower()
    return str(opt_raw).strip().lower()


def _opt_attribute_fallback_pass(
    opt_pool: Sequence[OpticBlankCatalogItem],
    opt_qterms: Sequence[str],
    opt_done_ids: Sequence[str],
) -> List[OpticBlankRecallHit]:
    """属性兜底通道：主路（词条 BM25 + 编码双路 RRF）未召回的在售料号，
    只要查询词以编号前缀命中规格代码、或以镀膜标签命中 extra_meta.coating，
    就以 tier=1 放宽命中并入候选，保证"主路没召回也得找得到"。"""
    opt_seen = set(opt_done_ids)
    opt_cands: List[Tuple[float, OpticBlankCatalogItem, Tuple[str, ...]]] = []
    for glass_blank in opt_pool:
        if glass_blank.blank_id in opt_seen:
            continue
        opt_code_norm = _opt_normalize_part_number(glass_blank.blank_code)
        opt_coating = _opt_item_coating_text(glass_blank)
        opt_matched: List[str] = []
        if len(opt_code_norm) >= 3:
            for opt_tm in opt_qterms:
                opt_tn = _opt_normalize_part_number(opt_tm)
                if len(opt_tn) < 3 or not any(ch.isdigit() for ch in opt_tn):
                    continue
                if opt_code_norm.startswith(opt_tn) or opt_tn.startswith(opt_code_norm):
                    opt_matched.append(f"code_prefix:{opt_tm}")
        if opt_coating:
            for opt_tm in opt_qterms:
                opt_tl = opt_tm.lower().strip()
                if len(opt_tl) >= 2 and (opt_tl in opt_coating or opt_coating in opt_tl):
                    opt_matched.append(f"coating:{opt_tm}")
        if not opt_matched:
            continue
        opt_sc = 0.0
        if any(m.startswith("code_prefix:") for m in opt_matched):
            opt_sc += 0.6
        if any(m.startswith("coating:") for m in opt_matched):
            opt_sc += 0.4
        opt_cands.append((opt_sc, glass_blank, tuple(sorted(set(opt_matched)))))
    opt_cands.sort(key=lambda r: (-r[0], r[1].blank_id))
    opt_out: List[OpticBlankRecallHit] = []
    for opt_idx, (opt_sc, glass_blank, opt_matched) in enumerate(opt_cands):
        opt_out.append(
            OpticBlankRecallHit(
                blank_id=glass_blank.blank_id,
                opt_bm25=0.0,
                opt_sec_raw=opt_sc,
                opt_rrf=0.25 / (60.0 + opt_idx + 1.0),
                opt_ips=1.0,
                opt_matched=opt_matched,
                opt_ch_note="opt_attribute_fallback",
                opt_tier=1,
            )
        )
    return opt_out


def _opt_dual_pass(
    opt_vis_items: Sequence[OpticBlankCatalogItem],
    opt_qterms: Sequence[str],
    opt_tzone: str,
    opt_bscale: float,
    opt_sscale: float,
    opt_tier: int,
) -> List[OpticBlankRecallHit]:
    opt_pool = [it for it in opt_vis_items if not opt_tzone or it.glass_series == opt_tzone]
    if not opt_pool:
        return []
    opt_bmap, opt_mmap = opt_bm25_scores(opt_pool, opt_qterms, opt_bscale=opt_bscale)
    if not opt_bmap:
        return []
    opt_smap: Dict[str, float] = {}
    opt_nmap: Dict[str, str] = {}
    for glass_blank in opt_pool:
        if glass_blank.blank_id in opt_bmap:
            opt_sv, opt_nt = opt_secondary_channel_score(glass_blank, opt_qterms, opt_tzone, opt_sscale=opt_sscale)
            opt_smap[glass_blank.blank_id] = opt_sv
            opt_nmap[glass_blank.blank_id] = opt_nt

    opt_bord = sorted(opt_bmap, key=lambda iid: (-opt_bmap[iid], iid))
    opt_sord = sorted(opt_smap, key=lambda iid: (-opt_smap[iid], iid))
    opt_brk = {iid: idx + 1 for idx, iid in enumerate(opt_bord)}
    opt_srk = {iid: idx + 1 for idx, iid in enumerate(opt_sord)}
    opt_imap = {it.blank_id: it for it in opt_pool}

    opt_out: List[OpticBlankRecallHit] = []
    for opt_iid in opt_bord:
        opt_ra = opt_brk[opt_iid]
        opt_rb = opt_srk.get(opt_iid, len(opt_sord) + 1)
        opt_rrf = (1.0 / (60.0 + opt_ra)) + (1.0 / (60.0 + opt_rb))
        opt_iw = opt_ips_weight(opt_imap[opt_iid].blank_exp_pos)
        opt_out.append(
            OpticBlankRecallHit(
                blank_id=opt_iid,
                opt_bm25=opt_bmap[opt_iid],
                opt_sec_raw=opt_smap.get(opt_iid, 0.0),
                opt_rrf=opt_rrf * (0.85 + 0.15 * opt_iw),
                opt_ips=opt_iw,
                opt_matched=opt_mmap.get(opt_iid, ()),
                opt_ch_note=opt_nmap.get(opt_iid, "opt_rrf"),
                opt_tier=opt_tier,
            )
        )
    opt_out.sort(key=lambda h: (-h.opt_rrf, h.blank_id))
    return opt_out


def opt_execute_recall(
    opt_vis_items: Sequence[OpticBlankCatalogItem],
    opt_qterms: Sequence[str],
    opt_tzone: str = "",
    opt_all_masked: bool = False,
    opt_mreason: str = "",
    opt_bscale: float = 1.0,
    opt_sscale: float = 1.0,
) -> OpticBlankRecallResult:
    if opt_all_masked:
        return OpticBlankRecallResult(
            opt_status=opt_mreason or "OPT_ALL_MASKED",
            opt_tier_used=0,
            opt_trace=("opt:all_candidates_masked",),
            opt_hits=(),
        )
    if not opt_vis_items:
        return OpticBlankRecallResult(
            opt_status="OPT_CORPUS_EMPTY",
            opt_tier_used=0,
            opt_trace=("opt:visible_corpus_empty",),
            opt_hits=(),
        )
    opt_trc: List[str] = ["opt:tier0_strict_visible_recall"]
    opt_rhits = _opt_dual_pass(opt_vis_items, opt_qterms, opt_tzone, opt_bscale, opt_sscale, opt_tier=0)
    opt_pool = [it for it in opt_vis_items if not opt_tzone or it.glass_series == opt_tzone]

    if not opt_rhits and opt_tzone:
        opt_rhits = _opt_dual_pass(opt_vis_items, opt_qterms, "", opt_bscale, opt_sscale, opt_tier=0)
        opt_pool = list(opt_vis_items)

    opt_fb_hits = _opt_attribute_fallback_pass(opt_pool, opt_qterms, [h.blank_id for h in opt_rhits])
    if opt_fb_hits:
        opt_trc.append("opt:tier1_code_prefix_coating_fallback")
        opt_rhits = list(opt_rhits) + opt_fb_hits

    if not opt_rhits:
        opt_trc.append("opt:zero_relevant_hits")
        return OpticBlankRecallResult(
            opt_status="OPT_ZERO_RELEVANT_HITS",
            opt_tier_used=0,
            opt_trace=tuple(opt_trc),
            opt_hits=(),
        )
    opt_tu = opt_rhits[0].opt_tier
    opt_code = "OPT_RELAXED_OK" if opt_tu > 0 else "OPT_OK"
    return OpticBlankRecallResult(
        opt_status=opt_code,
        opt_tier_used=opt_tu,
        opt_trace=tuple(opt_trc),
        opt_hits=tuple(opt_rhits),
    )
