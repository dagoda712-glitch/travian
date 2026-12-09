#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/app/village_cycle.py（ap-07）
版本：v0.5（state 帳號級鍵每輪只寫一次——第一個成功寫入的村帶帳號級鍵，之後的村只寫自己的鍵；多村驗證用的 INFO log：切村、requires 跳過、帳號級 stage 前切回）｜v0.4.1（診斷：apply_auto_queue 對自動村每輪印一行診斷（Plus 秒數、plus_active、基準、結果）；Plus 偵測加第二個來源——玩家資訊的 plus_active，兩者任一成立就算有 Plus；快照 queue_free_in_s 改以 snap 重算）｜v0.4（B3：新增 apply_auto_queue——queue_slots 由種族基準推得的村，偵測到 Plus（dorf1 的 Plus 剩餘秒數＞0）就加 1 條（上限 3）；Stage.requires 檢查：requires＝"hero" 的 stage 只在英雄村跑）｜v0.3.1（新增 report_hold、page_hold_did：hold 的共同收尾——log、寫 Actions、6 小時一次通知；輪首閘門改用它，main 的「村莊設定合併失敗」與「啟動檢查 hard」hold 也用它）｜v0.3（B1 收尾：換村改用 switch_active，切村回應已核對所以省掉再 assert 的一次 GET；新增 prepare_account_stages——多村時帳號級 stage 前切回英雄村（hero_did）或主村；通知去重：輪首閘門 hold 同一 did 6 小時只通知一次，通知列 result＝failed、被抑制的重複列 result＝skipped）｜v0.2.1（修正：輪首閘門 hold 在 main_did 未填時也寫 Actions——log_event 加 did 備援參數，閘門傳頁面上目前村）｜v0.2（B1：實際切村；換村清 rc.pages＋頁面屬於該村的不變量；新增 run_lock_gate 帳號級輪首閘門，run_village_cycle 可用 lock_check=False 略過逐村鎖）｜v0.1.2（GA 修正：record_main 要 UTC 字串，改傳 serialize.to_utc_str(rc.io.now())；v0.1.1：動作名稱改用 constants.ACTION_VILLAGE_SKIP）
用途：單一村莊一輪的流程：核對目前村莊→village_lock→observe→依 registry 順序跑村級 stage。
      寫入類 stage 執行前再核對一次目前村莊；不符則該村剩餘寫入 stage 全記 skipped、不 disable()。
依賴：ap-02、ap-03、ap-04、ap-05、dm-09、ac-01、cm-01、cm-03、cm-04、cm-10、if-01、if-05。
部署狀態：未部署（GA 前不 live）。

處置：拆（舊 runner.run_build_cycle 的串接段；決策與送出已在各 stage）。

行為
  run_village_cycle(rc, vc)→VillageRun（含最後的快照，orchestrator 要給帳號級 stage 用）；
  run_village(rc, vc)→list[StageResult]（卡片簽名，薄包裝）。
  ①assert_active（進村一次）；不符就 switch_to 切過去，再 assert_active 一次，仍不符＝村莊跳過
    （B1：已在目標村時只有 1 次 GET，與舊流程相同）
  ②rc.bind_pages(did)：換村清空 rc.pages；assert_pages_belong：快取的 dorf1 必須屬於這一村（不符丟 PageMismatch）
  ③decide_lock（lock_check＝True 才做，預設 True＝舊行為）：skip＝寫一列「村莊跳過」、不 disable()；
    record＝record_main 後寫 Config（set_keys）。orchestrator 已做輪首閘門（run_lock_gate）時傳 lock_check=False。
  ④observe_village；observe_player＋write_player_state（best-effort，SessionLost 例外）
  ⑤每個村級 stage：mode_key 為 None（build）或 mode 為 dry／live 者先 assert_active；
    stage 的 snapshot_updates 套回快照（失敗只 rc.warn，不丟掉 stage 的結果）。
  ①～④ 的例外（ParseError／GatewayError／SessionLost／lock 寫入失敗）不吞，往上丟（orchestrator 做村級隔離）。
