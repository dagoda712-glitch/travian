#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/actions/hide_exec.py（ac-06）
版本：v0.2.1（只改 send_reinforce 的 docstring：own_villages 現在是全部自己的村，邏輯沒變）｜v0.2.0（新增 send_reinforce／confirm_ok_reinforce：增援自己占領的固定綠洲，eventType 5，兵留在綠洲、不返回；confirm_matches 加 event_type 參數，預設仍是搶奪）｜v0.1.3（A5b；v0.1.3：POST 網址改 building?id=16&tt=2；第一步失敗診斷改抓真正的錯誤文字／轉址資訊）｜v0.1.2（近期佔領檢查改為可選，預設關閉；第一步失敗時附診斷）
用途：send_troops(gw, did, decision, mode, *, map_half, …) → ExecResult：照 domain 的 HideDecision 派兵躲避（搶奪空綠洲）。
      兩步驟＋確認頁核對＋送出後重讀概況確認。另有純函式 confirm_matches、confirm_ok、recent_occupy（舊 hide_troops 的核對邏輯）。
依賴：if-02（Gateway）、ps-06（parse_overview、parse_send_confirm）、cm-02（HideDecision、ExecResult）、cm-04（Mode）、
      cm-07（geo.map_id）、cm-09（SendConfirm、TileSafety）、cm-11（ParseError）。
      不 import ac-07：綠洲即時驗證由 stage（ap-15）以參數 verify 注入（actions 同層互不依賴，卡片 ac-06 沒有列 ac-07）；
      cm-04（Mode，型別；判斷用字串，同 hero_exec）。卡片列的 cm-05 在 v0.1 沒有 import（建議從卡片移除）。
部署狀態：未部署（GA 前不 live；✗ 未對真實遊戲跑過，只用假 Gateway＋S17d 實機確認頁離線核對）。

來源：舊 hide_troops.py v0.5 的 run_once／_open_confirm／_live_safe／confirm_matches／confirm_ok（✓ 已讀）。**重新規劃**（§5.1 b、e 不成立）：
  1. 舊流程全程用 Playwright page（goto／fill／click／wait_for_url）；Gateway 沒有 fill，且 HTTP 回應不會載進瀏覽器，
     所以**三步全走 gw.request（HTTP POST）**，不動 if-02：
       第一步 POST /build.php?gid=16&tt=2（欄位 troop[tN]、villagename、x、y、eventType、ok；✓ Asia 8 第一步表單：無 hidden、無 token）
       → 回應即確認頁（form#troopSendForm，ps-06 解析）
       第三步 POST 同網址，欄位＝確認頁 form 的 hidden 欄位（✓ S17d 確認頁；checksum 本來由按鈕 onclick 填進欄位再 submit）。
     第三步的欄位由 SendConfirm 重建（action＝troopsSend/<villageId>/<epoch－trip_s>、redeployHero 恆空）；離線對 S17d 逐欄比對一致（見交接）。
  2. 決策不在這裡：候選、順序、units、scope、full 都來自 HideDecision（A3c）；本層不算來襲、不選綠洲、不等歸來（等待由 ap-15 睡）。
  3. 舊 confirm_matches 的「標題含掠奪」中文字面核對不搬：類型只認 SendConfirm.event_type＝4；多核對 village_did＝did、
     scout／catapult 目標為空；兵種鍵 u1～u10／hero（舊 t1～t11），hero 必須是 0。
  4. 時間一律 epoch 秒：confirm_ok 的頁面時間＝SendConfirm.epoch－trip_s（舊 info["epoch"]）；現在＝頁面時間＋send_delay_s（舊 clicks_s＝45，
     為瀏覽器點擊耗時；HTTP 沒有這段，保留預設 45 當保守餘量，可調）。
  5. 近期佔領判斷（舊 oasis_check.recent_occupy_warning）放在這裡（A3c 留給 ap-16／ac-07；ac-07 只回事實）：
     TileSafety.occupy_events 含「今天／昨天／分鐘／小時」字樣 → 該候選不派。✗ 只有 zh-TW 樣本（S15a 實有「昨天, 15:39」）。
     **v0.1.1**：此檢查改為參數 check_recent_occupy，預設 False（只看即時驗證 safe＝未佔領且動物為 0）；
     原因：舊規則等於「近 48 小時內有任何佔領事件就不派」，實測（2026-11-22）把候選全擋、躲兵一直 skipped。要恢復舊行為傳 True。
     被擋時的 detail 會附命中的事件原文（前 30 字），方便診斷。
  6. 不重試：確認頁之前的任何失敗只回報該候選並換下一個（沒有送出）；第三步 POST 之後一律以重讀概況為準，重讀失敗標「結果不明」。
