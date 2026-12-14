#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/app/stages/_util.py（A6a2 共用小工具；卡片沒列，交接區塊要補記）
版本：v0.1.4（新增 has_rally_point：hero／hide 共用，集結點要等級 ≥ 1 才算有）｜v0.1.3（12.4：新增 ROUND_S／slot_free_s／deadline_s；build_options 讀頁失敗時 rc.warn 一行原因）｜v0.1.2（GA-fix8：build_options 改用 observe.fetch_build_options，抓空地的三個分頁；原本只抓預設分頁，研究院等軍事／資源建築不在清單裡）｜v0.1.1（A6a2b：加 ACTION_HIDE／ACTION_OASIS、set_hide_context／hide_context_of）｜v0.1（A6a2）
用途：A6a2 各 stage 共用的幾個函式：英雄所在村判斷、同一輪 stage 之間的旗標（rc.stage_notes）、Actions 列、
      need_facts 補資料迴圈（build_planner／plan_validate 缺頁面時由 stage 抓完再呼叫）。
部署狀態：未部署（GA 前不 live）。未實測（本機沒有整個 repo）。
"""
import math
from typing import Any, Callable, Optional, Tuple

from ...common import serialize
from ...common.constants import RALLY_GID
from ...common.decisions import BuildDecision, BuildFacts, BuildTarget, FactsNeed
from ...common.models import ActionRow, HideContext, VillageContext, clip_text
from ...common.modes import Mode
from ...common.schema import ParseError
from ...infra.gateway import GatewayError
from ...parsers.buildings import parse_building_cost
from ...parsers.village import parse_dorf2
from ..observe import fetch_build_options
from ..run_context import RunContext

# Actions.action 名稱（沿用舊 runner；≤40 字）
ACTION_ITEM_TRANSFER = "轉移"
ACTION_FOCUS = "加成"
ACTION_GUARD = "防搶加成"
ACTION_FILL_IN = "插隊"
ACTION_HERO = "冒險"
ACTION_HIDE = "躲兵"            # v0.1.1（A6a2b；舊 hide_observe 的 observe 列叫「躲兵觀察」，新版只有 dry／live，一律「躲兵」）
ACTION_OASIS = "綠洲掃描"      # v0.1.1（A6a2b）

ROUND_S = 1800                # （v0.1.3，12.4）輪距：內建 30 分，不開 Config 鍵（使用者決定；依據 11/28 Actions 每 30 分一輪）。排程改變時要改這個常數。

MAX_FACT_FETCHES = 6          # 一輪最多補幾次頁面資料（build_planner 檔頭寫 3～5 次）
DETAIL_MAX = 300


# ---------------------------------------------------------------- 英雄所在村
def hero_here(rc: RunContext, vc: VillageContext) -> bool:
    """英雄是否在這個村。rc.hero 有村 id 就比對（in_village_did 優先，沒有用 home_did）；
    讀不到英雄時退回 main_did（單村期間）；main_did 也沒有就當作在這裡（不因為讀不到而整輪不動）。"""
    h = rc.hero
    if h is not None:
        did = h.in_village_did if h.in_village_did is not None else h.home_did
        if did is not None:
            return did == vc.did
    main = (rc.cfg or {}).get("main_did")
    return main is None or main == vc.did


# ---------------------------------------------------------------- 集結點（v0.1.4；hero／hide 共用）
def has_rally_point(rc: RunContext) -> Optional[bool]:
    """dorf2 有沒有「已蓋好」的集結點（gid 16 且等級 ≥ 1；從零蓋、還在施工的 L0 不算，冒險與派兵仍會被拒）。
    dorf2 讀不到或解析失敗回 None（呼叫端照舊流程）。dorf2 取自 rc.get_page（observe 已抓過，不多請求）。"""
    try:
        d2 = parse_dorf2(rc.get_page("dorf2.php"))
    except (GatewayError, ParseError):
        return None
    return any(sl.gid == RALLY_GID and (sl.level or 0) >= 1 for sl in d2.slots)


# ---------------------------------------------------------------- 輪距與截止時間（v0.1.3，12.4）
def slot_free_s(snap, queue_slots: int) -> int:
    """施工佇列「現在有空位」＝0，否則（滿了）取 snap.queue_free_in_s（最短剩餘秒數）。
    統一用這個式子，不直接信 queue_free_in_s：observe 的定義本來就是未滿為 0，但 build 升級後回報的值曾不分有沒有空位。"""
    if snap.queue_slots_used < queue_slots:
        return 0
    return max(0, int(snap.queue_free_in_s or 0))


def deadline_s(slot_free: int) -> int:
    """截止時間：每輪都在輪的起點執行，之後的輪是 ROUND_S 的整數倍；下一個「能開工」的輪＝佇列空出後的第一個輪。
    deadline＝ROUND_S × max(1, ceil(slot_free ÷ ROUND_S))。例：現在就有空位→30 分；17 分後空出→30 分；31 分後空出→60 分。"""
    return ROUND_S * max(1, math.ceil(max(0, slot_free) / ROUND_S))


# ---------------------------------------------------------------- 同一輪 stage 之間的旗標
def _key(did: int, name: str) -> str:
    return f"{did}:{name}"


def set_note(rc: RunContext, did: int, name: str) -> None:
    """focus_acted（focus 這輪切了／失敗，守衛不跑）、built（這輪已有建城動作，加成與守衛不跑）。"""
    rc.stage_notes[_key(did, name)] = True


def has_note(rc: RunContext, did: int, name: str) -> bool:
    return bool(rc.stage_notes.get(_key(did, name)))


# ---------------------------------------------------------------- Actions 列
def make_row(rc: RunContext, did: int, action: str, mode: Mode, result: str, detail: str,
             target: Optional[BuildTarget] = None) -> ActionRow:
    t = target
    return ActionRow(
        ts_utc=serialize.to_utc_str(rc.io.now()), action=action[:40],
        aid=t.aid if t else None, gid=t.gid if t else None, level=(t.to_level - 1) if t else None,
        cost=serialize.res_to_cost_str(t.cost) if t else None,
        mode=mode.value, result=result, detail=clip_text(serialize.redact(detail), DETAIL_MAX), did=did)


# ---------------------------------------------------------------- need_facts 迴圈
def decision_step(fn: Callable[[BuildFacts], BuildDecision]) -> Callable[[BuildFacts], Tuple[BuildDecision, Optional[FactsNeed]]]:
    """把「回 BuildDecision 的呼叫」包成 run_with_facts 要的 step：kind＝need_facts 時帶出 need。"""
    def step(facts: BuildFacts):
        d = fn(facts)
        return d, (d.need if d.kind == "need_facts" else None)
    return step


def run_with_facts(rc: RunContext, step: Callable[[BuildFacts], Tuple[Any, Optional[FactsNeed]]]) -> Tuple[Any, BuildFacts]:
    """反覆呼叫 step(facts) → (結果, need)；need 不是 None 就抓頁面補進 facts 再呼叫（每次都從頭算，安全）。
    抓取規則（decisions.BuildFacts 的說明）：dorf2 讀失敗往上丟；建築頁讀不到成本＝None；空地清單（三個分頁合併）任一頁讀失敗＝空 tuple。
    抓頁走 rc.get_page（本輪同一路徑只抓一次）。超過 MAX_FACT_FETCHES 次仍缺資料丟 RuntimeError。"""
    dorf2 = None
    costs, options = {}, {}
    for _ in range(MAX_FACT_FETCHES + 1):
        facts = BuildFacts(dorf2=dorf2, upgrade_costs=costs, options=options)
        value, need = step(facts)
        if need is None:
            return value, facts
        if need.kind == "dorf2":
            dorf2 = parse_dorf2(rc.get_page("dorf2.php"))
        elif need.kind == "upgrade_cost":
            # 新版建築頁網址 building?id=<gid>&inslot=<aid> + raw 原始 HTML（舊 build.php 渲染頁
            # 在 JS 失效時升級區是空的、成本讀不到，planner 會誤判等佇列）
            gid = next((s.gid for s in (dorf2.slots if dorf2 else ()) if s.aid == need.aid), None)
            try:
                costs[need.aid] = parse_building_cost(rc.get_page(
                    f"building?id={gid}&inslot={need.aid}", raw_if=lambda h: True))
            except ParseError:
                costs[need.aid] = None
        elif need.kind == "build_options":
            try:
                # v0.1.2：空地頁一個分頁只列一類建築（1 基礎、2 軍事、3 資源），要三頁合併才完整。
                # 同一輪內路徑相同，observe 寫 Buildable 時抓過的頁會被 rc.get_page 的快取重用。
                options[need.aid] = fetch_build_options(rc, need.aid)
            except ParseError as exc:
                # v0.1.3：清單讀不到時是空 tuple，planner 會當成「該 gid 不在可蓋清單裡」；多寫一行原因才分得出
                # 「頁面讀不到」與「真的不能蓋」（建城文件 9.3）。ParseError 的訊息只含頁面名稱與原因，不含頁面內容。
                rc.warn(f"build_options 讀取失敗（aid={need.aid}）：{exc}；清單視為空")
                options[need.aid] = ()
        else:
            raise ValueError(f"未知的 need_facts 種類：{need.kind}")
    raise RuntimeError("補頁面資料超過上限仍不足")


# ---------------------------------------------------------------- 本輪的躲兵環境（v0.1.1，A6a2b）
def set_hide_context(rc: RunContext, did: int, ctx: HideContext) -> None:
    """oasis stage 把掃描／讀 Sheet 得到的綠洲清單放進「換了 oases／blocked 的 HideContext」，供同一輪後面的 hide 使用。
    VillageContext 是 frozen，stage 不能改它；orchestrator（A6b）每輪新建 RunContext，所以不會跨輪。"""
    rc.stage_notes[_key(did, "hide_context")] = ctx


def hide_context_of(rc: RunContext, vc: VillageContext) -> HideContext:
    """本輪有效的 HideContext：oasis stage 設過就用它，否則用 vc.hide_context。"""
    got = rc.stage_notes.get(_key(vc.did, "hide_context"))
    return got if isinstance(got, HideContext) else vc.hide_context
