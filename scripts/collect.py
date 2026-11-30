"""국토부 실거래가 API 수집.

매일 실행: 최근 3개월을 다시 받아서 '새로 신고된 거래'와 '해제된 거래'를 표시.
(실거래는 계약 후 30일 안에 신고하므로 지난달 거래도 계속 새로 올라옴)

사용법:
  python3 scripts/collect.py                 # 매일 실행 (최근 3개월)
  python3 scripts/collect.py --months 36     # 처음 한 번: 과거 3년치 채우기
  python3 scripts/collect.py --types sale    # 매매만
"""
import argparse
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (DATA, RENT_MAX_AGE, TYPES, Watchlist, load_env,  # noqa: E402
                    load_regions, months_back, now_kst, read_csv, today_str, write_csv)

FIELDS = [
    "key", "type", "gu", "sgg", "dong", "apt", "watch", "area", "bucket", "floor",
    "date", "amount", "deposit", "monthly", "kind", "cancel", "cancel_day",
    "build_year", "apt_dong", "jibun", "first_seen", "cancel_seen",
]


class ApiError(Exception):
    pass


def service_key():
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key:
        raise ApiError("인증키가 없습니다. .env 파일의 DATA_GO_KR_KEY를 채워주세요.")
    # Encoding 키(%포함)를 넣었으면 그대로, Decoding 키면 인코딩
    return key if "%" in key else urllib.parse.quote(key, safe="")


def fetch_page(url, lawd, ymd, page, rows=1000):
    q = "serviceKey=%s&LAWD_CD=%s&DEAL_YMD=%s&pageNo=%d&numOfRows=%d" % (
        service_key(), lawd, ymd, page, rows)
    full = url + "?" + q
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(full, timeout=30) as resp:
                body = resp.read()
            break
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")[:200]
            if e.code in (401, 403):
                raise ApiError("인증 실패(%d). 활용신청 승인 여부와 인증키를 확인하세요. %s" % (e.code, msg))
            last = "HTTP %d %s" % (e.code, msg)
        except Exception as e:  # 네트워크 일시 오류
            last = str(e)
        time.sleep(2 * (attempt + 1))
    else:
        raise ApiError("요청 실패: %s" % last)

    text = body.decode("utf-8", "ignore")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise ApiError("응답을 읽을 수 없습니다: %s" % text[:200])

    code = (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "").strip()
    if code not in ("00", "000"):
        msg = root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg") or text[:200]
        raise ApiError("API 오류 %s: %s" % (code, msg))

    items = []
    for it in root.iter("item"):
        items.append({c.tag: (c.text or "").strip() for c in it})
    total = int((root.findtext(".//totalCount") or "0").strip() or 0)
    return items, total


def fetch_all(url, lawd, ymd):
    out, page = [], 1
    while True:
        items, total = fetch_page(url, lawd, ymd, page)
        out.extend(items)
        if not items or len(out) >= total:
            return out
        page += 1
        time.sleep(0.2)


def to_int(s):
    s = (s or "").replace(",", "").strip()
    try:
        return int(float(s))
    except ValueError:
        return 0


def is_new_build(build_year):
    y = to_int(build_year)
    return y >= now_kst().year - RENT_MAX_AGE if y else True


def normalize(t, gu, raw, watch):
    apt = raw.get("aptNm", "")
    dong = raw.get("umdNm", "")
    area = raw.get("excluUseAr", "")
    try:
        area_f = float(area)
    except ValueError:
        area_f = 0.0
    y, m, d = raw.get("dealYear", ""), raw.get("dealMonth", ""), raw.get("dealDay", "")
    date = "%s-%02d-%02d" % (y, to_int(m), to_int(d)) if y else ""
    amount = to_int(raw.get("dealAmount"))
    deposit = to_int(raw.get("deposit"))
    monthly = to_int(raw.get("monthlyRent"))
    floor = raw.get("floor", "")
    jibun = raw.get("jibun", "")
    if t == "rent":
        kind = "전세" if monthly == 0 else "월세"
    elif t == "presale":
        kind = raw.get("ownershipGbn", "")  # 분 / 입
    else:
        kind = raw.get("dealingGbn", "")  # 중개거래 / 직거래
    cancel = "Y" if raw.get("cdealType", "").strip().upper() == "O" else ""
    key = "|".join([t, raw.get("sggCd", ""), dong, jibun, apt, area, floor, date,
                    str(amount), str(deposit), str(monthly)])
    return {
        "key": key, "type": t, "gu": gu, "sgg": raw.get("sggCd", ""), "dong": dong,
        "apt": apt, "watch": watch, "area": "%.2f" % area_f, "bucket": str(int(area_f)),
        "floor": floor, "date": date, "amount": amount or "", "deposit": deposit or "",
        "monthly": monthly or "", "kind": kind, "cancel": cancel,
        "cancel_day": raw.get("cdealDay", ""), "build_year": raw.get("buildYear", ""),
        "apt_dong": raw.get("aptDong", ""), "jibun": jibun,
    }


