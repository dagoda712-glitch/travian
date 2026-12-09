#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/app/stages/_target.py（A6a2 共用；新檔，交接區塊要補記）
版本：v0.2（新增 predict_target／TargetInfo／gaps_of：預判結果分 wait／affordable／unknown，guard 沒有 build_order 時也能算下一目標；
        dorf1 讀取與所有預判步驟都包在 try 裡，讀頁失敗回 unknown＋ERR_PREFIX 說明，不丟例外；resolve_target 改為包 predict_target，回傳不變）
        ｜v0.1（12.4：由 item_transfer.py 的 _resolve_target 搬出，focus 與 item_transfer 共用；邏輯不變，另加 assume_free）
用途：不寫任何東西，預判「這輪要蓋什麼、付不付得起」→ 等資源的 BuildTarget（ready_in_s＝還要等幾秒）。
      與 build stage 用同一套規則：有 build_order → 驗證（非 proceed 略過）→ plan_with_order（parallel_cells、rebuild_fixed）；
      沒有 → 先看集結點（rebuild_fixed），再走舊流程 plan。
assume_free：True＝假設施工佇列有空位來算目標（queue_secs＝()）。佇列已滿時 build 看到的是 wait_queue，
      但要不要先切加成正是為了「空出來那一輪」，所以目標要照「佇列空了」來算（與 guard 的下一目標同一個道理）。
      呼叫端只在佇列已滿時傳 True；佇列有空位時用實際佇列（queue_secs＝None）。
"""
import dataclasses
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from ...common import serialize
from ...common.decisions import BuildDecision, BuildTarget
from ...common.models import VillageContext, VillageSnapshot
from ...common.schema import ParseError
from ...domain.build_planner import plan, plan_with_order
from ...domain.plan_validate import parse_build_order, usable_order, validate_order, validation_need
from ...infra.gateway import GatewayError
from ...parsers.village import parse_dorf1
from ..run_context import RunContext
from . import _util as U

__all__ = ["ERR_PREFIX", "TargetInfo", "predict_target", "resolve_target", "gaps_of"]

ERR_PREFIX = "預判失敗"          # 說明以此開頭＝預判本身出錯（呼叫端可以寫一列原因）


@dataclass(frozen=True)
class TargetInfo:
    kind: str                       # wait＝要等資源（target.ready_in_s＞0）／affordable＝現在就付得起／unknown＝算不出來
    target: Optional[BuildTarget]
    why: str
    error: bool = False             # 預判本身出錯（讀頁失敗、計畫讀不懂…）


def gaps_of(target: BuildTarget, stock) -> Dict[int, int]:
    """缺口 {1..4: 缺多少}，只放 > 0 的。"""
    return {i + 1: c - s for i, (c, s) in enumerate(zip(target.cost, stock)) if c > s}


def _from_decision(d: BuildDecision, src: str) -> TargetInfo:
    if d.kind == "build" and d.target is not None:
        return TargetInfo("affordable", dataclasses.replace(d.target, ready_in_s=0), src)
    if d.kind == "wait_resources" and d.target is not None:
        if (d.wait_s or 0) > 0:
            return TargetInfo("wait", dataclasses.replace(d.target, ready_in_s=d.wait_s), src)
        return TargetInfo("affordable", dataclasses.replace(d.target, ready_in_s=0), src)
    return TargetInfo("unknown", None, f"建城決策是 {d.kind}（不是等資源或可建），沒有缺口可算")


def _legacy_info(rc: RunContext, vc: VillageContext, d1, src: str, queue_secs) -> TargetInfo:
    """沒有 build_order（或計畫已達成）時，與 build stage 舊流程用同一個 plan() 預判。
    target_building_level>0（含倉庫／糧倉候選）建城前還不能預判，略過。"""
    if int(rc.cfg.get("target_building_level", 0)) > 0:
        return TargetInfo("unknown", None, "target_building_level>0（含倉庫／糧倉候選）：建城前還不能預判目標，略過")
    d = plan(d1, vc.build_settings, vc.is_capital, extra=[], touched=set(), queue_secs=queue_secs)
    return _from_decision(d, src)


def predict_target(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, *,
                   assume_free: bool = False) -> TargetInfo:
    """預判下一個建城目標（不看 snap.next_target）。任何讀頁或計畫錯誤都回 unknown（error＝True），不丟例外。"""
    bs = vc.build_settings
    qs = () if assume_free else None
    err = "，略過；build stage 會自己處理"
    try:
        d1 = parse_dorf1(rc.get_page("dorf1.php", raw_if=rc.dorf1_raw_if))
        if not bs.build_order:
            # 沒有 build_order 也先看 39 號位（集結點），與 build stage 一致
            fx, _ = U.run_with_facts(rc, U.decision_step(
                lambda f: plan_with_order((), d1, f, bs, vc.is_capital, touched=(), queue_secs=qs,
                                          parallel_cells=True, rebuild_fixed=True)))
            if fx.kind in ("build", "wait_resources", "storage_too_small"):
                return _from_decision(fx, "預判（重建集結點）")
            return _legacy_info(rc, vc, d1, "預判（舊流程 plan）", qs)
        steps = parse_build_order(bs.build_order)
        _, facts = U.run_with_facts(rc, lambda f: (None, validation_need(steps, d1, f, vc.is_capital)))
        verdict = validate_order(steps, d1, facts, vc.is_capital, vc.did, serialize.to_utc_str(rc.io.now()))
        if verdict.verdict != "proceed":
            return TargetInfo("unknown", None, "build_order 被拒（hold），不預判（build stage 會寫計畫被拒）")
        order = usable_order(steps, vc.is_capital)
        d, _ = U.run_with_facts(rc, U.decision_step(
            lambda f: plan_with_order(order, d1, f, bs, vc.is_capital, touched=(), queue_secs=qs,
                                      parallel_cells=True, rebuild_fixed=True)))
        if d.kind == "done":                             # 計畫已達成 → build 會走成長清單第 1 層
            return _legacy_info(rc, vc, d1, "預判（計畫已達成，成長清單第 1 層）", qs)
        return _from_decision(d, "預判（build_order）")
    except (GatewayError, ParseError, RuntimeError, ValueError) as e:
        return TargetInfo("unknown", None, f"{ERR_PREFIX}（{type(e).__name__}：{e}）{err}", True)


def resolve_target(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, *,
                   assume_free: bool = False) -> Tuple[Optional[BuildTarget], str]:
    """focus／item_transfer 用：→ (BuildTarget｜None, 說明)。前面有 stage 補上 snap.next_target 就直接用；
    否則預判，只有「等資源」才回目標；已付得起、算不出來回 None。預判出錯時說明以 ERR_PREFIX 開頭。"""
    if snap.next_target is not None:
        return snap.next_target, "snapshot.next_target"
    info = predict_target(rc, vc, snap, assume_free=assume_free)
    if info.kind == "wait":
        return info.target, info.why
    if info.kind == "affordable":
        return None, "目標已付得起，不需轉"
    return None, info.why
