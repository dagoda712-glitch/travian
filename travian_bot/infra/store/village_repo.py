#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/infra/store/village_repo.py（if-06）
版本：v0.2.2（Villages 欄位不合法的錯誤訊息附上欄位字母與填法提示，不含儲存格的值）｜v0.2.1（追加新村列的名稱截到 60 字，符合 C6 name 上限）｜v0.2（B2：load_villages_detail 回傳「哪些欄位是空白」，merge_settings 才能做 列→Config→種族基準 的回退；新增 ensure_villages_tab（分頁不存在才建，已存在不動）、add_detected；load_villages 行為不變）｜v0.1（A4b-1）
用途：Villages 分頁（C6，一列一村）。load_villages／load_villages_detail（唯讀）、set_enabled（村級緊急停用）、
      ensure_villages_tab（建分頁＋表頭，不寫資料列）、add_detected（偵測到頁面上的新村，追加一列 enabled＝FALSE 待設定）。
      人工編輯的分頁：表頭不符只報錯、不覆寫。
依賴：if-04（gsheets）、cm-01（models）、cm-10（serialize）。
部署狀態：未部署（GA 前不 live）。

規則
  · 沒有 Villages 分頁、或只有表頭＝單村模式，load_villages 回 []。
  · 每列用 VillageSettingsRow.from_row 讀（空白欄位採 C6 預設），讀完再驗全表規則
    （did 不重複、最多 1 列 is_capital），任何不合法丟 VillageTableError（只含列號、欄位、規則，不含值）。
  · 全空白的列略過。
