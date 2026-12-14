#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/app/stages/item_transfer.py（ap-11）
版本：v0.8（ready_soon 的門檻改為 15 分鐘：道具庫轉移自己用 READY_SOON_S＝900 秒，不再用 _util.deadline_s 的 30 分鐘；focus、guard 不受影響）｜v0.7（12.4：ready_soon——目標約在下一個能開工的輪之前會自己湊齊就不轉（先以 state＝None 問，不讀道具庫、不寫列）；目標預判搬到 _target.py 與 focus 共用）｜v0.6（12.4／12.7：precondition 拿掉 hero_here——冒險中也能轉，使用者確認；item_transfer_exec 只帶 villageId，不檢查英雄位置）｜v0.5（預判與 build v0.4 一致：plan_with_order 傳 rebuild_fixed＝True，39（集結點）、40（城牆）是空地就先預判重建；沒有 build_order 也先看集結點）｜v0.4（把「已有目標之後的轉移」拆成 transfer_for_target，build stage 建完一棟後可再轉一次；行為不變）｜v0.3（功能2：有 build_order 也預判目標（照 fill_in.py 的驗證＋plan_with_order 流程）；不管來襲，付不起且道具庫夠就轉；轉成功後一併清掉 build.php?id= 的頁面快取；預判失敗寫一列原因）｜v0.2（建城前自己預判目標，不再依賴 snapshot.next_target）｜v0.1.2（A6a2＋診斷輸出（print，不依賴 logging 設定）；只加 log 與 Actions detail 的道具庫存量，判斷邏輯不變）
用途：英雄道具庫 → 村莊轉資源 stage：next_target 付不起時，domain.item_transfer 決定轉哪些，
      actions.item_transfer_exec 送出並驗證，寫一列 Actions（動作「轉移」）。僅英雄所在村。
依賴：ap-03、ap-06、dm-05、ac-03、if-07、cm-02。
部署狀態：未部署（GA 前不 live）。未實測。

來源：runner.py `_try_transfer`（✓）。與舊版的差異
  1. 觸發條件：佇列還有空位（v0.6 起不要求英雄在本村）；目標（need＝升級成本總量）建城前自己預判（_resolve_target，同舊流程 plan）。
  2. attack_eta_s：快照沒有，來襲數 > 0 才抓 dorf1（rc.get_page，本輪已抓過不重抓）取 Dorf1.attack_eta_s；
     沒有來襲＝None（舊 `st.attack_eta_s if st.attacks else None`）。
  3. queue_busy＝佇列已滿（舊版固定 False，因為只在 wait_res 才呼叫；這裡寫成實際判斷，precondition 下一定是 False）。
  4. 先以 state＝None 呼叫一次 decide：回 not_needed（沒來襲／ETA 太遠）就不讀 graphql（省一個請求），也不寫 Actions；
     其他結果才讀 TransferState 再決策。
  5. 設定：TransferSettings 由 Config hero_transfer_min／max_gap／eta_min 組；only_on_incoming 用預設 True
     （config_schema 沒有 transfer_exposure 鍵，需要時另開）。
  6. 成功（verified）後：快照 stock 加上轉入量、next_target.ready_in_s＝0，並清掉 rc.pages 的 dorf1，
     讓後面的 build 重新讀 dorf1（舊版「資源到位：重讀 dorf1，同一輪重新決策、開工」）。
  7. 舊版每個非 transfer 結果都寫一列；新版 not_needed 不寫（否則每輪一列），其餘寫 skipped。
v0.3（功能2）變更
  8. 不管來襲：TransferSettings.only_on_incoming 寫死 False。付不起（目標在等資源）、佇列有空位、英雄在本村，
     且缺口 ≤ hero_transfer_max_gap、道具庫每種要轉的 ≥ hero_transfer_min 且 ≥ 缺口，就轉（這兩個值請在 Config 調整）。
  9. 有 build_order 也預判：parse_build_order → validate_order（非 proceed 就略過，build stage 會寫「計畫被拒」）→
     usable_order → plan_with_order（parallel_cells＝True，與 build stage 一致）；計畫已達成改走成長清單第 1 層（舊 plan，
     target_building_level>0 仍略過）。目標回 storage_too_small（build 會先升倉庫／糧倉）時不預判。
 10. build_order 取自 vc.build_settings.build_order（與 plan_repo 同為 Config 的 build_order 鍵），省掉每輪一次 Sheet 讀取。
 11. 轉成功後除了 dorf1，也清掉 rc.pages 內 build.php?id= 開頭的頁面（空地建造清單、建築頁）：否則新蓋建築時，規劃器讀到的
     是轉資源前的舊頁面（沒有綠色按鈕），會誤判成 blocked。
 13. （v0.5）預判含重建集結點／城牆：與 build stage 一致，rebuild_fixed＝True。重建的目標在等資源，一樣會轉；沒有 build_order 時
     只預判集結點（城牆 gid 要看 build_order）。預判本身出錯（缺資料補抓失敗等）走既有的「預判失敗」列。
 12. 不成功要寫原因：決策不轉（缺口太大、道具庫不足、超過倉容…）、轉移失敗、預判本身失敗，都寫一列 Actions「轉移」並帶原因；
     「目標已付得起」「不是等資源」這類不需要轉的情況不寫（否則每輪一列）。
