#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/domain/village_lock.py（dm-09）
版本：v0.2（B1：新增帳號級輪首閘門 decide_gate、hero_warning；decide_lock／record_main 不變）｜v0.1（A3c）
用途：C8 村莊鎖（單村期間 Config 的 main_did／main_did_set_utc）。第一次執行記錄、之後只讀；
      每輪核對 main_did 與目前 active 村，不符該村本輪跳過（寫「村莊跳過」），不 disable()。純函式，不碰網路與時鐘。
依賴：cm-01（VillageLock、ValidationError）、cm-02（LockDecision）。
部署狀態：未部署（GA 前不 live）。A6b 接入 village_cycle。

公開介面
  decide_lock(lock, active_did)               → LockDecision（ok／skip；ok 且 record＝True 表示鎖尚未記錄）
  record_main(active_did, now_utc, existing)  → VillageLock（existing 已有 main_did 就原樣回傳，絕不覆蓋）
  decide_gate(lock, page_dids, multi=, single_did=) → GateDecision（B1：帳號級輪首閘門，取代逐村核對；2.8.2）
  hero_warning(hero_did, page_dids)           → 警告字串或 None（hero_did 不在清單只警告，不 hold）

B1 閘門規則（2.8.2）
  ・多村模式（Villages 有列）：main_did 沒填 → hold；不在頁面村莊清單 → hold；不自動記錄（避免把排序最前的村誤記成主村）。
  ・單村模式（Villages 為空）：沒記錄 → 記錄 single_did（merge_settings 選出的那一村）；已記錄但不在清單 → hold。
  ・只有 main_did 沒有 main_did_set_utc → ok，fill_utc＝True（由呼叫端補時間）。
  ・hold＝整輪不動作（寫一列 Actions、通知），不呼叫 disable()。

新寫（卡片：舊源無）。與卡片差異：record_main 多 now_utc 參數（main_did_set_utc 要寫時間，domain 不讀時鐘，
由呼叫端傳 serialize 格式的 UTC 字串）與可選的 existing（用來保證「之後只讀」）。
"""
from dataclasses import dataclass
from typing import Optional, Sequence

from ..common.decisions import LockDecision
from ..common.models import ValidationError, VillageLock

__all__ = ["decide_lock", "record_main", "GateDecision", "decide_gate", "hero_warning"]


def _valid_did(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def decide_lock(lock: Optional[VillageLock], active_did: Optional[int]) -> LockDecision:
    """核對村莊鎖。
    ・目前村未知（None 或不是 ≥1 的 int）→ skip（不記錄；不能把未知寫成主村）。
    ・鎖還沒記錄（lock 為 None 或 main_did 為 None）→ ok＋record＝True（第一次執行）。
    ・main_did 等於目前村 → ok。
    ・不符 → skip，reason 含兩個 did（寫「村莊跳過」；不 disable）。"""
    if not _valid_did(active_did):
        return LockDecision("skip", "目前村莊未知，本輪跳過")
    main = None if lock is None else lock.main_did
    if main is None:
        return LockDecision("ok", "主村尚未記錄，記錄目前村為主村", record=True)
    if main == active_did:
        return LockDecision("ok", "目前村是主村")
    return LockDecision("skip", f"目前村 {active_did} 不是主村 {main}，本輪跳過")


def record_main(active_did: int, now_utc: str, existing: Optional[VillageLock] = None) -> VillageLock:
    """建立「第一次記錄」的鎖。existing 已有 main_did 時原樣回傳（只讀，不覆蓋）。
    active_did 不是 ≥1 的 int、或 now_utc 不是非空字串 → ValidationError（不靜默用預設值）。"""
    if existing is not None and existing.main_did is not None:
        return existing
    if not _valid_did(active_did):
        raise ValidationError("VillageLock", "main_did", active_did, "type")
    if not isinstance(now_utc, str) or not now_utc.strip():
        raise ValidationError("VillageLock", "main_did_set_utc", now_utc, "type")
    return VillageLock(main_did=active_did, main_did_set_utc=now_utc.strip())


# ---------------------------------------------------------------- B1：帳號級輪首閘門
@dataclass(frozen=True)
class GateDecision:
    """kind：ok／hold。record＝True：要把 record_did 記成 main_did（單村第一次執行）。
    fill_utc＝True：main_did 已有、main_did_set_utc 空白，要由呼叫端補時間。"""
    kind: str
    reason: str
    record: bool = False
    record_did: Optional[int] = None
    fill_utc: bool = False


def decide_gate(lock: Optional[VillageLock], page_dids: Sequence[int], *, multi: bool,
                single_did: Optional[int] = None) -> GateDecision:
    """每輪開頭核對一次主村（見檔頭規則）。page_dids＝頁面村莊清單的 did（含群組內的村）。"""
    dids = [d for d in page_dids if _valid_did(d)]
    if not dids:
        return GateDecision("hold", "頁面村莊清單是空的或讀不到，本輪 hold")
    main = None if lock is None else lock.main_did
    stamp = None if lock is None else lock.main_did_set_utc
    if main is None:
        if multi:
            return GateDecision("hold", "多村模式需要先在 Config 填 main_did（不自動記錄），本輪 hold")
        if not _valid_did(single_did) or single_did not in dids:
            return GateDecision("hold", "單村模式無法確定要記錄的村，本輪 hold")
        return GateDecision("ok", "主村尚未記錄，記錄目前村為主村", record=True, record_did=single_did)
    if main not in dids:
        return GateDecision("hold", f"main_did {main} 不在頁面村莊清單，本輪 hold")
    if stamp is None:
        return GateDecision("ok", "main_did 已有、記錄時間空白，將補時間", fill_utc=True)
    return GateDecision("ok", "主村在頁面村莊清單內")


def hero_warning(hero_did: Optional[int], page_dids: Sequence[int]) -> Optional[str]:
    """hero_did 有填卻不在頁面村莊清單 → 警告字串（呼叫端 rc.warn；英雄綁定的 stage 之後跳過）。沒填或在清單內回 None。"""
    if hero_did is None:
        return None
    if hero_did in set(page_dids):
        return None
    return f"hero_did {hero_did} 不在頁面村莊清單，英雄綁定的 stage 將跳過"
