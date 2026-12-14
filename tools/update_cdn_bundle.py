#!/usr/bin/env python3
"""更新本機 CDN JS bundle（assets/cdn/<版本>/js/...）。

遊戲換 gpack 版本後，GitHub Actions 的 IP 連不到 CDN（403），
session.py 改由本機檔案供應頁面 JS；版本對不上時 bot 會 hold。
這支腳本要在「能連到 CDN」的環境跑（自己的電腦），不要在 Actions 跑。

用法：
  1. 用瀏覽器登入遊戲，另存任一村莊頁的 HTML（或檢視原始碼存檔）。
  2. python tools/update_cdn_bundle.py saved_page.html
     腳本會抓出頁面引用的 gpack JS 網址，逐檔下載到
     travian_bot/assets/cdn/<版本>/js/...（與 session.py 的路徑一致）。
  3. 把新增的版本目錄 commit 進 repo，舊版本目錄可刪。
"""
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

_JS_RE = re.compile(r"https://cdn\.legends\.travian\.com/gpack/([0-9][0-9.]*)/(js/[^\"'?\s]+)")
_ROOT = Path(__file__).resolve().parent.parent / "travian_bot" / "assets" / "cdn"


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    html = Path(argv[1]).read_text(encoding="utf-8", errors="ignore")
    found = sorted(set(_JS_RE.findall(html)))
    if not found:
        print("頁面裡找不到 gpack JS 網址，請確認存的是登入後的村莊頁原始碼")
        return 1
    versions = sorted({v for v, _ in found})
    print(f"找到 {len(found)} 個 JS 檔，版本：{', '.join(versions)}")
    for ver, rel in found:
        url = f"https://cdn.legends.travian.com/gpack/{ver}/{rel}"
        dest = _ROOT / ver / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            print(f"下載失敗（HTTP {exc.code}）：{url}")
            print("這個環境也被 CDN 擋了。請改在自己的電腦（能正常開遊戲頁的網路）跑這支腳本。")
            return 1
        dest.write_bytes(body)
        print(f"  {rel} -> {dest}（{len(body)} bytes）")
    print("完成。把 travian_bot/assets/cdn/ 下新增的版本目錄 commit 進 repo。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
