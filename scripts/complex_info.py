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


def main():
    load_env()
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
                    found[w] = {"kaptCode": it.get("kaptCode"), "kaptName": name, "dong": dong}
            if page * 1000 >= total or not items:
                break
            page += 1
        time.sleep(0.3)
    print("K-apt에서 찾은 관심단지: %d곳" % len(found))

    # 2) 단지별 기본정보 + 상세정보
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
