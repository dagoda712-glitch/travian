"""
travian_bot/app/stages/focus.py（ap-12）
版本：v0.2.1（只在佇列已滿時才假設佇列已空：resolve_target(assume_free＝佇列是否已滿)；佇列有空位用實際佇列，與設計 12.4 一致）｜v0.2（12.4／12.7：order 40→15，在 item_transfer 之前；不再依賴 snapshot.next_target，自己預判目標（佇列滿時照「空出來那一輪」算）；
        依截止時間決定切不切；拿掉 hero_here 與 built 條件；不動的列只在 dry 寫）｜v0.1（A6a2）
用途：英雄產量加成切換 stage：目標等資源時，用 domain.focus 依「下一個能開工的輪」決定要不要切、切到哪一種，
      actions.focus_exec 送出並驗證，寫一列 Actions（動作「加成」）。切完由 item_transfer 補剩下的缺口。
依賴：ap-03、ap-06、dm-04、ac-04、if-07、cm-02、_target（目標預判）、_util（slot_free_s／deadline_s）。
部署狀態：未部署（GA 前不 live）。未實測。

來源：runner.py `_try_focus`（✓）。與 v0.1 的差異
  1. 觸發條件：只要求 vc／snap 不是 None。目標由 _target.resolve_target(assume_free＝佇列已滿) 預判；沒有等資源的目標（已付得起、
     計畫被拒、佇列滿且… 不是等資源）→ skipped。不再要求佇列有空位、不再要求本輪沒有建城動作（focus 現在在 build 之前）、
     不再要求英雄在本村（切產量加成是帳號級的英雄設定，使用者確認冒險中也能切；首次英雄不在村的輪看 Actions「加成」列確認）。
  2. 決策：deadline＝_util.deadline_s(_util.slot_free_s(snap, queue_slots))；decide_focus(…, deadline_s, target) 依截止時間判斷。
  3. 設定：FocusSettings(min_hours＝Config hero_focus_min_hours，預設 0.25)；back_to_balanced 不再使用。
     距上次切換＝Actions「加成」最近一筆 result＝ok（None＝沒紀錄，不擋；讀取失敗回 0.0，擋）。
  4. 要切（成功、失敗、讀取失敗、乾跑）都在 stage_notes 記 focus_acted，守衛本輪不跑（舊 `focus_switched`）。
  5. 切換成功後重抓 dorf1 比對產量（預期＝現產量 − 現加成 + 新加成，容許差 2），不符只寫進 detail 並通知；
     以實測產量回報 snapshot_updates["prod"]，並以新產量重算 next_target.ready_in_s（缺口 ÷ 新產量 ＋ 30 秒，同 _wait_res），
     讓後面的 item_transfer 用 ready_in_s ≤ deadline_s 判斷要不要轉。只有真的切了才回報 next_target
     （沒切就不回報，避免 fill_in 等看 next_target 的 stage 行為跟著改變）。
  6. 「不動」：live 不寫列（現在每輪都會跑，寫了會每輪一列），dry 才寫一列 skipped 方便觀察；讀取失敗、預判失敗、切換仍照寫。
  7. 每輪多一個 read_focus 請求（目標等資源時）；不想要時把 focus_mode 設 off。
"""
import dataclasses

from ...actions.focus_exec import read_focus, set_focus
from ...common.decisions import FOCUS_NAMES
from ...common.models import StageResult, VillageContext, VillageSnapshot
from ...common.modes import Mode
from ...common.schema import ParseError
from ...domain.focus import FocusSettings, decide_focus, hero_bonus
from ...infra.gateway import GatewayError
from ...parsers.village import parse_dorf1
from ..formatting import flv, fname
from ..run_context import RunContext
from ..stage_base import Stage
from . import _util as U
from ._target import ERR_PREFIX, resolve_target

__all__ = ["STAGE", "precondition", "run"]

_TOL = 2   # 產量驗證容許差（舊 runner）


def precondition(rc: RunContext, vc, snap) -> bool:
    """v0.2：只要求 vc／snap 有值；目標由 run() 自己預判（observe 不給 next_target）。"""
    return vc is not None and snap is not None


def _ready_s(cost, stock, prod) -> int:
    """缺口 ÷ 產量 ＋ 30 秒（同 build_planner 的 _wait_res）；已付得起＝0；產量 ≤ 0 用 1 避免除以 0（等同很久）。"""
    worst = 0.0
    for c, s_, p in zip(cost, stock, prod):
        gap = c - s_
        if gap > 0:
            worst = max(worst, gap / max(p, 1) * 3600.0)
    return 0 if worst <= 0 else int(worst) + 30


