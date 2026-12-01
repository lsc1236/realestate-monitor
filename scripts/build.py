"""쌓인 실거래 데이터 → 대시보드용 docs/data.json + 오늘의 이벤트 정리."""
import json
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CONFIG as CONFIG_DIR  # noqa: E402
from common import (DATA, DOCS, TYPES, Watchlist, load_regions, months_back,  # noqa: E402
                    now_kst, read_csv, today_str)

PYEONG = 3.3058


def load_type(t, wl=None):
    tdir = os.path.join(DATA, t)
    wl = wl or Watchlist()
    rows = []
    if os.path.isdir(tdir):
        for f in sorted(os.listdir(tdir)):
            if f.endswith(".csv"):
                rows.extend(read_csv(os.path.join(tdir, f)))
    for r in rows:
        # 관심단지는 지금의 watchlist.csv 기준으로 다시 묶음 (단지 추가 시 과거 기록까지 바로 반영)
        r["watch"] = wl.match(r["gu"], r["dong"], r["apt"])
        for k in ("amount", "deposit", "monthly"):
            r[k] = int(r[k]) if r.get(k) else 0
        r["area"] = float(r["area"] or 0)
    return rows


def med(xs):
    return int(statistics.median(xs)) if xs else None


def load_asking():
    """호가 데이터(맥에서 수집, 2단계) — 단지별 최신 최저 호가."""
    path = os.path.join(DATA, "asking", "latest.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def load_listings():
    """등록 매물 수 추이 → 단지별 [날짜, 매매, 전세, 월세, 매매 최저호가(주력평형용 아님, 단지 전체)].
    자동 기록(data/asking/history.csv) + 직접 기록(config/매물수_기록.csv)을 합침."""
    from common import CONFIG
    agg = defaultdict(lambda: defaultdict(lambda: {"매매": 0, "전세": 0, "월세": 0}))
    for r in read_csv(os.path.join(DATA, "asking", "history.csv")):
        try:
            agg[r["name"]][r["date"]][r["trade"]] += int(r["count"] or 0)
        except (KeyError, ValueError):
            continue
    for r in read_csv(os.path.join(CONFIG, "매물수_기록.csv")):
        name, d = (r.get("단지") or "").strip(), (r.get("날짜") or "").strip()
        if name and d:
            for k in ("매매", "전세", "월세"):
                if (r.get(k) or "").strip().isdigit():
                    agg[name][d][k] = int(r[k])
    out = {}
    for name, days in agg.items():
        out[name] = sorted([d, v["매매"], v["전세"], v["월세"]] for d, v in days.items())
    return out


def asking_history(name, bucket):
    """단지·평형별 매매 최저호가 추이 [날짜, 최저호가]."""
    return getattr(asking_history, "cache", {}).get((name, bucket), [])


def load_asking_history():
    cache = defaultdict(list)
    for r in read_csv(os.path.join(DATA, "asking", "history.csv")):
        if r.get("trade") == "매매" and (r.get("min") or "").isdigit():
            cache[(r["name"], r["bucket"])].append([r["date"], int(r["min"])])
    for v in cache.values():
        v.sort()
    asking_history.cache = cache


_STATIONS = None


def with_station(info, geo):
    """단지 좌표가 있으면 가장 가까운 지하철역·거리·도보 시간 (data/stations.json, OpenStreetMap)."""
    global _STATIONS
    if not geo or not geo.get("lat"):
        return info
    if _STATIONS is None:
        p = os.path.join(DATA, "stations.json")
        _STATIONS = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []
    if not _STATIONS:
        return info
    from complex_info import nearest_station
    out = dict(info or {})
    out.update(nearest_station(geo["lat"], geo["lon"], _STATIONS))
    return out


def load_manual_info():
    """config/단지정보_수동.csv: 검색으로 직접 찾은 용적률·건폐율 (가장 우선)."""
    out = {}
    path = os.path.join(CONFIG_DIR, "단지정보_수동.csv")
    if not os.path.exists(path):
        return out
    for r in read_csv(path):
        d = {}
        for col, key in (("용적률", "far"), ("건폐율", "bcr")):
            try:
                d[key] = float(r.get(col) or "")
            except ValueError:
                pass
        if r.get("메모"):
            d["ratio_note"] = r["메모"]
        if r.get("출처"):
            d["ratio_src"] = r["출처"]
        out[r["이름"]] = d
    return out


def apply_manual(info, m):
    if not m:
        return info
    info = dict(info or {})
    for k, v in m.items():
        if k in ("far", "bcr") and v == int(v):
            v = int(v)
        info[k] = v
    return info


def merge_info(k, n):
    """K-apt(공식) 우선, 비었거나 0이면 네이버 값으로 보완."""
    out = dict(k or {})
    for key, v in (n or {}).items():
        if v and not out.get(key):
            out[key] = v
    hh, pk = out.get("households"), out.get("parking")
    if hh and pk and not out.get("parking_per_hh"):
        out["parking_per_hh"] = round(pk / hh, 2)
    out["source"] = " + ".join(x for x, y in (("K-apt·건축물대장", k), ("네이버", n)) if y)
    return out or None


def monthly_counts(sales, rents, months):
    """월별 계약 건수: 매매(해제 제외) / 전세 / 월세, 전세 중위가."""
    rows = []
    for ym in months:
        key = ym[:4] + "-" + ym[4:]
        s = [r for r in sales if r["date"].startswith(key) and not r["cancel"]]
        j = [r for r in rents if r["date"].startswith(key) and r["kind"] == "전세"]
        w = [r for r in rents if r["date"].startswith(key) and r["kind"] == "월세"]
        rows.append([ym, len(s), len(j), len(w), med([r["deposit"] for r in j])])
    return rows


def main():
    today = today_str()
    week_ago = (now_kst() - timedelta(days=7)).strftime("%Y-%m-%d")
    wl = Watchlist()
    regions = load_regions()
    sale = load_type("sale", wl)
    presale = load_type("presale", wl)
    rent = load_type("rent", wl)
    asking = load_asking()
    listings = load_listings()
    kapt = {}
    kp = os.path.join(DATA, "complex_info.json")
    if os.path.exists(kp):
        with open(kp, encoding="utf-8") as f:
            kapt = json.load(f)
    manual = load_manual_info()
    naver_info = {}
    coords = {}
    for r in read_csv(os.path.join(CONFIG_DIR, "naver_complex.csv")):
        def fnum(k, cast=float):
            try:
                return cast(float(r.get(k)))
            except (TypeError, ValueError):
                return None
        ap = r.get("준공") or ""
        ni = {"households": fnum("세대수", int), "dongs": fnum("동수", int),
              "approved": "%s-%s-%s" % (ap[:4], ap[4:6], ap[6:8]) if len(ap) >= 8 else ap,
              "far": fnum("용적률"), "bcr": fnum("건폐율"), "parking": fnum("주차대수", int),
              "parking_per_hh": fnum("세대당주차"), "builder": r.get("시공사") or "", "top_floor": fnum("최고층", int)}
        ni = {k: v for k, v in ni.items() if v}
        if ni:
            naver_info[r["이름"]] = ni
        try:
            coords[r["이름"]] = {"lat": float(r["위도"]), "lon": float(r["경도"])}
        except (KeyError, ValueError, TypeError):
            pass
    load_asking_history()
    months12 = months_back(12)

    # ---------- 구별 월간 통계 (매매, 해제 제외) ----------
    months = months_back(13)
    by_gu_month = defaultdict(list)
    for r in sale:
        if r["cancel"] or not r["date"] or r["kind"] == "직거래":
            continue
        ym = r["date"][:7].replace("-", "")
        by_gu_month[(r["gu"], ym)].append(r)
    gu_stats = []
    for reg in regions:
        if reg.get("요약표시", "Y") != "Y":
            continue
        gu = reg["구"]
        series = []
        for ym in months:
            rs = by_gu_month.get((gu, ym), [])
            ppp = [r["amount"] / (r["area"] / PYEONG) for r in rs if r["area"] > 0]
            series.append({"ym": ym, "count": len(rs), "median": med([r["amount"] for r in rs]),
                           "ppp": med(ppp)})
        new_today = sum(1 for r in sale if r["gu"] == gu and r["first_seen"] == today)
        new_week = sum(1 for r in sale if r["gu"] == gu and r["first_seen"] >= week_ago
                       and r["first_seen"] != "기존")
        gu_stats.append({"gu": gu, "series": series, "new_today": new_today, "new_week": new_week})

    # ---------- 관심 단지 ----------
    def group(rows):
        g = defaultdict(list)
        for r in rows:
            if r.get("watch"):
                g[(r["watch"], r["bucket"])].append(r)
        return g

    g_sale, g_pre, g_rent = group(sale), group(presale), group(rent)
    cutoff3 = (now_kst() - timedelta(days=92)).strftime("%Y-%m-%d")
    cutoff6 = (now_kst() - timedelta(days=183)).strftime("%Y-%m-%d")

    events = {"new": [], "cancel": [], "high": []}
    watch_out = []
    all_names = {n for (n, b) in list(g_sale) + list(g_pre) + list(g_rent)}
    targets = []
    for it in wl.items:
        if "*" in it["kws"]:
            prefix = it["name"].replace(" 전체", "") + " · "
            for n in sorted(x for x in all_names if x.startswith(prefix)):
                targets.append(dict(it, name=n, group=it["name"]))
        else:
            targets.append(dict(it, group=""))
    for it in targets:
        name = it["name"]
        buckets = sorted({b for (n, b) in list(g_sale) + list(g_pre) + list(g_rent) if n == name},
                         key=lambda b: int(b))
        cards = []
        for b in buckets:
            trades = sorted([r for r in g_sale.get((name, b), []) + g_pre.get((name, b), [])],
                            key=lambda r: r["date"])
            # 시세 판단용: 해제·직거래 제외 (직거래는 가족 간 등 시세와 동떨어진 경우가 많음)
            valid = [r for r in trades if not r["cancel"] and r["kind"] != "직거래"]
            rents = [r for r in g_rent.get((name, b), [])]
            jeonse3 = [r["deposit"] for r in rents if r["kind"] == "전세" and r["date"] >= cutoff3]
            sale6 = [r["amount"] for r in valid if r["date"] >= cutoff6]
            top = max(valid, key=lambda r: r["amount"]) if valid else None
            last = valid[-1] if valid else None

            # 오늘 이벤트
            # 신고가는 매매끼리, 분양권끼리 따로 비교
            known = [r for r in valid if r["first_seen"] != today]
            prev_by_type = {t: max([r["amount"] for r in known if r["type"] == t], default=0)
                            for t in ("sale", "presale")}
            for r in trades:
                prev_max = prev_by_type.get(r["type"], 0)
                info = {"name": name, "bucket": b, "date": r["date"], "amount": r["amount"],
                        "floor": r["floor"], "type": TYPES[r["type"]]["label"], "kind": r["kind"],
                        "apt": r["apt"]}
                if r["first_seen"] == today and not r["cancel"]:
                    events["new"].append(info)
                    if prev_max and r["amount"] > prev_max and r["kind"] != "직거래":
                        events["high"].append(dict(info, prev_max=prev_max))
                if r["cancel_seen"] == today:
                    events["cancel"].append(info)

            if not valid and not rents:
                continue
            ask = asking.get(name, {}).get(b)
            cards.append({
                "bucket": b,
                "count3": sum(1 for r in valid if r["date"] >= cutoff3),
                "count_all": len(valid),
                "last": last and {"date": last["date"], "amount": last["amount"], "floor": last["floor"],
                                  "type": TYPES[last["type"]]["label"], "kind": last["kind"]},
                "top": top and {"date": top["date"], "amount": top["amount"], "floor": top["floor"]},
                "pct_from_top": round((last["amount"] / top["amount"] - 1) * 100, 1) if last and top else None,
                "jeonse3": med(jeonse3),
                "jeonse_ratio": round(med(jeonse3) / med(sale6) * 100, 1) if jeonse3 and sale6 else None,
                "asking": ask,
                "ask_gap": round((ask["min"] / last["amount"] - 1) * 100, 1)
                if ask and ask.get("min") and last else None,
                "ask_hist": asking_history(name, b),
                "trades": [[r["date"], r["amount"], r["floor"],
                            1 if r["cancel"] else (2 if r["kind"] == "직거래" else 0),
                            "P" if r["type"] == "presale" else "S"] for r in trades],
                "jeonse": [[r["date"], r["deposit"]] for r in rents if r["kind"] == "전세"],
                "monthly": monthly_counts(trades, rents, months12),
                "spark": [[ym, med([r["amount"] for r in valid if r["date"][:7].replace("-", "") == ym])]
                          for ym in months_back(24)],
                "rent3": sum(1 for r in rents if r["date"] >= cutoff3),
                "rent_prev3": sum(1 for r in rents if cutoff6 <= r["date"] < cutoff3),
            })
        # 준공연도 → 꼬리표 (신축 / 준신축 / 구축 / 재건축 연한 / 입주 전)
        years = [int(r["build_year"]) for (n, b), rs in g_sale.items() if n == name
                 for r in rs if (r.get("build_year") or "").isdigit()]
        by = max(set(years), key=years.count) if years else None
        age = now_kst().year - by if by else None
        if by is None:
            tag = "입주 전"
        elif age <= 10:
            tag = "신축"
        elif age < 20:
            tag = "준신축"
        elif age < 30:
            tag = "구축"
        else:
            tag = "재건축 연한"
        geo = coords.get(name, {})
        base = {"name": name, "gu": it["gu"], "memo": it["memo"], "group": it["group"],
                "lat": geo.get("lat"), "lon": geo.get("lon"),
                "info": apply_manual(with_station(merge_info(kapt.get(name), naver_info.get(name)), geo), manual.get(name)),
                "listings": listings.get(name, []), "build_year": by, "tag": tag}
        if not cards:
            watch_out.append(dict(base, cards=[]))
            continue
        main_b = max(cards, key=lambda c: (c["count_all"], c["bucket"] == "84"))["bucket"]
        watch_out.append(dict(base, main=main_b, cards=cards))

    # 최근 7일 신고가 (콘텐츠용): 새로 신고된 거래 중 직전 최고가를 넘은 것
    week_highs = []
    for (name, b), rows in list(g_sale.items()) + list(g_pre.items()):
        valid = sorted([r for r in rows if not r["cancel"] and r["kind"] != "직거래"],
                       key=lambda r: (r["first_seen"], r["date"]))
        for r in valid:
            if r["first_seen"] in ("기존", "") or r["first_seen"] < week_ago:
                continue
            before = [x["amount"] for x in valid if x is not r and
                      (x["first_seen"] == "기존" or x["first_seen"] < r["first_seen"])]
            if before and r["amount"] > max(before):
                week_highs.append({"name": name, "bucket": b, "date": r["date"], "amount": r["amount"],
                                   "prev_max": max(before), "floor": r["floor"],
                                   "seen": r["first_seen"]})
    week_highs.sort(key=lambda x: x["amount"] - x["prev_max"], reverse=True)

    # 전월세 계약 많은 신축 (입주장 물량 신호): 단지 전체 면적 합산, 최근 3개월
    rent_hot = []
    for w in watch_out:
        r3 = sum(c.get("rent3", 0) for c in w["cards"])
        p3 = sum(c.get("rent_prev3", 0) for c in w["cards"])
        if r3:
            main = max(w["cards"], key=lambda c: c.get("rent3", 0))  # 전월세 가장 많은 평형
            rent_hot.append({"name": w["name"], "gu": w["gu"], "rent3": r3, "prev3": p3,
                             "jeonse3": main and main["jeonse3"], "jr": main and main["jeonse_ratio"],
                             "bucket": main and main["bucket"]})
    rent_hot.sort(key=lambda x: x["rent3"], reverse=True)

    out = {
        "generated_at": now_kst().strftime("%Y-%m-%d %H:%M"),
        "today": today,
        "gu_stats": gu_stats,
        "watch": watch_out,
        "events": events,
        "week_highs": week_highs[:20],
        "rent_hot": rent_hot[:15],
        "months12": months12,
        "new_today_total": sum(1 for r in sale + presale if r["first_seen"] == today),
        "has_asking": bool(asking),
        "has_rent": bool(rent),
        "policy": [{"date": r["날짜"], "name": r["이름"], "memo": r.get("메모", ""), "src": r.get("출처", "")}
                   for r in read_csv(os.path.join(CONFIG_DIR, "정책일정.csv")) if r.get("날짜")],
        "asking_date": max([v.get("date", "") for d in asking.values() for v in d.values()] or [""]),
        "alerts": read_csv(os.path.join(CONFIG_DIR, "맞춤알림.csv")),
        "asking_done": sum(1 for d in asking.values() if d),
    }
    os.makedirs(DOCS, exist_ok=True)
    with open(os.path.join(DOCS, "data.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("대시보드 데이터 생성: 관심단지 %d곳, 오늘 신규 %d건, 신고가 %d건, 해제 %d건" % (
        sum(1 for w in watch_out if w["cards"]), len(events["new"]), len(events["high"]),
        len(events["cancel"])))


if __name__ == "__main__":
    main()
