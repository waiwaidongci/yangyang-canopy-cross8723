"""换布边改料清单：共用辅料约束下的峰高优化。

裁缝组在待抽批次上评估换布边。只有原做法和备选做法的组合都通过交叉
支持门槛（启用交叉）才允许改料。全部待抽缝位共用一份辅料预算，每改
一条缝位在领料时扣减一份。清单按（全场最高估计峰高, 总估计峰高）的
字典序最小选择改法；已领料的缝位锁定照单做，估计峰高仍计入全场口径。
"""

from dataclasses import dataclass
from math import fsum

from .features import SUPPORTED, CrossModel
from .records import SeamRecord


@dataclass(frozen=True)
class PlanItem:
    id: str
    lot_id: str
    seam_type: str
    original_edge: str
    assigned_edge: str
    estimate_mm: float
    switched: bool
    locked: bool
    status: str


def _estimate(model: CrossModel, seam: str, edge: str) -> float:
    return model.predict((seam, edge)).cross_mm


def _best_alternative(
    model: CrossModel, seam: str, original: str, candidates: list[str]
) -> tuple[float, str] | None:
    """两种组合都过交叉支持门槛才换：原做法与备选都必须启用交叉。"""
    if model.status((seam, original)) != SUPPORTED:
        return None
    best = None
    for edge in sorted(set(candidates)):
        if edge == original or model.status((seam, edge)) != SUPPORTED:
            continue
        estimate = _estimate(model, seam, edge)
        if best is None or (estimate, edge) < best:
            best = (estimate, edge)
    return best


def plan_switches(
    model: CrossModel,
    pending: list[SeamRecord],
    alternatives: dict[str, list[str]],
    budget: int,
    locked: dict[str, str],
) -> tuple[list[PlanItem], dict]:
    """在辅料预算内选择改法，先压全场最高估计峰高，同高再压总峰高。

    `alternatives` 按缝位号给出现场备选布边，`locked` 记录已领料缝位的
    既定做法（照单做，不再改，也不占用本次预算）。返回按缝位号排序的
    清单和汇总口径。
    """
    fixed: list[PlanItem] = []
    free: list[tuple[SeamRecord, float, tuple[float, str] | None]] = []
    for row in sorted(pending, key=lambda item: item["id"]):
        seam, original = row["seam_type"], row["edge_finish"]
        if row["id"] in locked:
            assigned = locked[row["id"]]
            fixed.append(PlanItem(
                row["id"], row["lot_id"], seam, original, assigned,
                _estimate(model, seam, assigned), assigned != original,
                True, model.status((seam, assigned)),
            ))
        else:
            free.append((row, _estimate(model, seam, original),
                         _best_alternative(model, seam, original, alternatives.get(row["id"], []))))

    ceilings = sorted({item.estimate_mm for item in fixed}
                      | {keep for _, keep, _ in free}
                      | {option[0] for _, _, option in free if option is not None})
    limit = ceilings[-1] if ceilings else 0.0
    for ceiling in ceilings:
        needed = sum(1 for _, keep, _ in free if keep > ceiling)
        if needed > budget:
            continue
        if any(keep > ceiling and (option is None or option[0] > ceiling)
               for _, keep, option in free):
            continue
        if any(item.estimate_mm > ceiling for item in fixed):
            continue
        limit = ceiling
        break

    mandatory = {index for index, (_, keep, _) in enumerate(free) if keep > limit}
    remaining = budget - len(mandatory)
    gains = sorted(
        ((keep - option[0], index) for index, (_, keep, option) in enumerate(free)
         if index not in mandatory and option is not None and keep > option[0]),
        key=lambda entry: (-entry[0], free[entry[1]][0]["id"]),
    )
    chosen = mandatory | {index for _, index in gains[:remaining]}

    items = list(fixed)
    for index, (row, keep, option) in enumerate(free):
        if index in chosen:
            assert option is not None
            estimate, edge = option
            items.append(PlanItem(row["id"], row["lot_id"], row["seam_type"],
                                  row["edge_finish"], edge, estimate, True, False, SUPPORTED))
        else:
            items.append(PlanItem(row["id"], row["lot_id"], row["seam_type"],
                                  row["edge_finish"], row["edge_finish"], keep, False, False,
                                  model.status((row["seam_type"], row["edge_finish"]))))
    items.sort(key=lambda item: item.id)
    estimates = [item.estimate_mm for item in items]
    summary = {
        "缝位数": len(items),
        "改料缝位数": sum(1 for item in items if item.switched),
        "其中已领锁定": sum(1 for item in items if item.locked),
        "本次可用辅料": budget,
        "最高估计峰高（mm）": round(max(estimates), 4) if estimates else None,
        "总估计峰高（mm）": round(fsum(estimates), 4) if estimates else None,
    }
    return items, summary