"""
from dataclasses import dataclass, field, fields, replace
from typing import Any, Callable, Dict, List, Optional, Sequence

import dataclasses

from ..actions import village_switch
from ..common import serialize
from ..common.constants import ACTION_VILLAGE_SKIP   # "村莊跳過"（cm-03，C5／C8）
from ..common.modes import Mode
from ..common.models import ActionRow, StageResult, VillageContext, VillageLock, VillageRef, VillageSnapshot
from ..domain import village_lock
from ..infra.session import SessionLost
from ..infra.store import config_repo
from ..parsers.village import parse_dorf1
from . import observe, registry
from .run_context import RunContext
from .stage_base import run_stage, stage_mode, unmet_requires

__all__ = ["VillageRun", "run_village", "run_village_cycle", "run_lock_gate", "report_hold", "page_hold_did", "apply_auto_queue", "apply_updates", "log_line", "log_event"]

_FROZEN_KEYS = ("did",)


@dataclass
class VillageRun:
    did: int
    snapshot: Optional[VillageSnapshot] = None
    results: List[StageResult] = field(default_factory=list)
    skipped_reason: Optional[str] = None      # 非 None＝整村沒跑（村莊跳過）


# ---------------------------------------------------------------- 小工具
def log_line(rc: RunContext, level: str, stage: str, did: Optional[int], msg: str) -> None:
    """§6.5 log 格式：{ts_utc} {LEVEL} {stage} {did或-} {msg}；msg 先 redact。"""
    print(f"{serialize.to_utc_str(rc.io.now())} {level} {stage} {did if did else '-'} {serialize.redact(msg)}")


def log_event(rc: RunContext, vc: Optional[VillageContext], action: str, result: str, detail: str, *,
              did: Optional[int] = None) -> None:
    """寫一列 Actions（best-effort；失敗只 rc.warn）。did 沒有就不寫。
    did 的取法：vc 有就用 vc.did；否則用呼叫端給的 did；再否則用 Config 的 main_did。"""
    did = vc.did if vc is not None else (did or rc.cfg.get("main_did"))
    if not did:
        rc.warn("沒有 did，略過寫 Actions")
        return
    try:
        row = ActionRow(ts_utc=serialize.to_utc_str(rc.io.now()), action=action, aid=None, gid=None, level=None,
                        cost=None, mode="dry" if rc.dry_flag else "live", result=result,
                        detail=serialize.redact(detail)[:300], did=did)
        rc.io.log_actions(rc.sh, [row])
    except Exception as exc:  # noqa: BLE001
        rc.warn(f"寫入 Actions 失敗：{type(exc).__name__}")


def _skip_result(note: str) -> StageResult:
    return StageResult(status="skipped", actions=[], snapshot_updates={}, note=serialize.redact(note)[:200],
                       requests_used=0, elapsed_s=0.0)


def _fail_result(note: str) -> StageResult:
    return StageResult(status="failed", actions=[], snapshot_updates={}, note=serialize.redact(note)[:200],
                       requests_used=0, elapsed_s=0.0)


def apply_updates(snap: VillageSnapshot, updates: Dict[str, Any]) -> VillageSnapshot:
    """把 StageResult.snapshot_updates 套回快照（C2 唯讀，回新物件）。鍵不是 C2 欄位、或想改 did、
    或套完 ensure_valid 不過＝丟例外（呼叫端只 rc.warn）。"""
    if not updates:
        return snap
    names = {f.name for f in fields(snap)}
    bad = [k for k in updates if k not in names or k in _FROZEN_KEYS]
    if bad:
        raise ValueError("snapshot_updates 含不可更新的鍵：" + "、".join(sorted(bad)))
    new = replace(snap, **updates)
    new.ensure_valid()
    return new


def _lock_from_cfg(cfg: Dict[str, Any]) -> VillageLock:
    # ✗ 空的村莊鎖怎麼建（main_did／main_did_set_utc 皆 None）要看 models／village_lock 實作
    return VillageLock(main_did=cfg.get("main_did"), main_did_set_utc=cfg.get("main_did_set_utc"))


def _record_lock(rc: RunContext, lock: VillageLock) -> None:
    """記錄村莊鎖：寫 Config 並同步 rc.cfg。寫入失敗丟出（村莊鎖寫不進去不該靜默）。"""
    stamp = lock.main_did_set_utc
    if not isinstance(stamp, str):
        stamp = serialize.to_utc_str(stamp)
    config_repo.set_keys(rc.sh, {"main_did": str(lock.main_did), "main_did_set_utc": stamp})
    rc.cfg["main_did"] = lock.main_did
    rc.cfg["main_did_set_utc"] = stamp


def _skipped(rc: RunContext, vc: VillageContext, reason: str) -> VillageRun:
    log_line(rc, "WARN", "village_cycle", vc.did, f"村莊跳過：{reason}")
    log_event(rc, vc, ACTION_VILLAGE_SKIP, "skipped", reason)
    return VillageRun(did=vc.did, snapshot=None, results=[_skip_result(f"村莊跳過：{reason}")],
                      skipped_reason=reason)


# ---------------------------------------------------------------- 主流程
QUEUE_AUTO_NOTE = "queue_auto"      # rc.stage_notes 的旗標名（鍵 "{did}:queue_auto"）：這個村的 queue_slots 是自動推得（main 設）
PLUS_EXTRA_SLOTS = 1                # Plus 多 1 條施工佇列
MAX_QUEUE_SLOTS = 3                 # C6：queue_slots 1～3


def apply_auto_queue(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, plus_active: Optional[bool] = None):
    """queue_slots 由種族基準自動推得的村（main 在 rc.stage_notes 設了旗標）：偵測到 Plus 就加 1 條佇列（上限 3），
    回 (新 vc, 重算 queue_free_in_s 的新快照)。Config 或 Villages 明確指定 queue_slots 的村不動、也不印診斷。
    Plus 偵測有兩個來源，任一成立就算有：①dorf1 側欄的 Plus 剩餘秒數＞0（observe 已抓的頁面，不送請求）；
    ②玩家資訊的 plus_active（observe_player 的結果，由呼叫端傳入）。兩者都讀不到＝不加（保守）。
    診斷：每個自動村每輪印一行，列出兩個來源的值與結果，查清楚偵測可不可靠後可以改成只在加了才印。"""
    if not rc.stage_notes.get(f"{vc.did}:{QUEUE_AUTO_NOTE}"):
        return vc, snap
    base = vc.build_settings.queue_slots
    plus_s, why = None, ""
    html = rc.pages.get("dorf1.php")
    if not html:
        why = "｜dorf1 沒有快取"
    else:
        try:
            plus_s = parse_dorf1(html).plus_s
        except Exception as exc:  # noqa: BLE001  observe 已解析過同一頁；失敗就只看第二個來源
            why = f"｜dorf1 解析失敗（{type(exc).__name__}）"
    has_plus = bool(plus_s and plus_s > 0) or plus_active is True
    eff = min(MAX_QUEUE_SLOTS, base + PLUS_EXTRA_SLOTS) if has_plus else base
    log_line(rc, "INFO", "queue_slots", vc.did,
             f"診斷：自動｜基準={base}｜dorf1 Plus 秒數={plus_s}｜plus_active={plus_active}{why}｜"
             f"{'有 Plus' if has_plus else '沒偵測到 Plus'}→{eff} 條施工佇列")
    if eff == base:
        return vc, snap
    vc2 = dataclasses.replace(vc, build_settings=dataclasses.replace(vc.build_settings, queue_slots=eff))
    free = 0 if snap.queue_slots_used < eff else snap.queue_free_in_s     # observe 的算法：未滿＝0，滿了＝最短剩餘秒數
    return vc2, dataclasses.replace(snap, queue_free_in_s=free)


_UNSET = object()


def _read_player(rc: RunContext):
    """讀玩家資訊（種族、Plus、文化點）；讀不到只 rc.warn 並回 None。SessionLost 往上丟。"""
    try:
        return observe.observe_player(rc)
    except SessionLost:
        raise
    except Exception as exc:  # noqa: BLE001
        rc.warn(f"讀不到玩家資訊（{type(exc).__name__}）")
        return None


ACCOUNT_STATE_DONE = "state:account"     # rc.stage_notes 的鍵（不含 did）：本輪已寫過帳號級 state 鍵


def _record_player(rc: RunContext, vc: VillageContext, snap: VillageSnapshot, info: Any = _UNSET) -> None:
    """玩家資訊 → state 分頁。帳號級鍵（種族、Plus、文化點、村莊名額）每輪只寫一次：第一個「讀到玩家資訊且寫入成功」的村
    帶帳號級鍵，之後的村只寫自己的鍵（queue_slots、cap_*）。單村帳號行為與以前相同（只有一個村，一定是第一個）。
    注意：這只是不再重複送同樣的帳號級列，Sheet 請求數沒有變（每村仍是一次 read＋一次 write）。"""
    if info is _UNSET:
        info = _read_player(rc)
    account = not rc.stage_notes.get(ACCOUNT_STATE_DONE)
    if account:
        line = observe.cp_summary(info)
        if line:
            log_line(rc, "INFO", "observe", vc.did, line)
    ok = observe.write_player_state(rc, vc, info, snap, vc.build_settings.queue_slots, account=account)
    if ok and account and info is not None:
        rc.stage_notes[ACCOUNT_STATE_DONE] = True


GATE_NOTIFY_INTERVAL_H = 6.0     # 閘門 hold 的通知間隔（與 4.1「計畫被拒」同為 6 小時）


def _gate_notify_due(rc: RunContext, did: Optional[int]) -> bool:
    """閘門 hold 該不該通知：同一 did 最近一筆「村莊跳過、result＝failed」距今 ≥ 6 小時（或沒有）才通知。
    沒有 did、讀取失敗、時間讀不懂（last_action_age_hours 會 warn 並回 0.0）一律照常通知——hold 是要人處理的事，寧可多通知。"""
    if did is None:
        return True
    problems: List[str] = []
    try:
        age = rc.io.last_action_age_hours(rc.sh, ACTION_VILLAGE_SKIP, did, "failed", warn=problems.append)
    except Exception as exc:  # noqa: BLE001
        rc.warn(f"閘門通知去重查詢失敗（{type(exc).__name__}），照常通知")
        return True
    if problems:
        rc.warn("閘門通知去重讀不到 Actions，照常通知")
        return True
    return age is None or age >= GATE_NOTIFY_INTERVAL_H


def page_hold_did(rc: RunContext, refs: Sequence[VillageRef]) -> Optional[int]:
    """hold 的 Actions 列要帶的 did：Config 的 main_did；沒填就用頁面目前選中的村，再沒有就第一個。"""
    active = next((r.did for r in refs if r.active), refs[0].did if refs else None)
    return rc.cfg.get("main_did") or active


def report_hold(rc: RunContext, msg: str, *, did: Optional[int], stage: str = "village_lock") -> None:
    """hold 的共同收尾：log ERROR、寫一列 Actions、通知 6 小時一次（同一 did）。不丟例外（寫入失敗只 rc.warn）。
    通知列 result＝failed（去重只查這種列）；6 小時內重複的 hold 寫 skipped、不再通知。"""
    due = _gate_notify_due(rc, did)
    log_line(rc, "ERROR", stage, None, msg)
    log_event(rc, None, ACTION_VILLAGE_SKIP, "failed" if due else "skipped",
              msg if due else f"{msg}（{GATE_NOTIFY_INTERVAL_H:g} 小時內已通知，本次不重複通知）", did=did)
    if due:
        rc.io.notify(msg)


def run_lock_gate(rc: RunContext, refs: Sequence[VillageRef], vcs: Sequence[VillageContext], *, multi: bool,
                  record_lock: Callable[[RunContext, VillageLock], None] = _record_lock) -> Optional[str]:
    """B1 帳號級輪首閘門（2.8.2）。通過回 None；hold 回原因（已 log＋寫 Actions＋通知，不呼叫 disable()）。
    單村第一次執行要記錄 main_did 時，先 assert_active 確認目前村真的是要記錄的那一村（與舊流程相同的保護）。
    GatewayError／SessionLost／寫 Config 失敗不吞，往上丟（呼叫端處理）。"""
    gw = rc.gateway
    map_half = rc.profile.map_half
    page_dids = [r.did for r in refs]
    lock = _lock_from_cfg(rc.cfg)
    single_did = vcs[0].did if (not multi and vcs) else None
    decision = village_lock.decide_gate(lock, page_dids, multi=multi, single_did=single_did)

    # hold 的 Actions 列要帶一個 did：main_did 未填時 Config 沒有可用的，改用頁面上目前選中的村（沒有就第一個）
    page_did = next((r.did for r in refs if r.active), page_dids[0] if page_dids else None)

    def _hold(reason: str) -> str:
        report_hold(rc, f"輪首閘門 hold：{reason}", did=rc.cfg.get("main_did") or page_did)
        return reason

    if decision.kind == "hold":
        return _hold(decision.reason)
    if decision.record:
        if not village_switch.assert_active(gw, decision.record_did, map_half=map_half):
            return _hold(f"記錄 main_did 前，目前村莊不是 {decision.record_did}")
        new_lock = village_lock.record_main(decision.record_did, serialize.to_utc_str(rc.io.now()), existing=None)
        record_lock(rc, new_lock)
        log_line(rc, "INFO", "village_lock", decision.record_did, "第一次執行，已記錄 main_did")
    elif decision.fill_utc:
        stamp = serialize.to_utc_str(rc.io.now())
        config_repo.set_keys(rc.sh, {"main_did_set_utc": stamp})     # 只補時間，不動 main_did
        rc.cfg["main_did_set_utc"] = stamp
        log_line(rc, "INFO", "village_lock", rc.cfg.get("main_did"), "main_did_set_utc 空白，已補上")
    warn = village_lock.hero_warning(rc.cfg.get("hero_did"), page_dids)
    if warn:
        rc.warn(warn)
        log_line(rc, "WARN", "village_lock", None, warn)
    return None


def run_village_cycle(rc: RunContext, vc: VillageContext, *,
                      record_lock: Callable[[RunContext, VillageLock], None] = _record_lock,
                      lock_check: bool = True) -> VillageRun:
    gw = rc.gateway
    map_half = rc.profile.map_half
    if not village_switch.assert_active(gw, vc.did, map_half=map_half):
        # B1：實際切村（newdid）；切村回應的頁面已讀出目前村，不符就跳過（不再多抓一次 dorf1）
        now = village_switch.switch_active(gw, vc.did, map_half=map_half)
        log_line(rc, "INFO", "village_switch", vc.did, f"目前村不是 {vc.did}，已送 newdid 切村，回應頁面的目前村＝{now}")
        if now != vc.did:
            return _skipped(rc, vc, f"目前村莊不是 {vc.did}")
    rc.bind_pages(vc.did, map_half)                                    # 換村清 rc.pages
    rc.assert_pages_belong(vc.did, map_half)                           # 不變量：快取頁面屬於這一村

    if lock_check:
        lock = _lock_from_cfg(rc.cfg)
        decision = village_lock.decide_lock(lock, vc.did)
        if decision.kind == "skip":
            return _skipped(rc, vc, decision.reason)
        if decision.record:
            new_lock = village_lock.record_main(vc.did, serialize.to_utc_str(rc.io.now()),
                                                existing=lock if lock.main_did else None)
            record_lock(rc, new_lock)
            log_line(rc, "INFO", "village_lock", vc.did, "第一次執行，已記錄 main_did")

    snap = observe.observe_village(rc, vc)
    rc.assert_pages_belong(vc.did, map_half)                           # observe 若重抓 dorf1，確認仍是這一村
    info = _read_player(rc)                                            # 玩家資訊（不多送請求：用 rc.pages 的 dorf1）
    vc, snap = apply_auto_queue(rc, vc, snap, getattr(info, "plus_active", None))   # B3：queue_slots 自動推得的村，Plus 有效就加 1 條
    _record_player(rc, vc, snap, info)

    results: List[StageResult] = []
    broken: Optional[str] = None
    for stage in registry.village_stages():
        mode = stage_mode(stage, vc, rc.dry_flag, rc=rc)
        if mode is not Mode.OFF:
            unmet = unmet_requires(stage, rc, vc)                   # B3：requires＝"hero" 的 stage 只在英雄村跑（不送請求、不寫 Actions）
            if unmet:
                log_line(rc, "INFO", stage.name, vc.did, unmet)
                results.append(_skip_result(unmet))
                continue
        is_write = stage.mode_key is None or mode is not Mode.OFF   # build（無 mode_key）與 dry／live
        if is_write:
            if broken is not None:
                results.append(_skip_result(f"村莊跳過：{broken}（{stage.name}）"))
                continue
            try:
                ok = village_switch.assert_active(gw, vc.did, map_half=map_half)
            except SessionLost:
                raise
            except Exception as exc:  # noqa: BLE001
                note = f"{stage.name}：寫入前核對目前村莊失敗（{type(exc).__name__}）"
                log_event(rc, vc, stage.name, "failed", note)
                results.append(_fail_result(note))
                continue
            if not ok:
                broken = f"寫入前目前村莊不是 {vc.did}"
                log_line(rc, "WARN", stage.name, vc.did, f"村莊跳過：{broken}")
                log_event(rc, vc, ACTION_VILLAGE_SKIP, "skipped", f"{broken}（{stage.name} 起）")
                results.append(_skip_result(f"村莊跳過：{broken}（{stage.name}）"))
                continue
        res = run_stage(stage, rc, vc, snap)
        results.append(res)
        if res.snapshot_updates:
            try:
                snap = apply_updates(snap, res.snapshot_updates)
            except Exception as exc:  # noqa: BLE001
                rc.warn(f"{stage.name} 的 snapshot_updates 套用失敗（{type(exc).__name__}），沿用原快照")
    return VillageRun(did=vc.did, snapshot=snap, results=results, skipped_reason=None)


def prepare_account_stages(rc: RunContext, refs: Sequence[VillageRef], ran_dids: Sequence[int]) -> Optional[str]:
    """帳號級 stage（hero 等）之前：跑過多於一村時，session 與 rc.pages 都停在最後一村，這裡切回英雄村（hero_did 在清單內）、
    否則主村（main_did），並 bind_pages 換成那一村。成功或不需要回 None；回字串＝原因，呼叫端略過帳號級 stage。
    跑過 ≤1 村時什麼都不做（0 個請求），單村行為不變。最後一村已經是目標村時也不送請求。
    GatewayError／SessionLost 往上丟（呼叫端處理）。"""
    if len(set(ran_dids)) <= 1:
        return None
    page = {r.did for r in refs}
    hero, main = rc.cfg.get("hero_did"), rc.cfg.get("main_did")
    target = hero if hero in page else (main if main in page else None)
    if target is None:
        return "找不到英雄村或主村，帳號級 stage 略過"
    if ran_dids[-1] == target and getattr(rc, "pages_did", None) == target:
        return None
    map_half = rc.profile.map_half
    now = village_switch.switch_active(rc.gateway, target, map_half=map_half)
    log_line(rc, "INFO", "village_switch", target, f"帳號級 stage 前切回英雄村 {target}，回應頁面的目前村＝{now}")
    if now != target:
        return f"帳號級 stage 前切回村 {target} 失敗，帳號級 stage 略過"
    rc.bind_pages(target, map_half)
    return None


def run_village(rc: RunContext, vc: VillageContext) -> List[StageResult]:
    """卡片簽名：只回 stage 結果。"""
    return run_village_cycle(rc, vc).results
