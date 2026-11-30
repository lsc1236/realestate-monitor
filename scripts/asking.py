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
LAST_GEO = {}
PROBE_FAST = False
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


def _norm(s):
    return re.sub(r"[\s·()\-]", "", s or "").lower()


def resolve_complex(page, query, gu=""):
    """검색 → 단지 하나로 바로 가면 그 번호, 결과가 여러 개면 페이지가 받아온 목록에서 이름이 맞는 아파트를 고름."""
    found = []

    def on_resp(r):
        if "/api/search" in r.url:
            try:
                d = r.json()
            except Exception:
                return
            for c in d.get("complexes", []) or []:
                found.append(c)

    page.on("response", on_resp)
    try:
        page.goto("https://new.land.naver.com/search?sk=" + query, wait_until="domcontentloaded", timeout=40000)
        page.wait_for_timeout(4000)
    finally:
        page.remove_listener("response", on_resp)
    m = re.search(r"/complexes/(\d+)", page.url)
    if m:
        return m.group(1)
    q = _norm(query.split(" ")[-1])
    best = None
    for c in found:
        name = _norm(c.get("complexName"))
        addr = (c.get("cortarAddress") or "") + (c.get("detailAddress") or "")
        if c.get("realEstateTypeCode") not in (None, "APT", "ABYG", "JGC"):
            continue
        score = (name == q) * 3 + (q in name or name in q) * 2 + (gu and gu in addr) * 2 + ("서울" in addr)
        if best is None or score > best[0]:
            best = (score, str(c.get("complexNo") or ""))
    return best[1] if best and best[0] >= 2 else ""


def load_map():
    return {r["이름"]: r for r in read_csv(MAP_PATH)}


def save_map(m):
    rows = sorted(m.values(), key=lambda r: r["이름"])
    write_csv(MAP_PATH, rows, ["이름", "검색어", "단지번호", "네이버단지명", "위도", "경도", "세대수", "동수", "준공",
                               "용적률", "건폐율", "주차대수", "세대당주차", "시공사", "최고층", "메모"])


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
            sg = re.search(r"sameAddressGroup=(\w+)", u)
            tts = {a.get("tradeTypeCode") for a in d.get("articleList", [])}
            state["calls"].append((m.group(1) if m else "?", pg.group(1) if pg else "?", len(d.get("articleList", [])),
                                   sorted(tts), sg.group(1) if sg else "-"))
            for a in d.get("articleList", []):
                if a.get("tradeTypeCode") == trade:  # 다른 유형이 섞여 오면 버림
                    got[a.get("articleNo")] = a
            state["more"] = bool(d.get("isMoreData"))
        elif DEBUG and "/api/complexes/" in u and "overview" not in u:
            try:
                d = r.json()
                det = d.get("complexDetail", d) if isinstance(d, dict) else {}
                print("    [단지 API]", u.split("?")[0][-60:], "키:", [k for k in det.keys()][:60] if isinstance(det, dict) else type(det))
            except Exception:
                pass
        elif "/api/complexes/overview/%s" % complex_no in u:
            try:
                state["overview"] = r.json()
                state["name"] = state["overview"].get("complexName", "")
                ov = state["overview"]
                state["lat"], state["lon"] = ov.get("latitude"), ov.get("longitude")
                state["hh"], state["dongs"] = ov.get("totalHouseHoldCount"), ov.get("totalDongCount")
                state["approved"] = ov.get("useApproveYmd")
            except Exception:
                pass

    page.on("response", on_resp)
    try:
        page.goto("https://new.land.naver.com/complexes/%s?a=APT&b=%s&e=RETAIL" % (complex_no, trade),
                  wait_until="domcontentloaded", timeout=40000)
        pause(page, 2, 3)
        # 화면의 '동일매물 묶기'를 켜서 같은 집 중복 매물을 처음부터 빼고 받음 (넘길 페이지가 3~4배 줄어듦)
        try:
            if DEBUG:
                print("    묶기 체크박스 개수:", page.locator("#address_group2").count(),
                      "체크됨:", page.locator("#address_group2").count() and page.is_checked("#address_group2"),
                      "label 개수:", page.locator("label[for=address_group2]").count())
            if page.locator("#address_group2").count() and not page.is_checked("#address_group2"):
                got.clear()
                state["more"] = True
                page.evaluate("() => document.querySelector('label[for=address_group2]').click()")
                pause(page, 1.5, 2.5)
                if DEBUG:
                    print("    묶기 체크 후 상태:", page.is_checked("#address_group2"))
        except Exception as e:
            if DEBUG:
                print("    묶기 오류:", e)
        for _ in range(3 if PROBE_FAST else 60):  # 목록 스크롤 (최대 60페이지 ≈ 1,200건)
            if not state["more"]:
                break
            before = len(got)
            page.mouse.move(300, 500)
            page.mouse.wheel(0, 4000)
            pause(page, 0.8, 1.5)
            if len(got) == before:
                # 목록 영역에 직접 스크롤
                page.evaluate("""() => { const el = document.querySelector('.item_list--article')
                                  || document.querySelector('.item_list'); if (el) el.scrollTop = el.scrollHeight; }""")
                pause(page, 1.2, 2)
                if len(got) == before:
                    break
    finally:
        page.remove_listener("response", on_resp)
    if DEBUG:
        print("    [%s] 요청 %d번, 모은 매물 %d, 더있음=%s" % (trade, len(state["calls"]), len(got), state["more"]))
        for c in state["calls"][:12]:
            print("       tradeType=%s page=%s 건수=%d 유형=%s 묶기=%s" % c)
        ov = state["overview"]
        if ov:
            print("    overview:", {k: v for k, v in ov.items() if "ount" in k})
    LAST_GEO.update({k: state.get(k) for k in ("lat", "lon", "hh", "dongs", "approved")})
    return list(got.values()), state["name"]


