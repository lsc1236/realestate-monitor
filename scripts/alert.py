"""오늘의 실거래 일지를 텔레그램으로 보냄 (docs/data.json 기준).

  python3 scripts/alert.py          # 보내기
  python3 scripts/alert.py --dry    # 보내지 않고 화면에만 출력
"""
import json
import os
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DOCS, load_env  # noqa: E402


def won(m):
    m = int(m or 0)
    eok, rest = divmod(m, 10000)
    if eok and rest:
        return "%d억 %s" % (eok, format(rest, ","))
    if eok:
        return "%d억" % eok
    return "%s만" % format(rest, ",")


def line(e, extra=""):
    t = "" if e["type"] == "매매" else "[%s%s] " % (e["type"][:3], ("·" + e["kind"]) if e["kind"] else "")
    return "· %s%s %s㎡ %s (%s층, 계약 %s)%s" % (
        t, e["name"], e["bucket"], won(e["amount"]), e["floor"], e["date"][5:], extra)


def compose(d):
    ev = d["events"]
    out = ["📊 %s 강남권 실거래 일지" % d["today"]]
    gu_today = [g for g in d["gu_stats"] if g["new_today"]]
    out.append("🆕 오늘 새로 신고 %d건 (관심단지 %d건)" % (d["new_today_total"], len(ev["new"])))
    if gu_today:
        out.append("   " + " · ".join("%s %d" % (g["gu"], g["new_today"]) for g in gu_today))

    if ev["high"]:
        out.append("\n🔥 신고가")
        for e in sorted(ev["high"], key=lambda x: x["amount"] - x["prev_max"], reverse=True)[:10]:
            out.append(line(e, " ▲%s" % won(e["amount"] - e["prev_max"])))
    others = [e for e in ev["new"] if e not in [{k: v for k, v in h.items() if k != "prev_max"}
                                                for h in ev["high"]]]
    if others:
        out.append("\n📝 관심단지 신규 신고")
        for e in sorted(others, key=lambda x: x["amount"], reverse=True)[:15]:
            out.append(line(e))
        if len(others) > 15:
            out.append("  …외 %d건" % (len(others) - 15))
    if ev["cancel"]:
        out.append("\n❌ 해제(취소)")
        for e in ev["cancel"][:10]:
            out.append(line(e))
    if not (ev["new"] or ev["cancel"]):
        out.append("\n관심단지는 오늘 새 신고가 없어요.")
    url = os.environ.get("DASHBOARD_URL", "").strip()
    if url:
        out.append("\n👉 대시보드: %s" % url)
    text = "\n".join(out)
    return text[:4000]


def send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("텔레그램 설정이 없어 보내지 않았습니다 (.env의 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).")
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        ok = json.loads(r.read().decode()).get("ok")
    print("텔레그램 전송:", "성공" if ok else "실패")
    return ok


def main():
    load_env()
    with open(os.path.join(DOCS, "data.json"), encoding="utf-8") as f:
        d = json.load(f)
    text = compose(d)
    if "--dry" in sys.argv:
        print(text)
        return
    send(text)


if __name__ == "__main__":
    main()