v0.1.3 修正：718.7 的表單 action 是 /building?id=16&tt=2；舊路徑 build.php?gid=16&tt=2 若被轉址，POST 會變 GET、body 遺失，
  回來的是空白第一步表單（log：「不是送兵確認頁（沒有 troopSendForm）」）。SEND_PATH／OVERVIEW_PATH 改用新路徑。
  舊診斷 err='error' in 頁面文字 恆為真（每頁都有 errorDialog 腳本），改為擷取頁面上真正的錯誤元素文字、最終網址、轉址次數、回填座標。
v0.2.0（增援固定綠洲；與 send_troops 的差異）
  1. 目標是使用者自己占領的綠洲（Config hide_reinforce_x／y），不是空綠洲：即時驗證沿用 verify（oasis_exec.verify_oasis），但判斷改成
     「已佔領（occupied）且 owner_village 在 own_villages 內」；TileSafety.safe 對已佔領格恆為 False，不能用。不是自己的 → failed（設定錯誤，不換候選）。
  2. eventType 5（增援）。✓ 派兵頁 718.7 的 radio：5 增援、3 攻擊正常、4 攻擊搶奪；SendConfirm.event_type 已認 3／4／5（parsed.py 註解有增援確認頁樣本）。
  3. 兵留在綠洲，沒有「返回」：confirm_ok_reinforce 只核對送出時間早於第一波（scope[0]），不看返回時間與 margin。
  4. 送出後重讀概況，找 link_did＝目標 map id 的 out* 移動（不含 outHero）；✗ 增援的 class 很可能是 outSupply（概況樣本有見過 outSupply，
     但沒有標明是增援）。找不到 → failed「請人工確認（不重試）」，與搶奪相同的保守做法。
  5. **不撤回**：停在綠洲的兵不在 RallyOverview.movements（無種類 class），units_away 固定 None（D1 才擴充），這版只送不撤，撤回要手動。
