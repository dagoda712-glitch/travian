#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/actions/village_switch.py（ac-01）
版本：v0.3（新增 switch_active：送切村請求並回傳回應頁面的目前村，讓呼叫端不必再多抓一次 dorf1 核對；switch_to 改用它）｜v0.2（B1：switch_to 實際切村；新增 read_active）｜v0.1（A5b；B1 才實際切村）
用途：read_active(gw, map_half=None) → did｜None；switch_to(gw, did, *, map_half=None, active_did=None) → ExecResult；
      assert_active(gw, did, *, map_half=None) → bool。
依賴：if-02（Gateway，v0.3 起 get 支援 did）、ps-02（parse_active_village）、cm-03（PATH_DORF1）、cm-02（ExecResult）。
部署狀態：未部署（GA 前不 live）。

來源：無（新寫，§4.2 卡片）。
  read_active：抓 dorf1 原始 HTML（純 HTTP，不渲染），用 parse_active_village 讀目前選中的村。讀不到、兩處來源不一致回 None。
    抓頁失敗（GatewayError）不吞掉、往上丟。
  switch_to（v0.2）：
    ・active_did 等於 did → 已經在目標村，不送請求，回 skipped。
    ・否則 GET dorf1.php?newdid=<did>（純 HTTP；切村是伺服器端狀態，渲染與否都一樣），用回傳的頁面核對目前村：
      符合回 ok、不符回 failed（不猜）。
    ・active_did 不給（None）＝不知道目前在哪一村，一律送切村請求。
    ・切村請求失敗（GatewayError）往上丟，不當成「不符」。
    ・切村會改變伺服器端狀態：bot 與人共用 session 時，手動切村會被切走（已知限制，見文件七）。
  assert_active：抓 dorf1 原始 HTML，目前選中的村是否為 did。抓頁失敗丟 GatewayError（不當成不符）。
"""
from typing import Optional

from ..common.constants import PATH_DORF1
from ..common.decisions import ExecResult
from ..infra.gateway import Gateway
from ..parsers.village_list import parse_active_village

__all__ = ["read_active", "switch_active", "switch_to", "assert_active"]


def _check_did(did) -> None:
    if isinstance(did, bool) or not isinstance(did, int) or did < 1:
        raise ValueError("did 需為 int ≥ 1")


def read_active(gw: Gateway, map_half=None) -> Optional[int]:
    """目前選中的村莊 did；讀不到或兩處來源不一致回 None。抓頁失敗丟 GatewayError。"""
    html = gw.get(PATH_DORF1, raw=True)
    return parse_active_village(html, map_half)


def switch_active(gw: Gateway, did: int, *, map_half=None) -> Optional[int]:
    """送切村請求（GET dorf1.php?newdid=<did>，純 HTTP），回傳回應頁面顯示的目前村；讀不到或兩處來源不一致回 None。
    不做「已在目標村」的短路（要短路用 switch_to 的 active_did）。切村請求失敗（GatewayError）往上丟。"""
    _check_did(did)
    html = gw.get(PATH_DORF1, raw=True, did=did)
    return parse_active_village(html, map_half)


def switch_to(gw: Gateway, did: int, *, map_half=None, active_did: Optional[int] = None) -> ExecResult:
    """把伺服器端的目前村切到 did（見檔頭）。"""
    _check_did(did)
    if active_did is not None and active_did == did:
        return ExecResult("skipped", f"已在村 {did}，不切村", 0, None)
    now = switch_active(gw, did, map_half=map_half)
    if now == did:
        return ExecResult("ok", f"已切到村 {did}", 1, None)
    return ExecResult("failed", f"切村後目前村莊不是 {did}", 1, None)


def assert_active(gw: Gateway, did: int, *, map_half=None) -> bool:
    """目前選中的村莊是否為 did。抓頁失敗丟 GatewayError（不當成不符）。"""
    _check_did(did)
    return read_active(gw, map_half) == did
