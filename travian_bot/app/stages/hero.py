#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
travian_bot/app/stages/hero.py（ap-17）
版本：v0.5（B3：Actions 的 did 改取英雄村 hero_village_did（hero_did，沒填用 main_did；單村不變），與 prepare_account_stages 切回的村一致）｜v0.4.2（集結點判斷搬到 _util.has_rally_point，與 hide 共用）｜v0.4.1（集結點要等級 ≥ 1 才算有；施工中的 L0 不算）｜v0.4（沒有集結點時略過並寫 skipped，比照 hide.py v0.2）｜v0.3（click_adventure 傳 allow_hard）｜v0.2（hero_allowed 字串拆分修正）｜v0.1（A6a2）
用途：英雄冒險 stage（帳號級）：讀英雄 → domain.adventure 決策 → actions.hero_exec 點冒險 → 寫 Actions（動作「冒險」）。
依賴：ap-03、ap-06、dm-06、ac-05、if-07、cm-02。
部署狀態：未部署（GA 前不 live）。未實測。

來源：runner.py `run_hero_cycle`、`_hero_log`（✓）。卡片寫「沿用（純搬）」，實際要改的地方：
  1. 開關：舊 Config hero_adventure → hero_mode（off／dry／live，由 stage_base 處理）。
  2. 英雄狀態：ac-05 read_hero（冒險頁原始 HTML；HUD＋viewData）。舊版用 dorf1 HUD 的體力是因為渲染頁 title 常被清空，
     ac-05 取原始 HTML，不再有這個問題。讀到後更新 rc.hero。
  3. 冒險清單：不在家等一定 skip 的情況不抓；其餘才抓渲染頁（要 table.adventureList 的 icon／clickable）並用 ps-05 parse_adventures。
  4. 來襲數：dorf1（rc.get_page）的 incoming_attacks（目前村；舊版同）；dorf1 不是村莊頁（session 問題）→ 略過。
  5. 不再 sleep(2～6)：等待交給 GatewayLimits（ac-02 檔頭同）。
  6. skip 的寫法同舊版：status 50／9（去程／返回）安靜略過；其他 skip 寫一列 skipped（舊「未出發」）。
  7. 帳號級：did＝Config main_did；沒有就 skipped（寫不了 Actions）。
  8. （v0.4）沒有集結點（dorf2 沒有等級 ≥ 1 的 gid 16；v0.4.1：施工中的 L0 不算有）時不抓冒險清單、不點，
     回 ok 並寫一列 skipped「沒集結點」。原因：派兵與英雄冒險都需要集結點（使用者確認，建城文件 13.1）；
     沒集結點時按鈕可能 disabled（skipped）也可能被拒（failed，整輪 exit code 1），不如先擋。
     dorf2 取自 rc.get_page（observe 已抓過，不多請求）；dorf2 讀不到就照舊流程。
