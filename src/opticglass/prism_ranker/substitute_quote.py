"""冕牌系缺货时的可询价替代清单检索：跨谱系光学参数门禁与末位名额决策说明。

业务规则：
- 同谱系料：与目标谱系一致，省去换材复核，可直接询价；光学偏差仅参与排序与边缘判定。
- 跨谱系料：必须同时具备折射率 nd 与阿贝数 vd，且 |Δnd|、|Δvd| 均不超过询盘允差，
  否则一律不可直接询价（缺参数或超差都进入 non_quotable 清单并给出理由）。
- 末位名额：只剩一个名额且同谱系与跨谱系候选并存时，若同谱系候选已接近允差边缘
  （偏差占比 ≥ OPT_EDGE_RATIO）而跨谱系候选光学偏差更小，则末位选跨谱系料；
  否则末位选同谱系料（省去换材复核）。两种取舍都必须输出可审计的中文理由。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from opticglass.glass_catalog.contracts import OpticBlankCatalogItem

OPT_DEFAULT_ND_TOL = 0.001
OPT_DEFAULT_VD_TOL = 0.8
OPT_EDGE_RATIO = 0.8

OPT_GATE_SAME_SERIES = "OPT_SAME_SERIES_NO_REQUAL"
OPT_GATE_CROSS_VERIFIED = "OPT_CROSS_SERIES_VERIFIED"
OPT_GATE_MISSING_ND_VD = "OPT_SUBSTITUTE_MISSING_ND_VD"
OPT_GATE_NO_REFERENCE = "OPT_SUBSTITUTE_NO_REFERENCE"
OPT_GATE_TOL_EXCEEDED = "OPT_SUBSTITUTE_TOLERANCE_EXCEEDED"

OPT_FINAL_CROSS = "OPT_FINAL_SLOT_CROSS_SERIES_LOWER_DEVIATION"
OPT_FINAL_SAME = "OPT_FINAL_SLOT_SAME_SERIES_NO_REQUAL"
OPT_RANKED_SAME = "OPT_SUBSTITUTE_RANKED_SAME_SERIES"
OPT_RANKED_CROSS = "OPT_SUBSTITUTE_RANKED_CROSS_SERIES"


@dataclass(frozen=True)
class OpticBlankInquirySpec:
    """询盘光学基准与允差：nd/vd 为期望基准值，nd_tol/vd_tol 为允许误差上限。"""

    opt_nd: Optional[float] = None
    opt_vd: Optional[float] = None
    opt_nd_tol: float = OPT_DEFAULT_ND_TOL
    opt_vd_tol: float = OPT_DEFAULT_VD_TOL


@dataclass(frozen=True)
class OpticBlankQuoteGate:
    """单个候选料号的可询价门禁结论。"""

    blank_id: str
    opt_quotable: bool
    opt_gate: str
    opt_same_series: bool
    opt_dev_nd: float
    opt_dev_vd: float
    opt_edge_ratio: float
    opt_detail: str


def _opt_safe_float(opt_raw: Any) -> Optional[float]:
    if opt_raw is None or isinstance(opt_raw, bool):
        return None
    try:
        return float(opt_raw)
    except (TypeError, ValueError):
        return None


def opt_parse_inquiry(opt_payload: Optional[Dict[str, Any]]) -> OpticBlankInquirySpec:
    """解析询盘光学参数；允差必须为正数，否则抛出 ValueError。"""
    opt_doc = dict(opt_payload or {})
    opt_nd = _opt_safe_float(opt_doc.get("nd", opt_doc.get("refractive_index")))
    opt_vd = _opt_safe_float(opt_doc.get("vd", opt_doc.get("abbe_number")))
    opt_nd_tol = _opt_safe_float(opt_doc.get("nd_tol"))
    opt_vd_tol = _opt_safe_float(opt_doc.get("vd_tol"))
    opt_spec = OpticBlankInquirySpec(
        opt_nd=opt_nd,
        opt_vd=opt_vd,
        opt_nd_tol=opt_nd_tol if opt_nd_tol is not None else OPT_DEFAULT_ND_TOL,
        opt_vd_tol=opt_vd_tol if opt_vd_tol is not None else OPT_DEFAULT_VD_TOL,
    )
    if opt_spec.opt_nd_tol <= 0.0 or opt_spec.opt_vd_tol <= 0.0:
        raise ValueError("OPT_INVALID_INQUIRY_TOLERANCE")
    return opt_spec


def opt_item_nd_vd(glass_blank: OpticBlankCatalogItem) -> Tuple[Optional[float], Optional[float]]:
    """从目录 extra_meta 读取折射率 nd 与阿贝数 vd（缺项返回 None）。"""
    opt_nd = _opt_safe_float(glass_blank.opt_meta.get("nd", glass_blank.opt_meta.get("refractive_index")))
    opt_vd = _opt_safe_float(glass_blank.opt_meta.get("vd", glass_blank.opt_meta.get("abbe_number")))
    return opt_nd, opt_vd


def opt_resolve_reference(
    glass_blanks: Sequence[OpticBlankCatalogItem],
    opt_zone: str,
    opt_inquiry: OpticBlankInquirySpec,
) -> Tuple[Optional[float], Optional[float], str]:
    """确定光学偏差基准：询盘显式值优先，缺省回退到目标谱系最高分在册料的 nd/vd。"""
    opt_ref_nd, opt_ref_vd = opt_inquiry.opt_nd, opt_inquiry.opt_vd
    opt_src = "inquiry"
    if opt_ref_nd is None or opt_ref_vd is None:
        opt_best: Optional[Tuple[Tuple[float, str], float, float]] = None
        for glass_blank in glass_blanks:
            if glass_blank.glass_series != opt_zone:
                continue
            opt_nd, opt_vd = opt_item_nd_vd(glass_blank)
            if opt_nd is None or opt_vd is None:
                continue
            opt_key = (-glass_blank.opt_base_score, glass_blank.blank_id)
            if opt_best is None or opt_key < opt_best[0]:
                opt_best = (opt_key, opt_nd, opt_vd)
        if opt_best is not None:
            if opt_ref_nd is None:
                opt_ref_nd = opt_best[1]
            if opt_ref_vd is None:
                opt_ref_vd = opt_best[2]
            opt_src = "catalog_series"
    return opt_ref_nd, opt_ref_vd, opt_src


def _opt_edge_ratio(opt_dev_nd: float, opt_dev_vd: float, opt_inquiry: OpticBlankInquirySpec) -> float:
    opt_ratios: List[float] = []
    if opt_dev_nd >= 0.0:
        opt_ratios.append(opt_dev_nd / opt_inquiry.opt_nd_tol)
    if opt_dev_vd >= 0.0:
        opt_ratios.append(opt_dev_vd / opt_inquiry.opt_vd_tol)
    return max(opt_ratios) if opt_ratios else 0.0


def opt_gate_substitute(
    glass_blank: OpticBlankCatalogItem,
    opt_zone: str,
    opt_ref_nd: Optional[float],
    opt_ref_vd: Optional[float],
    opt_inquiry: OpticBlankInquirySpec,
) -> OpticBlankQuoteGate:
    """可询价门禁：同谱系直接放行；跨谱系缺 nd/vd 或任一误差超允差即拒绝直接询价。"""
    opt_same = glass_blank.glass_series == opt_zone
    opt_nd, opt_vd = opt_item_nd_vd(glass_blank)
    opt_dev_nd = abs(opt_nd - opt_ref_nd) if (opt_nd is not None and opt_ref_nd is not None) else -1.0
    opt_dev_vd = abs(opt_vd - opt_ref_vd) if (opt_vd is not None and opt_ref_vd is not None) else -1.0
    opt_ratio = _opt_edge_ratio(opt_dev_nd, opt_dev_vd, opt_inquiry)

    if opt_same:
        return OpticBlankQuoteGate(
            blank_id=glass_blank.blank_id,
            opt_quotable=True,
            opt_gate=OPT_GATE_SAME_SERIES,
            opt_same_series=True,
            opt_dev_nd=opt_dev_nd,
            opt_dev_vd=opt_dev_vd,
            opt_edge_ratio=opt_ratio,
            opt_detail="同谱系料，省去换材复核，可直接询价",
        )

    if opt_nd is None or opt_vd is None:
        opt_missing: List[str] = []
        if opt_nd is None:
            opt_missing.append("折射率nd")
        if opt_vd is None:
            opt_missing.append("阿贝数vd")
        return OpticBlankQuoteGate(
            blank_id=glass_blank.blank_id,
            opt_quotable=False,
            opt_gate=OPT_GATE_MISSING_ND_VD,
            opt_same_series=False,
            opt_dev_nd=opt_dev_nd,
            opt_dev_vd=opt_dev_vd,
            opt_edge_ratio=opt_ratio,
            opt_detail="跨谱系替代料缺" + "、".join(opt_missing) + "，不可直接询价",
        )

    if opt_ref_nd is None or opt_ref_vd is None:
        return OpticBlankQuoteGate(
            blank_id=glass_blank.blank_id,
            opt_quotable=False,
            opt_gate=OPT_GATE_NO_REFERENCE,
            opt_same_series=False,
            opt_dev_nd=opt_dev_nd,
            opt_dev_vd=opt_dev_vd,
            opt_edge_ratio=opt_ratio,
            opt_detail="询盘未给出折射率/阿贝数基准且目录无同谱系参考，不可直接询价",
        )

    if opt_dev_nd > opt_inquiry.opt_nd_tol or opt_dev_vd > opt_inquiry.opt_vd_tol:
        return OpticBlankQuoteGate(
            blank_id=glass_blank.blank_id,
            opt_quotable=False,
            opt_gate=OPT_GATE_TOL_EXCEEDED,
            opt_same_series=False,
            opt_dev_nd=opt_dev_nd,
            opt_dev_vd=opt_dev_vd,
            opt_edge_ratio=opt_ratio,
            opt_detail=(
                f"光学偏差超询盘允差：|Δnd|={opt_dev_nd:.4f}（允差{opt_inquiry.opt_nd_tol}），"
                f"|Δvd|={opt_dev_vd:.2f}（允差{opt_inquiry.opt_vd_tol}），不可直接询价"
            ),
        )

    return OpticBlankQuoteGate(
        blank_id=glass_blank.blank_id,
        opt_quotable=True,
        opt_gate=OPT_GATE_CROSS_VERIFIED,
        opt_same_series=False,
        opt_dev_nd=opt_dev_nd,
        opt_dev_vd=opt_dev_vd,
        opt_edge_ratio=opt_ratio,
        opt_detail="跨谱系料 nd/vd 齐备且偏差在询盘允差内，可直接询价",
    )


def opt_fill_substitute_slots(
    opt_scored: Sequence[Tuple[float, OpticBlankCatalogItem, Any, OpticBlankQuoteGate]],
    opt_limit: int,
) -> Tuple[List[Tuple[Tuple[float, OpticBlankCatalogItem, Any, OpticBlankQuoteGate], str]], List[str]]:
    """按分数填充名额；末位名额在同/跨谱系候选间做带理由的取舍。"""
    opt_cap = max(1, int(opt_limit))
    opt_selected: List[Tuple[Tuple[float, OpticBlankCatalogItem, Any, OpticBlankQuoteGate], str]] = []
    opt_explains: List[str] = []
    opt_remaining = list(opt_scored)
    while opt_remaining and len(opt_selected) < opt_cap:
        if len(opt_selected) == opt_cap - 1 and len(opt_remaining) > 1:
            opt_si = next((i for i, r in enumerate(opt_remaining) if r[3].opt_same_series), None)
            opt_ci = next((i for i, r in enumerate(opt_remaining) if not r[3].opt_same_series), None)
            if opt_si is not None and opt_ci is not None:
                opt_s = opt_remaining[opt_si]
                opt_c = opt_remaining[opt_ci]
                opt_s_ratio = opt_s[3].opt_edge_ratio
                opt_c_ratio = opt_c[3].opt_edge_ratio
                if opt_s_ratio >= OPT_EDGE_RATIO and opt_c_ratio < opt_s_ratio:
                    opt_explains.append(
                        f"末位名额二选一：同谱系 {opt_s[1].blank_id} 可省去换材复核但光学偏差已达允差边缘"
                        f"（占比 {opt_s_ratio:.2f} ≥ {OPT_EDGE_RATIO:.2f}），跨谱系 {opt_c[1].blank_id} "
                        f"光学偏差更小（占比 {opt_c_ratio:.2f}），末位选 {opt_c[1].blank_id}"
                    )
                    opt_selected.append((opt_c, OPT_FINAL_CROSS))
                    opt_remaining.pop(opt_ci)
                else:
                    opt_explains.append(
                        f"末位名额二选一：同谱系 {opt_s[1].blank_id} 光学偏差处于允差安全区"
                        f"（占比 {opt_s_ratio:.2f} < {OPT_EDGE_RATIO:.2f}）且可省去换材复核，"
                        f"跨谱系 {opt_c[1].blank_id} 需换材复核，末位选 {opt_s[1].blank_id}"
                    )
                    opt_selected.append((opt_s, OPT_FINAL_SAME))
                    opt_remaining.pop(opt_si)
                continue
        opt_top = opt_remaining.pop(0)
        opt_reason = OPT_RANKED_SAME if opt_top[3].opt_same_series else OPT_RANKED_CROSS
        opt_selected.append((opt_top, opt_reason))
    return opt_selected, opt_explains