def run(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, mode: Mode) -> StageResult:
    gw = rc.gateway
    full = snap.queue_slots_used >= vc.build_settings.queue_slots      # 佇列已滿才假設佇列已空；有空位用實際佇列
    t, why = resolve_target(rc, vc, snap, assume_free=full)
    if t is None or t.ready_in_s <= 0:
        if why.startswith(ERR_PREFIX):                  # 預判本身出錯：寫一列原因（其餘「不需切」不寫，避免每輪一列）
            row = U.make_row(rc, vc.did, U.ACTION_FOCUS, mode, "skipped", why)
            return StageResult(status="ok", actions=[row], note=why[:200])
        return StageResult(status="skipped", note=why if t is None else "目標已付得起，不需切")
    head = f"{fname(t)} {flv(t.to_level - 1, t.gid)}"
    gaps = {i + 1: c - s for i, (c, s) in enumerate(zip(t.cost, snap.stock)) if c > s}
    free = U.slot_free_s(snap, vc.build_settings.queue_slots)
    deadline = U.deadline_s(free)
    try:
        focus = read_focus(gw)
    except (GatewayError, ParseError) as e:
        U.set_note(rc, vc.did, "focus_acted")
        rc.io.notify(f"英雄產量加成：讀取狀態失敗，略過本輪（不影響建城）: {e!r}")
        row = U.make_row(rc, vc.did, U.ACTION_FOCUS, mode, "failed", f"{head}｜讀取失敗｜{e!r}", t)
        return StageResult(status="failed", actions=[row], note=f"讀取加成失敗：{type(e).__name__}")

    age = rc.io.last_action_age_hours(rc.sh, U.ACTION_FOCUS, vc.did)
    settings = FocusSettings(min_hours=float(rc.cfg.get("hero_focus_min_hours", 0.25)))
    dec = decide_focus(snap, focus, settings, age, deadline_s=deadline, target=t)
    age_txt = "無紀錄" if age is None else f"{age:.1f}h"
    desc = (f"{head}｜目前 {FOCUS_NAMES[focus.current]}｜缺口={gaps}｜產量={list(snap.prod)}｜"
            f"加成量={list(focus.types)}｜距上次切換={age_txt}｜佇列空出={free}s｜截止={deadline}s｜{dec.reason}")
    if not dec.act:
        if mode is Mode.DRY:                            # v0.2：不動只在 dry 寫列（現在每輪都跑）
            return StageResult(status="ok", actions=[U.make_row(rc, vc.did, U.ACTION_FOCUS, mode, "skipped", desc, t)],
                               note=dec.reason)
        return StageResult(status="ok", note=dec.reason)

    U.set_note(rc, vc.did, "focus_acted")
    res = set_focus(gw, dec, mode)
    new = FOCUS_NAMES.index(dec.focus)
    expect = tuple(snap.prod[r - 1] - hero_bonus(focus.current, focus.types, r) + hero_bonus(new, focus.types, r)
                   for r in (1, 2, 3, 4))
    extra, updates = "", {}
    if res.result == "dry":
        extra = f"｜預期產量={list(expect)}"
    elif res.result == "ok":
        try:
            after = parse_dorf1(rc.get_page("dorf1.php", refresh=True))
            bad = [FOCUS_NAMES[r] for r in (1, 2, 3, 4) if abs(after.prod[r - 1] - expect[r - 1]) > _TOL]
            extra = f"｜產量 預期={list(expect)} 實際={list(after.prod)}" + ("｜驗證符合" if not bad else f"｜驗證不符：{'、'.join(bad)}")
            if bad:
                rc.io.notify(f"英雄產量加成已切到 {dec.focus}，但產量與預期不符：{'、'.join(bad)}")
            updates = {"prod": tuple(after.prod)}
        except (GatewayError, ParseError) as e:
            extra = f"｜切換後重讀產量失敗：{e!r}"
            updates = {"prod": expect}
        new_ready = _ready_s(t.cost, snap.stock, updates["prod"])
        updates["next_target"] = dataclasses.replace(t, ready_in_s=new_ready)
        extra += f"｜新產量下還要等={new_ready}s｜截止={deadline}s"
        rc.io.notify(f"英雄產量加成：{FOCUS_NAMES[focus.current]} → {dec.focus}（{dec.reason}）")
    elif res.result == "failed":
        rc.io.notify(f"英雄產量加成切換失敗（不重試）: {res.detail}")
    row = U.make_row(rc, vc.did, U.ACTION_FOCUS, mode, res.result, f"{desc}｜{res.detail}{extra}", t)
    return StageResult(status="failed" if res.result == "failed" else "ok", actions=[row],
                       snapshot_updates=updates, note=res.detail if res.result == "failed" else "")


STAGE = Stage(name="focus", scope="village", mode_key="focus", order=15, precondition=precondition, run=run)