def collect_type(t, months, wl, regions, today, log, force_baseline=False, only_gu=None):
    conf = TYPES[t]
    tdir = os.path.join(DATA, t)
    baseline = force_baseline or not (
        os.path.isdir(tdir) and any(f.endswith(".csv") for f in os.listdir(tdir)))
    if only_gu:
        regions = [r for r in regions if r["구"] in only_gu]
    fetched_gu = {r["구"] for r in regions}
    if baseline:
        log("  [%s] 첫 수집이라 기존 거래로 표시합니다 (알림 X)" % conf["label"])
    stats = {"new": 0, "cancel": 0, "fail": 0}

    for ymd in months:
        path = os.path.join(tdir, ymd + ".csv")
        old = {r["key"]: r for r in read_csv(path)}
        rows = {}
        failed_gu = set()
        for reg in regions:
            gu, lawd = reg["구"], reg["법정동코드"]
            try:
                items = fetch_all(conf["url"], lawd, ymd)
            except ApiError as e:
                fatal = ("인증", "SERVICE_KEY", "LIMITED", "DEADLINE", "UNREGISTERED", "SERVICE ERROR")
                if any(f in str(e).upper() or f in str(e) for f in fatal):
                    raise
                log("  ! %s %s %s 실패: %s" % (conf["label"], ymd, gu, e))
                failed_gu.add(gu)
                stats["fail"] += 1
                continue
            for raw in items:
                watch = wl.match(gu, raw.get("umdNm", ""), raw.get("aptNm", ""))
                if conf["keep"] == "watch" and not watch:
                    continue
                if t == "rent" and not is_new_build(raw.get("buildYear")):
                    continue  # 전월세는 입주 10년 이내 신축만
                r = normalize(t, gu, raw, watch)
                prev = old.get(r["key"])
                if prev:
                    r["first_seen"] = prev.get("first_seen", "")
                    r["cancel_seen"] = prev.get("cancel_seen", "")
                    if r["cancel"] and not prev.get("cancel"):
                        r["cancel_seen"] = today
                        stats["cancel"] += 1
                else:
                    r["first_seen"] = "기존" if baseline else today
                    r["cancel_seen"] = ("기존" if baseline else today) if r["cancel"] else ""
                    if not baseline:
                        stats["new"] += 1
                        if r["cancel"]:
                            stats["cancel"] += 1
                rows[r["key"]] = r
            time.sleep(0.2)
        # 실패한 구, 이번에 안 받은 구는 예전 데이터를 그대로 유지
        for k, r in old.items():
            if (r.get("gu") in failed_gu or r.get("gu") not in fetched_gu) and k not in rows:
                rows[k] = r
        ordered = sorted(rows.values(), key=lambda r: (r["date"], r["gu"], r["apt"], r["key"]))
        write_csv(path, ordered, FIELDS)
        log("  %s %s: %d건" % (conf["label"], ymd, len(ordered)))
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=3)
    ap.add_argument("--types", default="sale,presale,rent")
    ap.add_argument("--gu", default="", help="특정 구만 (예: 영등포구)")
    ap.add_argument("--baseline", action="store_true", help="새로 채우는 기록을 '기존'으로 표시 (알림 X)")
    args = ap.parse_args()
    only_gu = {g.strip() for g in args.gu.split(",") if g.strip()} or None

    load_env()
    wl, regions, today = Watchlist(), load_regions(), today_str()
    months = months_back(args.months)
    print("수집 시작 %s / 기간 %s~%s" % (today, months[0], months[-1]))
    total = {}
    try:
        for t in [x.strip() for x in args.types.split(",") if x.strip()]:
            m = months
            if t == "rent" and args.months > 12:
                m = months[-12:]  # 전월세는 최근 1년만
            total[t] = collect_type(t, m, wl, regions, today, print, args.baseline, only_gu)
    except ApiError as e:
        print("\n중단: %s" % e)
        sys.exit(2)
    print("\n완료:", {TYPES[t]["label"]: s for t, s in total.items()})


if __name__ == "__main__":
    main()