安全：英雄永遠不帶；checksum 是 token，只存在於記憶體中的 POST 本文，不進 detail／例外訊息。
"""
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from ..common.decisions import ExecResult, HideCandidate, HideDecision
from ..common.geo import map_id as geo_map_id
from ..common.modes import Mode
from ..common.parsed import SendConfirm, TileSafety
from ..common.schema import ParseError
from ..infra.gateway import Gateway
from ..parsers.rally import parse_overview, parse_send_confirm

__all__ = ["SEND_PATH", "OVERVIEW_PATH", "RECENT_MARKERS", "confirm_matches", "confirm_ok", "confirm_ok_reinforce", "recent_occupy",
           "send_troops", "send_reinforce"]

SEND_PATH = "building?id=16&tt=2"            # v0.1.3：718.7 第一步表單 action（舊 build.php?gid=16&tt=2 可能被轉址而丟掉 POST body）
OVERVIEW_PATH = "building?id=16&tt=1"
RECENT_MARKERS = ("今天", "昨天", "分鐘", "小時")      # 舊 recent_occupy_warning；✗ 只見 zh-TW
_FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded"}
_UNIT_KEYS = tuple(f"u{i}" for i in range(1, 11))
_EVENT_RAID = 4                                          # ✓ SendConfirm.event_type：搶奪
_EVENT_REINFORCE = 5                                     # ✓ 增援（派兵頁 718.7 radio value＝5）
_EVENT_NAMES = {_EVENT_RAID: "搶奪", _EVENT_REINFORCE: "增援"}


def _mode_value(mode: Any) -> str:
    v = str(getattr(mode, "value", mode)).strip().lower()
    return v if v in ("off", "dry", "live") else "off"


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# ---------------------------------------------------------------- 純函式：核對
def recent_occupy(events: Iterable[str], markers: Sequence[str] = RECENT_MARKERS) -> bool:
    """附近有最近的佔領事件（相對時間字樣）→ True。"""
    return any(any(k in e for k in markers) for e in events)


def confirm_matches(info: SendConfirm, units: Dict[str, int], pos: Sequence[int], did: int,
                    event_type: int = _EVENT_RAID) -> Tuple[bool, str]:
    """按確認前的核對：兵力、目標、類型、出發村都要和預期一致，英雄必須是 0。回傳 (ok, 說明)。
    units：預期派出的 {'u1': n, …}（不含英雄）；pos：預期目標 (x, y)；did：預期出發村；event_type：預期類型（預設搶奪 4；增援 5）。"""
    name = _EVENT_NAMES.get(event_type, str(event_type))
    if not info.has_confirm:
        return False, "確認頁沒有確認鈕"
    if info.village_did != did:
        return False, f"出發村不符：確認頁 {info.village_did}、預期 {did}"
    if info.units.get("hero") != 0:
        return False, "確認頁的英雄欄不是 0（英雄永遠不帶）"
    for k in _UNIT_KEYS:
        want = units.get(k, 0)
        if info.units.get(k) != want:
            return False, f"兵力不符：{k} 確認頁 {info.units.get(k)}、預期 {want}"
    if info.event_type != event_type:
        return False, f"類型不是{name}（eventType={info.event_type}）"
    if (info.x, info.y) != (pos[0], pos[1]):
        return False, f"目標不符：確認頁 ({info.x}|{info.y})、預期 ({pos[0]}|{pos[1]})"
    if info.scout_target or info.catapult_target1 or info.catapult_target2:
        return False, f"確認頁有偵察／投石目標（{name}不該有）"
    return True, "ok"


def confirm_ok(info: SendConfirm, scope: Sequence[int], *, margin: int = 30,
               send_delay_s: int = 45) -> Tuple[bool, int, str]:
    """以確認頁的單程秒數做最後核對。頁面時間＝epoch－trip_s；送出時間＝頁面時間＋send_delay_s。
    ① 送出時間要在範圍內第一波之前；② 返回時間（送出＋2×單程）要晚於第一波（至少撐過第一波）。
    回傳 (ok, 撐過幾波, 說明)。是否撐過全部由呼叫端比較。"""
    if info.trip_s <= 0 or not scope:
        return False, 0, "單程秒數或來襲範圍不合法"
    send = (info.epoch - info.trip_s) + send_delay_s
    back = send + 2 * info.trip_s
    arrivals = sorted(scope)
    if send >= arrivals[0]:
        return False, 0, "來不及：送出時第一波已到"
    n = sum(1 for a in arrivals if send < a < back - margin)
    if not (send < arrivals[0] < back - margin):
        return False, n, "返回前第一波就到了"
    return True, n, f"單程 {info.trip_s}s、返回 epoch {back}、撐過 {n}/{len(arrivals)} 波"


def confirm_ok_reinforce(info: SendConfirm, scope: Sequence[int], *, send_delay_s: int = 45) -> Tuple[bool, int, str]:
    """增援（兵留在綠洲、不返回）的最後核對：送出時間（頁面時間＋send_delay_s）要早於範圍內第一波。
    之後每一波來襲本村都沒有這批兵，所以「撐過」＝scope 全部；單程只供記錄。回傳 (ok, 撐過幾波, 說明)。"""
    if info.trip_s <= 0 or not scope:
        return False, 0, "單程秒數或來襲範圍不合法"
    send = (info.epoch - info.trip_s) + send_delay_s
    arrivals = sorted(scope)
    if send >= arrivals[0]:
        return False, 0, "來不及：送出時第一波已到"
    return True, len(arrivals), f"單程 {info.trip_s}s、兵留在綠洲不返回、本村撐過 {len(arrivals)}/{len(arrivals)} 波"


# ---------------------------------------------------------------- 表單
def _step1_body(units: Dict[str, int], pos: Sequence[int], event_type: int = _EVENT_RAID) -> str:
    fields: List[Tuple[str, str]] = [(f"troop[t{k[1:]}]", str(n)) for k, n in units.items()]   # u3 → t3（舊鍵 t1～t10）
    fields += [("villagename", ""), ("x", str(pos[0])), ("y", str(pos[1])),
               ("eventType", str(event_type)), ("ok", "ok")]
    return urlencode(fields)


def _step3_body(info: SendConfirm) -> str:
    """確認頁 form#troopSendForm 的 hidden 欄位（✓ S17d 逐欄對照；順序同頁面）。"""
    page_ts = info.epoch - info.trip_s
    fields: List[Tuple[str, str]] = [
        ("action", f"troopsSend/{info.village_did}/{page_ts}"),
        ("eventType", str(info.event_type)),
        ("villagename", info.villagename or ""),
        ("x", str(info.x)), ("y", str(info.y)),
        ("redeployHero", ""),
        ("checksum", info.checksum),
    ]
    for i, k in enumerate(_UNIT_KEYS + ("hero",), start=1):
        fields.append((f"troops[0][t{i}]", str(info.units[k])))
    fields += [("troops[0][scoutTarget]", info.scout_target or ""),
               ("troops[0][catapultTarget1]", info.catapult_target1 or ""),
               ("troops[0][catapultTarget2]", info.catapult_target2 or ""),
               ("troops[0][villageId]", str(info.village_did))]
    return urlencode(fields)


