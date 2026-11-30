"""네이버 부동산 등록 매물(호가·매물 수) 기록 — 내 맥에서만 실행.

브라우저가 단지 페이지를 사람처럼 열어 매매·전세·월세 목록을 넘기며
화면에 불러온 매물 정보만 읽습니다. (인증값을 꺼내 직접 요청하지 않음)
단지 사이에 몇 초씩 쉬면서 하루 한 번만 돌립니다.

  python3 scripts/asking.py --test 잠실엘스    # 한 단지만 시험
  python3 scripts/asking.py                    # 관심단지 전체 (오늘 이미 했으면 건너뜀)
  python3 scripts/asking.py --force            # 오늘 했어도 다시

결과
  config/naver_complex.csv     관심단지 ↔ 네이버 단지번호 (자동으로 채움, 틀리면 직접 수정)
  data/asking/latest.json      단지·평형별 최신 호가 요약 (대시보드용)
  data/asking/history.csv      날짜별 기록 (호가·매물 수 추이용)
"""
import argparse
import json
import os
import random
import re
import statistics
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CONFIG, DATA, Watchlist, read_csv, today_str, write_csv  # noqa: E402

ASK_DIR = os.path.join(DATA, "asking")
MAP_PATH = os.path.join(CONFIG, "naver_complex.csv")
HIST_PATH = os.path.join(ASK_DIR, "history.csv")
HIST_FIELDS = ["date", "name", "bucket", "trade", "count", "min", "median", "max"]
TRADES = {"A1": "매매", "B1": "전세", "B2": "월세"}
DEBUG = False
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/148.0 Safari/537.36")


def price_to_man(s):
    """'25억 5,000' → 255000 (만원), '9,500' → 9500."""
    s = (s or "").replace(",", "").replace(" ", "")
    if not s:
        return None
    m = re.match(r"(?:(\d+)억)?(\d+)?", s)
    if not m or not (m.group(1) or m.group(2)):
        return None
    return int(m.group(1) or 0) * 10000 + int(m.group(2) or 0)


def pause(page, a=2.0, b=4.0):
    page.wait_for_timeout(int(random.uniform(a, b) * 1000))


# ---------------- 단지번호 찾기 ----------------
def search_targets():
    """관심단지 목록 → 검색어. 압구정 전체는 실거래에 잡힌 단지명으로 펼침."""
    wl = Watchlist()
    out = []
    for it in wl.items:
        if "*" in it["kws"]:
            prefix = it["name"].replace(" 전체", "")
            path = os.path.join(DATA, "sale")
            names = set()
            if os.path.isdir(path):
                for f in os.listdir(path):
                    for r in read_csv(os.path.join(path, f)):
                        if r.get("dong") == it["dong"]:
                            names.add(r["apt"])
            for apt in sorted(names):
                short = re.sub(r"\(.*?\)", "", apt).strip()
                out.append(("%s · %s" % (prefix, apt), "%s %s" % (prefix, short)))
        else:
            out.append((it["name"], it["name"]))
    return out


def resolve_complex(page, query):
    page.goto("https://new.land.naver.com/search?sk=" + query, wait_until="domcontentloaded", timeout=40000)
    page.wait_for_timeout(4000)
    m = re.search(r"/complexes/(\d+)", page.url)
    return m.group(1) if m else ""


def load_map():
    return {r["이름"]: r for r in read_csv(MAP_PATH)}


def save_map(m):
    rows = sorted(m.values(), key=lambda r: r["이름"])
    write_csv(MAP_PATH, rows, ["이름", "검색어", "단지번호", "네이버단지명", "메모"])


# ---------------- 매물 읽기 ----------------
def read_listings(page, complex_no, trade):
    """단지 페이지를 해당 거래유형으로 열고 목록을 끝까지 스크롤하며 화면이 불러온 매물을 모음."""
    got, state = {}, {"more": True, "name": "", "calls": [], "overview": {}}

    def on_resp(r):
        u = r.url
        if "/api/articles/complex/%s" % complex_no in u:
            try:
                d = r.json()
            except Exception:
                return
            m = re.search(r"tradeType=([A-Z0-9%:]*)", u)
            pg = re.search(r"[?&]page=(\d+)", u)
            tts = {a.get("tradeTypeCode") for a in d.get("articleList", [])}
            state["calls"].append((m.group(1) if m else "?", pg.group(1) if pg else "?", len(d.get("articleList", [])), sorted(tts)))
            for a in d.get("articleList", []):
                if a.get("tradeTypeCode") == trade:  # 다른 유형이 섞여 오면 버림
                    got[a.get("articleNo")] = a
            state["more"] = bool(d.get("isMoreData"))
        elif "/api/complexes/overview/%s" % complex_no in u:
            try:
                state["overview"] = r.json()
                state["name"] = state["overview"].get("complexName", "")
            except Exception:
                pass

    page.on("response", on_resp)
    try:
        page.goto("https://new.land.naver.com/complexes/%s?a=APT&b=%s&e=RETAIL" % (complex_no, trade),
                  wait_until="domcontentloaded", timeout=40000)
        pause(page, 3, 5)
        for _ in range(60):  # 목록 스크롤 (최대 60페이지 ≈ 1,200건)
            if not state["more"]:
                break
            before = len(got)
            page.mouse.move(300, 500)
            page.mouse.wheel(0, 4000)
            pause(page, 1.5, 3)
            if len(got) == before:
                # 목록 영역에 직접 스크롤
                page.evaluate("""() => { const el = document.querySelector('.item_list--article')
                                  || document.querySelector('.item_list'); if (el) el.scrollTop = el.scrollHeight; }""")
                pause(page, 1.5, 3)
                if len(got) == before:
                    break
    finally:
        page.remove_listener("response", on_resp)
    if DEBUG:
        print("    [%s] 요청 %d번, 모은 매물 %d, 더있음=%s" % (trade, len(state["calls"]), len(got), state["more"]))
        for c in state["calls"][:12]:
            print("       tradeType=%s page=%s 건수=%d 유형=%s" % c)
        ov = state["overview"]
        if ov:
            print("    overview:", {k: v for k, v in ov.items() if "ount" in k})
    return list(got.values()), state["name"]


