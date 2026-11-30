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
from common import CONFIG, DOCS, load_env, now_kst, read_csv  # noqa: E402
from datetime import datetime, timedelta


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


def find_card(d, name, bucket):
    w = next((x for x in d["watch"] if x["name"] == name), None)
    if not w:
        return None
    return next((c for c in w["cards"] if abs(int(c["bucket"]) - int(bucket or w.get("main") or 0)) <= 3), None)


def custom_alerts(d):
    """조건: 호가이하 / 실거래이하 / 신고가 (값은 만원)."""
    hits = []
    for r in read_csv(os.path.join(CONFIG, "맞춤알림.csv")):
        name, b, cond = (r.get("단지") or "").strip(), (r.get("평형") or "").strip(), (r.get("조건") or "").strip()
        val = int(r["값"]) if (r.get("값") or "").strip().isdigit() else None
        c = find_card(d, name, b) if name else None
        if not c:
            continue
        if cond == "호가이하" and val and c.get("asking") and c["asking"].get("min") and c["asking"]["min"] <= val:
            hits.append("%s %s㎡ 매물 최저 %s (기준 %s 이하)" % (name, c["bucket"], won(c["asking"]["min"]), won(val)))
        elif cond == "실거래이하" and val:
            for e in d["events"]["new"]:
                if e["name"] == name and abs(int(e["bucket"]) - int(c["bucket"])) <= 3 and e["amount"] <= val:
                    hits.append("%s %s㎡ 실거래 %s 공개 (기준 %s 이하)" % (name, e["bucket"], won(e["amount"]), won(val)))
        elif cond == "신고가":
            for e in d["events"]["high"]:
                if e["name"] == name and abs(int(e["bucket"]) - int(c["bucket"])) <= 3:
                    hits.append("%s %s㎡ 신고가 %s" % (name, e["bucket"], won(e["amount"])))
    return hits


def weekly(d):
    """월요일 주간 리포트: 최근 7일 신고가 TOP5, 최고가 대비 많이 빠진 곳, 입주장 TOP3."""
    L = ["\n🗓 주간 오답노트 (%s 기준)" % d["today"]]
    wh = d.get("week_highs", [])[:5]
    L.append("🔥 지난주 신고가 %d건" % len(d.get("week_highs", [])))
    for e in wh:
        L.append("  · %s %s㎡ %s (+%s)" % (e["name"], e["bucket"], won(e["amount"]), won(e["amount"] - e["prev_max"])))
    drops = []
    for w in d["watch"]:
        c = next((x for x in w["cards"] if x["bucket"] == w.get("main")), None)
        if c and c.get("count3") and c.get("pct_from_top") is not None and c["pct_from_top"] < 0:
            drops.append((c["pct_from_top"], w["name"], c))
    drops.sort()
    if drops:
        L.append("📉 최고가보다 많이 빠진 곳")
        for p, n, c in drops[:3]:
            L.append("  · %s %s㎡ %s (%s%%)" % (n, c["bucket"], won(c["last"]["amount"]), p))
    rh = d.get("rent_hot", [])[:3]
    if rh:
        L.append("🏗 입주장 전월세 TOP3: " + ", ".join("%s %d건" % (r["name"], r["rent3"]) for r in rh))
    return "\n".join(L)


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
    # 맞춤 알림 (config/맞춤알림.csv)
    hits = custom_alerts(d)
    if hits:
        out.append("\n🔔 맞춤 알림")
        out.extend("· " + h for h in hits)
    # 월요일: 주간 리포트
    if now_kst().weekday() == 0:
        out.append(weekly(d))
    # 수집 상태
    ad = d.get("asking_date") or ""
    if ad:
        try:
            late = (now_kst().date() - datetime.strptime(ad, "%Y-%m-%d").date()).days
        except ValueError:
            late = 0
        if late >= 3:
            out.append("\n⚠️ 네이버 호가가 %d일째 갱신되지 않았어요 (마지막 %s). 맥을 켜두거나 수집 상태를 확인해주세요." % (late, ad))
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