def _diagnose(r1: Any, sent_xy: Sequence[int]) -> str:
    """第一步失敗的診斷（不含 token）：長度、確認頁特徵、最終網址、轉址次數、頁面上真正的錯誤文字、表單回填座標。"""
    if r1 is None:
        return ""
    t = getattr(r1, "text", "") or ""
    hist = getattr(r1, "history", None)
    out = (f"｜status={getattr(r1, 'status', '?')} len={len(t)} form={'troopSendForm' in t}"
           f" btn={'confirmSendTroops' in t} url={str(getattr(r1, 'url', '?'))[-40:]}"
           f" redirects={len(hist) if hist is not None else '?'}")
    try:
        soup = BeautifulSoup(t, "html.parser")
        msgs = []
        for el in soup.select('[class*="error"], [class*="Error"], .alert, .message'):
            tx = " ".join(el.get_text(" ", strip=True).split())[:60]
            if tx and tx not in msgs:
                msgs.append(tx)
        x_el, y_el = soup.select_one("input#xCoordInput"), soup.select_one("input#yCoordInput")
        echo = f"{x_el.get('value') if x_el else None}|{y_el.get('value') if y_el else None}"
        out += f" msgs={msgs[:3]} echo_xy={echo}(送出 {sent_xy[0]}|{sent_xy[1]})"
    except Exception as e:  # 診斷不能害主流程
        out += f" diag_err={type(e).__name__}"
    return out


# ---------------------------------------------------------------- 決策檢查
def _units_of(decision: HideDecision) -> Optional[Dict[str, int]]:
    units: Dict[str, int] = {}
    for item in decision.units:
        if not (isinstance(item, tuple) and len(item) == 2):
            return None
        k, n = item
        if k not in _UNIT_KEYS or not _is_int(n) or n < 1 or k in units:
            return None                                  # 不收英雄、未知鍵、非正數量、重複鍵
        units[k] = n
    return units or None


def _cand_map_id(c: HideCandidate, map_half: int) -> int:
    mid = geo_map_id(c.x, c.y, map_half)
    if c.map_id is not None and c.map_id != mid:
        raise ValueError("候選的 map_id 與座標不符")
    return mid


def _short(parts: List[str], limit: int = 280) -> str:
    s = "；".join(parts)
    return s if len(s) <= limit else s[:limit - 1] + "…"