"""
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from ...common import serialize
from ...common.models import (VILLAGE_COLUMNS, ValidationError, VillageSettingsRow,
                              clip_text, validate_village_table)
from . import gsheets

VILLAGES_TAB = "Villages"
VILLAGES_HEADER = tuple(VILLAGE_COLUMNS)
NOTE_MAX = 200
NAME_MAX = 60                      # C6 VillageSettingsRow.name 上限（schema _str(60, 1)）
# C6 讀入時，空白會被 VillageSettingsRow.from_row 填成 C6 預設的欄位；merge_settings 要知道它們原本是不是空白
BLANK_TRACKED = ("enabled", "role", "is_capital", "queue_slots", "priority")
DETECTED_NOTE = "偵測到的新村，待設定（enabled＝FALSE）"


_HINTS = {
    "did": "要填 ≥ 1 的整數",
    "name": "不可空白、最多 60 字",
    "enabled": "只能填 TRUE 或 FALSE",
    "role": "只能填 capital／resource／military／other，或留空（依 is_capital 推得）",
    "is_capital": "只能填 TRUE 或 FALSE，或留空（空白＝FALSE）",
    "queue_slots": "只能填 1～3，或留空（空白＝依 Config 或種族基準）",
    "hide_mode": "只能填 off／dry／live，或留空（空白＝用 Config）",
    "guard_mode": "只能填 off／dry／live，或留空（空白＝用 Config）",
    "fill_mode": "只能填 off／dry／live，或留空（空白＝用 Config）",
    "priority": "只能填 1～999 的整數，或留空（空白＝100；數字小的村先處理）",
    "note": "最多 200 字",
}


def _row_hint(exc: Exception) -> str:
    """欄位不合法時的填法提示：欄位字母＋該欄的合法值。只用欄位名，不含儲存格的值（避免外洩）。"""
    field = getattr(exc, "field", None)
    if field in VILLAGES_HEADER:
        col = _col(VILLAGES_HEADER.index(field) + 1)
        hint = _HINTS.get(field)
        return f"｜{col} 欄 {field}" + (f" {hint}" if hint else "")
    return ""


class VillageTableError(ValueError):
    """Villages 分頁格式或內容不合法。訊息不含儲存格內容。"""


def _col(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _blank_row(row: Sequence[Any]) -> bool:
    return all(str(c).strip() == "" for c in row)


def _check_header(values: Sequence[Sequence[Any]]) -> None:
    head = tuple(str(c).strip() for c in values[0][:len(VILLAGES_HEADER)])
    if head != VILLAGES_HEADER:
        raise VillageTableError("Villages 表頭與 C6 不符（欄序固定：" + "、".join(VILLAGES_HEADER) + "）")


def load_villages_detail(sh: Any) -> Tuple[List[VillageSettingsRow], Dict[int, FrozenSet[str]]]:
    """讀 Villages → (列清單, {did: 空白的欄位集合})。空白集合只含 BLANK_TRACKED 裡原本是空白的欄位。
    沒有分頁或沒有資料列回 ([], {})（單村模式）。其餘規則同 load_villages。"""
    ws = gsheets.get_worksheet(sh, VILLAGES_TAB)
    if ws is None:
        return [], {}
    values = ws.get_all_values()
    if not values or _blank_row(values[0]):
        return [], {}
    _check_header(values)
    rows: List[VillageSettingsRow] = []
    blanks: Dict[int, FrozenSet[str]] = {}
    for i, cells in enumerate(values[1:], start=2):
        if _blank_row(cells):
            continue
        try:
            row = VillageSettingsRow.from_row(cells)
        except ValidationError as exc:
            raise VillageTableError(f"Villages 第 {i} 列不合法：{exc}{_row_hint(exc)}") from None
        rows.append(row)
        blanks[row.did] = frozenset(
            name for name in BLANK_TRACKED
            if len(cells) <= VILLAGES_HEADER.index(name) or str(cells[VILLAGES_HEADER.index(name)]).strip() == "")
    errors = validate_village_table(rows)
    if errors:
        raise VillageTableError(f"Villages 全表規則不合法：{errors[0]}")
    return rows, blanks


def load_villages(sh: Any) -> List[VillageSettingsRow]:
    """讀 Villages → list[VillageSettingsRow]。沒有分頁或沒有資料列回 []（單村模式）。"""
    return load_villages_detail(sh)[0]


def ensure_villages_tab(sh: Any) -> bool:
    """沒有 Villages 分頁才建立並寫表頭（不寫任何資料列，所以仍是單村模式）。回傳是否新建。
    分頁已存在就一律不動（人工編輯的分頁不覆寫；表頭不符由 load_villages_detail 報錯）。"""
    if gsheets.get_worksheet(sh, VILLAGES_TAB) is not None:
        return False
    ws, created = gsheets.ensure_worksheet(sh, VILLAGES_TAB, rows=100, cols=len(VILLAGES_HEADER))
    if created:
        gsheets.batch_write(ws, [list(VILLAGES_HEADER)], start="A1")
    return bool(created)


def add_detected(sh: Any, refs: Sequence[Any]) -> List[int]:
    """頁面上有、Villages 還沒有的村，各追加一列（did、名稱、enabled＝FALSE、其餘空白、note 註明待設定）。回傳新增的 did。

    只在 Villages 已經有資料列（多村模式）時才追加：單村模式（沒分頁、只有表頭）絕不新增列，
    否則一筆自動追加的列會讓帳號悄悄變成多村模式。重複執行不會重複新增。表頭不符丟 VillageTableError。
    """
    ws = gsheets.get_worksheet(sh, VILLAGES_TAB)
    if ws is None:
        return []
    values = ws.get_all_values()
    if not values or _blank_row(values[0]):
        return []
    _check_header(values)
    known = set()
    for cells in values[1:]:
        if _blank_row(cells):
            continue
        try:
            known.add(serialize.from_cell(cells[0] if cells else "", "int"))
        except serialize.SerializeError:
            continue
    if not known:
        return []                                   # 只有表頭＝單村模式
    new = [r for r in refs if r.did not in known]
    if not new:
        return []
    out = []
    for r in new:
        row = [""] * len(VILLAGES_HEADER)
        row[VILLAGES_HEADER.index("did")] = serialize.to_cell(r.did, "int")
        row[VILLAGES_HEADER.index("name")] = serialize.to_cell(serialize.redact(r.name or f"村{r.did}"), "str", NAME_MAX)
        row[VILLAGES_HEADER.index("enabled")] = serialize.to_cell(False, "bool")
        row[VILLAGES_HEADER.index("note")] = serialize.to_cell(DETECTED_NOTE, "str", NOTE_MAX)
        out.append(row)
    gsheets.batch_write(ws, out)
    return [r.did for r in new]


def set_enabled(sh: Any, did: int, enabled: bool, note: Optional[str] = None) -> bool:
    """把某村的 enabled 設成 TRUE／FALSE。note 有給時放在該列既有 note 的前面（以｜分隔，≤200 字，已遮蔽機密；超長時截掉的是舊 note）。

    回傳是否寫入；沒有 Villages 分頁（單村模式）或找不到該 did 回 False。表頭不符丟 VillageTableError。
    寫入失敗直接丟出。只改這一列的 enabled（與 note），不動別的欄位。
    """
    if isinstance(did, bool) or not isinstance(did, int) or did < 1:
        raise ValueError("did 需為 int ≥ 1")
    if not isinstance(enabled, bool):
        raise ValueError("enabled 需為 bool")
    ws = gsheets.get_worksheet(sh, VILLAGES_TAB)
    if ws is None:
        return False
    values = ws.get_all_values()
    if not values or _blank_row(values[0]):
        return False
    _check_header(values)
    c_enabled = VILLAGES_HEADER.index("enabled") + 1
    c_note = VILLAGES_HEADER.index("note") + 1
    for i, cells in enumerate(values[1:], start=2):
        try:
            if serialize.from_cell(cells[0] if cells else "", "int") != did:
                continue
        except serialize.SerializeError:
            continue
        gsheets.batch_write(ws, [[serialize.to_cell(enabled, "bool")]], start=f"{_col(c_enabled)}{i}")
        if note:
            old = str(cells[c_note - 1]).strip() if len(cells) >= c_note else ""
            text = serialize.redact(note)
            merged = f"{text}｜{old}" if old else text
            gsheets.batch_write(ws, [[clip_text(merged, NOTE_MAX)]], start=f"{_col(c_note)}{i}")
        return True
    return False