def read_detail(page, complex_no):
    """단지 페이지의 [단지정보] 탭을 눌러 화면이 불러온 단지 상세(용적률·건폐율·주차 등)를 읽음. 단지마다 처음 한 번만."""
    got = {}

    def on_resp(r):
        u = r.url.split("?")[0]
        if u.rstrip("/").endswith("/api/complexes/%s" % complex_no):
            try:
                d = r.json()
                got.update(d.get("complexDetail") or {})
            except Exception:
                pass

    page.on("response", on_resp)
    try:
        page.goto("https://new.land.naver.com/complexes/%s?a=APT&e=RETAIL" % complex_no,
                  wait_until="domcontentloaded", timeout=40000)
        pause(page, 2, 3)
        page.evaluate("""() => { const el = [...document.querySelectorAll('a, button, span')]
            .find(e => (e.innerText || '').trim() === '단지정보'); if (el) el.click(); }""")
        pause(page, 2, 3)
    finally:
        page.remove_listener("response", on_resp)
    if DEBUG:
        print("    단지정보 키:", list(got.keys())[:50])
    def f(k):
        v = got.get(k)
        return "" if v in (None, "") else str(v)
    return {"용적률": f("batlRatio"), "건폐율": f("btlRatio"), "주차대수": f("parkingPossibleCount"),
            "세대당주차": f("parkingCountByHousehold"), "시공사": f("constructionCompanyName"),
            "난방": f("heatMethodTypeCode"), "최고층": f("highFloor"), "최저층": f("lowFloor")}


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
    ap.add_argument("--probe-ui", action="store_true", help="화면 버튼 위치 확인용")
    ap.add_argument("--fast", action="store_true", help="시험용: 목록 3번만 넘김")
    args = ap.parse_args()
    global DEBUG, PROBE_FAST
    DEBUG = args.debug
    PROBE_FAST = args.fast

    from playwright.sync_api import sync_playwright

    today = today_str()
    os.makedirs(ASK_DIR, exist_ok=True)
    hist = read_csv(HIST_PATH)
    targets = search_targets()
    if args.test:
        targets = [t for t in targets if args.test in t[0]] or [(args.test, args.test)]
    done = set() if (args.force or args.test) else {r["name"] for r in hist if r["date"] == today}
    tried_path = os.path.join(ASK_DIR, ".tried_%s" % today)
    tried = set(open(tried_path, encoding="utf-8").read().splitlines()) if os.path.exists(tried_path) else set()
    todo = [t for t in targets if t[0] not in done and (args.force or args.test or t[0] not in tried)]
    if not todo:
        print("오늘(%s) 호가는 모두 기록했어요." % today)
        return
    print("오늘 남은 단지 %d곳 / 전체 %d곳" % (len(todo), len(targets)), flush=True)
    targets = todo
    gu_of = {it["name"]: it["gu"] for it in Watchlist().items}
    cmap = load_map()

    latest_path = os.path.join(ASK_DIR, "latest.json")
    latest = json.load(open(latest_path, encoding="utf-8")) if os.path.exists(latest_path) else {}
    new_rows = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="ko-KR", viewport={"width": 1400, "height": 900}, user_agent=UA)
        ctx.route("**/*", lambda route: route.abort()
                  if route.request.resource_type in ("image", "media", "font") else route.continue_())
        page = ctx.new_page()
        if args.probe_ui:
            page.goto("https://new.land.naver.com/complexes/22627?a=APT&b=A1&e=RETAIL", wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            found = page.evaluate("""() => [...document.querySelectorAll('label, button, input, span, a')]
                .filter(e => /동일|묶기|중복/.test(e.innerText || e.value || e.getAttribute('aria-label') || ''))
                .map(e => [e.tagName, e.id, e.className, (e.innerText || '').slice(0, 30), e.getAttribute('for')])""")
            for f in found:
                print(f)
            browser.close()
            return
        for name, query in targets:
            row = cmap.get(name) or {"이름": name, "검색어": query, "단지번호": "", "네이버단지명": "", "메모": ""}
            if not row.get("단지번호"):
                gu = gu_of.get(name) or ("강남구" if " · " in name else "")
                row["단지번호"] = resolve_complex(page, row.get("검색어") or query, gu)
                cmap[name] = row
                save_map(cmap)
                pause(page)
            no = row["단지번호"]
            if not args.test:
                with open(tried_path, "a", encoding="utf-8") as f:
                    f.write(name + "\n")
            if not no:
                print("  ? %s: 네이버 단지를 못 찾음 (config/naver_complex.csv에 단지번호를 직접 넣어주세요)" % name, flush=True)
                continue
            if not row.get("용적률") and not args.test:  # 단지정보는 처음 한 번만
                try:
                    det = read_detail(page, no)
                    for k in ("용적률", "건폐율", "주차대수", "세대당주차", "시공사", "최고층"):
                        if det.get(k):
                            row[k] = det[k]
                    save_map(cmap)
                    pause(page, 1.5, 3)
                except Exception as e:
                    print("    단지정보 실패:", e, flush=True)
            summary, rows = {}, []
            for tt, label in TRADES.items():
                arts, cname = read_listings(page, no, tt)
                changed = False
                if cname and not row.get("네이버단지명"):
                    row["네이버단지명"] = cname
                    changed = True
                if LAST_GEO.get("lat") and not row.get("위도"):
                    row["위도"], row["경도"] = LAST_GEO["lat"], LAST_GEO["lon"]
                    changed = True
                if LAST_GEO.get("hh") and not row.get("세대수"):
                    row["세대수"], row["동수"], row["준공"] = LAST_GEO["hh"], LAST_GEO.get("dongs") or "", LAST_GEO.get("approved") or ""
                    changed = True
                if changed:
                    save_map(cmap)
                s = summarize(arts, tt)
                for b, v in s.items():
                    summary.setdefault(b, {})[label] = v
                    rows.append({"date": today, "name": name, "bucket": b, "trade": label, **v})
                pause(page, 2, 4)
            # 대시보드용: 평형별 {min: 매매 최저호가, count: 매매 매물 수, 전세/월세 요약}
            latest[name] = {b: {"min": v.get("매매", {}).get("min"), "count": v.get("매매", {}).get("count", 0),
                                "median": v.get("매매", {}).get("median"),
                                "jeonse_min": v.get("전세", {}).get("min"), "jeonse_count": v.get("전세", {}).get("count", 0),
                                "wolse_count": v.get("월세", {}).get("count", 0), "date": today}
                            for b, v in summary.items()}
            tot = {l: sum(v.get(l, {}).get("count", 0) for v in summary.values()) for l in TRADES.values()}
            print("  %s (#%s %s): 매매 %d · 전세 %d · 월세 %d" % (name, no, row.get("네이버단지명", ""),
                                                            tot["매매"], tot["전세"], tot["월세"]), flush=True)
            if not args.test:  # 단지마다 바로 저장 (중간에 맥이 꺼져도 여기까지는 남음)
                hist = [r for r in hist if not (r["date"] == today and r["name"] == name)] + rows
                write_csv(HIST_PATH, hist, HIST_FIELDS)
                with open(latest_path, "w", encoding="utf-8") as f:
                    json.dump(latest, f, ensure_ascii=False)
                new_rows += rows
            pause(page, 2, 4)
        browser.close()

    if args.test:
        print(json.dumps(latest.get(targets[0][0], {}), ensure_ascii=False, indent=1)[:1500])
        return
    print("이번 실행 기록: %d개 단지" % len({r['name'] for r in new_rows}))


if __name__ == "__main__":
    main()
