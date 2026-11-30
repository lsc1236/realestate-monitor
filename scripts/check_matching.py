"""단지 매칭 점검표: 관심단지 키워드에 실제로 어떤 단지명이 잡혔는지 보여줌.

처음 수집 후 한 번 실행해서, 엉뚱한 단지가 섞였거나 빠진 단지가 없는지 확인.
  python3 scripts/check_matching.py
"""
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import load_type  # noqa: E402
from common import ROOT, Watchlist  # noqa: E402


def main():
    wl = Watchlist()
    rows = load_type("sale") + load_type("presale")
    hits = defaultdict(Counter)
    for r in rows:
        if r.get("watch"):
            key = r["watch"].split(" · ")[0] if " · " in r["watch"] else r["watch"]
            hits[key][(r["gu"], r["dong"], r["apt"], r["type"])] += 1
    lines = ["# 단지 매칭 점검표", ""]
    for it in wl.items:
        key = it["name"].replace(" 전체", "") if "*" in it["kws"] else it["name"]
        c = hits.get(key)
        if not c:
            lines.append("- ❓ **%s** — 잡힌 거래 없음 (키워드: %s)" % (it["name"], "|".join(it["kws"])))
            continue
        names = ", ".join("%s %s [%s] %s건" % (d, a, "분양권" if t == "presale" else "매매", n)
                          for (g, d, a, t), n in c.most_common())
        lines.append("- ✅ **%s** — %s" % (it["name"], names))
    out = "\n".join(lines)
    path = os.path.join(ROOT, "매칭점검표.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(out + "\n")
    print(out)
    print("\n저장:", path)


if __name__ == "__main__":
    main()
