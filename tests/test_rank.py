"""rank.py 自测：合成数据，不含真实住处。用法：python3 -B tests/test_rank.py
全部用合成数据，不联网。"""
import csv
import hashlib
import io
import json
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rank  # noqa: E402

HOME = (30.0000, 104.0000)  # 合成住处，GCJ-02
MEAL = "2026-12-21T12:00+08:00"  # 周一


def row(name, verdict="吃过说好", lat=None, lng=None, system="GCJ-02", hours="10:00-22:00", branch="一店", **kw):
    r = {c: "" for c in rank.COLUMNS}
    r.update(来源类型="博主视频", 店名=name, 分店=branch, 核实结论=verdict, 营业时间=hours, 谁说的="甲博主", 出处=f"https://example.com/{name}",
             时间点="01:23", 推荐菜="某菜", 原话="好吃", 营业时间来源="测试", 取数时间="2026-12-21", 地址来源="高德（测试）")
    if lat is not None:
        r.update(纬度=str(lat), 经度=str(lng), 坐标系=system)
    r.update(kw)
    return r


def said(name, source, verdict="推荐", branch="一店", **kw):
    """非视频来源的一行：默认齐全，不带地址和营业时间。"""
    r = {c: "" for c in rank.COLUMNS}
    r.update(来源类型=source, 店名=name, 分店=branch, 核实结论=verdict, 谁说的="某人", 出处=f"https://example.org/{source}/{name}",
             取数时间="2026-12-20", 原话="这家不错")
    if source in rank.SCORED:
        r.update(谁说的="", 原话="", 评分="4.6", 评价数="3210")
    if source == "朋友推荐":
        r.update(谁说的="朋友", 出处="", 取数时间="")
    r.update(kw)
    return r


def cover(**kw):
    """来源清单：默认全查了；kw 里写 来源=(状态, 说明) 覆盖，写 None 去掉这一行。"""
    rows = []
    for t in rank.SOURCES:
        state = kw.get(t, ("查了", ""))
        if state is None:
            continue
        done = state[0] == "查了"
        rows.append({"来源类型": t, "状态": state[0], "怎么查的": "搜店名" if done else "", "日期": "2026-12-20" if done else "", "说明": state[1]})
    return rows


def north(km):
    return HOME[0] + km / 111.2


def write(path, rows, columns=rank.COLUMNS):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


