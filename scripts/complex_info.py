"""관심단지 기본정보 (국토부 공동주택관리정보시스템 K-apt 공식 API).

세대수·동수·사용승인일·시공사·난방·복도유형·주차대수(지상/지하)·지하철 등.
자주 바뀌지 않으니 한 달에 한 번이면 충분 (GitHub Actions에서 매월 1일 또는 파일이 없을 때 실행).

  python3 scripts/complex_info.py          # 전체 갱신
결과: data/complex_info.json  {관심단지 이름: {...}}
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DATA, Watchlist, load_env, load_regions  # noqa: E402

LIST_URL = "https://apis.data.go.kr/1613000/AptListService4/getSigunguAptList4"
BASIS_URL = "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusBassInfoV5"
DETAIL_URL = "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusDtlInfoV5"
OUT = os.path.join(DATA, "complex_info.json")
RECAP_URL = "https://apis.data.go.kr/1613000/BldRgstHubService/getBrRecapTitleInfo"
TITLE_URL = "https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo"


_JIBUN = None


def jibun_of(name):
    """실거래 자료에서 그 단지의 가장 흔한 지번 (예: '1-1')."""
    global _JIBUN
    if _JIBUN is None:
        import csv
        from collections import Counter, defaultdict
        wl, cnt = Watchlist(), defaultdict(Counter)
        sdir = os.path.join(DATA, "sale")
        for f in (sorted(os.listdir(sdir))[-12:] if os.path.isdir(sdir) else []):
            with open(os.path.join(sdir, f), encoding="utf-8") as fp:
                for r in csv.DictReader(fp):
                    w = wl.match(r["gu"], r["dong"], r["apt"])
                    if w and r.get("jibun"):
                        cnt[w][r["jibun"]] += 1
        _JIBUN = {w: c.most_common(1)[0][0] for w, c in cnt.items()}
    return _JIBUN.get(name, "")


def ratios(bjd, jibun):
    """건축물대장 총괄표제부(없으면 표제부 합산)에서 용적률·건폐율·대지·연면적."""
    if len(bjd) < 10 or not jibun:
        return {}
    bun, _, ji = jibun.partition("-")
    params = dict(sigunguCd=bjd[:5], bjdongCd=bjd[5:10], platGbCd="0", bun=bun.zfill(4), ji=(ji or "0").zfill(4),
                  numOfRows=100, pageNo=1, _type="json")
    try:
        items, _ = call(RECAP_URL, **params)
    except Exception as e:
        print("   총괄표제부 실패:", e)
        items = []
    it = next((x for x in items if num(x.get("vlRat"))), None)
    if it:
        return {"far": round(float(it.get("vlRat") or 0), 1), "bcr": round(float(it.get("bcRat") or 0), 1),
                "plat_area": num(it.get("platArea")), "total_area": num(it.get("totArea")), "ratio_src": "총괄표제부"}
    try:
        items, _ = call(TITLE_URL, **params)
    except Exception:
        items = []
    items = [x for x in items if num(x.get("vlRat"))]
    if items:
        x = max(items, key=lambda r: float(r.get("vlRat") or 0))
        return {"far": round(float(x.get("vlRat") or 0), 1), "bcr": round(float(x.get("bcRat") or 0), 1),
                "plat_area": num(x.get("platArea")), "total_area": None, "ratio_src": "표제부"}
    return {}


def key():
    k = os.environ.get("DATA_GO_KR_KEY", "").strip()
    return k if "%" in k else urllib.parse.quote(k, safe="")


def call(url, **params):
    q = "serviceKey=%s&" % key() + urllib.parse.urlencode(params)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url + "?" + q, timeout=40) as r:
                body = r.read()
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))
    text = body.decode("utf-8", "ignore").strip()
    if text.startswith("{"):
        d = json.loads(text)
        b = d.get("response", {}).get("body", {})
        items = b.get("items") or b.get("item") or []
        if isinstance(items, dict):
            items = items.get("item", items)
        if isinstance(items, dict):
            items = [items]
        return items, int(b.get("totalCount") or len(items))
    root = ET.fromstring(body)
    code = (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "").strip()
    if code not in ("00", "000", ""):
        raise RuntimeError("API 오류 %s: %s" % (code, root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg")))
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    if not items and root.find(".//body/item") is not None:
        items = [{c.tag: (c.text or "").strip() for c in root.find(".//body/item")}]
    return items, int((root.findtext(".//totalCount") or "0").strip() or len(items))


def num(v):
    try:
        return int(float(str(v).replace(",", "")))
    except (ValueError, TypeError):
        return None


RATIOS_OK = True
OVERPASS = "https://overpass-api.de/api/interpreter"


def load_stations():
    """서울·수도권 지하철·전철역 좌표 (OpenStreetMap). 한 번 받아서 data/stations.json에 30일 보관."""
    path = os.path.join(DATA, "stations.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 30 * 86400:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    q = """[out:json][timeout:60];
    (node["railway"="station"]["station"~"subway|light_rail|train"](37.40,126.75,37.72,127.25);
     node["railway"="station"]["subway"="yes"](37.40,126.75,37.72,127.25););
    out body;"""
    els, last = None, None
    for server in (OVERPASS, "https://overpass.kumi.systems/api/interpreter",
                   "https://maps.mail.ru/osm/tools/overpass/api/interpreter", OVERPASS):
        try:
            req = urllib.request.Request(server, data=urllib.parse.urlencode({"data": q}).encode(),
                                         headers={"User-Agent": "realestate-monitor/1.0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                els = json.loads(r.read().decode())["elements"]
            break
        except Exception as e:  # 서버가 바쁘면 다음 서버로
            last = e
            time.sleep(5)
    if els is None:
        raise RuntimeError("지하철역 좌표 서버 응답 없음: %s" % last)
    st = {}
    for e in els:
        t = e.get("tags", {})
        name = t.get("name:ko") or t.get("name")
        if not name:
            continue
        name = name if name.endswith("역") else name + "역"
        key = (name, round(e["lat"], 3), round(e["lon"], 3))
        st[key] = {"name": name, "lat": e["lat"], "lon": e["lon"]}
    out = list(st.values())
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    return out


def nearest_station(lat, lon, stations):
    import math
    best = None
    for s in stations:
        dy = (s["lat"] - lat) * 111000
        dx = (s["lon"] - lon) * 111000 * math.cos(math.radians(lat))
        d = math.hypot(dx, dy)
        if best is None or d < best[0]:
            best = (d, s)
    if not best:
        return {}
    d, s = best
    return {"station": s["name"], "station_m": int(round(d, -1)), "walk_min": max(1, round(d * 1.3 / 75))}


def main():
    global RATIOS_OK
    load_env()
    try:  # 건축물대장 API 승인 여부 확인 (안 됐으면 용적률은 건너뜀)
        call(RECAP_URL, sigunguCd="11650", bjdongCd="10700", platGbCd="0", bun="0001", ji="0000", numOfRows=1, pageNo=1, _type="json")
    except Exception as e:
        RATIOS_OK = False
        print("건축물대장 API 아직 사용 불가 → 용적률·건폐율 건너뜀:", str(e)[:80])
    wl = Watchlist()
    regions = load_regions()
    # 1) 구별 단지 목록에서 관심단지의 K-apt 단지코드 찾기
    found = {}
    for reg in regions:
        page = 1
        while True:
            items, total = call(LIST_URL, sigunguCode=reg["법정동코드"], pageNo=page, numOfRows=1000)
            for it in items:
                name = it.get("kaptName", "")
                dong = it.get("as3") or it.get("as4") or ""
                w = wl.match(reg["구"], dong, name)
                if w and w not in found:
                    found[w] = {"kaptCode": it.get("kaptCode"), "kaptName": name, "dong": dong,
                                "bjdCode": it.get("bjdCode") or ""}
            if page * 1000 >= total or not items:
                break
            page += 1
        time.sleep(0.3)
    print("K-apt에서 찾은 관심단지: %d곳" % len(found))

    # 2) 단지별 기본정보 + 상세정보
    # 단지 좌표 (네이버 호가 수집 때 저장된 위도·경도)
    from common import CONFIG, read_csv
    coords = {}
    for r in read_csv(os.path.join(CONFIG, "naver_complex.csv")):
        try:
            coords[r["이름"]] = (float(r["위도"]), float(r["경도"]))
        except (KeyError, ValueError, TypeError):
            pass
    try:
        stations = load_stations()
        print("지하철역 좌표: %d곳" % len(stations))
    except Exception as e:
        stations = []
        print("지하철역 좌표 받기 실패:", e)

    out = {}
    for w, f in found.items():
        info = {"kaptCode": f["kaptCode"], "kaptName": f["kaptName"]}
        try:
            b, _ = call(BASIS_URL, kaptCode=f["kaptCode"])
            b = b[0] if b else {}
        except Exception as e:
            print("  ! 기본정보 실패 %s: %s" % (w, e))
            b = {}
        try:
            d, _ = call(DETAIL_URL, kaptCode=f["kaptCode"])
            d = d[0] if d else {}
        except Exception as e:
            print("  ! 상세정보 실패 %s: %s" % (w, e))
            d = {}
        use = b.get("kaptUsedate", "")
        pg, pu = num(d.get("kaptdPcnt")), num(d.get("kaptdPcntu"))
        hh = num(b.get("kaptdaCnt"))
        info.update({
            "households": hh,
            "dongs": num(b.get("kaptDongCnt")),
            "approved": "%s-%s-%s" % (use[:4], use[4:6], use[6:8]) if len(use) >= 8 else use,
            "builder": b.get("kaptBcompany", ""),
            "developer": b.get("kaptAcompany", ""),
            "heat": b.get("codeHeatNm", ""),
            "hall": b.get("codeHallNm", ""),
            "sale_type": b.get("codeSaleNm", ""),
            "top_floor": num(b.get("kaptTopFloor") or b.get("ktownFlrNo")),
            "parking": (pg or 0) + (pu or 0) if (pg is not None or pu is not None) else None,
            "parking_ground": pg, "parking_under": pu,
            "parking_per_hh": round(((pg or 0) + (pu or 0)) / hh, 2) if hh and (pg or pu) else None,
            "elevators": num(d.get("kaptdEcnt")),
            "cctv": num(d.get("kaptdCccnt")),
            "subway": " ".join(x for x in (d.get("subwayLine", ""), d.get("subwayStation", "")) if x),
            "subway_walk": d.get("kaptdWtimesub", ""),
            "address": b.get("doroJuso") or b.get("kaptAddr", ""),
        })
        if stations and w in coords:
            info.update(nearest_station(coords[w][0], coords[w][1], stations))
        if RATIOS_OK:
            r = ratios(f.get("bjdCode", ""), jibun_of(w))
            info.update(r)
            if not r:
                print("   용적률 못 찾음:", w)
        out[w] = info
        time.sleep(0.3)
    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=0)
    print("단지 기본정보 저장: %d곳 → %s" % (len(out), OUT))
    missing = [it["name"] for it in wl.items if "*" not in it["kws"] and it["name"] not in out]
    if missing:
        print("K-apt에 없는 단지 (입주 전 등):", ", ".join(missing))


if __name__ == "__main__":
    main()