"""
from ...actions.hero_exec import ADVENTURES_PATH, click_adventure, read_hero
from ...common.models import StageResult
from ...common.modes import Mode
from ...common.schema import ParseError
from ...domain.adventure import AdventureSettings, decide_adventure
from ...infra.gateway import GatewayError
from ...parsers.hero import parse_adventures
from ...parsers.village import parse_dorf1
from ..run_context import RunContext
from ..stage_base import Stage, hero_village_did
from . import _util as U

__all__ = ["STAGE", "precondition", "run"]

_STATUS_GOING, _STATUS_RETURNING, _STATUS_HOME = 50, 9, 100


def precondition(rc: RunContext, vc, snap) -> bool:
    return True


def _parse_allowed(raw) -> frozenset:
    """hero_allowed 可能是 list/tuple/set，也可能是設定表來的逗號字串（"normal,hard"）。
    字串直接丟 frozenset 會被拆成單一字元，所以先用逗號切開、去空白、轉小寫。"""
    if not raw:
        return frozenset({"normal"})
    if isinstance(raw, str):
        raw = raw.split(",")
    items = [str(x).strip().lower() for x in raw if str(x).strip()]
    return frozenset(items) or frozenset({"normal"})


def _settings(cfg) -> AdventureSettings:
    return AdventureSettings(min_health=int(cfg.get("hero_min_health", 45)),
                             hard_min_health=int(cfg.get("hero_hard_min_health", 60)),
                             allowed=_parse_allowed(cfg.get("hero_allowed")),
                             skip_on_incoming=bool(cfg.get("hero_skip_on_incoming", False)))


def run(rc: RunContext, vc, snap, mode: Mode) -> StageResult:
    did = hero_village_did(rc)                 # v0.5：英雄村（hero_did，沒填用 main_did）
    if did is None:
        return StageResult(status="skipped", note="main_did 未鎖定，英雄冒險不跑")
    gw, settings = rc.gateway, _settings(rc.cfg)

    d1_html = rc.get_page("dorf1.php")
    if not rc.session.is_village_html(d1_html):
        return StageResult(status="skipped", note="dorf1 不是村莊頁（session 問題由建城流程處理）")
    incoming = parse_dorf1(d1_html).incoming_attacks

    try:
        hero = read_hero(gw)
    except (GatewayError, ParseError) as e:
        rc.io.notify(f"英雄流程出錯（不影響建城）: {e!r}")
        row = U.make_row(rc, did, U.ACTION_HERO, mode, "failed", f"讀取英雄狀態失敗｜{e!r}")
        return StageResult(status="failed", actions=[row], note=f"讀取英雄失敗：{type(e).__name__}")
    rc.hero = hero

    # 一定 skip 的情況不抓冒險頁（和 decide_adventure 的前幾條一致）
    quick_skip = (hero.status not in (None, _STATUS_HOME) or hero.at_home is not True
                  or hero.adventure_no is not None or hero.arrival_in_s is not None)
    if quick_skip:
        dec = decide_adventure(hero, (), settings, incoming)
        if hero.status in (_STATUS_GOING, _STATUS_RETURNING):
            return StageResult(status="ok", note=f"略過：{dec.reason}")      # 去程／返回中：正常等待，不寫列
        row = U.make_row(rc, did, U.ACTION_HERO, mode, "skipped", dec.reason)
        return StageResult(status="ok", actions=[row])

    if U.has_rally_point(rc) is False:
        return StageResult(status="ok", actions=[U.make_row(rc, did, U.ACTION_HERO, mode, "skipped",
                                                            "沒集結點（39 號位是空地，或集結點還在施工、等級 0），英雄不能冒險")])

    try:
        advs = parse_adventures(rc.get_page(ADVENTURES_PATH, raw_if=lambda h: True))  # raw HTML 的 viewData JSON 即可，不等表格渲染
    except (GatewayError, ParseError) as e:
        rc.io.notify(f"英雄冒險略過：{e!r}")
        row = U.make_row(rc, did, U.ACTION_HERO, mode, "failed", f"讀取冒險清單失敗｜{e!r}")
        return StageResult(status="failed", actions=[row], note=f"讀取冒險清單失敗：{type(e).__name__}")

    dec = decide_adventure(hero, advs, settings, incoming)
    if not dec.act:
        return StageResult(status="ok", actions=[U.make_row(rc, did, U.ACTION_HERO, mode, "skipped", dec.reason)])

    adv = next(a for a in advs if a.number == dec.adv_id)
    health = hero.health_pct
    allow_hard = ("hard" in settings.allowed) and health is not None and health > settings.hard_min_health
    res = click_adventure(gw, adv, mode, allow_hard=allow_hard)
    what = f"{dec.reason}（體力 {hero.health_pct}%，來襲 {incoming}）"
    if res.result == "ok":
        rc.io.notify(f"英雄已出發：{what}")
    elif res.result == "failed":
        rc.io.notify(f"英雄冒險沒有確認成功（不重試）：{res.detail}")
    row = U.make_row(rc, did, U.ACTION_HERO, mode, res.result, f"{what}｜{res.detail}")
    return StageResult(status="failed" if res.result == "failed" else "ok", actions=[row],
                       note=res.detail if res.result == "failed" else "")


STAGE = Stage(name="hero", scope="account", mode_key="hero", order=60, precondition=precondition, run=run)