"""
import dataclasses
import logging

from ...actions.item_transfer_exec import execute_item_transfer, read_transfer_state
from ...common.models import StageResult, VillageContext, VillageSnapshot
from ...common.modes import Mode
from ...common.schema import ParseError
from ...domain.item_transfer import TransferSettings, decide_item_transfer
from ...infra.gateway import GatewayError
from ...parsers.village import parse_dorf1
from ..formatting import flv, fname
from ..run_context import RunContext
from ..stage_base import Stage
from . import _util as U
from ._target import ERR_PREFIX as _ERR_PREFIX, resolve_target as _resolve_target

__all__ = ["STAGE", "precondition", "run", "transfer_for_target"]

_log = logging.getLogger("item_transfer")

# v0.8：目標約在這麼多秒內會自己湊齊就不轉（ready_soon）。原本是 _util.deadline_s（佇列有空位時 1800 秒），這裡壓到 900 秒＝15 分鐘；
# 只影響道具庫轉移（run 與 build 的 _transfer_again 都走 transfer_for_target）。
READY_SOON_S = 900


class log:  # noqa: N801  診斷用：同時走 logging 與 print（GitHub log 一定看得到）
    @staticmethod
    def info(msg, *args):
        try:
            text = msg % args if args else msg
        except Exception:  # 格式錯誤也不能影響建城
            text = f"{msg} {args}"
        _log.info(text)
        print(f"[item_transfer] {text}", flush=True)


def precondition(rc: RunContext, vc, snap) -> bool:
    """建城前執行：不看 next_target（observe 一律給 None），目標由 run() 自己預判。"""
    if vc is None or snap is None:
        log.info("item_transfer 略過：vc／snap 為 None")
        return False
    if snap.queue_slots_used >= vc.build_settings.queue_slots:
        log.info("item_transfer 略過：佇列已滿（%s/%s）", snap.queue_slots_used, vc.build_settings.queue_slots)
        return False
    return True       # v0.6：不再要求英雄在本村；首次英雄不在村的輪，看 Actions「轉移」列的「前後對照」確認（12.7）


def run(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, mode: Mode) -> StageResult:
    t, why = _resolve_target(rc, vc, snap)
    log.info("item_transfer 目標：%s｜%s", (f"{t.name} →L{t.to_level} cost={t.cost}" if t is not None else None), why)
    if t is None:
        if why.startswith(_ERR_PREFIX):                  # 預判本身出錯：寫一列原因（其餘「不需轉」不寫，避免每輪一列）
            row = U.make_row(rc, vc.did, U.ACTION_ITEM_TRANSFER, mode, "skipped", why)
            return StageResult(status="ok", actions=[row], note=why[:200])
        return StageResult(status="skipped", note=why)
    return transfer_for_target(rc, vc, snap, mode, t)


def transfer_for_target(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, mode: Mode, t) -> StageResult:
    """（v0.4）目標 t（BuildTarget，ready_in_s>0＝還要等資源）已知之後：讀道具庫狀態 → 決策 → 轉移 → 寫一列 Actions「轉移」。
    run() 在建城前呼叫一次；build stage 在「升級成功、下一個目標又在等資源」時再呼叫一次（建完再轉一次）。
    snap 只用 stock、queue_slots_used、incoming_attacks（說明文字）；成功時 snapshot_updates 有 stock（呼叫端可用來判斷成功）。"""
    gw = rc.gateway
    cfg = rc.cfg
    # v0.3：不管來襲（only_on_incoming＝False）；缺口上限與道具庫門檻由 Config hero_transfer_max_gap／hero_transfer_min 決定
    settings = TransferSettings(min_inventory=int(cfg.get("hero_transfer_min", 20000)),
                                max_gap=int(cfg.get("hero_transfer_max_gap", 1000)),
                                eta_min=int(cfg.get("hero_transfer_eta_min", 45)),
                                only_on_incoming=False)
    need = tuple(t.cost)
    queue_busy = snap.queue_slots_used >= vc.build_settings.queue_slots
    eta = parse_dorf1(rc.get_page("dorf1.php")).attack_eta_s if snap.incoming_attacks else None   # 只用於說明文字
    log.info("item_transfer 預判：incoming_attacks=%s｜attack_eta_s=%s（不影響是否轉）｜缺口門檻=%s｜道具庫門檻=%s｜mode=%s",
             snap.incoming_attacks, eta, settings.max_gap, settings.min_inventory, mode)
    if queue_busy:
        return StageResult(status="skipped", note="施工佇列已滿，不轉")

    # v0.7：先以 state＝None 問一次 ready_soon——目標約在下一個能開工的輪之前會自己湊齊就不轉（省一個請求，也不寫列，避免每輪一列）
    deadline = min(U.deadline_s(U.slot_free_s(snap, vc.build_settings.queue_slots)), READY_SOON_S)
    pre = decide_item_transfer(need, None, queue_busy, eta, settings, ready_in_s=t.ready_in_s, deadline_s=deadline)
    if pre.kind == "ready_soon":
        log.info("item_transfer 略過：%s", pre.reason)
        return StageResult(status="skipped", note=pre.reason)

    head = f"{fname(t)} {flv(t.to_level - 1, t.gid)}"
    try:
        state = read_transfer_state(gw)
    except (GatewayError, ParseError) as e:
        rc.io.notify(f"英雄道具庫轉移：讀取狀態失敗，略過本輪（不影響建城）: {e!r}")
        row = U.make_row(rc, vc.did, U.ACTION_ITEM_TRANSFER, mode, "failed", f"{head}｜讀取狀態失敗｜{e!r}", t)
        return StageResult(status="failed", actions=[row], note=f"讀取轉移狀態失敗：{type(e).__name__}")

    dec = decide_item_transfer(need, state, queue_busy, eta, settings, ready_in_s=t.ready_in_s, deadline_s=deadline)
    gaps = [max(0, need[i] - state.stock[i]) for i in range(4)]
    inv = [(getattr(it, "amount", None) if it is not None else None) for it in state.inventory]
    log.info("item_transfer 決策：kind=%s｜缺口=%s｜道具庫=%s｜村莊現量=%s", dec.kind, gaps, inv, list(state.stock))
    desc = f"{head}｜{dec.kind}：{dec.reason}｜缺口={gaps}｜道具庫={inv}｜來襲ETA={eta}｜還要等={t.ready_in_s}s｜截止={deadline}s"
    if not dec.act:
        return StageResult(status="ok", actions=[U.make_row(rc, vc.did, U.ACTION_ITEM_TRANSFER, mode, "skipped", desc, t)])

    res = execute_item_transfer(gw, dec, mode)
    updates = {}
    if res.result == "ok":
        moved = {ln.resource: ln.amount for ln in dec.lines}
        updates = {"stock": tuple(snap.stock[i] + moved.get(i, 0) for i in range(4)),
                   "next_target": dataclasses.replace(t, ready_in_s=0)}
        rc.pages.pop("dorf1.php", None)           # 資源已變：後面的 build 重讀 dorf1
        for k in [k for k in rc.pages if k.startswith(("build.php?id=", "building?id=", "slot?id="))]:
            rc.pages.pop(k, None)                 # v0.3：空地建造清單／建築頁也是轉資源前的舊頁面（沒有綠色按鈕），一併重抓
        rc.io.notify(f"已從英雄道具庫轉資源：{res.detail}")
    elif res.result == "failed":
        rc.io.notify(f"英雄道具庫轉移沒有確認成功（不重試）：{res.detail}")
    row = U.make_row(rc, vc.did, U.ACTION_ITEM_TRANSFER, mode, res.result, f"{desc}｜{res.detail}", t)
    return StageResult(status="failed" if res.result == "failed" else "ok", actions=[row],
                       snapshot_updates=updates, note=res.detail if res.result == "failed" else "")


STAGE = Stage(name="item_transfer", scope="village", mode_key="item_transfer", order=20,
              precondition=precondition, run=run)