class Rank(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rank-test-"))
        self.n = 0
        self.terms = self.tmp / "terms.txt"
        self.terms.write_text("# 测试词表\n测试住处甲\n样例站北口\n", encoding="utf-8")

    def go(self, rows=None, *extra, meal=MEAL, shops=None, terms=None, out=None, home=HOME, name="测试住处甲", sources=None):
        if shops is None:
            shops = self.tmp / f"shops{self.n}.csv"
            write(shops, rows)
        if not isinstance(sources, Path):
            path = self.tmp / f"sources{self.n}.csv"
            write(path, cover() if sources is None else sources, rank.COVER_COLUMNS)
            sources = path
        self.n += 1
        out = out or (self.tmp / f"out{self.n}")
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = rank.main(["--shops", str(shops), "--sources", str(sources), "--home-lat", str(home[0]), "--home-lng", str(home[1]),
                              "--home-name", name, "--meal", meal, "--terms", str(terms or self.terms),
                              "--out", str(out), *extra])
        return code, out, err.getvalue()

    def groups(self, out):
        return {g: [x["店名"] for x in v] for g, v in
                json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"].items()}

    def ok(self, rows, *extra, **kw):
        code, out, err = self.go(rows, *extra, **kw)
        self.assertEqual(code, 0, err)
        return self.groups(out), out

    # ---- 排序与分组 ----
    def test_order_by_exact_distance(self):
        g, _ = self.ok([row("远店", lat=north(1.123), lng=104.0), row("近店", lat=north(1.067), lng=104.0)])
        self.assertEqual(g["备选"], ["近店", "远店"])

    def test_not_eaten_excluded(self):
        g, _ = self.ok([row("吃过", lat=north(1), lng=104.0), row("招牌", "只拍招牌"), row("休息", "店休"),
                        row("提到", "只是提到"), row("没核", "未核实")])
        self.assertEqual(g["备选"], ["吃过"])
        self.assertEqual(sorted(g["不进备选"]), sorted(["招牌", "休息", "提到", "没核"]))

    def test_unknown_hours_stay_in_picks(self):
        g, out = self.ok([row("没查到", lat=north(0.5), lng=104.0, hours=""), row("开门", lat=north(1), lng=104.0)])
        self.assertEqual(g["备选"], ["开门", "没查到"])
        self.assertIn("没查到", (out / "可公开版.md").read_text(encoding="utf-8"))

    def test_hours(self):
        rows = [row("夜宵", lat=north(1), lng=104.0, hours="17:00-02:00"),
                row("两段", lat=north(1.1), lng=104.0, hours="10:30-14:00,17:00-21:30")]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], ["两段"])
        self.assertEqual(g["饭点不开门"], ["夜宵"])
        g, _ = self.ok(rows, meal="2026-12-22T01:00+08:00")
        self.assertEqual(g["备选"], ["夜宵"])

    def test_hours_invalid(self):
        for bad in ("17:00-24:30", "23:00-24:59", "11:00-11:00", "中午"):
            code, _, err = self.go([row("坏", lat=north(1), lng=104.0, hours=bad)])
            self.assertEqual(code, 1, bad)
        g, _ = self.ok([row("全天", lat=north(1), lng=104.0, hours="00:00-24:00")], meal="2026-12-22T03:00+08:00")
        self.assertEqual(g["备选"], ["全天"])

    def test_timezone(self):
        rows = [row("午市", lat=north(1), lng=104.0, hours="11:00-13:30")]
        for meal in ("2026-12-21T12:00+08:00", "2026-12-21T04:00+00:00", "2026-12-21T13:00+09:00"):
            g, _ = self.ok(rows, meal=meal)
            self.assertEqual(g["备选"], ["午市"], meal)

    def test_rest_days_and_status(self):
        rows = [row("周一休", lat=north(1), lng=104.0, 休息日="周一"),
                row("今天休", lat=north(1.1), lng=104.0, 休息日="2026-12-21"),
                row("暂停", lat=north(1.2), lng=104.0, 营业状态="暂停营业"),
                row("搬了", lat=north(1.3), lng=104.0, hours="", 营业状态="已搬迁待核"),
                row("周二休", lat=north(1.4), lng=104.0, 休息日="周二")]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], ["周二休"])
        self.assertEqual(sorted(g["饭点不开门"]), ["今天休", "周一休"])
        self.assertEqual(sorted(g["暂停或搬迁"]), ["搬了", "暂停"])

    def test_branch_pending(self):
        rows = [row("名店", lat=north(1.1), lng=104.0, branch="待定（东店）", 地址="东街1号"),
                row("名店", lat=north(2.2), lng=104.0, branch="待定（西店）", 地址="西街2号")]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], [])
        self.assertEqual(g["待核"], ["名店", "名店"])

    def test_evidence_required(self):
        rows = [row("无证据", lat=north(1), lng=104.0, 出处="", 时间点="", 原话=""),
                row("没吃上", lat=north(1.1), lng=104.0, 原话="今天没吃上，看着香"),
                row("缺来源", lat=north(1.2), lng=104.0, 营业时间来源=""),
                row("齐全", lat=north(1.3), lng=104.0)]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], ["齐全"])
        self.assertEqual(sorted(g["待核"]), sorted(["无证据", "没吃上", "缺来源"]))

    def test_merge_order_independent(self):
        a = row("合并", branch="一店")
        b = row("合并", lat=north(1), lng=104.0, branch="一店", 出处="https://example.com/v2")
        for rows in ([a, b], [b, a]):
            g, _ = self.ok(rows)
            self.assertEqual(g["备选"], ["合并"])
        c = row("冲突", lat=north(1), lng=104.0, hours="17:00-21:00")
        d = row("冲突", lat=north(1), lng=104.0, hours="11:00-21:00", 出处="https://example.com/v3")
        g, _ = self.ok([c, d])
        self.assertEqual(g["待核"], ["冲突"])

    def test_same_name_different_address(self):
        rows = [row("同名", lat=north(1), lng=104.0, branch="", 地址="甲街11号"),
                row("同名", lat=north(3), lng=104.0, branch="", 地址="乙街22号", 出处="https://example.com/x")]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], ["同名", "同名"])

    def test_revisit_count(self):
        d = north(1)
        rows = [row("复访", lat=d, lng=104.0, 出处="https://example.com/v1"), row("复访", lat=d, lng=104.0, 出处="https://example.com/v2"),
                row("复制", lat=d, lng=104.0, 出处="https://example.com/c1"), row("复制", lat=d, lng=104.0, 出处="https://example.com/c1")]
        _, out = self.ok(rows)
        log = {x["店名"]: x for x in json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]["备选"]}
        self.assertEqual(log["复访"]["到访次数"], 2)
        self.assertEqual(log["复制"]["到访次数"], 1)

    # ---- 可公开版 ----
    def test_public_bands_no_home_no_link(self):
        _, out = self.ok([row("楼下", lat=north(0.1), lng=104.0), row("近店", lat=north(2), lng=104.0)])
        public = (out / "可公开版.md").read_text(encoding="utf-8")
        private = (out / "备选单.md").read_text(encoding="utf-8")
        self.assertNotIn("测试住处甲", public)
        self.assertIn("测试住处甲", private)
        self.assertIn("1 公里内", public)
        self.assertIn("1 至 3 公里", public)
        self.assertNotIn("0 公里", public.replace("10 公里", ""))
        self.assertNotIn("https://", public)
        self.assertIn("https://", private)

    def test_public_privacy_variants(self):
        terms = self.tmp / "terms-hotel.txt"
        terms.write_text("\ufeffHotel Delta\n云栖样例酒店\n测试住处甲\n", encoding="utf-8")  # 首行带 BOM
        for said in ("就在 HOTEL DELTA 楼下", "云栖 样例酒店对面", "云栖**样例**酒店旁边", "坐标 30.0001,104.0002 这里"):
            code, out, err = self.go([row("店", lat=north(1), lng=104.0, 推荐菜=said)], terms=terms)
            self.assertEqual(code, 1, said)
            self.assertFalse(out.exists(), said)

        g, _ = self.ok([row("店", lat=north(1), lng=104.0, 推荐菜="店在 30.5123,104.6234")], terms=terms)
        self.assertEqual(g["备选"], ["店"])

    def test_terms_required(self):
        empty = self.tmp / "empty.txt"
        empty.write_text("# 只有注释\n\n", encoding="utf-8")
        code, _, err = self.go([row("店", lat=north(1), lng=104.0)], terms=empty)
        self.assertEqual(code, 1)
        self.assertIn("没有有效的词", err)
        code, _, err = self.go([row("店", lat=north(1), lng=104.0)], terms=self.tmp / "nope.txt")
        self.assertEqual(code, 1)

    # ---- 报错路径 ----
    def test_bad_csv(self):
        p = self.tmp / "dup.csv"
        p.write_text(",".join(rank.COLUMNS + ["核实结论"]) + "\n" + ",".join(["x"] * (len(rank.COLUMNS) + 1)) + "\n", encoding="utf-8")
        code, _, err = self.go(shops=p)
        self.assertEqual(code, 1)
        self.assertIn("列名重复", err)
        r = row("逗号", lat=north(1), lng=104.0)
        line = ",".join(r[c] for c in rank.COLUMNS).replace("10:00-22:00", "10:00-14:00,17:00-22:00")
        p = self.tmp / "comma.csv"
        p.write_text(",".join(rank.COLUMNS) + "\n" + line + "\n", encoding="utf-8")
        code, _, err = self.go(shops=p)
        self.assertEqual(code, 1)
        self.assertIn("格", err)
        p = self.tmp / "quote.csv"
        good = ",".join(row("乙", lat=north(1), lng=104.0)[c] for c in rank.COLUMNS)
        bad = ",".join(row("甲", lat=north(1), lng=104.0)[c] for c in rank.COLUMNS[:-1]) + ',"没闭合'
        p.write_text(",".join(rank.COLUMNS) + "\n" + bad + "\n" + good + "\n", encoding="utf-8")
        code, _, err = self.go(shops=p)
        self.assertEqual(code, 1)

    def test_bad_values(self):
        rows = [row("店", lat=north(1), lng=104.0)]
        for args, home in ((["--max-km", "nan"], HOME), (["--max-km", "-1"], HOME), ([], (104.0, 30.0)),
                           ([], (float("nan"), 104.0)), ([], (30.0, 464.0))):
            code, _, _ = self.go(rows, *args, home=home)
            self.assertEqual(code, 1, (args, home))
        code, _, _ = self.go(rows, meal="2026-12-21T25:00+08:00")
        self.assertEqual(code, 1)
        code, _, _ = self.go(rows, name="   ")
        self.assertEqual(code, 1)
        code, _, err = self.go([row("坏", "好吃")])
        self.assertEqual(code, 1)
        self.assertIn("核实结论不合法", err)
        p = self.tmp / "missing.csv"
        write(p, [row("缺列")], [c for c in rank.COLUMNS if c != "坐标系"])
        code, _, err = self.go(shops=p)
        self.assertEqual(code, 1)
        self.assertIn("缺列", err)

    def test_empty_value_words(self):
        g, _ = self.ok([row("未查", lat=None, hours="未查到", 纬度="未查到", 经度="未查到")])
        self.assertEqual(g["待补坐标"], ["未查"])

    def test_outputs_safe(self):
        shops = self.tmp / "s.csv"
        write(shops, [row("近店", lat=north(1), lng=104.0)])
        before = hashlib.sha256(shops.read_bytes()).hexdigest()
        full = self.tmp / "full"
        full.mkdir()
        (full / "备选单.md").write_text("占位", encoding="utf-8")
        alias = self.tmp / "nothere" / ".." / "full"
        code, _, _ = self.go(shops=shops, out=alias)
        self.assertEqual(code, 1)
        self.assertEqual((full / "备选单.md").read_text(encoding="utf-8"), "占位")
        self.assertEqual(hashlib.sha256(shops.read_bytes()).hexdigest(), before)

    # ---- 坐标系 ----
    def test_coordinate_systems(self):
        def gcj_to_bd(lat, lng):  # 通行正算式，只用于往返核对
            x, y = lng, lat
            z = math.sqrt(x*x + y*y) + 0.00002*math.sin(y*math.pi*3000/180)
            t = math.atan2(y, x) + 0.000003*math.cos(x*math.pi*3000/180)
            return z*math.sin(t)+0.006, z*math.cos(t)+0.0065
        gcj = (30.657438, 104.065845)
        self.assertLess(rank.km(rank.bd_to_gcj(*gcj_to_bd(*gcj)), gcj), 0.001)
        moved = rank.wgs_to_gcj(30.659862, 104.063342)
        self.assertTrue(0.2 < rank.km(moved, (30.659862, 104.063342)) < 0.8)  # 成都一带偏移几百米
        self.assertEqual(rank.wgs_to_gcj(48.85, 2.35), (48.85, 2.35))  # 国外不偏移
        # 住处给 WGS-84、店给 BD-09，同一个地点距离接近 0
        bd = gcj_to_bd(*rank.wgs_to_gcj(*HOME))
        g, out = self.ok([row("同点", lat=bd[0], lng=bd[1], system="BD-09")], "--home-system", "WGS-84")
        d = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]["备选"][0]["直线距离公里"]
        self.assertLess(d, 0.01)


    def test_order_independent_points(self):
        from itertools import permutations
        lats = [north(1.0), north(1.0) + 0.0012, north(1.0) + 0.0024]  # 两端相距约 267 米
        results = set()
        for perm in permutations(lats):
            rows = [row("三点", lat=x, lng=104.0, 出处=f"https://example.com/{i}") for i, x in enumerate(perm)]
            g, _ = self.ok(rows)
            results.add((tuple(g["备选"]), tuple(g["待核"])))
        self.assertEqual(results, {((), ("三点",))})

    def test_max_km_crossing(self):
        rows = [row("跨界", lat=north(0.95), lng=104.0, 出处="https://example.com/a"),
                row("跨界", lat=north(0.99) + 0.0005, lng=104.0, 出处="https://example.com/b")]
        out = set()
        for rs in (rows, rows[::-1]):
            g, _ = self.ok(rs, "--max-km", "1")
            out.add((tuple(g["备选"]), tuple(g["太远"]), tuple(g["待核"])))
        self.assertEqual(len(out), 1)

    def test_source_choice(self):
        a = row("来源", lat=north(1), lng=104.0, 营业时间来源="", 取数时间="")
        b = row("来源", lat=north(1), lng=104.0, 出处="https://example.com/b")
        for rs in ([a, b], [b, a]):
            g, _ = self.ok(rs)
            self.assertEqual(g["备选"], ["来源"])

    def test_branch_link(self):
        a = row("分店", lat=north(1), lng=104.0, branch="东店", 地址="东街1号")
        b = row("分店", lat=north(1), lng=104.0, branch="", 地址="东街1号", 营业状态="已停业", 出处="https://example.com/b")
        for rs in ([a, b], [b, a]):
            g, _ = self.ok(rs)
            self.assertEqual(g["暂停或搬迁"], ["分店"])
            self.assertEqual(g["备选"], [])

    def test_systems_merge(self):
        def gcj_to_bd(lat, lng):
            z = math.sqrt(lng*lng + lat*lat) + 0.00002*math.sin(lat*math.pi*3000/180)
            t = math.atan2(lat, lng) + 0.000003*math.cos(lng*math.pi*3000/180)
            return z*math.sin(t)+0.006, z*math.cos(t)+0.0065
        bd = gcj_to_bd(north(1), 104.0)
        rows = [row("两系", lat=north(1), lng=104.0, branch=""),
                row("两系", lat=bd[0], lng=bd[1], system="BD-09", branch="", 营业状态="已停业", 出处="https://example.com/b")]
        g, _ = self.ok(rows)
        self.assertEqual(g["暂停或搬迁"], ["两系"])

    def test_contradiction_and_dishes(self):
        rows = [row("矛盾", lat=north(1), lng=104.0, 出处="https://example.com/v1", 时间点="02:13"),
                row("矛盾", "店休", lat=north(1), lng=104.0, 出处="https://example.com/v1", 时间点="02:13", 原话="今天没吃上")]
        g, _ = self.ok(rows)
        self.assertEqual(g["待核"], ["矛盾"])
        rows = [row("菜", lat=north(1), lng=104.0, 推荐菜="豆腐"),
                row("菜", "只是提到", lat=north(1), lng=104.0, 推荐菜="烤鱼", 原话="没吃过烤鱼", 出处="https://example.com/2")]
        _, out = self.ok(rows)
        public = (out / "可公开版.md").read_text(encoding="utf-8")
        self.assertIn("豆腐", public)
        self.assertNotIn("烤鱼", public)

    def test_denials(self):
        for said in ("今天店休，没开，白跑了", "今天没有吃到，店家歇业", "这一家我没吃过"):
            g, _ = self.ok([row("否认", lat=north(1), lng=104.0, 原话=said)])
            self.assertEqual(g["待核"], ["否认"], said)

    def test_fragments(self):
        d = north(1)
        rows = [row("片段", lat=d, lng=104.0, 出处=f"https://example.com/v1#t={t}") for t in (12, 23, 34)]
        rows += [row("复访", lat=d, lng=104.0, 出处="https://example.com/v3"),
                 row("复访", lat=d, lng=104.0, 出处="https://example.com/v4")]
        g, out = self.ok(rows, "--top", "1")
        self.assertEqual(g["备选"][0], "复访")

    def test_rest_days(self):
        for bad in ("2026-02-30", "周一,周八", "周八,周一", "周一,随便乱写"):
            code, _, err = self.go([row("休", lat=north(1), lng=104.0, 休息日=bad)])
            self.assertEqual(code, 1, bad)
        night = "2026-12-22T01:00+08:00"  # 周二凌晨 1 点，属于周一晚档
        g, _ = self.ok([row("周一休夜宵", lat=north(1), lng=104.0, hours="17:00-02:00", 休息日="周一"),
                        row("周二休夜宵", lat=north(1.1), lng=104.0, hours="17:00-02:00", 休息日="周二")], meal=night)
        self.assertEqual(g["备选"], ["周二休夜宵"])
        self.assertEqual(g["饭点不开门"], ["周一休夜宵"])

    def test_strict_csv(self):
        head = ",".join(rank.COLUMNS) + "\n"
        good = ",".join(row("好", lat=north(1), lng=104.0)[c] for c in rank.COLUMNS)
        cases = {"lastquote": head + good[:-1] + '"没闭合\n', "quotejunk": head + good.replace("好吃", '"临时"店休') + "\n"}
        for name, text in cases.items():
            p = self.tmp / f"{name}.csv"
            p.write_text(text, encoding="utf-8")
            code, _, err = self.go(shops=p)
            self.assertEqual(code, 1, name)
        p = self.tmp / "multiline.csv"
        r = row("跨行", lat=north(1), lng=104.0, 原话="第一行\n第二行\u2028还有")
        write(p, [r])
        code, _, err = self.go(shops=p)
        self.assertEqual(code, 0, err)

    def test_placeholders(self):
        for kw in (dict(时间点="02:99"), dict(出处="待补"), dict(取数时间="待查")):
            g, _ = self.ok([row("占位", lat=north(1), lng=104.0, **kw)])
            self.assertEqual(g["待核"], ["占位"], kw)

    def test_privacy(self):
        bad = ["就在测试\u200b住处甲楼下", "就在测试，住处甲楼下", "<b>测试</b>住处甲", "测试&nbsp;住处甲",
               "坐标３０．０００１，１０４．０００２", "定位30.0001，人均28.50元，经度104.0002", "坐标30.0,104.0",
               "坐标 30%2E0001%2C104%2E0002"]
        for said in bad:
            code, out, err = self.go([row("店", lat=north(1), lng=104.0, 推荐菜=said)])
            self.assertEqual(code, 1, said)
            self.assertFalse(out.exists(), said)
        g, _ = self.ok([row("店", lat=north(1), lng=104.0, 推荐菜="米饭套餐30.12元，四人餐104.77元")])
        self.assertEqual(g["备选"], ["店"])
        # 原话里的网址整段从可公开版删掉（连同网址里编码的坐标）
        _, out = self.ok([row("店", lat=north(1), lng=104.0, 推荐菜="看这里 https://m.example.com/?origin=30%2E0001%2C104%2E0002 好吃")])
        public = (out / "可公开版.md").read_text(encoding="utf-8")
        self.assertNotIn("example.com", public)
        self.assertNotIn("30%2E0001", public)
        self.assertIn("［链接略］", public)

    def test_terms_must_have_home(self):
        terms = self.tmp / "old.txt"
        terms.write_text("其他城市旧站\n", encoding="utf-8")
        code, _, err = self.go([row("店", lat=north(1), lng=104.0)], terms=terms)
        self.assertEqual(code, 1)
        self.assertIn("没有本次住处名", err)

    def test_misc_inputs(self):
        for hours in (",,,", "，", "至"):
            code, _, _ = self.go([row("怪", lat=north(1), lng=104.0, hours=hours)])
            self.assertEqual(code, 1, hours)
        code, _, _ = self.go([row("店", lat=north(1), lng=104.0)], meal="2026-12-21T12:00+08:60")
        self.assertEqual(code, 1)
        code, _, _ = self.go([row("店", lat=north(1), lng=104.0)], terms=self.tmp)
        self.assertEqual(code, 1)
        f = self.tmp / "afile"
        f.write_text("x", encoding="utf-8")
        code, _, _ = self.go([row("店", lat=north(1), lng=104.0)], out=f / "sub")
        self.assertEqual(code, 1)
        junk = self.tmp / "junk.txt"
        junk.write_text("测试住处甲\n---\n", encoding="utf-8")
        g, _ = self.ok([row("店", lat=north(1), lng=104.0)], terms=junk)
        self.assertEqual(g["备选"], ["店"])

    def test_log_open_values(self):
        rows = [row("开", lat=north(1), lng=104.0), row("未知", lat=north(1.1), lng=104.0, hours=""),
                row("晚市", lat=north(1.2), lng=104.0, hours="17:00-21:00"), row("周休", lat=north(1.3), lng=104.0, 休息日="周一")]
        _, out = self.ok(rows)
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        val = {x["店名"]: x["饭点开门"] for v in log.values() for x in v}
        self.assertEqual(val, {"开": True, "未知": None, "晚市": False, "周休": False})


    def test_public_has_no_quotes(self):
        _, out = self.ok([row("店", lat=north(1), lng=104.0, 原话="人均 < 50，测试住处甲旁边，分量 > 两人份")])
        public = (out / "可公开版.md").read_text(encoding="utf-8")
        self.assertNotIn("人均", public)
        self.assertNotIn("测试住处甲", public)

    def test_angle_brackets(self):
        for dish in ("人均 < 50，测试住处甲旁边，分量 > 两人份", "午饭<30元 测试住处甲旁 晚餐>50元"):
            code, out, _ = self.go([row("店", lat=north(1), lng=104.0, 推荐菜=dish)])
            self.assertEqual(code, 1, dish)

    def test_links_kept_apart(self):
        rows = [row("西面馆", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa"),
                row("西面馆", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=bbbbbbbbbbb"),
                row("东面馆", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=ccccccccccc")]
        g, out = self.ok(rows, "--top", "1")
        self.assertEqual(g["备选"][0], "西面馆")
        rows = [row("抖店", lat=north(1), lng=104.0, 出处="https://www.douyin.com/user/x?modal_id=111"),
                row("抖店", "店休", lat=north(1), lng=104.0, 出处="https://www.douyin.com/user/x?modal_id=222", 原话="店休")]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], ["抖店"])
        g, _ = self.ok([row("同条", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa&t=30"),
                        row("同条", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa&t=90")])
        _, out = self.ok([row("同条", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa&t=30"),
                          row("同条", lat=north(1), lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa&t=90")])
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]["备选"]
        self.assertEqual(log[0]["到访次数"], 1)
        _, out = self.ok([row("菜", lat=north(1), lng=104.0, 推荐菜="豆腐 https://example.com/menu，火候正好"),
                          row("菜", lat=north(1), lng=104.0, 推荐菜="鱼香肉丝", 出处="https://example.com/2"),
                          row("菜", lat=north(1), lng=104.0, 谁说的="甲博主（https://example.com/p?id=7）", 出处="https://example.com/3")])
        public = (out / "可公开版.md").read_text(encoding="utf-8")
        self.assertIn("鱼香肉丝", public)
        self.assertIn("火候正好", public)
        self.assertNotIn("example.com", public)

    def test_placeholders_everywhere(self):
        rows = [row("占位店", lat=north(1), lng=104.0, branch="待补", 地址="甲街1号"),
                row("占位店", lat=north(1.1), lng=104.0, branch="待补", 地址="乙街2号", 出处="https://example.com/x")]
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], [])
        self.assertEqual(g["待核"], ["占位店", "占位店"])
        _, out = self.ok([row("菜", lat=north(1), lng=104.0, 推荐菜="待补")])
        self.assertNotIn("待补", (out / "可公开版.md").read_text(encoding="utf-8"))

    def test_home_name_exact(self):
        for words in ("酒店\n", "住处甲\n", "春熙路\n"):
            terms = self.tmp / f"t{len(words)}.txt"
            terms.write_text(words, encoding="utf-8")
            code, _, err = self.go([row("店", lat=north(1), lng=104.0)], terms=terms)
            self.assertEqual(code, 1, words)

    def test_coordinates(self):
        for dish in ("坐标30.\u200b0001,104.\u200b0002", "坐标30.0001,104.0002.", "坐标30.<b>0001</b>,104.0002",
                     "定位30.001，104.001米线店旁边", "坐标 30.000, 104.000."):
            code, _, _ = self.go([row("店", lat=north(1), lng=104.0, 推荐菜=dish)])
            self.assertEqual(code, 1, dish)

    def test_two_branches_not_chained(self):
        east, west = north(1.0), north(1.0) + 0.00072  # 相距约 80 米
        mid = (east + west) / 2
        rows = [row("面馆", lat=east, lng=104.0, branch="东店", 地址="东街1号", 出处="https://example.com/e"),
                row("面馆", lat=west, lng=104.0, branch="西店", 地址="西街2号", 出处="https://example.com/w"),
                row("面馆", lat=mid, lng=104.0, branch="", 地址="", 出处="https://example.com/m")]
        from itertools import permutations
        seen = set()
        for perm in permutations(rows):
            g, _ = self.ok(list(perm))
            seen.add((tuple(sorted(g["备选"])), tuple(g["待核"])))
        self.assertEqual(seen, {(("面馆", "面馆"), ("面馆",))})

    def test_log_open(self):
        rows = [row("停业", lat=north(1), lng=104.0, 营业状态="已停业"), row("暂停", lat=north(1.1), lng=104.0, 营业状态="暂停营业"),
                row("搬了", lat=north(1.2), lng=104.0, 营业状态="已搬迁待核"),
                row("周休没吃", "只是提到", lat=north(1.3), lng=104.0, 休息日="周一")]
        _, out = self.ok(rows)
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        val = {x["店名"]: x["饭点开门"] for v in log.values() for x in v}
        self.assertEqual(val, {"停业": False, "暂停": False, "搬了": None, "周休没吃": False})

    def test_sources_shown(self):
        _, out = self.ok([row("缺来源", lat=north(1), lng=104.0, 营业时间来源="", 取数时间="2026-12-21")])
        private = (out / "备选单.md").read_text(encoding="utf-8")
        self.assertIn("2026-12-21）", private)
        _, out = self.ok([row("两址", lat=north(1), lng=104.0, branch="", 地址="北街1号", 地址来源="地图甲"),
                          row("两址", lat=north(1), lng=104.0, branch="", 地址="南街2号", 地址来源="地图乙", 出处="https://example.com/b")])
        private = (out / "备选单.md").read_text(encoding="utf-8")
        self.assertIn("北街1号（地图甲）", private)
        self.assertIn("南街2号（地图乙）", private)

    def test_bad_dates_links(self):
        for kw in (dict(取数时间="2026-12-210"), dict(取数时间="2026-12-21 25:61"), dict(取数时间="2026-12-21乱写"),
                   dict(出处="https://"), dict(出处="https://待补"), dict(出处="https:// 复制链接")):
            g, _ = self.ok([row("坏", lat=north(1), lng=104.0, **kw)])
            self.assertEqual(g["待核"], ["坏"], kw)

    def test_rest_only_separators(self):
        for rest in ("，", "，、；", ",,,"):
            code, _, _ = self.go([row("休", lat=north(1), lng=104.0, 休息日=rest)])
            self.assertEqual(code, 1, rest)

    def test_denials_more(self):
        for said in ("这家今天没开，换一家。", "这家关门，换了一家。", "今天没有吃上，换了一家。"):
            g, _ = self.ok([row("否认", lat=north(1), lng=104.0, 原话=said)])
            self.assertEqual(g["待核"], ["否认"], said)
        g, _ = self.ok([row("复核过", lat=north(1), lng=104.0, 原话="上次来没吃上，今天终于吃到了", 备注="否认已复核")])
        self.assertEqual(g["备选"], ["复核过"])

    def test_ascii_quotes_rejected(self):
        for col, val in (("原话", '他说"好吃'), ("备注", '临时"店休')):
            p = self.tmp / f"q{col}.csv"
            r = row("引号", lat=north(1), lng=104.0)
            r[col] = val
            p.write_text(",".join(rank.COLUMNS) + "\n" + ",".join(r[c] for c in rank.COLUMNS) + "\n", encoding="utf-8")
            code, _, err = self.go(shops=p)
            self.assertEqual(code, 1, col)
            self.assertIn("英文双引号", err)


    def test_placeholder_status_rest_branch(self):
        for kw in (dict(营业状态="待核"), dict(休息日="待查"), dict(branch="待补")):
            g, _ = self.ok([row("占位", lat=north(1), lng=104.0, **kw)])
            self.assertEqual(g["待核"], ["占位"], kw)

    def test_prices_not_links(self):
        _, out = self.ok([row("价", lat=north(1), lng=104.0, 推荐菜="牛杂 12.5/碗；串串 0.5/串；No.1/招牌牛杂（见 https://example.com/a）")])
        public = (out / "可公开版.md").read_text(encoding="utf-8")
        for s in ("12.5/碗", "0.5/串", "No.1/招牌牛杂", "）"):
            self.assertIn(s, public)
        self.assertNotIn("example.com", public)

    def test_empty_words_not_dishes(self):
        _, out = self.ok([row("空", lat=north(1), lng=104.0, 推荐菜="未查到")])
        self.assertNotIn("未查到 |", (out / "可公开版.md").read_text(encoding="utf-8").replace("营业时间", ""))

    def test_loose_assignment_order(self):
        east, west = north(1.0), north(1.0) + 0.003
        a = row("店", lat=east, lng=104.0, branch="东店", 地址="东街1号", 出处="https://example.com/e")
        b = row("店", lat=west, lng=104.0, branch="西店", 地址="西街2号", 出处="https://example.com/w")
        c = row("店", lat=east, lng=104.0, branch="", 地址="", 出处="https://example.com/c")
        d = row("店", lat=west, lng=104.0, branch="", 地址="", 出处="https://example.com/d")
        from itertools import permutations
        seen = set()
        for perm in permutations([a, b, c, d]):
            _, out = self.ok(list(perm))
            log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
            seen.add(tuple(sorted((x["分店"], x["到访次数"]) for v in log.values() for x in v)))
        self.assertEqual(seen, {(("东店", 2), ("西店", 2))})


    def test_home_name_exact_only(self):
        terms = self.tmp / "longer.txt"
        terms.write_text("机场测试住处甲\n样例站北口\n", encoding="utf-8")
        code, _, err = self.go([row("店", lat=north(1), lng=104.0)], terms=terms)
        self.assertEqual(code, 1)
        self.assertIn("没有本次住处名", err)

    def test_status_conflict_unknown(self):
        rows = [row("矛盾", lat=north(1), lng=104.0, 营业状态="正常"),
                row("矛盾", lat=north(1), lng=104.0, 营业状态="已停业", 出处="https://example.com/2")]
        _, out = self.ok(rows)
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        self.assertEqual([x["饭点开门"] for x in log["待核"]], [None])

    def test_share_params(self):
        d = north(1)
        rows = [row("西", lat=d, lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa&si=one"),
                row("西", lat=d, lng=104.0, 出处="https://www.youtube.com/watch?v=aaaaaaaaaaa&si=two"),
                row("东", lat=d, lng=104.0, 出处="https://www.youtube.com/watch?v=ccccccccccc")]
        _, out = self.ok(rows)
        log = {x["店名"]: x["到访次数"] for x in json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]["备选"]}
        self.assertEqual(log, {"西": 1, "东": 1})

    def test_all_reasons_kept(self):
        g, out = self.ok([row("全", lat=north(1), lng=104.0, 营业状态="已停业", 休息日="周一")])
        reason = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]["暂停或搬迁"][0]["原因"]
        self.assertIn("已停业", reason)
        self.assertIn("休息", reason)

    def test_split_sources_shown_apart(self):
        rows = [row("拆", lat=north(1), lng=104.0, 营业时间来源="地图甲", 取数时间=""),
                row("拆", lat=north(1), lng=104.0, 营业时间来源="", 取数时间="2026-12-21", 出处="https://example.com/2")]
        _, out = self.ok(rows)
        private = (out / "备选单.md").read_text(encoding="utf-8")
        self.assertIn("地图甲，取数时间未记", private)
        self.assertIn("来源未记，2026-12-21", private)

    # ---- 多来源（2.0） ----
    def reports(self, out):
        return (out / "备选单.md").read_text(encoding="utf-8"), (out / "可公开版.md").read_text(encoding="utf-8")

    def log(self, out, group="备选"):
        return {x["店名"]: x for x in json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"][group]}

    def test_shop_without_blogger(self):
        """起因：只看两位博主，朋友推荐的店一开始就不在资料里。"""
        rows = [row("博主店", lat=north(1), lng=104.0),
                said("砂锅店", "朋友推荐", 地址="青街1号", 纬度=str(north(3)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图"),
                said("砂锅店", "全网搜索")]
        g, out = self.ok(rows)
        self.assertEqual(g["备选"], ["博主店", "砂锅店"])  # 砂锅店两类来源，但营业时间没查到，排在公示时间开门的后面
        self.assertEqual(self.log(out)["砂锅店"]["几类来源推荐"], ["全网", "朋友"])
        rows[1].update(营业时间="10:00-22:00", 营业时间来源="地图", 取数时间="2026-12-20")
        g, _ = self.ok(rows)
        self.assertEqual(g["备选"], ["砂锅店", "博主店"])
        g, _ = self.ok(rows, "--sort", "距离")
        self.assertEqual(g["备选"], ["博主店", "砂锅店"])

    def test_same_company_counts_once(self):
        base = dict(地址="青街1号", 纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图")
        _, out = self.ok([said("店", "大众点评", **base), said("店", "美团", 评分="4.8", 评价数="1.2万")])
        self.assertEqual(self.log(out)["店"]["几类来源推荐"], ["点评／美团"])
        private, public = self.reports(out)
        self.assertIn("只有 1 类来源推荐（点评／美团）", private)
        self.assertIn("大众点评 4.6 分（3210条，2026-12-20）", private)
        self.assertIn("美团 4.8 分", public)

    def test_sources_required(self):
        shop = [row("店", lat=north(1), lng=104.0)]
        for name in rank.MUST:
            code, out, err = self.go(shop, sources=cover(**{name: None}))
            self.assertEqual(code, 1, name)
            self.assertIn(name, err)
            self.assertFalse(out.exists())
        for bad, word in ((("没查成", ""), "原因"), (("不适用", "待补"), "原因"), (("大概查了", "x"), "状态不合法"), (("", ""), "状态不合法")):
            code, _, err = self.go(shop, sources=cover(小红书=bad))
            self.assertEqual(code, 1, bad)
            self.assertIn(word, err)
        for col in ("怎么查的", "日期"):
            c = cover()
            c[2][col] = ""
            code, _, err = self.go(shop, sources=c)
            self.assertEqual(code, 1, col)
            self.assertIn("怎么查的和日期", err)
        code, _, err = self.go(shop, sources=cover() + cover()[:1])
        self.assertEqual(code, 1)
        self.assertIn("两行", err)
        code, _, err = self.go(shop, sources=self.tmp / "没有.csv")
        self.assertEqual(code, 1)
        self.assertIn("来源清单不存在", err)

    def test_cover_must_match_rows(self):
        rows = [row("店", lat=north(1), lng=104.0), said("店", "小红书")]
        for c in (cover(小红书=("没查成", "要登录")), cover(小红书=("不适用", "用户不用"))):
            code, _, err = self.go(rows, sources=c)
            self.assertEqual(code, 1)
            self.assertIn("小红书", err)
        code, _, err = self.go([row("店", lat=north(1), lng=104.0), said("店", "朋友推荐")], sources=cover(朋友推荐=None))
        self.assertEqual(code, 1)
        self.assertIn("来源清单里没有这一类", err)

    def test_missing_sources_told(self):
        c = cover(小红书=("没查成", "网页要登录，测试住处甲附近没信号"), 美团=("没查成", "只有手机能看"))
        _, out = self.ok([row("店", lat=north(1), lng=104.0)], sources=c)
        private, public = self.reports(out)
        for text in (private, public):
            self.assertIn("没查成：小红书、美团。那里有没有更好的店，这份单子不知道。", text)
        self.assertIn("网页要登录", private)
        self.assertNotIn("网页要登录", public)  # 说明里可能带住处，不进可公开版
        _, out = self.ok([row("店", lat=north(1), lng=104.0)])
        self.assertNotIn("没查成", self.reports(out)[0])

    def test_silent_sources_listed(self):
        _, out = self.ok([row("店", lat=north(1), lng=104.0), said("店", "大众点评", "只是提到")], sources=cover(美团=("没查成", "x")))
        private, _ = self.reports(out)
        line = next(x for x in private.splitlines() if x.startswith("| 1 | 店 |"))
        self.assertIn("| 全网搜索、小红书、当地平台、朋友推荐 |", line)  # 查了没提到的才列；没查成的不列
        self.assertIn("只有 1 类来源推荐（博主），点评／美团提到了但没推荐", private)

    def test_against(self):
        base = dict(地址="青街1号", 纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图")
        g, out = self.ok([said("差店", "小红书", "不推荐", **base), said("两说", "小红书", **base), said("两说", "全网搜索", "不推荐", 差评要点="上菜慢")])
        self.assertEqual(g["不进备选"], ["差店"])
        self.assertEqual(g["有争议"], ["两说"])  # 一类说好、一类说不好，不进前几名
        self.assertEqual(g["备选"], [])
        private, public = self.reports(out)
        self.assertIn("1 类来源推荐，1 类来源说不好", private)
        self.assertNotIn("两说", public)
        self.assertIn("另有 1 家有人推荐也有人说不好，没放进来", public)
        g, out = self.ok([said("两说", "小红书", **base), said("两说", "朋友推荐"), said("两说", "全网搜索", "不推荐", 差评要点="上菜慢"),
                          said("都说好", "小红书", **{**base, "地址": "青街9号", "纬度": str(north(3))}), said("都说好", "朋友推荐")])
        self.assertEqual(g["备选"], ["都说好", "两说"])  # 类数一样，没人说不好的在前，哪怕远一点
        private, public = self.reports(out)
        for text in (private, public):
            self.assertIn("另有 1 条不推荐", text)
        self.assertIn("全网搜索：上菜慢", private)

    def test_recommend_needs_proof(self):
        base = dict(地址="青街1号", 纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图")
        cases = [("小红书", dict(出处="")), ("小红书", dict(出处="小红书某篇笔记")), ("小红书", dict(原话="")), ("小红书", dict(谁说的="待补")),
                 ("小红书", dict(取数时间="昨天")), ("大众点评", dict(评分="")), ("大众点评", dict(评分="", 评价数="", 原话="大家都说好")), ("美团", dict(评价数="")), ("朋友推荐", dict(原话=""))]
        for source, kw in cases:
            g, _ = self.ok([said("店", source, **{**base, **kw})])
            self.assertEqual(g["待核"], ["店"], (source, kw))
        for source, kw in (("朋友推荐", {}), ("大众点评", dict(评分="", 评价数="", 原话="2026 年必吃榜")), ("大众点评", dict(出处="截图 2026-12-20")), ("小红书", dict(出处="用户截图2026-12-20"))):
            g, _ = self.ok([said("店", source, **{**base, **kw})])
            self.assertEqual(g["备选"], ["店"], (source, kw))
        g, _ = self.ok([said("店", "小红书", **{**base, "出处": "截图 2026-13-40"})])
        self.assertEqual(g["待核"], ["店"])

    def test_promotion(self):
        base = dict(地址="青街1号", 纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图")
        for kw in (dict(原话="受邀来吃，好吃"), dict(备注="页面标了广告"), dict(备注="霸王餐评价")):
            g, _ = self.ok([said("店", "小红书", **{**base, **kw})])
            self.assertEqual(g["待核"], ["店"], kw)
        g, _ = self.ok([said("店", "小红书", **{**base, "原话": "不是广告，自己花钱吃的", "备注": "推广已复核"})])
        self.assertEqual(g["备选"], ["店"])
        g, _ = self.ok([row("店", lat=north(1), lng=104.0, 备注="这条是商家请的")])
        self.assertEqual(g["待核"], ["店"])
        g, _ = self.ok([said("店", "小红书", "只是提到", **{**base, "备注": "页面标了广告"})])
        self.assertEqual(g["不进备选"], ["店"])

    def test_numbers_checked(self):
        for source, kw, word in (("大众点评", dict(评分="46"), "评分"), ("大众点评", dict(评分="0"), "评分"), ("大众点评", dict(评分="5.5"), "评分"),
                                 ("大众点评", dict(评价数="很多"), "评价数"), ("大众点评", dict(人均="62"), "人均"), ("大众点评", dict(人均="便宜"), "人均"),
                                 ("小红书", dict(评分="4.6"), "评分"), ("小红书", dict(发布日期="去年"), "发布日期"), ("小红书", dict(发布日期="2026-02-30"), "发布日期")):
            code, _, err = self.go([said("店", source, **kw)])
            self.assertEqual(code, 1, kw)
            self.assertIn(word, err)
        for kw in (dict(评分="4.6分", 评价数="999+条", 人均="62元"), dict(评分="５", 评价数="1.2万", 人均="¥62"), dict(评价数="3,210", 人均="1500日元"), dict(评价数="2,860 条", 人均="约62元/人"), dict(评价数="1w+", 人均="$12-15"), dict(人均="60-80元", 发布日期="2025-11")):
            code, _, err = self.go([said("店", "大众点评", **kw)])
            self.assertEqual(code, 0, (kw, err))

    def test_newest_score_shown(self):
        base = dict(地址="青街1号", 纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图")
        rows = [said("店", "大众点评", **base, 评分="4.1", 取数时间="2026-11-01"), said("店", "大众点评", 评分="4.7", 取数时间="2026-12-19")]
        for rs in (rows, rows[::-1]):
            private = self.reports(self.ok(rs)[1])[0]
            table = private.split("## 放到一起比")[1].split("## 备选前")[0]
            self.assertIn("4.7 分", table)
            self.assertNotIn("4.1 分", table)

    def test_verdict_by_source(self):
        for r, word in ((said("店", "小红书", "吃过说好"), "核实结论不合法"), (row("店", "推荐"), "核实结论不合法"),
                        (said("店", "抖音"), "来源类型不合法"), (row("店", 来源类型=""), "来源类型不合法")):
            code, _, err = self.go([r])
            self.assertEqual(code, 1)
            self.assertIn(word, err)

    def test_no_branch_rows_join(self):
        """单店没有分店名：别的来源只写店名，也归到有地址的那一行。"""
        rows = [row("小馆", lat=north(1), lng=104.0, branch="", 地址="青街1号"), said("小馆", "小红书", branch=""), said("小馆", "大众点评", branch="")]
        from itertools import permutations
        seen = set()
        for perm in permutations(rows):
            g, out = self.ok(list(perm))
            seen.add((tuple(g["备选"]), tuple(g["待补坐标"]), tuple(self.log(out)["小馆"]["几类来源推荐"])))
        self.assertEqual(seen, {(("小馆",), (), ("博主", "小红书", "点评／美团"))})
        two = [row("小馆", lat=north(1), lng=104.0, branch="", 地址="青街1号"), row("小馆", lat=north(3), lng=104.0, branch="", 地址="红街2号", 出处="https://example.com/z"),
               said("小馆", "小红书", branch="")]
        g, _ = self.ok(two)
        self.assertEqual(sorted(g["备选"]), ["小馆", "小馆"])
        self.assertEqual(g["待核"], ["小馆"])  # 同名两家，分不清说的是哪一家

    def test_loose_row_links_one_branch(self):
        """两家分店被一条说不清的记录连在一起时，只和东店同地址的那条仍归东店。"""
        east, west = north(1.0), north(1.0) + 0.00072  # 相距约 80 米
        rows = [row("面馆", lat=east, lng=104.0, branch="东店", 地址="东街1号", 出处="https://example.com/e"),
                row("面馆", lat=west, lng=104.0, branch="西店", 地址="西街2号", 出处="https://example.com/w"),
                row("面馆", lat=(east + west) / 2, lng=104.0, branch="", 出处="https://example.com/m"),
                row("面馆", branch="", 地址="东街1号", 出处="https://example.com/c")]
        _, out = self.ok(rows)
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        self.assertEqual(sorted((x["分店"], x["到访次数"]) for x in log["备选"]), [("东店", 2), ("西店", 1)])
        self.assertEqual([x["到访次数"] for x in log["待核"]], [1])

    def test_brand_rows(self):
        rows = [row("连锁", lat=north(1), lng=104.0, branch="东店", 地址="东街1号"), row("连锁", lat=north(2), lng=104.0, branch="西店", 地址="西街2号", 出处="https://example.com/w"),
                said("连锁", "小红书", branch="不分店")]
        g, out = self.ok(rows)
        self.assertEqual(g["备选"], ["连锁", "连锁"])
        private, _ = self.reports(out)
        self.assertEqual(private.count("2 类来源推荐（博主、小红书（只说了牌子））"), 2)
        self.assertIn("没说是哪家分店，按整个牌子算", private)
        g, _ = self.ok([said("只有牌子", "小红书", branch="不分店")])
        self.assertEqual(g["待补坐标"], ["只有牌子"])
        code, _, err = self.go([said("连锁", "小红书", branch="不分店", 地址="东街1号")])
        self.assertEqual(code, 1)
        self.assertIn("不分店", err)
        # 博主吃过却写“不分店”：这一条待核，别的店照常出单
        g, out = self.ok([row("连锁", branch="不分店", hours=""), row("别家", lat=north(1), lng=104.0)])
        self.assertEqual((g["待核"], g["备选"]), (["连锁"], ["别家"]))
        self.assertIn("不能写“不分店”", self.reports(out)[0])
        g, _ = self.ok([row("连锁", "吃过说不好", branch="不分店", hours=""), self.full("连锁", branch="东店")])
        self.assertEqual(g["备选"], ["连锁"])  # 不知道是哪家，不能算到东店头上

    def test_public_hides_writers(self):
        rows = [row("店", lat=north(1), lng=104.0), said("店", "小红书", 谁说的="小红薯1234", 原话="私人笔记原话", 推荐菜="砂锅"), said("店", "朋友推荐", 谁说的="学生小王", 原话="平时都要排队")]
        _, out = self.ok(rows)
        private, public = self.reports(out)
        for word in ("小红薯1234", "私人笔记原话", "学生小王", "平时都要排队", "example.org"):
            self.assertNotIn(word, public)
        for word in ("小红薯1234", "学生小王"):
            self.assertIn(word, private)
        self.assertIn("博主、小红书、朋友", public)
        self.assertIn("砂锅", public)
        self.assertIn("甲博主（01:23）", public)

    def test_score_is_not_coordinate(self):
        """评分两两放在一起，不会被当成坐标误拦。"""
        terms = self.tmp / "t.txt"
        terms.write_text("测试住处甲\n", encoding="utf-8")
        rows = [said("店", "大众点评", 评分="4.61", 地址="青街1号", 纬度="4.7", 经度="4.7", 坐标系="WGS-84", 地址来源="地图"), said("店", "美团", 评分="4.62")]
        code, _, err = self.go(rows, terms=terms, home=(4.61, 4.62))
        self.assertEqual(code, 0, err)

    def test_sources_order_independent(self):
        from itertools import permutations
        rows = [row("甲", lat=north(1), lng=104.0, branch="东店", 地址="东街1号"), said("甲", "小红书", branch="东店"), said("甲", "大众点评", branch="不分店"),
                said("乙", "全网搜索", branch="", 地址="青街3号", 纬度=str(north(2)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图"), said("乙", "朋友推荐", branch="")]
        seen = set()
        for perm in permutations(rows):
            _, out = self.ok(list(perm))
            seen.add(json.dumps({k: (v["几类来源推荐"], v["不推荐条数"]) for k, v in self.log(out).items()}, ensure_ascii=False))
        self.assertEqual(len(seen), 1)

    # ---- 试跑查出来的（2.0 定稿前） ----
    BASE = dict(地址="青街1号", 纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="地图", 营业时间="10:00-22:00", 营业时间来源="地图")

    def test_hygiene_not_in_picks(self):
        """起因：差评写着“吃完闹肚子”的店，凭一条旧好评就进了备选，可公开版也不提醒。"""
        for words in ("吃完闹肚子（3 条）；菜里有异物", "有人拉肚子", "看到蟑螂", "几条说不卫生"):
            g, out = self.ok([said("店", "小红书", **self.BASE), said("店", "朋友推荐"), said("店", "大众点评", "只是提到", 差评要点=words)])
            self.assertEqual((g["备选"], g["有争议"]), ([], ["店"]), words)
            private, public = self.reports(out)
            self.assertIn("涉及卫生", private)
            self.assertNotIn("| 店 |", public)
        g, _ = self.ok([said("店", "小红书", **self.BASE), said("店", "大众点评", "只是提到", 差评要点="没有人说不卫生", 备注="卫生已复核")])
        self.assertEqual(g["备选"], ["店"])
        g, _ = self.ok([said("店", "小红书", **self.BASE), said("店", "大众点评", "只是提到", 差评要点="上菜慢，排队久")])
        self.assertEqual(g["备选"], ["店"])

    def test_old_recommendation(self):
        """两年以前的推荐标出年份，不算进类数，也不单独撑起一家店。饭点是 2026-12-21。"""
        for day in ("2024-03", "2023", "2024-11", "2024-12-20", "2024-12-21"):  # 满两年的那天就算旧
            g, out = self.ok([said("店", "小红书", 发布日期=day, **self.BASE)])
            self.assertEqual(g["待核"], ["店"], day)
            self.assertIn(f"小红书（{day[:4]} 年）", self.reports(out)[0])
        for day in ("2024-12-22", "2024", "2024-12", "2025-06", ""):  # 只写到月或年的，按那段时间的最后一天算
            g, _ = self.ok([said("店", "小红书", 发布日期=day, **self.BASE)])
            self.assertEqual(g["备选"], ["店"], day)
        g, out = self.ok([said("店", "小红书", 发布日期="2023-05", **self.BASE), said("店", "朋友推荐")])
        self.assertEqual(self.log(out)["店"]["几类来源推荐"], ["朋友"])
        self.assertEqual(self.log(out)["店"]["两年以前的推荐"], ["小红书（2023 年）"])
        for text in self.reports(out):
            self.assertIn("两年以前的不算：小红书（2023 年）", text)
        g, _ = self.ok([row("店", lat=north(1), lng=104.0, 发布日期="2022-01-01")])
        self.assertEqual(g["待核"], ["店"])
        g, _ = self.ok([said("店", "朋友推荐", 取数时间="2026-12-20", **self.BASE), said("店", "小红书", "不推荐", 发布日期="2022-01")])
        self.assertEqual(g["备选"], ["店"])  # 旧的坏话同样不算数
        private = self.reports(self.ok([said("店", "小红书", **self.BASE)])[1])[0]
        self.assertIn("第 2 行没写发布日期", private)

    def test_ate_is_not_praise(self):
        """博主吃了但说一般、说不好的，不能算推荐。"""
        for verdict in ("吃过说一般", "吃过说不好"):
            g, _ = self.ok([row("店", verdict, lat=north(1), lng=104.0, 原话="跟我想的不太一样")])
            self.assertEqual(g["不进备选"], ["店"], verdict)
        g, _ = self.ok([row("店", "吃过说不好", lat=north(1), lng=104.0, 原话="太咸了"), said("店", "小红书", branch="一店")])
        self.assertEqual(g["有争议"], ["店"])
        g, out = self.ok([row("店", "吃过说一般", lat=north(1), lng=104.0, 原话="还行吧"), said("店", "小红书", branch="一店")])
        self.assertEqual(g["备选"], ["店"])
        self.assertEqual(self.log(out)["店"]["几类来源推荐"], ["小红书"])
        g, _ = self.ok([row("店", lat=north(1), lng=104.0), row("店", "吃过说不好", lat=north(1), lng=104.0)])
        self.assertEqual(g["待核"], ["店"])  # 同一条视频两种说法

    def test_against_needs_proof(self):
        """说人家不好，也要有出处和依据，不能凭空扣分。"""
        for kw in (dict(出处=""), dict(原话="", 差评要点="")):
            g, _ = self.ok([said("店", "朋友推荐", 取数时间="2026-12-20", **self.BASE), said("店", "全网搜索"), said("店", "小红书", "不推荐", **kw)])
            self.assertEqual(g["待核"], ["店"], kw)
        g, _ = self.ok([said("店", "朋友推荐", 取数时间="2026-12-20", **self.BASE), said("店", "全网搜索"), said("店", "小红书", "不推荐")])
        self.assertEqual(g["备选"], ["店"])

    def test_partly_checked(self):
        """起因：大众点评只读到相册，也只能写“查了”，单子就说得像查全了。"""
        c = cover(大众点评=("只查到一部分", "只看到相册，测试住处甲附近没信号"))
        rows = [row("店", lat=north(1), lng=104.0), said("别家", "大众点评", "只是提到")]
        for x in c:
            if x["来源类型"] == "大众点评":
                x.update(怎么查的="看了公开相册", 日期="2026-12-20")
        _, out = self.ok(rows, sources=c)
        private, public = self.reports(out)
        for text in (private, public):
            self.assertIn("只查到一部分：大众点评。那里有没有更好的店，这份单子不知道。", text)
            self.assertNotIn("查了：博主视频、全网搜索、小红书、大众点评", text)
        self.assertNotIn("相册", public)
        line = next(x for x in private.splitlines() if x.startswith("| 1 | 店 |"))
        self.assertIn("| 全网搜索、小红书、美团、当地平台、朋友推荐 |", line)  # 没查全的来源，不说它“没提到”
        for bad in (dict(说明=""), dict(怎么查的=""), dict(日期="")):
            c2 = [dict(x, **bad) if x["来源类型"] == "大众点评" else x for x in c]
            code, _, err = self.go(rows, sources=c2)
            self.assertEqual(code, 1, bad)
            self.assertIn("大众点评", err)

    def test_not_asked_sources_told(self):
        _, out = self.ok([row("店", lat=north(1), lng=104.0)], sources=cover(小红书=("不适用", "用户说不用查"), 美团=("不适用", "国外没有")))
        for text in self.reports(out):
            self.assertIn("没有查：小红书、美团", text)

    def test_status_words_from_platforms(self):
        for word, group in (("营业中", "备选"), ("正常营业", "备选"), ("歇业关闭", "暂停或搬迁"), ("装修中", "暂停或搬迁"), ("已搬迁", "暂停或搬迁")):
            g, _ = self.ok([row("店", lat=north(1), lng=104.0, 营业状态=word)])
            self.assertEqual(g[group], ["店"], word)
        g, out = self.ok([row("店", lat=north(1), lng=104.0, 营业状态="休息中")])
        self.assertEqual(g["备选"], ["店"])
        self.assertIn("只是查的那一刻没开门", self.reports(out)[0])
        code, _, err = self.go([row("店", lat=north(1), lng=104.0, 营业状态="很火")])
        self.assertEqual(code, 1)
        self.assertIn("留空", err)

    def test_hours_differ_same_answer(self):
        """两个平台写的营业时间差半小时，饭点都开门，不必整家待核。"""
        a = row("店", lat=north(1), lng=104.0, hours="10:30-22:00", 营业时间来源="甲图")
        b = row("店", lat=north(1), lng=104.0, hours="11:00-22:00", 营业时间来源="乙图", 出处="https://example.com/b")
        seen = set()
        for rs in ([a, b], [b, a]):
            g, out = self.ok(rs)
            self.assertEqual(g["备选"], ["店"])
            private, public = self.reports(out)
            for w in ("10:30-22:00", "11:00-22:00", "甲图", "乙图", "几处写的营业时间不一样"):
                self.assertIn(w, private)
            self.assertIn("11:00-22:00", public)
            seen.add(json.dumps(self.log(out)["店"]["原因"], ensure_ascii=False))
        self.assertEqual(len(seen), 1)
        g, _ = self.ok([dict(a, 营业时间="17:00-22:00"), dict(b, 营业时间="18:00-22:00")])
        self.assertEqual(g["饭点不开门"], ["店"])
        g, _ = self.ok([dict(a, 营业时间="17:00-22:00"), b])
        self.assertEqual(g["待核"], ["店"])
        g, _ = self.ok([dict(a, 营业时间来源=""), dict(b, 营业时间来源="")])
        self.assertEqual(g["待核"], ["店"])

    def test_closed_beats_missing_coordinates(self):
        g, out = self.ok([row("只开中午", hours="11:00-11:30")])
        self.assertEqual(g["饭点不开门"], ["只开中午"])
        self.assertIn("没有坐标", self.log(out, "饭点不开门")["只开中午"]["原因"])

    def test_two_decimal_coordinates_near_home(self):
        """两位小数的坐标，离住处不到 1 公里也要拦。"""
        for home, words in (((30.6574, 104.0658), "30.65，104.07"), ((30.6574, 104.0658), "104.06 30.66")):
            with self.assertRaises(rank.Stop):
                rank.privacy_check(f"在 {words} 那边", ["某某"], [home])
        rank.privacy_check("在 30.75，104.07 那边；4.61 和 4.62", ["某某"], [(30.6574, 104.0658)])

    def test_dishes_listed_once(self):
        rows = [row("店", lat=north(1), lng=104.0, 推荐菜="粉蒸牛肉"), said("店", "小红书", 推荐菜="粉蒸牛肉、牛杂汤")]
        for rs in (rows, rows[::-1]):
            for text in self.reports(self.ok(rs)[1]):
                self.assertIn("| 粉蒸牛肉、牛杂汤 |", text)

    def test_same_number_in_both_tables(self):
        _, out = self.ok([row("甲", lat=north(1), lng=104.0), row("乙", lat=north(2), lng=104.0)])
        private = self.reports(out)[0]
        self.assertIn("## 放到一起比（前 2 名）", private)
        self.assertIn("## 备选前 2 名", private)

    # ---- 四家审核第 1 轮查出来的 ----
    def full(self, name="店", source="小红书", verdict="推荐", **kw):
        return said(name, source, verdict, **{**self.BASE, **kw})

    def test_same_address_written_differently(self):
        """起因：门牌多两个空格、前面多写了省市区，差评就跟好评拆成两家，差店进了备选。"""
        for other in ("花街 33 号", "成都市武侯区花街33号", "花街33号2楼", "花街３３号"):
            rows = [self.full(branch="", 地址="花街33号"), said("店", "大众点评", "不推荐", branch="", 地址=other, 差评要点="菜里有异物")]
            for rs in (rows, rows[::-1]):
                g, _ = self.ok(rs)
                self.assertEqual((g["备选"], g["有争议"]), ([], ["店"]), other)

    def test_same_name_address_unmatched(self):
        """同名、没写分店、地址又对不上，也没有坐标可比的，先待核，不当成两家悄悄放行。"""
        rows = [self.full(branch="", 地址="花街33号"), said("店", "大众点评", "不推荐", branch="", 地址="柳巷8号", 差评要点="菜里有异物")]
        for rs in (rows, rows[::-1]):
            self.assertEqual(self.ok(rs)[0]["备选"], [])

    def test_branch_two_addresses(self):
        rows = [self.full(地址="东街1号"), said("店", "朋友推荐", 地址="南街188号")]
        g, out = self.ok(rows)
        self.assertEqual(g["待核"], ["店"])
        self.assertIn("地址不一样", self.reports(out)[0])
        rows[1]["备注"] = "地址已复核"
        self.assertEqual(self.ok(rows)[0]["备选"], ["店"])
        self.assertEqual(self.ok([self.full(地址="东街1号"), said("店", "朋友推荐", 地址="青羊区东街 1 号 3 层")])[0]["备选"], ["店"])

    def test_template_filled_runs(self):
        """照模板填完五类就能跑，不会被空着的可选行拦住。"""
        import csv as _csv
        path = Path(__file__).resolve().parents[1] / "assets" / "来源清单-模板.csv"
        with path.open(encoding="utf-8-sig") as f:
            rows = list(_csv.DictReader(f))
        self.assertEqual([r["来源类型"] for r in rows], list(rank.MUST))
        for r in rows:
            r.update(状态="查了", 怎么查的="搜店名", 日期="2026-12-20")
        self.ok([row("店", lat=north(1), lng=104.0)], sources=rows)

    def test_nothing_found(self):
        """查过没有合适的，或者全没查成，也要出一份说实话的单子。"""
        for state, word in (("查了", "查了：博主视频"), ("没查成", "没查成：博主视频")):
            g, out = self.ok([], sources=cover(**{t: (state, "" if state == "查了" else "要登录") for t in rank.SOURCES}))
            self.assertEqual(g["备选"], [])
            for text in self.reports(out):
                self.assertIn(word, text)
                self.assertIn("没有。", text)

    def test_not_mentioned_only_if_checked(self):
        """没查全的来源，不能说它“没提到”。"""
        c = cover(全网搜索=("没查成", "x"), 小红书=("没查成", "x"), 大众点评=("没查成", "x"), 美团=("不适用", "x"), 当地平台=None, 朋友推荐=None)
        _, out = self.ok([row("店", lat=north(1), lng=104.0)], sources=c)
        self.assertNotIn("没提到它", self.log(out)["店"]["原因"])
        c = cover(全网搜索=("查了", ""), 小红书=("没查成", "x"), 大众点评=("没查成", "x"), 美团=("不适用", "x"), 当地平台=None, 朋友推荐=None)
        _, out = self.ok([row("店", lat=north(1), lng=104.0)], sources=c)
        self.assertIn("，全网搜索查过但没提到它", self.log(out)["店"]["原因"])

    def test_old_words_change_nothing(self):
        """两年以前的说法不能左右到访次数、名次、推荐菜、差评和可公开版里的博主。"""
        east, west = self.full("东馆", 地址="东街1号"), self.full("西馆", 地址="西街2号")
        old = [row("西馆", 发布日期="2021-05", 推荐菜="老招牌鱼", hours=""), row("西馆", 发布日期="2021-06", 出处="https://example.com/2", hours=""),
               said("西馆", "全网搜索", "不推荐", 发布日期="2021", 差评要点="餐盘有异物", 出处="")]
        for r in old:
            r.update(地址="", 地址来源="", 取数时间="2026-12-20")
        g, out = self.ok([east, west] + old)
        self.assertEqual(g["备选"], ["东馆", "西馆"])
        private, public = self.reports(out)
        self.assertEqual(self.log(out)["西馆"]["到访次数"], 0)
        for word in ("老招牌鱼", "甲博主", "异物"):
            self.assertNotIn(word, public)
        self.assertNotIn("异物", private.split("## 放到一起比")[1].split("## 备选前")[0])
        self.assertIn("满两年，不算数", private)

    def test_board_year(self):
        """凭榜单推荐的，年份写在原话里也认；没写年份、写明没上榜的不算。"""
        def one(**kw):
            return self.ok([self.full(source="大众点评", 评分="", 评价数="", **kw)])[0]
        self.assertEqual(one(原话="2026 年必吃榜")["备选"], ["店"])
        self.assertEqual(one(原话="必吃榜", 发布日期="2026")["待核"], ["店"])  # 今天查到的榜不一定是今年的榜，年份要写在原话里
        for kw in (dict(原话="2023 年必吃榜"), dict(原话="2023 年必吃榜", 发布日期="2026-12-01"), dict(原话="入选必吃榜"), dict(原话="2026 年没上必吃榜")):
            self.assertEqual(one(**kw)["待核"], ["店"], kw)

    def test_rest_days_disagree(self):
        a = self.full(休息日="周一", 营业时间="10:00-21:00")
        b = said("店", "朋友推荐", 休息日="周二", 营业时间="11:00-22:00", 营业时间来源="乙图", 取数时间="2026-12-20")
        for rs in ([a, b], [b, a]):
            g, out = self.ok(rs)
            self.assertEqual(g["待核"], ["店"])
            self.assertIsNone(self.log(out, "待核")["店"]["饭点开门"])
        b["休息日"] = "2026-12-22"
        self.assertEqual(self.ok([a, b])[0]["饭点不开门"], ["店"])  # 周一休加某天临时休，不算打架
        g, out = self.ok([dict(a, 休息日="", 营业状态="装修中"), dict(b, 休息日="", 营业状态="已搬迁")])
        self.assertEqual(g["待核"], ["店"])

    def test_every_hours_needs_source(self):
        a = self.full(营业时间="10:00-21:00")
        for kw in (dict(营业时间来源=""), dict(取数时间="昨天")):
            b = said("店", "朋友推荐", **{**dict(营业时间="11:00-22:00", 营业时间来源="乙图", 取数时间="2026-12-20"), **kw})
            self.assertEqual(self.ok([a, b])[0]["待核"], ["店"], kw)
        self.assertEqual(self.ok([dict(a, 营业时间来源=""), dict(b, 营业时间来源="乙图", 取数时间="2026-12-20")])[0]["待核"], ["店"])
        _, out = self.ok([dict(a, 营业时间="9:00-21:00"), said("店", "朋友推荐", 营业时间="09:00-21:00")])
        self.assertIn("| 09:00-21:00 |", self.reports(out)[1])  # 9:00 和 09:00 是一种写法

    def test_distance_only_and_against_ties(self):
        near = self.full("近", 地址="近街1号", 纬度=str(north(0.3)), 营业时间="", 营业时间来源="")
        far = self.full("远", 地址="远街2号", 纬度=str(north(4)))
        self.assertEqual(self.ok([near, far])[0]["备选"], ["远", "近"])
        self.assertEqual(self.ok([near, far], "--sort", "距离")[0]["备选"], ["近", "远"])
        near.update(营业时间="10:00-22:00", 营业时间来源="地图")
        rows = [near, far, said("近", "朋友推荐"), said("远", "朋友推荐"), said("近", "全网搜索", "不推荐"), said("近", "全网搜索", "不推荐", 出处="https://example.org/b"), said("远", "全网搜索", "不推荐")]
        self.assertEqual(self.ok(rows)[0]["备选"], ["近", "远"])  # 都有人说不好，就比远近，不比条数

    def test_newest_by_clock(self):
        for early in ("2026-12-20 9:05", "2026-12-20 09:05", "2026-12-20"):
            rows = [self.full(source="大众点评", 评分="4.1", 人均="50元", 取数时间=early), said("店", "大众点评", 评分="4.6", 人均="59元", 取数时间="2026-12-20 13:05")]
            for rs in (rows, rows[::-1]):
                self.assertIn("4.6 分", self.reports(self.ok(rs)[1])[1], early)
        rows = [self.full(source="大众点评", 评分="4.1", 评价数="1.2万", 取数时间="2026-12-20"), said("店", "大众点评", 评分="4.6", 评价数="999", 取数时间="2026-12-20")]
        self.assertEqual({self.reports(self.ok(rs)[1])[1] for rs in (rows, rows[::-1])}.__len__(), 1)

    def test_brand_score_is_not_branch_score(self):
        rows = [self.full(source="大众点评", 评分="4.3", 人均="49元", 取数时间="2026-12-19"), said("店", "大众点评", branch="不分店", 评分="4.8", 人均="90元", 取数时间="2026-12-20")]
        for text in self.reports(self.ok(rows)[1]):
            self.assertIn("4.3 分", text)
        self.assertNotIn("90元", self.reports(self.ok(rows)[1])[0].split("## 备选前")[0])

    def test_hygiene_marker_and_words(self):
        for kw in (dict(差评要点="多条投诉食材发霉"), dict(差评要点="好多客人吃坏肚子"), dict(差评要点="吃出钢丝球"), dict(差评要点="碗里有不该有的东西", 备注="卫生投诉")):
            g, _ = self.ok([self.full(), said("店", "朋友推荐"), said("店", "大众点评", "只是提到", **kw)])
            self.assertEqual(g["有争议"], ["店"], kw)

    def test_dispute_text_and_count(self):
        rows = [self.full(), said("店", "大众点评", "不推荐", 评分="3.1", 差评要点="结账时多收了两道菜钱")]
        g, out = self.ok(rows)
        self.assertEqual(g["有争议"], ["店"])
        self.assertIn("多收了两道菜钱", self.reports(out)[0].split("## 有争议")[1])
        self.assertNotIn("多收了", self.reports(out)[1])
        g, out = self.ok(rows + [self.full("好店", 地址="好街1号")], "--max-km", "0.5")
        self.assertIn("另有 1 家有人推荐也有人说不好", self.reports(out)[1])  # 归到“太远”的也算进来

    def test_bad_words_need_source(self):
        g, _ = self.ok([self.full(), said("店", "大众点评", "只是提到", 差评要点="上菜慢", 出处="")])
        self.assertEqual(g["待核"], ["店"])
        g, _ = self.ok([self.full(), said("店", "全网搜索"), said("店", "朋友推荐", "不推荐", 谁说的="", 原话="太咸了")])
        self.assertEqual(g["待核"], ["店"])
        _, out = self.ok([said("差店", "小红书", "不推荐", 出处="")])
        self.assertIn("依据待核", self.reports(out)[0])
        _, out = self.ok([self.full(发布日期="2026-10"), said("店", "朋友推荐"), said("店", "全网搜索", "不推荐")])
        self.assertIn("第 4 行没写发布日期", self.reports(out)[0])

    def test_month_end(self):
        """只写到月的，按那个月真正的最后一天算。"""
        for meal, group in (("2026-04-29T12:00+08:00", "备选"), ("2026-04-30T12:00+08:00", "待核")):
            g, _ = self.ok([self.full(发布日期="2024-04")], meal=meal)
            self.assertEqual(g[group], ["店"], meal)

    def test_vague_date_told(self):
        for day, told in (("2024", True), ("2024-12", True), ("2025", False), ("2026-11-02", False)):
            private = self.reports(self.ok([self.full(发布日期=day)])[1])[0]
            self.assertEqual("可能已满两年" in private, told, day)

    def test_loose_row_marked(self):
        """有分店的店，没写分店的那条推荐也要标明，不能看着像说的就是这家分店。"""
        _, out = self.ok([self.full(), said("店", "全网搜索", branch="")])
        for text in self.reports(out):
            self.assertIn("全网（只说了牌子）", text)

    def test_future_date(self):
        self.assertEqual(self.ok([self.full(发布日期="2027-01-01")])[0]["待核"], ["店"])

    def test_dish_notes_not_public(self):
        rows = [self.full(谁说的="青柚札记", 推荐菜="豆腐（同事推荐）、鱼汤"), said("店", "全网搜索", 推荐菜="青柚札记说的肥肠、菜单见example.org")]
        public = self.reports(self.ok(rows)[1])[1]
        self.assertIn("豆腐", public)
        for word in ("同事", "青柚", "example"):
            self.assertNotIn(word, public)

    def test_more_promo_words(self):
        for words in ("参加试吃，好吃", "正文有团购链接", "是免费试来的"):
            self.assertEqual(self.ok([self.full(原话=words)])[0]["待核"], ["店"], words)
        self.assertEqual(self.ok([self.full(原话="试吃了一口就停不下来")])[0]["备选"], ["店"])

    def test_platform_number_words(self):
        for kw in (dict(评价数="3210条评价"), dict(营业状态="永久停业")):
            self.assertEqual(self.go([self.full(source="大众点评", **kw)])[0], 0, kw)

    def test_unicode_minus_near_home(self):
        with self.assertRaises(rank.Stop):
            rank.privacy_check("在 −33.86，151.21 附近", ["某某"], [(-33.8601, 151.2101)])

    # ---- 第 2 轮窄复核查出来的 ----
    def test_same_place(self):
        """地址写得一样才算一处；只写到门牌号的算可能是；别的都不算。"""
        for a, b, want in (("成都市武侯区老巷9号", "老巷 9 号", 2), ("花街33", "花街33号", 2), ("东路8号", "东路8号201铺", 1),
                           ("东路8号101铺", "东路8号201铺", 0), ("花街33号附1号", "花街33号附2号", 0), ("地铁2号线春熙路站D口", "地铁2号线天府广场站A口", 0),
                           ("高新区1号路18号", "高新区1号路99号", 0), ("成都市锦江区解放路10号", "成都市双流区解放路10号", 0), ("东市大街8号", "西市大街8号", 0),
                           ("新市街12号", "夜市街12号", 0), ("成都市老巷9号", "重庆市老巷9号", 0), ("老街1-2号", "老街12号", 0), ("", "老街12号", 0), ("未查到", "未查到", 0), ("玉林路12號", "玉林路12号", 2), ("春熙路3号楼12号", "春熙路3号楼18号", 0), ("玉林路12号", "玉林路12号附1号", 0)):
            self.assertEqual((rank.same_place(a, b), rank.same_place(b, a)), (want, want), (a, b))

    def shops(self, *rows):
        from itertools import permutations
        seen = set()
        for rs in permutations(rows):
            g, _ = self.ok(list(rs))
            seen.add(json.dumps({k: sorted(v) for k, v in g.items() if v}, ensure_ascii=False, sort_keys=True))
        self.assertEqual(len(seen), 1, seen)  # 与行序无关
        return self.ok(list(rows))

    def test_units_in_one_building(self):
        """一栋楼两家店，投诉写明了二楼铺号，就只算到二楼那家。"""
        up, down = (self.full("店", branch=b, 地址=f"东路8号{n}铺", 纬度=str(north(1)), 经度="104.0") for b, n in (("二楼店", 201), ("一楼店", 101)))
        _, out = self.shops(up, down, said("店", "大众点评", "只是提到", branch="", 地址="东路8号201铺", 差评要点="食材变质"))
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        self.assertEqual([x["分店"] for x in log["备选"]], ["一楼店"])
        self.assertEqual([x["分店"] for x in log["有争议"]], ["二楼店"])
        # 只写到门牌号，两家都对得上：坏话分不清是谁的，两家都先待核
        g, _ = self.shops(up, down, said("店", "大众点评", "只是提到", branch="", 地址="东路8号", 差评要点="食材变质"))
        self.assertEqual((g["备选"], g["待核"]), ([], ["店", "店"]))
        g, _ = self.shops(up, down, said("店", "大众点评", "只是提到", branch="", 地址="东路8号"))
        self.assertEqual(g["备选"], ["店", "店"])

    def test_unmatched_rows_do_not_block_or_unlock(self):
        near = self.full("张记", branch="春熙路店", 地址="春熙路10号")
        far = said("张记", "小红书", "只是提到", branch="", 地址="华阳老街88号")
        for extra in ([], [said("张记", "美团", "只是提到", branch="")]):
            g, out = self.shops(near, far, *extra)
            self.assertEqual(g["备选"], ["张记"])  # 远处同名店的一条提及，不该拦住近处的店
            bad = dict(far, 核实结论="不推荐", 差评要点="吃完闹肚子")
            g, out = self.shops(near, bad, *extra)
            self.assertEqual(g["备选"], ["张记"])  # 是连锁店的另一家：不拦，但要说一声
            self.assertIn("说不好，地址对不上，没算进来", self.reports(out)[0])
        one = dict(near, 分店="")
        for extra in ([], [said("张记", "美团", "只是提到", branch="")]):
            g, _ = self.shops(one, bad, *extra)
            self.assertEqual(g["备选"], [], extra)  # 没有分店的店，坏话写的地址对不上，多半是同一家
        g, _ = self.shops(one, dict(bad, 备注="地址已复核"))
        self.assertEqual(g["备选"], ["张记"])
        g, _ = self.shops(dict(near, 地址="花街33号"), said("张记", "小红书", "不推荐", branch="", 地址="花街33", 差评要点="食材发霉"))
        self.assertEqual(g["有争议"], ["张记"])

    def test_two_plain_shops_same_name(self):
        a, b = self.full(branch="", 地址="花街33号附1号"), self.full(branch="", 地址="花街33号附2号", 纬度=str(north(1.3)))
        self.assertEqual(self.shops(a, b)[0]["备选"], ["店", "店"])
        self.assertEqual(self.shops(a, b, said("店", "美团", "只是提到", branch="", 地址="老街2号"))[0]["备选"], ["店", "店"])

    def test_stale_facts_ignored(self):
        """两年前截的图：里面的地址、状态、评分都不能左右现在。"""
        old = said("店", "大众点评", "不推荐", 地址="旧街1号", 营业状态="装修中", 休息日="周二", 评分="3.2", 人均="18元", 取数时间="2021-02-25", 出处="截图 2021-02-25", 差评要点="有异物")
        g, out = self.shops(self.full(), old)
        self.assertEqual(g["备选"], ["店"])
        private, public = self.reports(out)
        self.assertNotIn("3.2", public)
        self.assertNotIn("提到了但没推荐", private)
        self.assertNotIn("18元", private.split("## 备选前")[0])
        self.assertIn("满两年，不算数", private)
        _, out = self.ok([self.full(), said("店", "全网搜索", "只是提到", 发布日期="2021", 人均="32元")])
        self.assertNotIn("32元", self.reports(out)[0].split("## 备选前")[0])

    def test_board_words(self):
        def one(**kw):
            return self.ok([self.full(source="大众点评", 评分="", 评价数="", **kw)])[0]
        for kw in (dict(原话="2023年必吃榜，2026年回顾"), dict(原话="2023年必吃榜，2026年未上榜"), dict(原话="2026 年未上榜"), dict(原话="2024年必吃榜", 发布日期="2024-05-10"),
                   dict(原话="2026年必吃榜", 发布日期="2026-12-22"), dict(原话="必吃榜", 发布日期="2027-01-01"), dict(原话="2022 年必吃榜，人均 2050 日元"),
                   dict(原话="2022年必吃榜，评价20999条"), dict(原话="2029 年必吃榜")):
            self.assertEqual(one(**kw)["待核"], ["店"], kw)
        self.assertEqual(one(原话="2026年必吃榜，2023年也上过榜")["备选"], ["店"])

    def test_conflict_not_called_open(self):
        a, b = self.full(营业时间="10:00-21:00", 休息日="周一"), said("店", "朋友推荐", 休息日="周二", 营业时间="11:00-22:00", 营业时间来源="乙图", 取数时间="2026-12-20")
        self.assertNotIn("都开门", self.reports(self.ok([a, b])[1])[0])
        self.assertNotIn("都开门", self.reports(self.ok([dict(a, 休息日="", 营业状态="装修中"), dict(b, 休息日="", 营业状态="已搬迁")])[1])[0])

    def test_map_rows(self):
        """只看小红书、又只说了牌子：地图查到的分店用“地图”行补，不算一类来源，也不用在来源清单里交代。"""
        c = cover(博主视频=("不适用", "用户说不用查"), 全网搜索=("不适用", "用户说不用查"), 大众点评=("不适用", "用户说不用查"), 美团=("不适用", "用户说不用查"), 当地平台=None, 朋友推荐=None)
        spot = dict(source="地图", verdict="", 谁说的="", 原话="")
        rows = [said("阿青", "小红书", branch="不分店"), self.full("阿青", branch="东店", 地址="东街1号", **spot), self.full("阿青", branch="西店", 地址="西街2号", 纬度=str(north(2)), **spot)]
        g, out = self.ok(rows, sources=c)
        self.assertEqual(g["备选"], ["阿青", "阿青"])
        private, _ = self.reports(out)
        self.assertNotIn("全网", private.split("## 放到一起比")[1])
        self.assertNotIn("地图提到了", private)
        g, _ = self.ok([self.full("只有地图", **spot)])
        self.assertEqual(g["不进备选"], ["只有地图"])
        for kw in (dict(评分="4.6"), dict(原话="好吃"), dict(核实结论="推荐")):
            self.assertEqual(self.go([dict(self.full("阿青", **spot), **kw)])[0], 1, kw)

    def test_held_count_only_real(self):
        rows = [self.full("店", branch="东店", 地址="东街1号"), self.full("店", branch="西店", 地址="西街2号", 纬度=str(north(2))), said("店", "全网搜索", branch="不分店"),
                row("店", "吃过说不好", branch="待定", hours="", 地址来源="")]
        self.assertNotIn("没放进来", self.reports(self.ok(rows)[1])[1])
        rows[3] = row("店", branch="待定", hours="", 地址来源="")
        for extra in ([], [said("店", "大众点评", "只是提到", branch="")]):  # 夸牌子的话不给待定的、分不清的另加一票
            g, out = self.ok(rows + extra)
            log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
            self.assertEqual([x["几类来源推荐"] for x in log["待核"]], [["博主"]])
            self.assertEqual([x["几类来源推荐"] for x in log["不进备选"]], [[]] * len(extra))
        _, out = self.ok([self.full(发布日期="2021"), said("店", "大众点评", "不推荐", 差评要点="服务差")])
        self.assertNotIn("没放进来", self.reports(out)[1])
        self.assertNotIn("0 类来源推荐", self.reports(out)[0])

    def test_english_names_and_dishes(self):
        rows = [self.full("Mr.Pizza", branch="Dr.Coffee旁店", 推荐菜="Dr.Pepper、豆腐（青柚札记推荐，超好吃）、肥肠（闺蜜说必点、别错过）", 谁说的="青柚札记")]
        private, public = self.reports(self.ok(rows)[1])
        self.assertIn("| Mr.Pizza | Dr.Coffee旁店 |", public)
        self.assertIn("| Dr.Pepper、豆腐、肥肠 |", public)
        self.assertIn("Dr.Pepper、豆腐（青柚札记推荐，超好吃）", private)
        public = self.reports(self.ok([self.full(推荐菜="牛肉面（清汤）、牛肉面（红烧）、https://a.com/x")])[1])[1]
        self.assertIn("| 牛肉面（清汤）、牛肉面（红烧） |", public)
        public = self.reports(self.ok([self.full(谁说的="牛肉", 推荐菜="红烧牛肉面、烤土豆、牛肉说必点肥肠")])[1])[1]
        self.assertIn("| 红烧牛肉面、烤土豆 |", public)

    def test_loose_score_not_branch_score(self):
        rows = [self.full(source="大众点评", 评分="4.3", 取数时间="2026-12-19"), said("店", "大众点评", branch="", 评分="4.8", 取数时间="2026-12-20")]
        self.assertIn("4.3 分", self.reports(self.ok(rows)[1])[1])

    def test_score_and_price_from_one_row(self):
        rows = [self.full(source="大众点评", 评分="4.1", 人均="90元", 取数时间="2026-12-20 13:05"), said("店", "大众点评", 评分="4.6", 人均="59元", 取数时间="2026-12-20 13:05")]
        self.shops(*rows)
        self.assertIn("大众点评 4.6 分（3210条，2026-12-20 13:05） | 大众点评 59元", self.reports(self.ok(rows)[1])[0])
        rows = [dict(rows[0], 取数时间="2026-12-20 13:05:54"), dict(rows[1], 取数时间="2026-12-20 13:05:01")]
        self.assertIn("4.1 分", self.reports(self.ok(rows)[1])[1])

    def test_hygiene_words_need_source(self):
        for r in (said("店", "朋友推荐", "只是提到", 谁说的="", 差评要点="有异物"), said("店", "全网搜索", "只是提到", 出处="", 备注="卫生投诉"),
                  row("店", "吃过说一般", 出处="", 原话="菜里有头发", hours="", 地址来源="")):
            self.assertEqual(self.ok([self.full(), r])[0]["待核"], ["店"], r["来源类型"])

    def test_notes_shown_when_not_picked(self):
        _, out = self.ok([self.full(verdict="不推荐")])
        self.assertIn("第 2 行没写发布日期", self.reports(out)[0].split("## 不进备选")[1])

    def test_template_matches(self):
        base = Path(__file__).resolve().parents[1] / "assets"
        head = (base / "店铺证据-模板.csv").read_text(encoding="utf-8-sig").splitlines()[0].split(",")
        self.assertEqual(head, rank.COLUMNS)
        lines = [x.split(",") for x in (base / "来源清单-模板.csv").read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        self.assertEqual(lines[0], rank.COVER_COLUMNS)
        self.assertEqual([x[0] for x in lines[1:]][:5], list(rank.MUST))
        code, _, err = self.go([row("店", lat=north(1), lng=104.0)], sources=base / "来源清单-模板.csv")
        self.assertEqual(code, 1)  # 空模板直接交上来要被拦住
        self.assertIn("状态不合法", err)

    # ---- 第 3 轮窄复核查出来的 ----
    def shown(self, out):
        """可公开版里列出来的（店名, 分店）。"""
        lines = self.reports(out)[1].split("| 店名 | 分店 |")
        return sorted(tuple(x.strip() for x in l.split("|")[1:3]) for l in lines[1].splitlines()[2:] if l.startswith("|")) if len(lines) > 1 else []

    def test_city_and_district_written_or_not(self):
        """起因：“玉林小区”“太古里东区”“前门大街”被当成区名拆掉，同一处认成两处，投诉就落了空。"""
        same = (("成都市武侯区玉林小区8号", "玉林小区8号"), ("成都市锦江区太古里东区101铺", "太古里东区101铺"), ("北京市朝阳区合生汇北区B1-20", "合生汇北区B1-20"),
                ("成都市成华区大观夜市18号", "大观夜市18号"), ("北京市朝阳区永辉超市1楼", "永辉超市1楼"), ("成都市武侯区老巷9号", "成都武侯区老巷9号"),
                ("北京市朝阳区三里屯1号", "北京朝阳区三里屯1号"), ("北京市东城区前门大街10号", "前门大街10号"), ("姑苏区道前街1号", "道前街1号"),
                ("四川省成都市武侯区玉林路12号", "武侯区玉林路12号"), ("花街三十三号", "花街33号"), ("东路8号二层", "东路8号2楼"), ("东路8号101室", "东路8号101号铺"),
                ("盐城市亭湖区人民路1号", "亭湖区人民路1号"), ("东路8号-1", "东路8号附1号"), ("上海市静安区大悦城西区10号", "大悦城西区10号"), ("东路8号101", "东路8号101铺"), ("四川省成都市武侯区玉林路12号", "成都市武侯区玉林路12号"), ("广西壮族自治区南宁市青秀区民族大道1号", "南宁市青秀区民族大道1号"), ("黑龙江省哈尔滨市中央大街1号", "哈尔滨市中央大街1号"),
                ("东路8号2楼101", "东路8号2层101室"), ("天府大道6号负一楼", "天府大道6号B1层"), ("天府大道6号地下1层", "天府大道6号负1楼"), ("东路8号01号铺", "东路8号1号铺"), ("东路8号101号商铺", "东路8号101铺"), ("东路8号B02室", "东路8号B2铺"))
        for a, b in same:
            self.assertEqual((rank.place_rel(a, b), rank.place_rel(b, a)), (2, 2), (a, b))
        for a, b, want in (("玉林路12号", "玉林路12号附1号", -1), ("东路8号101铺", "东路8号201铺", -1), ("成都双流区人民路10号", "成都市金牛区人民路10号", -1),
                           ("武侯区人民路10号", "金牛区人民路10号3楼", -1), ("万达城市广场10号", "广场10号", 0), ("玉林小区10号", "阳光小区10号", 0), ("万象城A区101铺", "万象城B区101铺", 0),
                           ("10号", "10号楼201", 0), ("东路10号", "东路10号院3栋", 0), ("花街33号", "花街33号对面", 0), ("东路8号", "东路8号万象城3楼", 1), ("东路8号", "东路8号101", 1), ("东路8号万象城3楼", "东路8号3楼", 1), ("春熙路10号101铺", "春熙路10号一楼", 1), ("成华大道10号1栋2楼201铺", "成华大道10号2楼", 1),
                           ("太古里8号2楼201铺", "太古里8号2楼扶梯口", 1), ("天府大道6号负一楼B102铺", "天府大道6号B1层", 1), ("锦里路8号2楼101", "锦里路8号101", 1), ("东路8号101-102铺", "东路8号101铺", 1),
                           ("东路8号101、102铺", "东路8号102铺", 1), ("东路8号101-105铺", "东路8号103铺", 1), ("东路8号101、102铺", "东路8号201铺", -1), ("东路8号1楼", "东路8号负1楼", -1), ("东路8号1栋101铺", "东路8号2栋101铺", -1),
                           ("东路8号A区101铺", "东路8号B区101铺", -1), ("东路8号附1号2楼", "东路8号附1号", 1), ("东路8号附1号", "东路8号附2号", -1), ("东路8号2号铺", "东路8号12号铺", -1), ("东路8号101号商铺", "东路8号102号商铺", -1), ("东路8号万象城1栋101铺", "东路8号万象城11栋101铺", -1), ("东路8号东区101铺", "东路8号西区101铺", -1), ("东路8号101、103铺", "东路8号102铺", -1), ("东路8号101和103铺", "东路8号103铺", 1), ("东路8号101铺", "东路8号1101铺", -1), ("东路8号万象城2楼201铺", "东路8号万象城201铺", 1), ("花街33号", "花街35号", 0)):
            self.assertEqual((rank.place_rel(a, b), rank.place_rel(b, a)), (want, want), (a, b))

    def test_every_way_to_write_one_unit(self):
        """1 栋 2 楼 201 铺，有人写全，有人只写楼层或铺号，写法又五花八门：两两比，一个都不能判成“写明了是别家”。"""
        from itertools import product
        blocks, floors = ("", "1栋", "一栋", "1幢", "1座", "1号楼"), ("", "2楼", "2层", "二楼", "二层", "L2", "F2", "2F", "L2层", "1-2楼", "1、2楼", "1至3层", "2-3F")
        units = ("", "201铺", "201号铺", "201号商铺", "201室", "201", "201号", "0201铺", "201-203铺", "201、202、203铺", "200、201铺", "201档口")
        same = {f"东路8号{mall}{b}{f}{' ' if f in ('L2', 'F2') else ''}{u}" for mall in ("", "万象城") for b, f, u in product(blocks, floors, units)} | {"东路8号2楼扶梯口", "东路8号L2-201", "东路 8 号 Ｌ2"}
        full = [x for x in same if rank.flat(x) != "东路8号"]
        for a in ("东路8号1栋2楼201铺", "东路8号万象城一栋二层201室", "东路8号L2", "东路8号1-2楼", "东路8号201、202铺", "东路8号L2-201", "东路8号2F201", "东路8号201"):
            self.assertEqual([(a, b) for b in full if rank.place_rel(a, b) < 1 or rank.place_rel(b, a) < 1], [])
        for a, b in (("东路8号负一楼B102铺", "东路8号B1"), ("东路8号B1-20", "东路8号负1层20铺"), ("东路8号B1", "东路8号地下一层"), ("东路8号A座", "东路8号A座3楼301"), ("东路8号L1-L3", "东路8号2楼"), ("东路8号L1-3层", "东路8号F2"), ("东路8号B1 20铺", "东路8号B1")):
            self.assertGreater(rank.place_rel(a, b), 0, (a, b))
        for other in ("东路8号202铺", "东路8号3楼", "东路8号L3", "东路8号2栋2楼201铺", "东路8号B2", "东路8号1栋2楼205室", "东路8号204、205铺", "东路8号L2-15", "东路8号3-4楼"):
            self.assertEqual(rank.place_rel("东路8号1栋2楼201铺", other), -1, other)

    def test_complaint_reaches_its_shop(self):
        for full, brief in (("成都市武侯区玉林小区8号", "玉林小区8号"), ("北京市东城区前门大街10号", "前门大街10号"), ("北京市朝阳区三里屯路10号", "北京朝阳区三里屯路10号")):
            g, _ = self.shops(self.full(地址=full), said("店", "小红书", "不推荐", branch="", 地址=brief, 差评要点="吃坏肚子"))
            self.assertEqual((g["备选"], g["有争议"]), ([], ["店"]), brief)
            self.assertEqual(self.ok([self.full(地址=full), said("店", "小红书", 地址=brief)])[0]["备选"], ["店"])

    def test_shared_mall_coordinates(self):
        """同一商场两家店坐标一样：写明铺号的按铺号归，不因为坐标近就糊在一起。"""
        spot = dict(纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="高德")
        down, up = (self.full("店", branch=b, 地址=f"东路8号{n}铺", **spot) for b, n in (("一楼店", 101), ("二楼店", 201)))
        bad = said("店", "大众点评", "只是提到", branch="", 地址="东路8号201铺", 差评要点="食材变质")
        for kw in ({}, spot):
            _, out = self.shops(down, up, dict(bad, **kw))
            self.assertEqual(self.shown(out), [("店", "一楼店")], kw)
        # 只写到门牌号，填不填坐标都一样：两家都先待核
        for kw in ({}, spot, dict(spot, 纬度=str(north(1.07)))):
            g, out = self.shops(down, up, dict(bad, 地址="东路8号", **kw))
            self.assertEqual((g["备选"], g["待核"], self.shown(out)), ([], ["店", "店"], []), kw)
        self.assertIn("同名的有几家都对得上", self.reports(self.ok([down, up, dict(bad, 地址="东路8号")])[1])[0])
        self.assertEqual(self.shown(self.shops(down, up, dict(bad, 地址="东路8号", **dict(spot, 纬度=str(north(5)))))[1]), [])  # 门牌对得上，坐标再远也先信门牌
        # 投诉写明是别的铺号，表里没有那家：和这家无关，只提一句
        g, out = self.shops(down, dict(bad, **spot))
        self.assertEqual((g["备选"], self.shown(out)), (["店"], [("店", "一楼店")]))
        self.assertIn("说不好，地址对不上", self.reports(out)[0])
        self.assertEqual(self.shown(self.shops(down, dict(down, 来源类型="全网搜索", 地址=""), dict(bad, **spot))[1]), [("店", "一楼店")])
        # 投诉只写到门牌号，另有一条中性提及写了别的铺号：不能借它的铺号把投诉撇清
        for other in (said("店", "美团", "只是提到", branch="", 地址="东路8号201铺"), said("店", "美团", "只是提到", branch="", 地址="东路8号201铺", 差评要点="有异物"), dict(said("店", "美团", "只是提到", branch="", 地址="东路8号201铺"), **dict(spot, 纬度=str(north(2))))):
            self.assertEqual(self.shown(self.shops(down, dict(bad, 地址="东路8号", **dict(spot, 纬度=str(north(2)))), other)[1]), [])
        beside = dict(said("店", "美团", "只是提到", branch="", 地址="商场东门"), **dict(spot, 纬度=str(north(1.08))))
        self.assertEqual(self.shown(self.shops(down, dict(bad, **dict(spot, 纬度=str(north(1.04)))), beside)[1]), [("店", "一楼店")])
        # 坐标重合的两家，投诉的地址和其中一家写得一样，就归那家
        a, b = (self.full("店", branch=n, 地址=d, **spot) for n, d in (("东店", "东路8号"), ("西店", "万象城北门")))
        self.assertEqual(self.shown(self.shops(a, b, dict(bad, 地址="东路8号", **spot))[1]), [("店", "西店")])
        # 同一个门牌隔得远的，不硬并成一家
        self.assertEqual(self.shops(down, self.full("店", branch="", 地址="东路8号", 纬度=str(north(4))))[0]["备选"], ["店", "店"])
        # 分写成两行“待定”的，两家都跟着待核
        g, _ = self.ok([down, up] + [dict(bad, 分店=f"待定（{b}）", 地址=f"东路8号{n}铺", **spot) for b, n in (("一楼店", 101), ("二楼店", 201))])
        self.assertEqual(g["备选"], [])
        # 别的铺的一条中性提及，坐标一样也不拦
        self.assertEqual(self.shops(down, dict(bad, 差评要点="", **spot))[0]["备选"], ["店"])
        # 坐标抄成了别家的：门牌对得上的那家也先不进分享稿
        other = self.full("店", branch="春熙路店", 地址="春熙路10号", 纬度=str(north(3)))
        self.assertEqual(self.shown(self.shops(up, other, dict(bad, 地址="东路8号", **dict(spot, 纬度=str(north(3)))))[1]), [])
        # 12 号和 12 号附 1 号是两家
        a, b = self.full("瑞记", branch="", 地址="玉林路12号", **spot), self.full("瑞记", branch="", 地址="玉林路12号附1号", **dict(spot, 纬度=str(north(1.03))))
        self.assertEqual(self.shops(a, b)[0]["备选"], ["瑞记", "瑞记"])

    def test_neutral_or_old_rows_never_unlock(self):
        """起因：单店被卫生投诉拦下以后，多写一条中性提及、或者一条旧地址，又放行了。"""
        shop, bad = self.full(branch="", 地址="花街33号"), said("店", "大众点评", "不推荐", branch="", 地址="花街口33号", 差评要点="食材变质")
        for extra in (said("店", "美团", "只是提到", branch="待定"), said("店", "美团", "只是提到", branch="", 地址="花街老巷口"), said("店", "全网搜索", "不推荐", branch="", 地址="花街对面", 差评要点="吃出虫子"),
                      said("店", "全网搜索", "只是提到", branch="", 地址="旧街1号", 取数时间="2021-02-25"), said("店", "全网搜索", branch="", 地址="旧街1号", 出处="截图 2021-02-25")):
            g, out = self.shops(shop, bad, extra)
            self.assertEqual((g["备选"], self.shown(out)), ([], []), extra)
        # 没写地址的近期投诉，不会被一条旧地址挤走
        g, out = self.shops(shop, said("店", "朋友推荐", "不推荐", branch="", 差评要点="吃完闹肚子"), said("店", "全网搜索", branch="", 地址="旧街1号", 取数时间="2021-02-25"))
        self.assertEqual((g["备选"], self.shown(out)), ([], []))

    def test_same_road_name_two_districts(self):
        """两个区都有人民路 10 号：没写区的投诉夹在中间，两家都先待核，不能把两家并成一家。"""
        a, b = self.full(branch="", 地址="武侯区人民路10号"), self.full(branch="", 地址="金牛区人民路10号", 纬度=str(north(4)))
        self.assertEqual(self.shops(a, b)[0]["备选"], ["店", "店"])
        g, _ = self.shops(a, b, said("店", "大众点评", "不推荐", branch="", 地址="人民路10号", 差评要点="有异物"))
        self.assertEqual((g["备选"], g["待核"]), ([], ["店", "店"]))

    def test_loose_words_find_the_shop(self):
        """只认得出一家店时，没写地址的推荐归给它，不被别的说不清的地址挤走；夸牌子的话也只算给认得出的店。"""
        shop, note = self.full(branch="", 地址="花街33号"), said("店", "美团", "只是提到", branch="", 地址="花街老巷口")
        for extra in (note, said("店", "美团", "只是提到", branch="", 地址="旧街1号", 纬度=str(north(3)), 经度="104.0", 坐标系="GCJ-02", 地址来源="高德", 取数时间="2021-02-25")):
            for more in (said("店", "朋友推荐", branch=""), said("店", "朋友推荐", branch="不分店")):
                _, out = self.shops(shop, extra, more)
                log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
                self.assertEqual([x["几类来源推荐"] for x in log["备选"]], [["小红书", "朋友"]])
                self.assertEqual([x["几类来源推荐"] for k, v in log.items() if k != "备选" for x in v if x["几类来源推荐"]], [])

        blind = {h: "" for h in ("纬度", "经度", "坐标系")}
        _, out = self.shops(dict(shop, **blind), said("店", "美团", "只是提到", branch="", 地址="旧街1号", 取数时间="2021-02-25"), said("店", "朋友推荐", branch=""))
        self.assertEqual(self.log(out, "待补坐标")["店"]["几类来源推荐"], ["小红书", "朋友"])

    def test_floor_only_complaint(self):
        """地图写“101 铺”，投诉只写“一楼”：说的可能就是这家，不能当成写明了是别家。"""
        down, up = (self.full("店", branch=b, 地址=f"春熙路10号{n}铺") for b, n in (("一楼店", 101), ("二楼店", 201)))
        for words in ("春熙路10号一楼", "春熙路10号2楼扶梯口"):
            bad = said("店", "大众点评", "不推荐", branch="", 地址=words, 差评要点="吃完闹肚子")
            self.assertEqual(self.shown(self.shops(down, up, bad)[1]), [], words)
            self.assertEqual(self.shown(self.shops(down, bad)[1]), [], words)

    def test_checked_row_covers_itself_only(self):
        """核过一条坏话，备注写“地址已复核”，不能把另一条没核的也放过。"""
        east, west = self.full(branch="东店", 地址="东街1号"), self.full(branch="西店", 地址="西街2号", 纬度=str(north(2)))
        for kw in (dict(地址=""), dict(地址="人民路附近")):
            done, bad = said("店", "朋友推荐", "不推荐", branch="", 备注="地址已复核", 差评要点="有异物", **kw), said("店", "小红书", "不推荐", branch="", 差评要点="吃出苍蝇", **kw)
            _, out = self.shops(east, west, done, bad)
            self.assertEqual(self.shown(out), [], kw)
            self.assertIn("第 5 行说", self.reports(self.ok([east, west, done, bad])[1])[0])
            self.assertEqual(len(self.shown(self.ok([east, west, done])[1])), 2)

    def test_checked_row_not_merged(self):
        """查清了不是这家、备注写了“地址已复核”的投诉，不能又并进来。"""
        for branch in ("", "东店"):
            for d in ("", "东街1号", "人民路附近"):
                shop, bad = self.full(branch=branch, 地址="东街1号3楼"), said("店", "大众点评", "不推荐", branch="", 地址=d, 差评要点="有异物")
                self.assertEqual(self.shown(self.shops(shop, bad)[1]), [], d)
                self.assertEqual(len(self.shown(self.shops(shop, dict(bad, 备注="地址已复核"))[1])), 1, d)

    def test_only_bad_rows_named(self):
        """单子里说的行号，只能是真说了坏话的那几行。"""
        rows = [self.full(branch="东店", 地址="东路8号万象城201铺"), said("店", "大众点评", "不推荐", branch="待定", 地址="东路8号万象城2楼", 差评要点="食材变质"),
                said("店", "美团", "只是提到", branch="待定", 地址="东路8号万象城2楼", 原话="开在二楼")]
        private, public = self.reports(self.ok(rows)[1])
        self.assertIn("第 3 行说同名的店", private)
        self.assertNotIn("第 3、4 行", private)
        slow = said("店", "美团", "不推荐", branch="待定", 地址="东路8号万象城2楼", 差评要点="上菜慢")
        log = json.loads((self.ok(rows[:2] + [slow])[1] / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        self.assertIn("第 3 行说同名的店有卫生问题", log["待核"][0]["先不进可公开版"])
        # 一条待定投诉照说明分写成两行：两家先不列，但不能说成两家都有人说不好
        spot = dict(纬度=str(north(1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="高德")
        rows = [self.full("店", branch=b, 地址=f"东路8号{n}铺", **spot) for b, n in (("一楼店", 101), ("二楼店", 201))]
        rows += [said("店", "大众点评", "不推荐", branch=f"待定（{b}）", 地址=f"东路8号{n}铺", 差评要点="食材变质") for b, n in (("一楼店", 101), ("二楼店", 201))]
        public = self.reports(self.ok(rows)[1])[1]
        self.assertIn("另有 2 家，同名的店有差评，还没核清", public)
        self.assertNotIn("有人说不好", public)

    def test_price_from_another_row_dated(self):
        rows = [self.full(source="大众点评", 评分="4.3", 人均="50元", 取数时间="2026-12-10"), said("店", "大众点评", 评分="4.7", 取数时间="2026-12-20", 出处="https://example.org/2")]
        self.assertIn("大众点评 50元（2026-12-10）", self.reports(self.ok(rows)[1])[0])

    def test_unnamed_unit_is_a_shop_too(self):
        """同一商场，一家写了分店名、一家只写了铺号：只写到门牌号的推荐分不清是谁的，不能全算给有分店名的那家。"""
        a, b = self.full("店", branch="一楼店", 地址="东路8号101铺"), self.full("店", branch="", 地址="东路8号201铺")
        _, out = self.shops(a, b, self.full("店", source="大众点评", branch="", 地址="东路8号"))
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        self.assertEqual([x["几类来源推荐"] for x in log["备选"]], [["小红书"], ["小红书"]])

        # 一条中性提及写了“一楼”，不能把“2楼201”的投诉说成是别家
        shop, bad = self.full(branch="二楼店", 地址="东路8号201铺"), said("店", "小红书", "不推荐", branch="待定", 地址="东路8号2楼201", 差评要点="有异物")
        self.assertEqual(self.shown(self.shops(shop, bad, said("店", "美团", "只是提到", branch="", 地址="东路8号1楼"))[1]), [])

    def test_near_complaint(self):
        """投诉没写分店，地址说不清，坐标离这家一百米：先待核。被坐标抄错的一行牵到别家去，也不能就此放过这家。"""
        near, bad = self.full("店", branch="一楼店", 地址="东路8号101铺"), self.full("店", source="大众点评", verdict="不推荐", branch="", 地址="花街口33号", 纬度=str(north(1.1)), 差评要点="有异物")
        self.assertEqual(self.shops(near, bad)[0]["待核"], ["店"])
        other = self.full("店", branch="春熙路店", 地址="春熙路10号", 纬度=str(north(3)))
        _, out = self.shops(near, other, bad, dict(said("店", "美团", "只是提到", branch="", 地址="春熙路10号"), 纬度=str(north(1.1)), 经度="104.0", 坐标系="GCJ-02", 地址来源="高德"))
        self.assertNotIn(("店", "一楼店"), self.shown(out))
        # 投诉只有坐标：离东店三十米、离西店一百米，算到东店头上，西店也先不进分享稿
        east, west = self.full("店", branch="东店", 地址="东街1号"), self.full("店", branch="西店", 地址="西街2号", 纬度=str(north(1.13)))
        g, out = self.shops(east, west, dict(bad, 地址="", 纬度=str(north(1.03))))
        self.assertEqual((g["有争议"], g["备选"], self.shown(out)), (["店"], ["店"], []))
        # 投诉没坐标、地址又说不清，被坐标抄错的一行带进了春熙路店：别的同名店照样先不进
        lost = said("店", "朋友推荐", "不推荐", branch="", 地址="老街8号", 差评要点="有异物")
        wrong = (dict(said("店", "美团", "只是提到", branch="", 地址=d), 纬度=str(north(5)), 经度="104.0", 坐标系="GCJ-02", 地址来源="高德") for d in ("老街8号2楼", "春熙路10号"))
        self.assertEqual(self.shown(self.shops(near, other, lost, *wrong)[1]), [])

    def test_held_shop_ranks_after(self):
        """类数一样的，同名店有卫生投诉、还没查清的排后面。"""
        rows = [self.full("近店", branch="东店", 地址="东街1号"), said("近店", "小红书", "不推荐", branch="", 地址="华阳老街88号", 差评要点="有异物"), self.full("远店", 纬度=str(north(2)))]
        g, out = self.ok(rows)
        self.assertEqual((g["备选"], self.shown(out)), (["远店", "近店"], [("远店", "一店")]))
        self.assertIn("认不出是哪家", self.reports(out)[0].split("## 备选前")[1])

    def test_hygiene_rules_same_everywhere(self):
        """归不过去的行，卫生字样和归过去的用同一套判断。"""
        near = self.full("张记", branch="春熙路店", 地址="春熙路10号")
        for kw in (dict(核实结论="只是提到", 备注="卫生投诉"), dict(核实结论="不推荐", 差评要点="吃完闹肚子"), dict(核实结论="不推荐", 差评要点="吃完闹肚子", 分店="待定")):
            g, out = self.shops(near, dict(said("张记", "小红书", branch="", 地址="华阳老街88号"), **kw))
            self.assertEqual((g["备选"], self.shown(out)), (["张记"], []), kw)  # 认不出是哪家：自己看得到，分享稿先不放
            private, public = self.reports(out)
            self.assertIn("认不出是哪家", private)
            self.assertIn("另有 1 家，同名的店有差评，还没核清说的是不是它", public)
            self.assertNotIn("有人说不好", public)
        video = dict(row("张记", "吃过说一般", branch="", hours="", 地址="华阳老街88号"), 原话="一般，菜里有头发")
        self.assertEqual(self.shown(self.shops(near, video)[1]), [])
        for kw in (dict(差评要点="没有人说不卫生", 备注="卫生已复核", 核实结论="只是提到"), dict(差评要点="吃完闹肚子", 备注="地址已复核", 核实结论="不推荐"), dict(差评要点="上菜慢", 核实结论="不推荐"),
                   dict(差评要点="吃完闹肚子", 核实结论="不推荐", 发布日期="2021")):
            g, out = self.shops(near, dict(said("张记", "小红书", branch="", 地址="华阳老街88号"), **kw))
            self.assertEqual((g["备选"], self.shown(out)), (["张记"], [("张记", "春熙路店")]), kw)
        one = dict(near, 分店="")
        self.assertEqual(self.shops(one, dict(said("张记", "小红书", "只是提到", branch="", 地址="春熙路东口"), 差评要点="没有人说不卫生", 备注="卫生已复核"))[0]["备选"], ["张记"])
        # 两家都有坐标、隔得远，是两家店，一家的投诉不连累另一家
        far = self.full("张记", source="大众点评", verdict="不推荐", branch="", 地址="华阳老街88号", 纬度=str(north(6)), 差评要点="吃完闹肚子")
        self.assertEqual(self.shown(self.shops(one, far)[1]), [("张记", "—")])

    def test_old_screenshot(self):
        """两年前截的图今天才整理进表，按截图那天算。"""
        old = self.full(source="大众点评", 出处="截图 2021-02-25", 取数时间="2026-12-20", 人均="18元")
        g, out = self.ok([old])
        self.assertEqual(g["备选"], [])
        g, out = self.shops(dict(old, 地址="", 纬度="", 经度="", 坐标系="", 地址来源="", 营业时间="", 营业时间来源=""), self.full(地址="新街8号", 发布日期="2026-12-01"))
        self.assertEqual(g["备选"], ["店"])
        private, public = self.reports(out)
        self.assertNotIn("4.6", public)
        self.assertNotIn("先按近两年的算", private)
        for day in ("", "2026-12-01"):  # 旧截图：年份按截图算，不再说“先按近两年的算”
            private = self.reports(self.ok([self.full(出处="截图 2021-02-25", 发布日期=day)])[1])[0]
            self.assertIn("小红书（2021 年）", private)
            self.assertNotIn("先按近两年的算", private)
        _, out = self.ok([self.full(source="大众点评", 出处="截图 2026-12-01", 取数时间="2026-12-20")])
        self.assertIn("2026-12-01", self.reports(out)[0].split("## 备选前")[0])

    def test_board_year_next_to_board(self):
        def one(words, **kw):
            return self.ok([self.full(source="大众点评", 评分="", 评价数="", 原话=words, **kw)])[0]
        for words in ("回顾2023年必吃榜（2026年更新）", "2026年回顾2023年必吃榜", "2023年必吃榜（2026条评价）", "2026年回顾：2022年必吃榜", "2026年回顾、2022年必吃榜", "2023年必吃榜 2026年更新",
                      "2026年必吃榜，未入选", "2026年未能上榜", "2026年必吃榜，今年落选了", "2026年黑珍珠榜，仅提名", "2026年回顾必吃榜", "必吃榜（2026年回顾）", "必吃榜（2026年打卡）", "必吃榜 2026年探店", "2026年打卡必吃榜餐厅", "入选2023年必吃榜，2026年回访这家上榜老店", "2023年必吃榜，2026人收藏的上榜餐厅", "2026年未进必吃榜", "2023 年入选成都必吃榜（2026 年更新）", "2023年必吃榜（2026 更新）", "必吃榜 2026 年探店", "2023年必吃榜，2026年榜单回顾", "2026年没有进必吃榜"):
            self.assertEqual(one(words, 发布日期="2026-12-01")["待核"], ["店"], words)
        for words in ("2026年必吃榜", "2026必吃榜", "必吃榜（2026）", "2025、2026年必吃榜", "2026 年度成都必吃榜", "2026年黑珍珠1钻榜", "必吃榜（2026年度）", "2024-2026年必吃榜", "2026年入选必吃榜", "2026年上榜", "2026年再次上榜", "2026年必吃榜，排队太久没进去", "2026年的必吃榜", "2026年人气榜", "2026年必吃榜，2023年也上过榜"):
            self.assertEqual(one(words)["备选"], ["店"], words)

    def test_brand_vote_only_to_real_shops(self):
        """一条拿不准的差评写成两行“待定”，不能变成“另有 2 家有人说不好”。"""
        rows = [said("店", "小红书", branch="不分店")] + [row("店", "吃过说不好", branch=f"待定（{b}）", hours="", 地址=f"东路8号{n}铺") for b, n in (("东店", 101), ("西店", 201))]
        self.assertNotIn("没放进来", self.reports(self.ok(rows)[1])[1])
        rows = [row("店", v, branch="待定", hours="", 地址="东路8号101铺", 出处=f"https://example.com/{v}") for v in ("吃过说好", "吃过说不好")]
        self.assertNotIn("另有", self.reports(self.ok(rows)[1])[1])
        spot = dict(source="地图", verdict="", 谁说的="", 原话="", 时间点="")
        rows = [said("店", "小红书", branch="不分店")] + [self.full(branch=b, 地址=f"东路8号{n}铺", **spot) for b, n in (("东店", 101), ("西店", 201))]
        _, out = self.ok(rows + [said("店", "大众点评", "只是提到", branch="", 地址="东路8号")])
        log = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
        self.assertEqual((len(log["备选"]), len(log["待核"])), (2, 0))

    def test_dish_flavours_kept(self):
        for dishes, want in (("鸳鸯锅（麻辣、番茄）、鸳鸯锅（麻辣、菌汤）", ("鸳鸯锅（麻辣、番茄）", "鸳鸯锅（麻辣、菌汤）")), ("拿铁（燕麦奶不另外加糖）、拿铁（全脂牛奶不另外加糖）", ("拿铁（燕麦奶不另外加糖）", "拿铁（全脂牛奶不另外加糖）"))):
            public = self.reports(self.ok([self.full(推荐菜=dishes)])[1])[1]
            for w in want:
                self.assertIn(w, public)
        public = self.reports(self.ok([self.full(), said("店", "小红书", 谁说的="青柚札记", 推荐菜="青柚札记 推荐鱼汤、豆腐（青柚札记）、肥肠（老板推荐，必点）、毛肚（青柚札记，微辣）")])[1])[1]
        self.assertNotIn("青柚", public)
        self.assertNotIn("老板", public)
        single = self.reports(self.ok([self.full(), said("店", "小红书", 谁说的="田", 推荐菜="田推荐鱼汤、田螺、豆腐")])[1])[1]
        self.assertNotIn("田推荐", single)
        self.assertIn("田螺", single)
        self.assertIn("肥肠", public)

    def test_map_row_has_no_date(self):
        spot = dict(source="地图", verdict="", 谁说的="", 原话="", 时间点="")
        code, _, err = self.go([self.full(**spot, 发布日期="2027-01-01")])
        self.assertEqual(code, 1)
        self.assertIn("发布日期", err)

    def test_closed_shop_not_called_open(self):
        rows = [self.full(营业时间="10:00-21:00", 营业状态="已停业"), said("店", "朋友推荐", 营业时间="11:00-22:00", 营业时间来源="乙图", 取数时间="2026-12-20")]
        self.assertNotIn("都开门", self.reports(self.ok(rows)[1])[0])

    def test_random_tables(self):
        """随机造表，盯住几条不能破的底线。"""
        import random
        for seed in range(60):
            check_random(self, random.Random(seed))


SPOTS = [("一楼店", "东路8号101铺", 1.0), ("二楼店", "东路8号201铺", 1.0), ("", "花街33号", 2.0), ("春熙路店", "成都市锦江区春熙路10号", 3.0), ("", "", None)]
TEXTS = ["", "东路8号", "东路8号101铺", "东路8号201铺", "东路8号附1号", "花街33号", "花街三十三号", "花街口33号", "春熙路10号", "成都锦江区春熙路10号", "华阳老街88号", "玉林小区8号", "东路8号1楼", "东路8号2楼扶梯口", "东路8号2楼201", "东路8号L1", "东路8号1-2楼"]


def public_rows(out):
    """进了可公开版的店，用的是证据表哪几行。"""
    picks = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]["备选"]
    return {n for x in picks if not x["先不进可公开版"] for n in x["行"]}


def check_random(t, rng):
    """1 行序不影响结果；2 卫生投诉只要认不准是哪家，同名店就不进可公开版，除非投诉写明是别家、或坐标证明隔得远；
    3 加中性提及、过期的行，不会把原先没进可公开版的店放进去；4 投诉少写了地址，也不会。"""
    shops = [t.full("店", branch=b, 地址=a, **({"纬度": str(north(k)), "经度": "104.0"} if k else {"纬度": "", "经度": "", "坐标系": "", "地址来源": ""})) for b, a, k in rng.sample(SPOTS, rng.randint(1, 3))]
    brand = [said("店", "全网搜索", branch="不分店")] if rng.random() < .3 else []

    def loose(verdict, **kw):
        r = said("店", rng.choice(["小红书", "大众点评", "朋友推荐"]), verdict, branch=rng.choice(["", "", "", "待定"]), 地址=rng.choice(TEXTS), **kw)
        if rng.random() < .4 and "纬度" not in kw:
            r.update(纬度=str(north(rng.choice([1.0, 1.03, 1.1, 2.0, 2.02, 3.0]))), 经度="104.0", 坐标系="GCJ-02", 地址来源="高德")
        return r
    dirty = [loose(rng.choice(["不推荐", "只是提到"]), 差评要点="吃完闹肚子") for _ in range(rng.randint(0, 2))]
    checked = [loose("不推荐", 差评要点="有异物", 备注="地址已复核", 纬度="", 经度="")] if rng.random() < .2 else []  # 核过的那条不算数，也不能替别的行作保
    rows = shops + brand + dirty + checked
    ids = lambda out, table: {id(table[n - 2]) for n in public_rows(out)} & {id(s) for s in shops if s["纬度"]}
    _, out = t.ok(rows)
    first = ids(out, rows)
    groups = json.loads((out / "rank-log.json").read_text(encoding="utf-8"))["分组"]
    t.assertEqual({n for v in groups.values() for x in v for n in x["行"]}, set(range(2, len(rows) + 2)), rows)  # 一行都不能丢
    for _ in range(2):
        mixed = rows[:]
        rng.shuffle(mixed)
        t.assertEqual(ids(t.ok(mixed)[1], mixed), first, rows)
    for s in (s for s in shops if id(s) in first):
        for d in dirty:
            spots = [float(x["纬度"]) for x in rows if x["纬度"] and (x is d or rank.place_rel(d["地址"], x["地址"]) == 2)]
            gap = spots and rank.place_rel(d["地址"], s["地址"]) < 1 and min(abs(x - float(s["纬度"])) for x in spots) * 111.2 > rank.CONFLICT_KM
            owner = rank.place_rel(d["地址"], s["地址"]) == -1 or rank.place_rel(d["地址"], s["地址"]) < 1 and any(x is not d and x is not s and (x["分店"] or x["纬度"]) and rank.place_rel(d["地址"], x["地址"]) >= 1 for x in rows)
            t.assertTrue(gap or owner, (s["分店"] or s["地址"], d["地址"], rows))
    for extra in (loose("只是提到"), loose("只是提到", 发布日期="2021"), dict(loose("推荐"), 取数时间="2021-02-25", 出处="截图 2021-02-25")):
        if extra["纬度"] and any(rank.place_rel(extra["地址"], d["地址"]) >= 1 for d in dirty):
            continue  # 这一行正好查明了投诉说的地址在哪，不算无关的话
        t.assertLessEqual(ids(t.ok(rows + [extra])[1], rows + [extra]), first, (extra, rows))
    if dirty:
        vague = [dict(d, 地址="", 纬度="", 经度="", 坐标系="", 地址来源="") for d in dirty]
        t.assertEqual(ids(t.ok(shops + brand + vague)[1], shops + brand + vague), set(), rows)



if __name__ == "__main__":
    unittest.main(verbosity=2)
