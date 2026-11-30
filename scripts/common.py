"""공통 설정: 경로, .env 읽기, 지역·관심단지 목록, 단지 매칭."""
import csv
import os
import re
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config")
DATA = os.path.join(ROOT, "data")
DOCS = os.path.join(ROOT, "docs")

KST = timezone(timedelta(hours=9))

# 전월세는 관심단지 중 준공 N년 이내 신축만 저장 (2026년 기준 → 2016년 이후 준공)
RENT_MAX_AGE = 10

# 거래 유형: 공공데이터포털 API 주소와 저장 방식
TYPES = {
    "sale": {
        "label": "매매",
        "url": "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev",
        "keep": "all",  # 구 전체 저장 (구별 통계용)
    },
    "presale": {
        "label": "분양권·입주권",
        "url": "https://apis.data.go.kr/1613000/RTMSDataSvcSilvTrade/getRTMSDataSvcSilvTrade",
        "keep": "all",
    },
    "rent": {
        "label": "전월세",
        "url": "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent",
        "keep": "watch",  # 양이 많아서 관심단지만 저장
    },
}


def now_kst():
    return datetime.now(KST)


def today_str():
    return now_kst().strftime("%Y-%m-%d")


def load_env():
    """.env 파일이 있으면 읽고, 없으면 환경변수(GitHub Secrets)를 씀."""
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if v and not os.environ.get(k):
                    os.environ[k] = v


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    os.replace(tmp, path)


def load_regions():
    return read_csv(os.path.join(CONFIG, "regions.csv"))


def norm(s):
    return re.sub(r"[\s·\-\(\)]", "", (s or "")).lower()


class Watchlist:
    def __init__(self):
        self.items = []
        for r in read_csv(os.path.join(CONFIG, "watchlist.csv")):
            name = (r.get("이름") or "").strip()
            if not name:
                continue
            kws = [norm(k) for k in (r.get("키워드") or "").split("|") if k.strip()]
            self.items.append({
                "name": name,
                "gu": (r.get("구") or "").strip(),
                "dong": (r.get("동") or "").strip(),
                "kws": kws,
                "memo": (r.get("메모") or "").strip(),
            })

    def match(self, gu, dong, apt):
        """거래 한 건이 어느 관심단지인지 찾음. 없으면 ''."""
        a = norm(apt)
        for it in self.items:
            if it["gu"] and it["gu"] != gu:
                continue
            if it["dong"] and it["dong"] != dong:
                continue
            for k in it["kws"]:
                if k == "*":  # 동 전체: 단지별로 따로 묶음 (예: 압구정 · 현대1차)
                    return "%s · %s" % (it["name"].replace(" 전체", ""), apt)
                if k and k in a:
                    return it["name"]
        return ""


def months_back(n, base=None):
    """최근 n개월의 YYYYMM 목록 (이번 달 포함, 오래된 순)."""
    d = base or now_kst()
    y, m = d.year, d.month
    out = []
    for _ in range(n):
        out.append("%04d%02d" % (y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))
