"""分布复核签收引擎：救护交班把一批救护记录核对签收，物种登记组凭签收接办放归分布证据。

业务规则（与交班口径一致）：
  - 一张签收覆盖一批救护记录；已放归的记录形成「放归分布证据」，仍在康复的记录只留作
    「救护凭据」，不得进入分布档案。
  - 签收编号全局唯一：同号签收并发送达只登记一次，接口返回原依据，不重复累加佐证。
  - 物种登记执行「更新信息」时凭确证的签收同步实际放归地点；两场独立放归保留两份来源。
  - 救护组可撤回现场确认，物种登记也可按来源撤回佐证；已撤回的放归确认立即从
    现行分布区域中移除，不再作为档案依据。
  - 救护对象与多个物种档案名称相近（无法唯一区分）时，不写入任何一方，留待人工核对。
  - 分布区域中历史人工标注（如 [救护: ...]）保留为底稿，放归佐证以带来源标记的形式追加。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterator

from app.store import store

# 签收台账：签收编号 -> 签收单。独立于 18 个业务模块表，不进入模块清单。
_SIGNOFFS: dict[str, dict[str, Any]] = {}

EVIDENCE_RELEASE = "放归分布证据"
EVIDENCE_RESCUE = "救护凭据"
LINE_CONFIRMED = "确证"
LINE_WITHDRAWN = "已撤回"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _signoff_status(lines: list[dict[str, Any]]) -> str:
    withdrawn = sum(1 for line in lines if line["状态"] == LINE_WITHDRAWN)
    if withdrawn == 0:
        return "确证"
    if withdrawn == len(lines):
        return "已撤回"
    return "部分撤回"


def create_release_signoff(
    *,
    signoff_no: str,
    batch_no: str,
    rescue_ids: list[int],
    operator: str = "",
    actual_locations: dict[Any, str] | None = None,
) -> dict[str, Any]:
    """救护交班批量核对入口：把一批救护记录登记为一张分布复核签收。

    同号签收重复送达时直接返回原依据（duplicated=True），不重复登记、不累加佐证。
    """
    signoff_no = str(signoff_no or "").strip()
    batch_no = str(batch_no or "").strip()
    if not signoff_no:
        return {"error": "签收编号不能为空"}
    if not batch_no:
        return {"error": "批次号不能为空"}
    if signoff_no in _SIGNOFFS:
        return {
            "duplicated": True,
            "message": f"签收 {signoff_no} 已登记，同号签收只增加一次佐证",
            "原依据": _SIGNOFFS[signoff_no],
        }
    if not rescue_ids:
        return {"error": "一批救护材料至少需要一条救护记录"}

    locations: dict[int, str] = {}
    for key, value in (actual_locations or {}).items():
        try:
            locations[int(key)] = str(value).strip()
        except (TypeError, ValueError):
            continue

    missing = [rid for rid in rescue_ids if store.find("rescue_record", int(rid)) is None]
    if missing:
        return {"error": f"救护记录不存在，无法核对签收：{missing}", "missing_rescue_ids": missing}

    lines: list[dict[str, Any]] = []
    for rid in rescue_ids:
        rescue = store.find("rescue_record", int(rid))
        released = rescue.get("status") == "已放归"
        lines.append({
            "rescue_id": int(rid),
            "救护对象": str(rescue.get("救护对象", "")),
            "发现地点": str(rescue.get("发现地点", "")),
            "凭据类型": EVIDENCE_RELEASE if released else EVIDENCE_RESCUE,
            "实际放归地点": (locations.get(int(rid)) or str(rescue.get("发现地点", ""))) if released else None,
            "状态": LINE_CONFIRMED,
            "撤回方": None,
            "撤回原因": None,
            "撤回于": None,
        })

    signoff = {
        "签收编号": signoff_no,
        "批次号": batch_no,
        "签收人": operator or "物种登记组",
        "签收于": _now(),
        "lines": lines,
        "状态": _signoff_status(lines),
    }
    _SIGNOFFS[signoff_no] = signoff
    released_count = sum(1 for line in lines if line["凭据类型"] == EVIDENCE_RELEASE)
    return {
        "created": True,
        "duplicated": False,
        "message": (
            f"签收 {signoff_no} 已登记：{released_count} 条放归分布证据、"
            f"{len(lines) - released_count} 条救护凭据"
        ),
        "signoff": signoff,
    }


def resolve_species(object_name: str) -> tuple[dict[str, Any] | None, str, list[dict[str, Any]]]:
    """按救护对象名称定位唯一物种档案，返回 (物种档案, 判定, 候选)。

    名称相近无法唯一区分时判定为 ambiguous，调用方不得给任何一个候选写入分布。
    """
    name = str(object_name or "").strip()
    rows = store.rows("species_register")
    if not name:
        return None, "missing", []
    exact = [r for r in rows if str(r.get("物种名称", "")).strip() == name]
    if len(exact) == 1:
        return exact[0], "exact", exact
    if len(exact) > 1:
        return None, "ambiguous", exact
    partial = []
    for row in rows:
        species_name = str(row.get("物种名称", "")).strip()
        if species_name and (name in species_name or species_name in name):
            partial.append(row)
    if len(partial) == 1:
        return partial[0], "partial", partial
    if len(partial) > 1:
        return None, "ambiguous", partial
    return None, "missing", []


def _valid_release_lines() -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    for signoff in _SIGNOFFS.values():
        for line in signoff["lines"]:
            if line["凭据类型"] == EVIDENCE_RELEASE and line["状态"] == LINE_CONFIRMED:
                yield signoff, line


def _render_distribution(row: dict[str, Any]) -> None:
    """分布区域 = 历史底稿（含人工标注）+ 逐条带来源标记的放归佐证。"""
    base = str(row.get("分布底稿", "")).strip()
    marks = [
        f'[放归佐证:{item["地点"]}#{item["来源签收"]}]'
        for item in row.get("分布佐证", [])
    ]
    row["分布区域"] = " ".join(text for text in [base, *marks] if text).strip()


def sync_species_distribution(species_id: int) -> dict[str, Any]:
    """物种登记「更新信息」时调用：凭确证的分布复核签收重建该物种的放归分布佐证。

    全量重建保证：同号签收只贡献一次佐证；两场独立放归保留两份来源；
    已撤回的确认不再出现；历史人工标注保留在分布底稿中。
    """
    row = store.find("species_register", species_id)
    if row is None:
        return {"error": f"物种档案 {species_id} 不存在或已归档"}
    if "分布底稿" not in row:
        row["分布底稿"] = str(row.get("分布区域", ""))

    evidence: list[dict[str, Any]] = []
    pending_check: list[dict[str, Any]] = []
    for signoff, line in _valid_release_lines():
        target, verdict, candidates = resolve_species(line["救护对象"])
        if verdict == "ambiguous":
            pending_check.append({
                "签收编号": signoff["签收编号"],
                "rescue_id": line["rescue_id"],
                "救护对象": line["救护对象"],
                "候选物种": [c.get("物种名称") for c in candidates],
            })
            continue
        if target is None or int(target.get("id", 0)) != int(species_id):
            continue
        evidence.append({
            "来源签收": signoff["签收编号"],
            "批次号": signoff["批次号"],
            "救护记录": line["rescue_id"],
            "地点": line["实际放归地点"],
        })

    row["分布佐证"] = evidence
    _render_distribution(row)
    return {
        "species_id": species_id,
        "物种名称": row.get("物种名称"),
        "分布区域": row["分布区域"],
        "分布佐证": evidence,
        "待核对签收": pending_check,
    }


def _propagate_retraction(pairs: set[tuple[str, int]]) -> list[dict[str, Any]]:
    """把已撤回的 (签收编号, 救护记录) 从各物种现行分布佐证中移除（只移除、不新增）。"""
    retracted: list[dict[str, Any]] = []
    for row in store.rows("species_register"):
        current = row.get("分布佐证")
        if not current:
            continue
        removed = [
            item for item in current
            if (item.get("来源签收"), item.get("救护记录")) in pairs
        ]
        if not removed:
            continue
        row["分布佐证"] = [
            item for item in current
            if (item.get("来源签收"), item.get("救护记录")) not in pairs
        ]
        _render_distribution(row)
        for item in removed:
            retracted.append({
                "species_id": row["id"],
                "物种名称": row.get("物种名称"),
                **item,
            })
    return retracted


def withdraw_release_confirmation(
    signoff_no: str,
    *,
    rescue_id: int | None = None,
    reason: str = "",
    actor: str = "救护组",
) -> dict[str, Any]:
    """撤回放归现场确认（整单或单笔），并立即从现行分布档案中移除对应佐证。"""
    signoff = _SIGNOFFS.get(str(signoff_no or "").strip())
    if signoff is None:
        return {"error": f"签收 {signoff_no} 不存在"}

    targets = [
        line for line in signoff["lines"]
        if rescue_id is None or line["rescue_id"] == int(rescue_id)
    ]
    if not targets:
        return {"error": f"签收 {signoff_no} 中没有救护记录 {rescue_id}"}

    newly_withdrawn = [line for line in targets if line["状态"] != LINE_WITHDRAWN]
    for line in newly_withdrawn:
        line["状态"] = LINE_WITHDRAWN
        line["撤回方"] = actor
        line["撤回原因"] = reason or ("现场确认被撤回" if actor == "救护组" else "按来源撤回分布佐证")
        line["撤回于"] = _now()
    signoff["状态"] = _signoff_status(signoff["lines"])

    retracted = _propagate_retraction({
        (signoff["签收编号"], line["rescue_id"]) for line in targets
    })
    return {
        "withdrawn": True,
        "signoff": signoff,
        "撤回明细": [
            {
                "rescue_id": line["rescue_id"],
                "凭据类型": line["凭据类型"],
                "实际放归地点": line["实际放归地点"],
            }
            for line in newly_withdrawn
        ],
        "被撤回的分布佐证": retracted,
        "message": (
            f"签收 {signoff_no} 已撤回 {len(newly_withdrawn)} 笔确认，"
            f"移除现行分布佐证 {len(retracted)} 条"
        ),
    }


def retract_distribution_by_source(signoff_no: str, *, reason: str = "") -> dict[str, Any]:
    """物种登记按来源撤回分布佐证：整单作废并同步清理现行分布区域。"""
    return withdraw_release_confirmation(
        signoff_no,
        reason=reason or "按来源撤回分布佐证",
        actor="物种登记",
    )


def handover_view(batch_no: str) -> dict[str, Any]:
    """物种登记交班视图：同一批签收逐笔给出处置口径。

    - 确证的放归 → 继续录入
    - 已撤回的放归 → 先办理撤回（不得再作为现行依据）
    - 仍在康复 → 留作救护凭据（不进入分布档案）
    - 物种名称相近无法区分 → 物种待核对
    """
    batch_no = str(batch_no or "").strip()
    signoffs = [s for s in _SIGNOFFS.values() if s["批次号"] == batch_no]
    if not signoffs:
        return {"error": f"批次 {batch_no} 没有签收记录"}

    lines_view: list[dict[str, Any]] = []
    proceed: list[int] = []
    retract_first: list[int] = []
    keep_as_rescue: list[int] = []
    to_check: list[int] = []
    for signoff in signoffs:
        for line in signoff["lines"]:
            if line["凭据类型"] == EVIDENCE_RESCUE:
                disposition = "留作救护凭据"
                keep_as_rescue.append(line["rescue_id"])
            elif line["状态"] == LINE_WITHDRAWN:
                disposition = "先办理撤回"
                retract_first.append(line["rescue_id"])
            else:
                target, verdict, _ = resolve_species(line["救护对象"])
                if verdict == "ambiguous":
                    disposition = "物种待核对"
                    to_check.append(line["rescue_id"])
                elif target is None:
                    disposition = "物种档案缺失"
                    to_check.append(line["rescue_id"])
                else:
                    disposition = "继续录入"
                    proceed.append(line["rescue_id"])
            lines_view.append({
                "签收编号": signoff["签收编号"],
                "签收状态": signoff["状态"],
                "rescue_id": line["rescue_id"],
                "救护对象": line["救护对象"],
                "凭据类型": line["凭据类型"],
                "实际放归地点": line["实际放归地点"],
                "确认状态": line["状态"],
                "处置": disposition,
            })
    return {
        "批次号": batch_no,
        "签收数": len(signoffs),
        "signoffs": signoffs,
        "lines": lines_view,
        "可继续录入": proceed,
        "需先办理撤回": retract_first,
        "留作救护凭据": keep_as_rescue,
        "待核对": to_check,
    }


def get_signoff(signoff_no: str) -> dict[str, Any] | None:
    return _SIGNOFFS.get(str(signoff_no or "").strip())