# ---------------------------------------------------------------- 主流程
def send_troops(gw: Gateway, did: int, decision: HideDecision, mode: Mode, *, map_half: int,
                verify: Callable[[Gateway, HideCandidate], TileSafety],
                max_confirm: int = 4, max_checks: int = 12, margin: int = 30, send_delay_s: int = 45,
                check_recent_occupy: bool = False) -> ExecResult:
    """依 decision 派兵。off→skipped；dry 走到確認頁核對後不送出；live 核對通過才送出，並重讀概況確認。
    check_recent_occupy：True＝沿用舊規則（occupy_events 有相對時間字樣就不派）；預設 False，只看即時驗證 safe。
    max_confirm：最多開幾次確認頁（第一步 POST）；max_checks：最多即時驗證幾個綠洲（便宜，不吃確認頁額度）。
    verify(gw, 候選)→TileSafety：綠洲即時驗證，由 stage 傳入（例：functools.partial(oasis_exec.verify_oasis, map_half=…) 包成兩參數）。
    驗證、第一步、重讀概況的 GatewayError／ParseError／RuntimeError（含 OasisExecError）／ValueError 都轉成回報，不重試。"""
    m = _mode_value(mode)
    if m == "off":
        return ExecResult("skipped", "mode=off，不動作", 0, None)
    n0 = gw.request_count()

    def res(result: str, detail: str, verified: Optional[bool] = None) -> ExecResult:
        return ExecResult(result, _short([detail]), gw.request_count() - n0, verified)

    if not decision.act or decision.kind != "go" or not decision.candidates:
        return res("skipped", f"決策不是派兵（kind={decision.kind or '空'}）")
    if not _is_int(did) or did < 1 or not _is_int(map_half) or map_half < 1:
        return res("failed", "did 或 map_half 不合法，不送出")
    units = _units_of(decision)
    scope = tuple(decision.scope)
    if units is None or not scope or not all(_is_int(a) for a in scope):
        return res("failed", "決策的 units／scope 不合法（要有正數量的 u1～u10、不含英雄，且 scope 非空），不送出")
    full_n = len(scope)

    tried: List[str] = []
    checks = confirms = 0
    for cand in decision.candidates:
        if checks >= max_checks or confirms >= max_confirm:
            break
        tag = f"({cand.x}|{cand.y})"
        try:
            mid = _cand_map_id(cand, map_half)
        except ValueError as e:
            tried.append(f"{tag} {e}")
            continue
        # ① 即時驗證綠洲
        checks += 1
        try:
            info = verify(gw, cand)
        except (RuntimeError, ParseError, ValueError) as e:       # GatewayError／OasisExecError 都是 RuntimeError
            tried.append(f"{tag} 驗證失敗：{type(e).__name__}")
            continue
        if not info.safe:
            tried.append(f"{tag} 即時驗證不通過（有動物／被佔領／動物未知）")
            continue
        if check_recent_occupy and recent_occupy(info.occupy_events):
            hit = next((e for e in info.occupy_events if any(k in e for k in RECENT_MARKERS)), "")
            tried.append(f"{tag} 附近剛有佔領事件：{hit[:30]}")
            continue
        # ② 第一步：POST 派兵表單 → 確認頁（還沒送出；離開確認頁＝不出兵 ✓）
        confirms += 1
        r1 = None
        try:
            r1 = gw.request("POST", SEND_PATH, headers=_FORM_HEADERS, data=_step1_body(units, (cand.x, cand.y)))
            if not r1.ok:
                tried.append(f"{tag} 第一步 HTTP {r1.status}")
                continue
            conf = parse_send_confirm(r1.text)
        except (RuntimeError, ParseError) as e:
            diag = _diagnose(r1, (cand.x, cand.y))
            tried.append(f"{tag} 第一步失敗：{type(e).__name__}：{str(e)[:60]}{diag}")
            continue
        same, why = confirm_matches(conf, units, (cand.x, cand.y), did)
        if not same:
            tried.append(f"{tag} 確認頁核對不符：{why}")
            continue
        good, n, msg = confirm_ok(conf, scope, margin=margin, send_delay_s=send_delay_s)
        if not good or (decision.full and n < full_n):
            tried.append(f"{tag} {msg if not good else f'只撐過 {n}/{full_n} 波，換下一個'}")
            continue
        if m == "dry":
            return res("dry", f"確認頁核對通過，未送出：{tag} {msg}")
        # ③ 第三步：送出（不重試）→ 以重讀概況為準
        post_err = ""
        try:
            r3 = gw.request("POST", SEND_PATH, headers=_FORM_HEADERS, data=_step3_body(conf))
            if not r3.ok:
                post_err = f"送出回應 HTTP {r3.status}"
        except RuntimeError as e:
            post_err = f"送出時出錯（可能已送達）：{e}"
        try:
            ov = parse_overview(gw.get(OVERVIEW_PATH, raw=True))
        except (RuntimeError, ParseError) as e:
            return res("failed", f"{tag} 已嘗試送出，但重讀概況失敗，結果不明，請人工確認（不重試）：{type(e).__name__}"
                       + (f"；{post_err}" if post_err else ""))
        sent = [mv for mv in ov.movements if "outRaid" in mv.kinds and mv.link_did == mid]
        if sent:
            back = (conf.epoch - conf.trip_s) + 2 * conf.trip_s
            return res("ok", f"已送出 {tag} map {mid}，約 epoch {back} 返回（撐過 {n}/{full_n} 波）", True)
        return res("failed", f"{tag} 送出後概況沒看到出擊，請人工確認（不重試）" + (f"；{post_err}" if post_err else ""), False)

    return res("skipped", "候選全部未通過，沒有派兵：" + (_short(tried[:4], 200) if tried else "沒有可試的候選"))