def summarize(articles, trade):
    """전용면적(정수)별 매물 수와 가격 요약."""
    by = defaultdict(list)
    seen = set()
    for a in articles:
        # 같은 집을 여러 중개사가 올린 중복 매물은 하나로 (동·층·면적·가격이 같으면 같은 집으로 봄)
        dup = (a.get("buildingName"), a.get("floorInfo"), a.get("area2"),
               a.get("dealOrWarrantPrc"), a.get("rentPrc"))
        if dup in seen:
            continue
        seen.add(dup)
        try:
            bucket = str(int(float(a.get("area2") or 0)))
        except ValueError:
            continue
        if bucket == "0":
            continue
        p = price_to_man(a.get("dealOrWarrantPrc"))
        if p:
            by[bucket].append(p)
    out = {}
    for b, ps in by.items():
        ps.sort()
        out[b] = {"count": len(ps), "min": ps[0], "median": int(statistics.median(ps)), "max": ps[-1]}
    return out


# ---------------- 실행 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", default="", help="한 단지만 시험 (관심단지 이름)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    global DEBUG
    DEBUG = args.debug

    from playwright.sync_api import sync_playwright

    today = today_str()
    os.makedirs(ASK_DIR, exist_ok=True)
    hist = read_csv(HIST_PATH)
    if not args.test and not args.force and any(r["date"] == today for r in hist):
        print("오늘(%s) 호가는 이미 기록했어요. 다시 하려면 --force" % today)
        return

    targets = search_targets()
    if args.test:
        targets = [t for t in targets if args.test in t[0]] or [(args.test, args.test)]
    cmap = load_map()

    latest_path = os.path.join(ASK_DIR, "latest.json")
    latest = json.load(open(latest_path, encoding="utf-8")) if os.path.exists(latest_path) else {}
    new_rows = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="ko-KR", viewport={"width": 1400, "height": 900}, user_agent=UA)
        page = ctx.new_page()
        for name, query in targets:
            row = cmap.get(name) or {"이름": name, "검색어": query, "단지번호": "", "네이버단지명": "", "메모": ""}
            if not row.get("단지번호"):
                row["단지번호"] = resolve_complex(page, row.get("검색어") or query)
                cmap[name] = row
                save_map(cmap)
                pause(page)
            no = row["단지번호"]
            if not no:
                print("  ? %s: 네이버 단지를 못 찾음 (config/naver_complex.csv에 단지번호를 직접 넣어주세요)" % name)
                continue
            summary = {}
            for tt, label in TRADES.items():
                arts, cname = read_listings(page, no, tt)
                if cname and not row.get("네이버단지명"):
                    row["네이버단지명"] = cname
                    save_map(cmap)
                s = summarize(arts, tt)
                for b, v in s.items():
                    summary.setdefault(b, {})[label] = v
                    new_rows.append({"date": today, "name": name, "bucket": b, "trade": label, **v})
                pause(page, 2, 4)
            # 대시보드용: 평형별 {min: 매매 최저호가, count: 매매 매물 수, 전세/월세 요약}
            latest[name] = {b: {"min": v.get("매매", {}).get("min"), "count": v.get("매매", {}).get("count", 0),
                                "median": v.get("매매", {}).get("median"),
                                "jeonse_min": v.get("전세", {}).get("min"), "jeonse_count": v.get("전세", {}).get("count", 0),
                                "wolse_count": v.get("월세", {}).get("count", 0), "date": today}
                            for b, v in summary.items()}
            tot = {l: sum(v.get(l, {}).get("count", 0) for v in summary.values()) for l in TRADES.values()}
            print("  %s (#%s %s): 매매 %d · 전세 %d · 월세 %d" % (name, no, row.get("네이버단지명", ""),
                                                            tot["매매"], tot["전세"], tot["월세"]))
            pause(page, 3, 6)
        browser.close()

    if args.test:
        print(json.dumps(latest.get(targets[0][0], {}), ensure_ascii=False, indent=1)[:1500])
        return
    hist = [r for r in hist if r["date"] != today] + new_rows
    write_csv(HIST_PATH, hist, HIST_FIELDS)
    with open(latest_path, "w", encoding="utf-8") as f:
        json.dump(latest, f, ensure_ascii=False)
    print("호가 기록 완료: %d개 단지, %d줄" % (len({r['name'] for r in new_rows}), len(new_rows)))


if __name__ == "__main__":
    main()