# ---------------------------------------------------------------- 增援固定綠洲（v0.2.0）
def send_reinforce(gw: Gateway, did: int, decision: HideDecision, mode: Mode, *, map_half: int,
                   verify: Callable[[Gateway, HideCandidate], TileSafety], own_villages: Sequence[Sequence[int]],
                   send_delay_s: int = 45) -> ExecResult:
    """依 decision（kind＝go，chosen＝固定綠洲）把 decision.units 增援到自己占領的綠洲。off→skipped；dry 走到確認頁核對後不送出；
    live 核對通過才送出，並重讀概況確認。不換候選、不重試（目標是固定的）。
    own_villages：自己所有村莊的座標（(x, y)；hide.py v0.5 起由側欄村莊列表取得，讀不到時只有家）；綠洲的佔領者村莊必須在其中，否則 failed（設定的座標不是自己的綠洲）。"""
    m = _mode_value(mode)
    if m == "off":
        return ExecResult("skipped", "mode=off，不動作", 0, None)
    n0 = gw.request_count()

    def res(result: str, detail: str, verified: Optional[bool] = None) -> ExecResult:
        return ExecResult(result, _short([detail]), gw.request_count() - n0, verified)

    cand = decision.chosen
    if not decision.act or decision.kind != "go" or cand is None:
        return res("skipped", f"決策不是派兵（kind={decision.kind or '空'}）")
    if not _is_int(did) or did < 1 or not _is_int(map_half) or map_half < 1:
        return res("failed", "did 或 map_half 不合法，不送出")
    units = _units_of(decision)
    scope = tuple(decision.scope)
    if units is None or not scope or not all(_is_int(a) for a in scope):
        return res("failed", "決策的 units／scope 不合法（要有正數量的 u1～u10、不含英雄，且 scope 非空），不送出")
    own = {(int(v[0]), int(v[1])) for v in own_villages}
    tag = f"({cand.x}|{cand.y})"
    try:
        mid = _cand_map_id(cand, map_half)
    except ValueError as e:
        return res("failed", f"{tag} {e}")

    # ① 即時驗證：已佔領、而且是自己的
    try:
        info = verify(gw, cand)
    except (RuntimeError, ParseError, ValueError) as e:
        return res("failed", f"{tag} 驗證失敗：{type(e).__name__}，不送出")
    if not info.occupied or info.owner_village is None or tuple(info.owner_village) not in own:
        return res("failed", f"{tag} 不是自己占領的綠洲（未佔領或佔領者不是自己的村），不送出，請檢查 hide_reinforce_x／y")

    # ② 第一步：POST 派兵表單（eventType 5）→ 確認頁（還沒送出）
    r1 = None
    try:
        r1 = gw.request("POST", SEND_PATH, headers=_FORM_HEADERS,
                        data=_step1_body(units, (cand.x, cand.y), _EVENT_REINFORCE))
        if not r1.ok:
            return res("failed", f"{tag} 第一步 HTTP {r1.status}")
        conf = parse_send_confirm(r1.text)
    except (RuntimeError, ParseError) as e:
        return res("failed", f"{tag} 第一步失敗：{type(e).__name__}：{str(e)[:60]}{_diagnose(r1, (cand.x, cand.y))}")
    same, why = confirm_matches(conf, units, (cand.x, cand.y), did, _EVENT_REINFORCE)
    if not same:
        return res("failed", f"{tag} 確認頁核對不符：{why}")
    good, n, msg = confirm_ok_reinforce(conf, scope, send_delay_s=send_delay_s)
    if not good:
        return res("skipped", f"{tag} {msg}")
    if m == "dry":
        return res("dry", f"確認頁核對通過，未送出：{tag} {msg}")

    # ③ 第三步：送出（不重試）→ 以重讀概況為準
    post_err = ""
    try:
        r3 = gw.request("POST", SEND_PATH, headers=_FORM_HEADERS, data=_step3_body(conf))
        if not r3.ok:
            post_err = f"送出回應 HTTP {r3.status}"
    except RuntimeError as e:
        post_err = f"送出時出錯（可能已送達）：{e}"
    try:
        ov = parse_overview(gw.get(OVERVIEW_PATH, raw=True))
    except (RuntimeError, ParseError) as e:
        return res("failed", f"{tag} 已嘗試送出，但重讀概況失敗，結果不明，請人工確認（不重試）：{type(e).__name__}"
                   + (f"；{post_err}" if post_err else ""))
    sent = [mv for mv in ov.movements
            if mv.link_did == mid and any(k.startswith("out") and k != "outHero" for k in mv.kinds)]
    if sent:
        return res("ok", f"已送出增援 {tag} map {mid}，單程 {conf.trip_s}s；兵留在綠洲，不會自動撤回（撐過 {n}/{len(scope)} 波）", True)
    return res("failed", f"{tag} 送出後概況沒看到增援出兵，請人工確認（不重試）" + (f"；{post_err}" if post_err else ""), False)
