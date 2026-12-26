#!/usr/bin/env python3
"""找饭备选排序：把几类来源的证据合到一起比，算直线距离、判饭点营业、分组排序，出《备选单》《可公开版》。

只读输入，只写新目录，标准库实现，不联网。
合并与行序无关（并查集认店、坐标取均值、来源择优），
严格 CSV 解析与逐格校验，休息日按营业起始日判，可公开版查不可见字符、标签、实体、网址编码与各种坐标写法。
"""
import argparse
import calendar
import csv
import hashlib
import html
import io
import json
import math
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

COLUMNS = ["来源类型", "店名", "分店", "地址", "纬度", "经度", "坐标系", "地址来源", "营业时间", "营业时间来源", "取数时间",
           "营业状态", "休息日", "谁说的", "出处", "时间点", "发布日期", "推荐菜", "原话", "评分", "评价数", "人均",
           "差评要点", "核实结论", "备注"]
COVER_COLUMNS = ["来源类型", "状态", "怎么查的", "日期", "说明"]
VIDEO = "博主视频"
MUST = (VIDEO, "全网搜索", "小红书", "大众点评", "美团")  # 每次都要交代查没查的五类
SOURCES = MUST + ("当地平台", "朋友推荐")
MAP = "地图"  # 只用来补地址、坐标、营业时间的行：不算一类来源，来源清单里也不用写
SCORED = {"大众点评", "美团", "当地平台"}  # 有评分的平台
# 数“几类来源推荐”时用：点评和美团是同一家公司的，不算两路独立的来源，合成一类
KIND = {VIDEO: "博主", "全网搜索": "全网", "小红书": "小红书", "大众点评": "点评／美团", "美团": "点评／美团",
        "当地平台": "当地平台", "朋友推荐": "朋友"}
KIND_ORDER = ("博主", "全网", "小红书", "点评／美团", "当地平台", "朋友")
VERDICTS = ("吃过说好", "吃过说一般", "吃过说不好", "只拍招牌", "店休", "只是提到", "未核实")  # 博主视频的行用
OPINIONS = ("推荐", "不推荐", "只是提到", "未核实")  # 其他来源的行用
GOOD, BAD = {"吃过说好", "推荐"}, {"吃过说不好", "不推荐"}
CHECKED = ("查了", "只查到一部分", "没查成", "不适用")
SEEN = ("查了", "只查到一部分")  # 看到过内容的，证据表里才可以有它的行
OLD_YEARS = 2  # 饭点前两年以前的说法只列出来，不算数
BRAND = "不分店"  # 说的是整个牌子，没说哪家分店
SYSTEMS = {"GCJ-02", "BD-09", "WGS-84"}
STATUS = ("", "正常", "暂停营业", "已搬迁待核", "已停业")
STATUS_WORDS = {"营业中": "正常", "正常营业": "正常", "装修中": "暂停营业", "已搬迁": "已搬迁待核",
                "歇业关闭": "已停业", "永久关闭": "已停业", "永久停业": "已停业", "已关店": "已停业"}  # 平台上的写法
CLOSED_NOW = {"休息中", "未营业", "已打烊"}  # 只是查的那一刻没开门，按没查到算
EMPTY = {"未查到", "无", "—", "-", "N/A", "n/a"}
PLACEHOLDER = re.compile(r"^(待补|待查|待核|待填|TODO|todo|TBD|tbd|\?+|？+)")
WEEK = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
NEGATIVE = re.compile(r"没吃|没有吃|没进去|没进店|路过|没开|关门|店休|歇业|白跑|换了一家|换一家")
PROMO = re.compile(r"广告|赞助|品牌合作|商业合作|商家邀请|商家请|受邀|霸王餐|免费体验|免费试吃|免费品尝|试吃官|免费试|参加试吃|邀请试吃|团购链接|优惠码|恰饭|推广")
HYGIENE = re.compile(r"卫生投诉|闹肚子|吃坏肚子|拉肚子|肠胃炎|肚子疼|肚子痛|腹泻|上吐下泻|食物中毒|异物|虫子|有虫|蟑螂|老鼠|苍蝇|头发|钢丝|玻璃渣|变质|发霉|霉变|过期|发臭|馊|不卫生|不干净|卫生差|卫生堪忧")
SCORE = re.compile(r"(\d(?:\.\d{1,2})?)\s*分?")
COUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?\s*[万千wWkK]?\+?)\s*(?:条(?:评价|点评|评论)?)?")
# 只认和榜名直接连着的年份：“2023年必吃榜”“2026年入选黑珍珠1钻榜”“2026年上榜”“必吃榜（2026）”；
# “2026年回顾”“2026年回访这家上榜老店”“2026人收藏”都不是榜单年份
_YEAR = r"(?<!\d)(20\d{2})(?:年度?的?|(?![\d年人条位元家个次分票赞日多+]))\s*(?:再次|继续|连续|又|也|成功)*"
_LATER = "回顾|更新|整理|盘点|汇总|评价|截图|打卡|探店|实测|去吃|吃过|去过|来过"
_NAME = rf"(?:(?!上|入|访|藏|这|那|{_LATER})[^\d，。；,;！!\n：:、（）()]|\d(?=[星钻])){{0,10}}?"
BOARD_YEAR = re.compile(rf"{_YEAR}(?:入选|选入|登上|荣登|上了|进入)?了?{_NAME}榜(?!单?(?:{_LATER}))|{_YEAR}(?:上|入|登)了?榜(?!的|老|餐|店|过)"
                        r"|榜单?[ （(]{0,2}(20\d{2})(?!\d)" + rf"(?!年?度?\s*(?:{_LATER}))" + r"(?=年?度?(?:[）)\s，。；,;！!]|$))")
NOT_ON_BOARD = re.compile(r"(?:没|未)(?:有|能)?(?:上|进(?!去|店|门|来)|入选|登)|落选|落榜|掉出|仅提名|只提名")
PRICE = re.compile(r"(?=.*\d)(?=.*[^\W\d_]|.*[¥$€£]).{1,24}")  # 有数字也有币种就行：62元、约62元、¥62、1500日元
SHOT = re.compile(r"(?:用户)?截图\s*(\d{4}-\d{2}-\d{2})")
BANDS = [(1, "1 公里内"), (3, "1 至 3 公里"), (5, "3 至 5 公里"), (10, "5 至 10 公里"), (math.inf, "10 公里以上")]
SAME_POINT_KM = 0.05
CONFLICT_KM = 0.2


class Stop(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Stop(why)


# ---------- 坐标系换算（统一到 GCJ-02，高德用的坐标系） ----------

def _out_of_china(lat, lng):
    return not (73.66 < lng < 135.05 and 3.86 < lat < 53.55)


def _tlat(x, y):
    r = -100 + 2*x + 3*y + 0.2*y*y + 0.1*x*y + 0.2*math.sqrt(abs(x))
    r += (20*math.sin(6*x*math.pi) + 20*math.sin(2*x*math.pi)) * 2/3
    r += (20*math.sin(y*math.pi) + 40*math.sin(y/3*math.pi)) * 2/3
    r += (160*math.sin(y/12*math.pi) + 320*math.sin(y*math.pi/30)) * 2/3
    return r


def _tlng(x, y):
    r = 300 + x + 2*y + 0.1*x*x + 0.1*x*y + 0.1*math.sqrt(abs(x))
    r += (20*math.sin(6*x*math.pi) + 20*math.sin(2*x*math.pi)) * 2/3
    r += (20*math.sin(x*math.pi) + 40*math.sin(x/3*math.pi)) * 2/3
    r += (150*math.sin(x/12*math.pi) + 300*math.sin(x/30*math.pi)) * 2/3
    return r


def wgs_to_gcj(lat, lng):
    # 只在中国境内的近似矩形里偏移；矩形边缘两侧会不连续（见 references/流程.md 第五节）
    if _out_of_china(lat, lng):
        return lat, lng
    a, ee = 6378245.0, 0.00669342162296594323
    dlat, dlng = _tlat(lng-105, lat-35), _tlng(lng-105, lat-35)
    rad = lat/180*math.pi
    magic = 1 - ee*math.sin(rad)**2
    sq = math.sqrt(magic)
    dlat = dlat*180 / ((a*(1-ee)) / (magic*sq) * math.pi)
    dlng = dlng*180 / (a/sq*math.cos(rad) * math.pi)
    return lat+dlat, lng+dlng


def bd_to_gcj(lat, lng):
    x, y = lng-0.0065, lat-0.006
    z = math.sqrt(x*x + y*y) - 0.00002*math.sin(y*math.pi*3000/180)
    t = math.atan2(y, x) - 0.000003*math.cos(x*math.pi*3000/180)
    return z*math.sin(t), z*math.cos(t)


def to_gcj(lat, lng, system):
    if system == "BD-09":
        return bd_to_gcj(lat, lng)
    if system == "WGS-84":
        return wgs_to_gcj(lat, lng)
    return lat, lng


def km(a, b):
    (la1, lo1), (la2, lo2) = a, b
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2-p1, math.radians(lo2-lo1)
    h = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*6371.0088*math.asin(math.sqrt(min(1.0, max(0.0, h))))


def coord(lat, lng, where):
    need(math.isfinite(lat) and math.isfinite(lng), f"{where}坐标不是有限数")
    need(-90 <= lat <= 90, f"{where}纬度 {lat} 超出 -90 至 90，可能把经纬度写反了")
    need(-180 <= lng <= 180, f"{where}经度 {lng} 超出 -180 至 180")
    return lat, lng


# ---------- 营业时间与休息日 ----------

SPAN = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")


def parse_hours(text, where=""):
    """'10:30-14:00,17:00-02:00' -> [(630, 840), (1020, 1560)]，跨午夜的结束分钟加 1440。空值返回 None。"""
    raw = (text or "").strip()
    if not raw or raw in EMPTY:
        return None
    t = unicodedata.normalize("NFKC", raw)
    t = t.replace("~", "-").replace("–", "-").replace("—", "-").replace("至", "-")
    t = re.sub(r"[;；、]", ",", t).replace(" ", "")
    parts = [p for p in t.split(",") if p]
    need(parts, f"{where}营业时间写法不认识：{text}（应写成 10:30-14:00，17:00-02:00；查不到就留空）")
    spans = []
    for part in parts:
        m = SPAN.match(part)
        need(m, f"{where}营业时间格式不认识：{text}（应写成 10:30-14:00，17:00-02:00）")
        h1, m1, h2, m2 = map(int, m.groups())
        need(h1 < 24 and m1 < 60 and m2 < 60, f"{where}营业时间数字不对：{part}")
        need(h2 < 24 or (h2 == 24 and m2 == 0), f"{where}营业时间结束不对：{part}（营业到次日零点半写 00:30，24 点只能写 24:00）")
        a, b = h1*60+m1, h2*60+m2
        need(a != b, f"{where}营业时间起止相同：{part}（全天营业写 00:00-24:00）")
        if b < a:
            b += 1440
        spans.append((a, b))
    return spans


def parse_rest(text, where=""):
    """'周一,2026-12-21' -> {'week': {0}, 'dates': {date(2026,12,21)}}；全表读入时整格校验。"""
    rest = {"week": set(), "dates": set()}
    t = unicodedata.normalize("NFKC", text or "").strip()
    if not t or t in EMPTY:
        return rest
    for tok in re.split(r"[,，、;；\s]+", t):
        if not tok:
            continue
        m = re.fullmatch(r"(?:周|星期|每周)([一二三四五六日天])(?:休息|店休)?", tok)
        if m:
            rest["week"].add(WEEK[m.group(1)])
            continue
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:店休|休息)?", tok)
        need(m, f"{where}休息日写法不认识：{tok}（写“周一”或“2026-12-21”，多个用中文逗号隔开）")
        try:
            rest["dates"].add(date.fromisoformat(m.group(1)))
        except ValueError:
            raise Stop(f"{where}休息日不是真实日期：{tok}")
    need(rest["week"] or rest["dates"], f"{where}休息日写法不认识：{text}（写“周一”或“2026-12-21”，没有就留空）")
    return rest


def is_rest(rest, day):
    return day.weekday() in rest["week"] or day in rest["dates"]


def open_state(spans, rest, when):
    """返回 (是否开门, 说明)。凌晨落在前一天跨午夜时段里的，按前一天（营业起始日）判休息日。"""
    minute = when.hour*60 + when.minute
    today, yesterday = when.date(), when.date() - timedelta(days=1)
    reasons = []
    for a, b in spans:
        if a <= minute < b:
            if is_rest(rest, today):
                reasons.append(f"{today.isoformat()} 休息")
                continue
            return True, "按公示时间饭点开门"
        if a <= minute + 1440 < b:
            if is_rest(rest, yesterday):
                reasons.append(f"前一天 {yesterday.isoformat()} 休息，没有夜间档")
                continue
            return True, "按公示时间饭点开门（前一天的夜间档）"
    if reasons:
        return False, "；".join(sorted(set(reasons)))
    return False, "饭点不在营业时间内"


# ---------- 读入 ----------

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def blank(v):
    v = (v or "").strip()
    return "" if v in EMPTY else v


def filled(v):
    """有内容且不是“待补”一类占位。"""
    v = blank(v)
    return bool(v) and not PLACEHOLDER.match(v)


def valid_mark(v):
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", (v or "").strip())
    return bool(m) and int(m.group(3)) < 60 and (m.group(1) is None or int(m.group(2)) < 60)


def valid_day(v):
    """整格是 2026-12-21 或 2026-12-21 13:05 这类真实日期时间，才算有效取数时间。"""
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", (v or "").strip())
    if not m:
        return False
    try:
        date.fromisoformat(m.group(1))
    except ValueError:
        return False
    if m.group(2) is not None:
        return int(m.group(2)) < 24 and int(m.group(3)) < 60 and (m.group(4) is None or int(m.group(4)) < 60)
    return True


def when(v):
    """取数时间换成能比大小的值，9:05 和 09:05 一样；只写到日的排在当天最前。"""
    if not valid_day(v):
        return ("", -1)
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", v.strip())
    return (m.group(1), int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4) or 0) if m.group(2) else -1)


def hours_text(spans):
    """营业时间的统一写法，9:00 和 09:00 算同一种。"""
    f = lambda t: f"{t // 60:02d}:{t % 60:02d}"
    return "，".join(f"{f(a)}-{f(b) if b <= 1440 else f(b - 1440)}" for a, b in spans)


CN = {c: i for i, c in enumerate("零一二三四五六七八九")}


def _digits(m):
    """二楼、三十三号这类写法换成数字，只管九十九以内。"""
    t = m.group(0)
    if "十" not in t:
        return str(CN[t]) if len(t) == 1 else t
    a, b = t.split("十", 1)
    if len(a) > 1 or len(b) > 1:
        return t
    return str((CN[a] if a else 1) * 10 + (CN[b] if b else 0))


def flat(address):
    """地址的统一写法：空格、标点、全半角、繁简、“层”和“楼”、“101号铺”和“101室”都不计较；数字中间的横线留着。"""
    t = unicodedata.normalize("NFKC", blank(address)).casefold().translate(str.maketrans("號樓層鋪區縣東兩", "号楼层铺区县东两"))
    t = re.sub(r"号\s*[-–—]\s*(\d+)(?=号|\s*$)", r"号附\1号", t)  # 8号-1 就是 8 号附 1 号
    # 商场楼层：L1-L3、L1-3层 是三层楼；L2-15、L2 201铺 是二楼的一个铺
    t = re.sub(r"(?<![a-z\d])[lf](\d)\s*[-–—~～至]\s*(?:[lf](\d)(?!\d)楼?|(\d)(?=楼|层|f))", lambda m: f"{m.group(1)}-{m.group(2)}楼" if m.group(2) else f"{m.group(1)}-{m.group(3)}", t)
    t = re.sub(r"(?<![a-z\d])([blf])(\d{1,2})(?:\s*[-–—]\s*|\s+)(?=\d)", lambda m: f"{'b' if m.group(1) == 'b' else ''}{m.group(2)}楼", t)
    t = re.sub(r"(?<=\d)至(?=\d)", "-", t)
    t = re.sub(r"(?<=\d)\s*[-–—~～]\s*(?=[a-z]?\d)", "\x00", t)
    t = re.sub(r"(?<=\d)\s*[、,/&和]\s*(?=[a-z]?\d)", "\x01", t)  # “101、103铺”是两个铺，不能粘成“101103铺”
    t = "".join(ch for ch in t if ch in "\x00\x01" or unicodedata.category(ch)[0] not in "PSZC").replace("\x00", "-").replace("\x01", "+")
    t = re.sub(r"(?<!\d)0+(?=\d)", "", t)  # 01号铺就是1号铺
    t = re.sub(r"[一二三四五六七八九十]+(?=[号楼层栋幢座])", _digits, t)
    t = re.sub(r"(?<=\d)号?(?:商铺|店铺|铺面|铺位|档口|摊位|铺|室|档)", "铺", t)
    t = re.sub(r"(?<=\d)(?:层|f(?![a-z]))", "楼", t)
    t = re.sub(r"(?:负|地下)(?=\d+楼)", "b", t)  # 负一楼、地下1层、B1 层
    t = re.sub(r"(?<![a-z\d])[lf](\d{1,2})(?![\d铺+-])楼?", r"\1楼", t)  # L2、F2
    t = re.sub(r"(?<![a-z\d])(b\d)(?![\d铺楼+-])", r"\1楼", t)  # B1
    t = re.sub(r"(?:(?<=\d[号楼栋幢座])|(?<=[a-z][栋座]))([a-z]?\d+)号?$", r"\1铺", t)  # 东路8号101、东路8号2楼101
    return t + "号" if t[-1:].isdigit() else t


VAGUE = re.compile(r"(?:广场|商场|大厦|中心|小区|步行街|大街|街|路|巷|道|店)?\d")  # 拆掉省市区后只剩“广场10号”“10号”的，不算拆对了


@lru_cache(maxsize=4096)
def readings(address):
    """地址开头的省、市、区县写没写、“成都市”省没省“市”字，各处不一样。不猜哪几个字是区名，把说得通的读法都列出来：{(市, 区县, 其余)}。"""
    t = flat(address)
    if not t:
        return set()
    out = {("", "", t)}
    head = re.match(r"[^\d]*", t).group(0)  # 省市区只会在第一个数字之前
    starts = {0} | {m.end() for m in re.finditer(r"省|自治区|特别行政区", head) if m.start() >= 2}
    for a in starts:
        out.add(("", "", t[a:]))
        cities = {("", a)} | {(head[a:i], i + 1) for i in range(a + 2, min(len(head), a + 7)) if head[i] == "市"}
        for city, b in cities:
            out.add((city, "", t[b:]))
            for j in range(b + 1, min(len(head), b + 11)):
                if head[j] in "区县":
                    out.add((city, head[b:j + 1], t[j + 1:]))
                    if not city:
                        out |= {(head[b:b + k], head[b + k:j + 1], t[j + 1:]) for k in (2, 3, 4) if b + k < j}
    return {(c, d, r) for c, d, r in out if r == t or r and not VAGUE.match(r)}


DOOR = re.compile(r"(.*?\d号)(?!线|路|街|巷|道|弄|桥|院|楼|门)(.*)")
BESIDE = re.compile(r"对面|斜对|旁|隔壁|附近|后|门口|口|侧|边|往|靠近")


def _each(texts):
    """“101-103”“101+103”这类连写拆成一个个号；横线两头都是数字的，中间的也算。"""
    out = set()
    for part in (p for t in texts for p in t.split("+")):
        ends = part.split("-")
        out |= set(ends)
        if len(ends) == 2 and ends[0].isdigit() and ends[1].isdigit() and 0 < int(ends[1]) - int(ends[0]) <= 20:
            out |= {str(n) for n in range(int(ends[0]), int(ends[1]))}
    return out


def _parts(tail):
    """门牌后面写明的铺号、楼层、栋、分区，各成一组。"""
    many = r"((?:[a-z]?\d+[-+])*[a-z]?\d+)"
    return (_each(re.findall(many + "铺", tail)), _each(re.findall(many + "楼", re.sub(r"\d+号楼", "", tail))),
            set(re.findall(r"([a-z]?\d+|[a-z])(?:栋|幢|座|号楼)", tail)), set(re.findall(r"(\d+|[a-z东西南北中])(?:区|馆|期)", tail)))


def _units(a, b):
    """门牌一样时比后面的楼层、铺位：-1 只给两边都写了、又写得不一样的铺号、楼层、栋、分区、附号；1 可能是同一处；0 说不清。"""
    x, y = re.match(r"(?:附(\d+)号)?(.*)", a).groups(), re.match(r"(?:附(\d+)号)?(.*)", b).groups()
    if x[0] != y[0]:
        return -1  # 12 号和 12 号附 1 号是两家
    if BESIDE.match(x[1]) or BESIDE.match(y[1]):
        return int(a == b)
    return -1 if any(p and q and not p & q for p, q in zip(_parts(x[1]), _parts(y[1]))) else 1


@lru_cache(maxsize=65536)
def place_rel(a, b):
    """两个地址：2 写的是同一处；1 一边写得粗，可能是同一处；-1 写明了不是一处（铺号、附号、市、区县不同）；0 说不清，或有一边没写。"""
    best = 0
    for c1, d1, r1 in readings(a):
        for c2, d2, r2 in readings(b):
            clash = c1 and c2 and c1 != c2 or d1 and d2 and d1 != d2
            if r1 == r2:
                if not clash:
                    return 2
                got = -1
            else:
                m1, m2 = DOOR.fullmatch(r1), DOOR.fullmatch(r2)
                if not (m1 and m2 and m1.group(1) == m2.group(1)):
                    continue
                got = -1 if clash else _units(m1.group(2), m2.group(2))
            best = got if best == 0 else max(best, got)
    return best


def same_place(a, b):
    """2 同一处；1 可能是同一处；0 不是，或说不清。"""
    return max(place_rel(a, b), 0)


def valid_link(v):
    """http(s) 开头、主机名像真的域名、中间没有空白和占位。"""
    v = (v or "").strip()
    if not v.startswith(("http://", "https://")) or re.search(r"\s", v):
        return False
    host = urlsplit(v).netloc
    return bool(re.fullmatch(r"[A-Za-z0-9.-]+(?::\d+)?", host)) and "." in host and not PLACEHOLDER.search(v)


def shot_day(v):
    """出处写“截图 2026-12-25”的，取出那一天；不是截图就空着。"""
    m = SHOT.fullmatch(unicodedata.normalize("NFKC", v or "").strip())
    return m.group(1) if m and valid_day(m.group(1)) else ""


def valid_origin(v):
    """出处写网址，或“截图 2026-12-25”（用户自己手机里截的图）。"""
    return valid_link(v) or bool(shot_day(v))


def valid_published(v):
    """发布日期可以写到日、月或年。"""
    m = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", v)
    if not m:
        return False
    try:
        date(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1))
    except ValueError:
        return False
    return True


def last_day(published):
    """只写到年或月的，按那段时间的最后一天算。"""
    y, m, d = ([int(x) for x in published.split("-")] + [0, 0])[:3]
    m = m or 12
    return y, m, d or calendar.monthrange(y, m)[1]


def is_old(published, today):
    """满两年的说法，满的那天就算。"""
    if not published:
        return False
    y, m, d = last_day(published)
    return (y + OLD_YEARS, m, d) <= (today.year, today.month, today.day)


def read_table(path, columns, name, empty_ok=False):
    """严格读 CSV：缺列、重复列、格数不对、引号不闭合都停。占位（待补、待查……）一律当作没填。"""
    try:
        raw = Path(path).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise Stop(f"{name}不是 UTF-8 编码，请另存为 UTF-8 的 CSV")
    reader = csv.reader(io.StringIO(raw, newline=""), strict=True)
    try:
        header = next(reader)
        header = [h.strip() for h in header]
        dup = sorted({h for h in header if header.count(h) > 1})
        need(not dup, f"{name}列名重复：{'、'.join(dup)}")
        missing = [c for c in columns if c not in header]
        need(not missing, f"{name}缺列：{'、'.join(missing)}")
        rows = []
        for cells in reader:
            line = reader.line_num
            if not any(c.strip() for c in cells):
                continue
            need(len(cells) == len(header), f"{name}第 {line} 行有 {len(cells)} 格，表头有 {len(header)} 列（含逗号的格子要用英文双引号括起来）")
            r = {h: c.strip() for h, c in zip(header, cells)}
            bad = [h for h in columns if '"' in r[h]]
            need(not bad, f"{name}第 {line} 行的“{'、'.join(bad)}”格里有英文双引号，原话里的引号改用中文“”")
            r["_placeholder"] = sorted(h for h in columns if r[h] and PLACEHOLDER.match(r[h]))
            for h in r["_placeholder"]:
                r[h] = ""
            r["_row"] = line
            rows.append(r)
    except StopIteration:
        raise Stop(f"{name}是空文件")
    except csv.Error as e:
        raise Stop(f"{name}第 {reader.line_num} 行 CSV 格式不对（多半是引号没闭合或引号放错位置）：{e}")
    need(rows or empty_ok, f"{name}没有数据")
    return rows


def load(path):
    rows = read_table(path, COLUMNS, "证据表", empty_ok=True)  # 几类都查了但没有合适的店，也要能出单子
    for r in rows:
        w = f"第 {r['_row']} 行"
        src, verdict = r["来源类型"], r["核实结论"]
        need(src in SOURCES or src == MAP, f"{w}来源类型不合法：{src or '空'}（只能是 {'、'.join(SOURCES)}，或只补地址用的“{MAP}”）")
        need(blank(r["店名"]), f"{w}缺店名（查不到店名的不进表）")
        allowed = VERDICTS if src == VIDEO else OPINIONS
        r["_notes"], r["_problems"], r["_holds"] = [], [], []
        if src == MAP:
            extra = [h for h in ("谁说的", "时间点", "发布日期", "推荐菜", "原话", "评分", "评价数", "人均", "差评要点") if blank(r[h])]
            need(not extra and verdict in ("", "只是提到"), f"{w}“{MAP}”的行只补地址、坐标、营业时间，{'、'.join(extra) or '核实结论'}要留空")
            verdict = r["核实结论"] = "只是提到"
        need(verdict in allowed, f"{w}核实结论不合法：{verdict or '空'}（{src}的行只能是 {'、'.join(allowed)}）")
        if r["营业状态"] in CLOSED_NOW:
            r["_notes"].append(f"{w}写的“{r['营业状态']}”只是查的那一刻没开门，按没查到算")
            r["营业状态"] = ""
        r["营业状态"] = STATUS_WORDS.get(r["营业状态"], r["营业状态"])
        need(r["营业状态"] in STATUS, f"{w}营业状态不合法：{r['营业状态']}（写正常、暂停营业、已搬迁待核、已停业，查不到就留空）")
        if r["分店"] == BRAND and verdict.startswith("吃过"):
            r["_notes"].append(f"{w}博主吃过的要看是哪家分店，不能写“{BRAND}”，先按“待定”算")
            r["分店"] = "待定"
        r["_brand"] = r["分店"] == BRAND
        if r["_brand"]:
            extra = [h for h in ("地址", "纬度", "经度", "营业时间", "营业状态", "休息日") if blank(r[h])]
            need(not extra, f"{w}分店写了“{BRAND}”就不要填{'、'.join(extra)}（知道是哪家就写分店名）")
        lat, lng = blank(r["纬度"]), blank(r["经度"])
        need(bool(lat) == bool(lng), f"{w}纬度和经度要么都填，要么都空")
        if lat:
            need(r["坐标系"] in SYSTEMS, f"{w}有坐标但坐标系不合法：{r['坐标系'] or '空'}（GCJ-02、BD-09 或 WGS-84）")
            try:
                la, lo = coord(float(lat), float(lng), w)
            except ValueError:
                raise Stop(f"{w}坐标不是数字")
            r["_pt"] = to_gcj(la, lo, r["坐标系"])
        r["_spans"] = parse_hours(r["营业时间"], w)
        r["营业时间"] = "" if r["_spans"] is None else hours_text(r["_spans"])
        r["_rest"] = parse_rest(r["休息日"], w)
        r["_score"] = r["_count"] = r["_price"] = ""
        score, count, price, published = (unicodedata.normalize("NFKC", blank(r[h])) for h in ("评分", "评价数", "人均", "发布日期"))
        need(not (score or count) or src in SCORED, f"{w}只有大众点评、美团、当地平台的行填评分和评价数，{src}的行留空")
        if score:
            m = SCORE.fullmatch(score)
            need(m and 0 < float(m.group(1)) <= 5, f"{w}评分写法不认识：{r['评分']}（写大于 0、不超过 5 的数，例如 4.6；还没有评分就留空）")
            r["_score"] = m.group(1)
        if count:
            m = COUNT.fullmatch(count)
            need(m, f"{w}评价数写法不认识：{r['评价数']}（例如 3210、1.2万、999+）")
            r["_count"] = m.group(1).replace(" ", "")
        if price:
            need(PRICE.fullmatch(price), f"{w}人均写法不认识：{r['人均']}（数字带上币种，例如 62元、1500日元）")
            r["_price"] = price.replace(" ", "")
        need(not published or valid_published(published), f"{w}发布日期写法不对：{r['发布日期']}（写成 2025-11-03、2025-11 或 2025）")
        r["_published"] = r["_asof"] = published
        # 凭榜单推荐的，看的是哪一年的榜；落选、仅提名写在哪一句都算
        r["_board"] = src in SCORED and verdict == "推荐" and not r["_score"] and "榜" in r["原话"]
        if r["_board"]:
            words = re.sub(r"(?<=\d)\s+(?=年)", "", unicodedata.normalize("NFKC", r["原话"]))
            r["_board_bad"] = bool(NOT_ON_BOARD.search(words))
            r["_board_year"] = max(("".join(x) for x in BOARD_YEAR.findall(words)), default="")
            r["_asof"] = min((x for x in (r["_board_year"], published) if x), key=last_day, default="")
        r["_video"] = norm_link(r["出处"])
        r["_pending"] = "待定" in r["分店"] or "分店" in r["_placeholder"]
        r["_branch"] = "" if r["_pending"] or r["_brand"] else blank(r["分店"])
    return rows


def load_cover(path, rows):
    """来源清单：五类来源都要交代查没查，没查全、没查成的写原因；没查成却有证据行，说明有一边写错了。"""
    cover = {}
    for c in read_table(path, COVER_COLUMNS, "来源清单"):
        w, src = f"来源清单第 {c['_row']} 行", c["来源类型"]
        need(src in SOURCES, f"{w}来源类型不合法：{src or '空'}（只能是 {'、'.join(SOURCES)}）")
        need(src not in cover, f"来源清单里“{src}”写了两行，合成一行")
        need(c["状态"] in CHECKED, f"{w}“{src}”状态不合法：{c['状态'] or '空'}（只能是 {'、'.join(CHECKED)}）")
        if c["状态"] in SEEN:
            need(filled(c["怎么查的"]) and valid_day(c["日期"]), f"{w}“{src}”写了{c['状态']}，就要写怎么查的和日期（2026-12-25）")
        if c["状态"] != "查了":
            need(filled(c["说明"]), f"{w}“{src}”{c['状态']}，要在说明里写{'缺了什么' if c['状态'] in SEEN else '原因'}")
        cover[src] = c
    lost = [x for x in MUST if x not in cover]
    need(not lost, f"来源清单里没有{'、'.join(lost)}。五类来源都要交代：查了，还是没查成、为什么")
    for src in SOURCES:
        used = [r["_row"] for r in rows if r["来源类型"] == src]  # “地图”的行不在此列
        need(not used or src in cover, f"证据表第 {used[0] if used else 0} 行用了“{src}”，来源清单里没有这一类")
        need(not used or cover[src]["状态"] in SEEN, f"来源清单写“{src}”{cover[src]['状态'] if src in cover else ''}，证据表第 {used[0] if used else 0} 行却用了它")
    return cover


TRACKING = {"t", "start", "time_continue", "from", "share_source", "share_medium", "share_token", "share_app_id",
            "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "spm_id_from", "vd_source",
            "xsec_token", "xsec_source", "timestamp", "is_from_webapp", "sender_device", "previous_page", "enter_from",
            "si", "feature", "pp", "share_from", "share_id", "share_plat", "u_code", "did", "iid", "mid", "ts",
            "unique_k", "spm", "fbclid", "gclid", "igshid", "ref", "ref_src"}


def norm_link(url):
    """认同一条视频用：去掉片段（#t=）与跟踪、时间参数，保留区分视频的参数（如 v=、modal_id=）。"""
    url = (url or "").strip()
    if not url:
        return ""
    p = urlsplit(url)
    keep = sorted(q for q in p.query.split("&") if q and q.split("=")[0].lower() not in TRACKING)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "&".join(keep), ""))


# ---------- 认店：与行序无关 ----------
# 规则只有三条，不多猜：
# 1. 分店名一样，或地址写得一样，就是一家；没写分店名、地址又说不清的，坐标几乎重合也先放在一起（地址不一样会待核）。
# 2. 只写到门牌号的，唯一对得上哪家就归哪家。
# 3. 归不过去的坏话不丢：可能说的就是这家的，这家待核；别的同名店写进备注，涉及卫生的，同名店都不进可公开版。

def near(a, b, limit):
    return bool(a["_pos"] and b["_pos"]) and km(a["_pos"], b["_pos"]) <= limit


def rel(a, b):
    return place_rel(a["_addr"], b["_addr"])


def apart(a, b):
    """写明了不是一家：分店名不同，或地址里的铺号、附号、市、区县不同。"""
    if a["_branch"] and b["_branch"]:
        return a["_branch"] != b["_branch"]
    return rel(a, b) == -1


def linked(a, b):
    if a["_branch"] and b["_branch"]:
        return a["_branch"] == b["_branch"]
    return rel(a, b) == 2 or near(a, b, SAME_POINT_KM) and not apart(a, b)


def components(rows):
    parent = list(range(len(rows)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in combinations(range(len(rows)), 2):
        if linked(rows[i], rows[j]):
            a, b = find(i), find(j)
            parent[max(a, b)] = min(a, b)
    groups = {}
    for i, r in enumerate(rows):
        groups.setdefault(find(i), []).append(r)
    return list(groups.values())


def clusters(rows):
    """连在一起的算一家；一串里混进了写明不是一家的，拆开，夹在中间的那条只连到一家才归过去。"""
    result = []
    for g in components(rows):
        named = sorted({r["_branch"] for r in g if r["_branch"]})
        hard = [r for r in g if any(apart(r, x) for x in g)]
        if len(named) <= 1 and not hard:
            result.append(g)
            continue
        cores = [[r for r in g if r["_branch"] == b] for b in named]
        # 没写分店、又写明是别的铺号的，自己也算一家；能归到某家分店的除外
        cores += components([r for r in hard if not r["_branch"] and not any(
            any(linked(r, x) for x in c) and not any(apart(r, x) for x in c) for c in cores)])
        fixed = {id(r) for c in cores for r in c}
        joined_to, rest = [list(c) for c in cores], []
        for r in (r for r in g if id(r) not in fixed):  # 只按确定的那几条判归属，与行序无关
            fits = [k for k, c in enumerate(cores) if not any(apart(r, x) for x in c)]
            hits = [k for k in fits if any(rel(r, x) == 2 for x in cores[k])] or [k for k in fits if any(linked(r, x) for x in cores[k])]
            if len(hits) == 1:
                joined_to[hits[0]].append(r)
            elif hits:
                r["_ambiguous"] = True
                result.append([r])
            else:
                rest.append(r)
        result += joined_to + (clusters(rest) if rest else [])
    return result


def filth(r):
    """这一行里还算数的卫生字样。"""
    if r["_old"] or "卫生已复核" in r["备注"]:
        return []
    said = r["原话"] if r["核实结论"] in BAD or r["核实结论"] == "吃过说一般" else ""
    return HYGIENE.findall("\n".join([r["差评要点"], "卫生投诉" if "卫生投诉" in r["备注"] else "", said]))


def complains(group):
    """这几行里有没有还算数的坏话。"""
    return any(not r["_old"] and (r["核实结论"] in BAD or filth(r)) for r in group)


def told(group):
    return "、".join(str(r["_row"]) for r in sorted(group, key=lambda r: r["_row"]))


def unsure(group):
    """分不清是哪一家的，和分店全是待定的，不当成一家真的店。"""
    return any(r.get("_ambiguous") or r.get("_homeless") for r in group) or all(r["_pending"] or r["_brand"] for r in group)


def anchored(group):
    """有分店名或有坐标，认得出是哪一家店。"""
    return not unsure(group) and any(r["_branch"] or r["_pos"] for r in group)


def pairs_of(g, h):
    return [(a, b) for a in g for b in h]


def elsewhere(g, h):
    """两边都有坐标，隔得远，肯定不是一家。"""
    known = [km(a["_pos"], b["_pos"]) for a, b in pairs_of(g, h) if a["_pos"] and b["_pos"]]
    return bool(known) and min(known) > CONFLICT_KM


def other_unit(r, h):
    """这一行自己写明了是别的铺号、别的区，和这家没有一处对得上。"""
    got = {rel(r, x) for x in h}
    return -1 in got and max(got) < 1


def coarse(g, h):
    return not elsewhere(g, h) and any(rel(a, b) == 1 for a, b in pairs_of(g, h)) and not any(rel(a, b) == -1 for a, b in pairs_of(g, h))


def attach(groups):
    """没写分店、地址只写到门牌号的，唯一对得上哪一组就归过去；对得上几组的，分不清是哪一家。"""
    def settled(g):  # 用户核过、写明不是表里这几家的（“地址已复核”），不再并
        return any("地址已复核" in r["备注"] and not r["_branch"] for r in g)

    def movable(g):
        return not unsure(g) and not settled(g) and not any(r["_branch"] or r["_pending"] for r in g)

    links = {i: [j for j, h in enumerate(groups) if j != i and not unsure(h) and not settled(h) and coarse(g, h)] for i, g in enumerate(groups) if movable(g)}
    gone = {}
    for i, hits in links.items():
        if len(hits) == 1 and hits[0] not in gone and (hits[0] not in links or links[hits[0]] == [i]):
            gone[i] = hits[0]
    for i, j in gone.items():
        groups[j].extend(groups[i])
    for i, hits in links.items():
        if i not in gone and len(hits) > 1 and not any(r["_pos"] for r in groups[i]):
            groups[i][0]["_ambiguous"] = True
    return [g for i, g in enumerate(groups) if i not in gone]


def warn(groups):
    """归不过去的话，要让同名的店知道：中性的只提一句；坏话按有没有可能说的就是这家，待核或写备注；涉及卫生的，一律先不进可公开版。"""
    def hold(h, bad_rows):
        dirty = [r for r in bad_rows if filth(r)]
        words = sorted({w for r in dirty for w in filth(r)})
        if words:
            h[0]["_holds"].append(f"第 {told(dirty)} 行说同名的店有卫生问题（{'、'.join(words)}），认不出是哪家，去之前先看清；没核清前不进可公开版")

    for g in groups:
        if any(r["_branch"] for r in g):
            # 没写分店、地址也没写得和这家一样的投诉，只是靠坐标归过来的：门牌对得上、离得近的别家，也先不进可公开版；
            # 它写的地址和这家根本对不上的，等于还是认不准，别家照样先不进
            for r in (r for r in g if not r["_branch"] and "地址已复核" not in r["备注"] and not any(x["_branch"] and rel(r, x) == 2 for x in g)):
                stray = r["_addr"] and not any(x["_branch"] and rel(r, x) > 0 for x in g)
                for h in groups:
                    if h is not g and anchored(h) and not other_unit(r, h) and (
                            any(rel(r, x) > 0 or near(r, x, CONFLICT_KM) for x in h) or stray and not elsewhere([r], h)):
                        hold(h, [r])
            continue
        # 坐标隔得远的是别家；但门牌对得上的，宁可信门牌（坐标也会抄错）
        others = [h for h in groups if h is not g and anchored(h) and (not elsewhere(g, h) or any(rel(a, b) > 0 for a, b in pairs_of(g, h)))]
        bad = [r for r in g if complains([r]) and "地址已复核" not in r["备注"]]  # 逐行看：核过一条，不等于同组的都核过
        bare = any(r.get("_homeless") for r in g)
        if not bad:
            if any(r["_addr"] for r in g) and not any(r["_pos"] or r["_pending"] for r in g):
                for h in others:
                    h[0]["_notes"].append(f"同名的还有第 {told(g)} 行{'，说不好' if complains(g) else ''}，地址对不上，没算进来")
            continue
        for h in others:
            unrelated = all(other_unit(r, h) for r in bad)  # 和这家无关，只提一句
            maybe = not unrelated and (len(others) == 1 and not any(r["_branch"] for r in h) or any(
                rel(a, b) > 0 or near(a, b, CONFLICT_KM) for a, b in pairs_of(g, h)))
            if maybe:
                h[0]["_problems"].append(f"第 {told(bad)} 行说同名的店不好，可能就是这家：是的话把地址或分店写成一样，不是就在那一行备注写“地址已复核”")
            else:
                h[0]["_notes"].append(f"第 {told(bad)} 行说这个名字的店不好，没写是哪家，没算进来" if bare else f"同名的还有第 {told(bad)} 行，说不好，地址对不上，没算进来")
            if not unrelated:
                hold(h, bad)


def joined(values):
    return "；".join(sorted({v for v in values if blank(v)}))


def group_rows(rows):
    """先按分店、地址、坐标认店，再把没写分店也没地址的行，和说整个牌子的行归进去。与行序无关。"""
    result = []
    for name in sorted({r["店名"] for r in rows}):
        mine = [r for r in rows if r["店名"] == name]
        brand = [r for r in mine if r["_brand"]]
        bare = [r for r in mine if not (r["_brand"] or r["_pending"] or r["_branch"] or r["_addr"] or r["_pos"])]
        bare = [r for r in bare if "地址已复核" not in r["备注"]]  # 核过、说的不是表里这几家的，单独列，不归进来
        aside = {id(r) for r in brand + bare}
        groups = attach(clusters([r for r in mine if id(r) not in aside]))
        if bare:
            hits = [g for g in groups if anchored(g)]
            hits = hits if len(hits) == 1 else groups
            if len(hits) == 1:
                for r in bare:
                    r["_loose"] = any(x["_branch"] or x["_pending"] for x in hits[0])
                hits[0].extend(bare)
            else:
                for r in bare:
                    r["_homeless"] = bool(hits)
                groups.append(bare)
        warn(groups)
        if brand:
            # 夸牌子的话算到每家认得出的分店上；分不清是哪家的、待定的不另得一票
            real = [g for g in groups if anchored(g)] or [g for g in groups if not unsure(g)]
            for g in real:
                g.extend(brand)
            if not real:
                groups.append(brand)
        result += [sorted(g, key=lambda r: r["_row"]) for g in groups]
    return result


def amount(text):
    """评价数换成数，只用来比大小：1.2万、3,210、999+。"""
    m = re.match(r"([\d.]+)([万千wk]?)", text.replace(",", "").lower())
    return float(m.group(1)) * {"万": 1e4, "w": 1e4, "千": 1e3, "k": 1e3}.get(m.group(2), 1) if m else 0.0


def newest(group, field):
    """各平台取数时间最新的一条：[(平台, 值, 那一行)]，按平台固定顺序。同一时刻有几个值的，取评价数多的。
    说整个牌子的行不算：牌子的评分不能当成这家分店的评分。"""
    out = []
    for t in SOURCES:
        have = [r for r in group if r["来源类型"] == t and r[field] and not (r["_brand"] or r.get("_loose") or r["_old"])]
        if have:
            pick = max(have, key=lambda r: (when(r["_seen"]), amount(r["_count"]), r[field], r["_price"]))
            out.append((t, pick[field], pick))
    return out


def merge(rows, meal):
    shops = []
    for r in rows:
        # 两年前查的地址、时间、评分不算现在的；两年前就截到的图，里面的话当然也满两年了。截图按截的那天算，不按整理进表的那天
        shot, got = shot_day(r["出处"]), r["取数时间"].strip() if valid_day(r["取数时间"]) else ""
        r["_seen"] = shot if shot and (not got or shot < got[:10]) else got or r["取数时间"]
        day = r["_seen"][:10] if valid_day(r["_seen"]) else ""
        r["_stale"] = is_old(day, meal)
        r["_old"] = is_old(r["_asof"], meal) or r["_stale"]
        if r["_stale"] and (not r["_asof"] or last_day(day) < last_day(r["_asof"])):
            r["_asof"] = day
        r["_addr"] = "" if r["_stale"] else blank(r["地址"])  # 认店只看还算数的地址和坐标
        r["_pos"] = None if r["_stale"] else r.get("_pt")
    for group in group_rows(rows):
        eaten = [r for r in group if r["核实结论"] == "吃过说好"]
        liked = [r for r in group if r["核实结论"] == "推荐"]
        good, against = eaten + liked, [r for r in group if r["核实结论"] in BAD]
        facts = [r for r in group if not r["_stale"]]
        fresh, bad = [r for r in good if not r["_old"]], [r for r in against if not r["_old"]]
        s = {"店名": group[0]["店名"], "rows": [r["_row"] for r in group], "problems": [], "reasons": [], "notes": []}
        named = sorted({r["_branch"] for r in group if r["_branch"]})
        pending = sorted({r["分店"] or "待补" for r in group if r["_pending"]})
        s["分店"] = "；".join(named) if named else "；".join(pending)
        if len(named) > 1:
            s["problems"].append("几条证据的分店不一样：" + "、".join(named))
        if pending:
            s["problems"].append("分店待定，确定是哪一家之前不排名")
        if any(r.get("_ambiguous") for r in group):
            s["problems"].append("同名的有几家都对得上，分不清是哪一家（地址只写到门牌号，或坐标夹在中间）")
        spots = [r["地址"] for r in facts if blank(r["地址"])]
        if any(place_rel(a, b) < 1 for a, b in combinations(spots, 2)) and not any("地址已复核" in r["备注"] for r in facts):
            s["problems"].append("几条证据的地址不一样，核清后在备注写“地址已复核”")
        for r in group:
            s["problems"] += r["_problems"]
        for r in group:
            s["notes"] += r["_notes"]
        s["_hold"] = "；".join(h for r in group for h in r["_holds"])
        s["_unsure"] = unsure(group)
        s["_guess"] = complains(group) and not complains([r for r in group if not r["_pending"]])  # 坏话全来自“待定”的行，还说不准是不是这家
        if any(r.get("_homeless") for r in group):
            s["problems"].append("没写分店，同名的有几家，分不清说的是哪一家")
        for r in group:
            if r["_brand"] or r.get("_loose"):
                s["notes"].append(f"第 {r['_row']} 行没说是哪家分店，按整个牌子算")
            if r["_placeholder"]:
                s["notes"].append(f"第 {r['_row']} 行“{'、'.join(r['_placeholder'])}”写的是占位，按没填处理")
            for f in ("营业状态", "休息日"):
                if f in r["_placeholder"] and not r["_stale"]:
                    s["problems"].append(f"第 {r['_row']} 行{f}写的是占位，还没核")
        # 地址与来源逐条配对显示，不分开排序
        pairs = sorted({(blank(r["地址"]), r["地址来源"]) for r in facts if blank(r["地址"]) or r["地址来源"]})
        s["地址显示"] = "；".join(f"{a or '地址未记'}（{src or '来源未记'}）" for a, src in pairs)
        s["地址"] = joined(r["地址"] for r in facts)
        s["备注"] = joined(r["备注"] for r in group)
        # 几处都提到的菜只写一遍；两年以前说的菜不列
        s["_dishes"] = list(dict.fromkeys(d for text in sorted({blank(r["推荐菜"]) for r in fresh}) for d in split_dishes(text)))
        s["推荐菜"] = "、".join(s["_dishes"])
        s["_writers"] = {blank(r["谁说的"]) for r in group if r["来源类型"] != VIDEO and blank(r["谁说的"])}
        s["evidence"] = sorted({(SOURCES.index(r["来源类型"]), r["谁说的"], r["出处"], r["时间点"], r["_published"], r["原话"],
                                 r["_score"], r["_count"], blank(r["差评要点"]), r["_old"], r["核实结论"]) for r in group if r["来源类型"] != MAP})
        s["核实结论"] = "吃过说好" if eaten else "推荐" if liked else "、".join(sorted({r["核实结论"] for r in group}))
        # 两年以前的说法只列出年份，不算进类数；说不好的也一样
        s["来源"] = [k for k in KIND_ORDER if any(KIND[r["来源类型"]] == k for r in fresh)]
        s["只说牌子"] = {k for k in s["来源"] if all(r["_brand"] or r.get("_loose") and named for r in fresh if KIND[r["来源类型"]] == k)}
        s["旧来源"] = [f"{k}（{max(r['_asof'][:4] for r in good if r['_old'] and KIND[r['来源类型']] == k)} 年）" for k in KIND_ORDER
                    if k not in s["来源"] and any(r["_old"] and KIND[r["来源类型"]] == k for r in good)]
        if good and not fresh:
            s["problems"].append(f"推荐都是两年以前的（{'、'.join(s['旧来源'])}），找到近两年的再排")
        undated = [str(r["_row"]) for r in good + against if r["来源类型"] in (VIDEO, "全网搜索", "小红书") and not r["_published"] and not r["_old"]]
        if undated:
            s["notes"].append(f"第 {'、'.join(undated)} 行没写发布日期，先按近两年的算")
        vague = [r for r in good + against if r["_asof"] and not r["_old"] and is_old((r["_asof"] + "-01-01")[:10], meal)]
        if vague:
            s["notes"].append(f"第 {'、'.join(str(r['_row']) for r in vague)} 行的日期只写到{'、'.join(sorted({r['_asof'] for r in vague}))}，可能已满两年，先按近的算")
        s["提到"] = {r["来源类型"] for r in group if r["来源类型"] != MAP and not r["_old"]}
        s["不推荐"] = bad
        s["不推荐类数"] = len({KIND[r["来源类型"]] for r in s["不推荐"]})
        s["卫生"] = sorted({w for r in group for w in filth(r)})
        s["评分"] = [(t, v, x["_count"], x["_seen"]) for t, v, x in newest(group, "_score")]
        # 有评分的那一行也写了人均，就用同一行的，免得一个平台拼出两行都没有的组合
        same = {t: x["_price"] for t, _, x in newest(group, "_score") if x["_price"]}
        scored = {t for t, _, _ in newest(group, "_score")}  # 评分那行没写人均、只好用另一行的，注明是哪天的
        s["人均"] = [(t, same.get(t) or (f"{v}（{x['_seen'][:10] or '日期未记'}）" if t in scored else v)) for t, v, x in newest(group, "_price")]
        s["差评"] = sorted({(SOURCES.index(r["来源类型"]), blank(r["差评要点"])) for r in group if blank(r["差评要点"]) and not r["_old"] and not r["_brand"]})
        # 同一条视频里同时出现“吃过说好”和别的结论，是互相矛盾
        verdict_by_video = {}
        for r in group:
            if r["_video"] and r["来源类型"] == VIDEO and not r["_old"]:
                verdict_by_video.setdefault((r["谁说的"], r["_video"]), set()).add(r["核实结论"])
        for (b, v), vs in sorted(verdict_by_video.items()):
            if "吃过说好" in vs and len(vs) > 1:
                s["problems"].append(f"{b} 同一条视频里既判“吃过说好”又判“{'、'.join(sorted(vs - {'吃过说好'}))}”，要回视频核")
        # 到访：同一博主的不同视频（链接去掉参数与片段）算不同到访
        per = {}
        for r in (r for r in eaten if not r["_old"]):
            per.setdefault(r["谁说的"], set()).add(r["_video"] or f"第{r['_row']}行")
        s["到访"] = max((len(v) for v in per.values()), default=0)
        s["博主数"] = len(per)
        # 坐标：取均值；任意两点超过 200 米算冲突
        pts = [r["_pt"] for r in facts if "_pt" in r]
        if pts:
            s["pts"] = pts
            s["pt"] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
            if any(km(p, q) > CONFLICT_KM for p, q in combinations(pts, 2)):
                s["problems"].append(f"几条证据的坐标相距超过 {CONFLICT_KM*1000:.0f} 米，要核是不是同一家")
            if not all(filled(r["地址来源"]) for r in facts if "_pt" in r):
                s["problems"].append("坐标缺地址来源")
        # 每周固定休哪天，几处说法不一样就不替用户合并；某一天临时休的照加
        weeks = {frozenset(r["_rest"]["week"]) for r in facts if r["_rest"]["week"]}
        s["_rest_conflict"] = len(weeks) > 1
        if s["_rest_conflict"]:
            s["problems"].append("几条证据写的休息日不一样：" + " ／ ".join(sorted({r["休息日"] for r in facts if r["_rest"]["week"]})))
        s["_rest"] = {"week": set() if s["_rest_conflict"] else set().union(*weeks),
                      "dates": set().union(*(r["_rest"]["dates"] for r in facts))}
        # 营业状态：几处写得不一样就算矛盾
        status = {r["营业状态"] for r in facts if r["营业状态"]}
        s["_status_conflict"] = len(status) > 1
        if s["_status_conflict"]:
            s["problems"].append("几条证据的营业状态互相矛盾：" + "、".join(sorted(status)))
        s["营业状态"] = "、".join(sorted(status - {"正常"})) or ("正常" if status else "")
        # 营业时间：几处写得不一样时，按每一种都算一遍饭点开不开；答案相同就照列，答案不同才算冲突
        hours = sorted({r["营业时间"] for r in facts if r["营业时间"]})
        answers = {open_state(parse_hours(h), s["_rest"], meal)[0] for h in hours}
        s["_hours_conflict"] = len(answers) > 1
        if s["_hours_conflict"]:
            s["problems"].append("几条证据的营业时间不一样，饭点开不开说法不一：" + " ／ ".join(hours))
        elif len(hours) > 1 and not (s["_rest_conflict"] or s["_status_conflict"]) and s["营业状态"] in ("", "正常"):
            s["notes"].append(f"几处写的营业时间不一样，按哪个算，饭点都{'开门' if answers == {True} else '不开门'}")
        s["营业时间"] = "" if s["_hours_conflict"] else " 或 ".join(hours)
        s["_spans"] = parse_hours(hours[0]) if s["营业时间"] else None
        shown, proven = [], True
        for h in hours if s["营业时间"] else []:
            # 每种写法取有来源和取数时间的那条（按取数时间、来源排序取最新，与行序无关）；没有齐全的，照实显示已有的
            mine = [r for r in facts if r["营业时间"] == h]
            full = sorted(((r["取数时间"], r["营业时间来源"]) for r in mine if filled(r["营业时间来源"]) and valid_day(r["取数时间"])),
                          key=lambda x: (when(x[0]), x), reverse=True)
            part = sorted({(r["营业时间来源"], r["取数时间"]) for r in mine if r["营业时间来源"] or r["取数时间"]})
            proven = proven and bool(full)
            shown.append(f"{h}（" + (f"{full[0][1]}，{full[0][0]}" if full else
                                    "；".join(f"{x or '来源未记'}，{y or '取数时间未记'}" for x, y in part) or "来源未记，取数时间未记") + "）")
        s["_hours_display"] = " 或 ".join(shown)
        if s["营业时间"] and good and not proven:
            s["problems"].append("营业时间缺来源或有效的取数时间（取数时间写成 2026-12-21 或 2026-12-21 13:05）")
        for r in (r for r in eaten if not r["_old"]):
            gaps = [k for k, ok in (("谁说的", filled(r["谁说的"])), ("出处", valid_link(r["出处"])),
                                    ("时间点", valid_mark(r["时间点"])), ("原话", filled(r["原话"]))) if not ok]
            if gaps:
                s["problems"].append(f"第 {r['_row']} 行判“吃过说好”但{'、'.join(gaps)}缺失或写法不对")
            if NEGATIVE.search(r["原话"]) and "否认已复核" not in r["备注"]:
                s["problems"].append(f"第 {r['_row']} 行原话里有“没吃上”“店休”“路过”一类说法，与“吃过说好”矛盾，要回视频核")
        for r in (r for r in liked if not r["_old"]):
            t, checks = r["来源类型"], []
            if t != "朋友推荐":
                checks += [("出处", valid_origin(r["出处"])), ("取数时间", valid_day(r["取数时间"]))]
            if r["_board"]:  # 上了榜单的可以没有评分，但要写清哪个榜、哪一年
                checks += [("榜单年份", bool(r["_board_year"])), ("上榜的说法", not r["_board_bad"])]
            elif t in SCORED:
                checks += [("评分", bool(r["_score"])), ("评价数", bool(r["_count"]))]
            else:
                checks += [("谁说的", filled(r["谁说的"])), ("原话", filled(r["原话"]))]
            gaps = [k for k, ok in checks if not ok]
            if gaps:
                s["problems"].append(f"第 {r['_row']} 行（{t}）判“推荐”但{'、'.join(gaps)}缺失或写法不对")
        for r in bad:  # 说人家不好，也要拿得出依据
            t = r["来源类型"]
            gaps = ([] if filled(r["谁说的"]) else ["谁说的"]) if t == "朋友推荐" else [] if (valid_link if t == VIDEO else valid_origin)(r["出处"]) else ["出处"]
            if not (filled(r["原话"]) or filled(r["差评要点"]) or r["_score"]):
                gaps.append("原话或差评要点")
            if gaps:
                s["problems"].append(f"第 {r['_row']} 行（{t}）判“{r['核实结论']}”但{'、'.join(gaps)}缺失或写法不对")
        for r in group:
            grave = "卫生投诉" in r["备注"] or r["核实结论"] == "吃过说一般" and HYGIENE.search(r["原话"])
            if (blank(r["差评要点"]) or grave) and r not in against and not r["_old"]:
                friend = r["来源类型"] == "朋友推荐"
                if not (filled(r["谁说的"]) if friend else valid_origin(r["出处"])):
                    s["problems"].append(f"第 {r['_row']} 行写了差评，{'谁说的' if friend else '出处'}缺失或写法不对")
            if r["_board"] and r["_board_year"] and int(r["_board_year"]) > meal.year + 1:
                s["problems"].append(f"第 {r['_row']} 行写的是 {r['_board_year']} 年的榜，核一下年份")
            if r["_published"] and r["_published"] > meal.date().isoformat()[:len(r["_published"])]:
                s["problems"].append(f"第 {r['_row']} 行发布日期 {r['_published']} 比饭点还晚，核一下年份")
        for r in fresh:
            if PROMO.search((r["原话"] + "\n" + r["备注"]).replace("推广已复核", "")) and "推广已复核" not in r["备注"]:
                s["problems"].append(f"第 {r['_row']} 行像是推广（有“广告”“赞助”“霸王餐”一类字样），是推广就改成“只是提到”，不是就在备注写“推广已复核”")
        shops.append(s)
    return shops


# ---------- 分组排序 ----------

# 一家店有几条原因时，归到这里最靠前的那组；已经知道饭点不开门的，不必再去补坐标
GROUPS = ("备选", "待核", "暂停或搬迁", "饭点不开门", "待补坐标", "太远", "有争议", "不进备选")
SHOWN = ("有争议", "待核", "暂停或搬迁", "饭点不开门", "待补坐标", "太远")  # 《备选单》里“备选”之后的次序


def hours_value(s, meal):
    """只按营业时间与休息日判：(True/False/None, 不开门的原因)。"""
    if s["_hours_conflict"] or s["_rest_conflict"]:
        return None, ""
    if s["_spans"] is not None:
        return open_state(s["_spans"], s["_rest"], meal)
    if is_rest(s["_rest"], meal.date()):
        return False, f"{meal.date().isoformat()} 休息"
    return None, ""


def open_value(s, meal):
    """饭点开门：True 按公示时间开门，False 不开，None 没法确认（与分组无关的事实判断）。"""
    if s["_status_conflict"]:
        return None
    status = set(s["营业状态"].split("、")) - {""}
    if status & {"暂停营业", "已停业"}:
        return False
    if "已搬迁待核" in status:
        return None
    return hours_value(s, meal)[0]


def checked(cover, state):
    return [t for t in SOURCES if t in cover and cover[t]["状态"] == state]


def kinds_text(s):
    """推荐它的几类来源；只说了牌子、没说哪家分店的标出来。"""
    return "、".join(k + ("（只说了牌子）" if k in s["只说牌子"] else "") for k in s["来源"])


def extras(s):
    """跟在类数后面的话：几条不推荐，哪些推荐太旧没算。"""
    return "".join([f"；另有 {len(s['不推荐'])} 条不推荐" if s["不推荐"] else "",
                    f"；两年以前的不算：{'、'.join(s['旧来源'])}" if s["旧来源"] else ""])


def backing(s, cover):
    """几类来源推荐，一句话。"""
    n = len(s["来源"])
    old = {x.split("（")[0] for x in s["旧来源"]}
    others = [k for k in KIND_ORDER if k not in s["来源"] and k not in old and any(KIND[t] == k for t in s["提到"])]
    text = f"{n} 类来源推荐（{kinds_text(s)}）" if n > 1 else f"只有 1 类来源推荐（{kinds_text(s)}）"
    if n == 1:
        text += f"，{'、'.join(others)}提到了但没推荐" if others else ""
        silent = [t for t in checked(cover, "查了") if t not in s["提到"]]
        text += f"，{'、'.join(silent)}查过但没提到它" if silent and not others else ""
    return text + extras(s)


def dispute(s):
    """有人推荐，但差评涉及卫生，或说不好的来源不比说好的少：不进备选前几名，也不进可公开版。"""
    why = [f"差评里有“{'”“'.join(s['卫生'])}”，涉及卫生"] if s["卫生"] else []
    if s["来源"] and s["不推荐类数"] >= len(s["来源"]):
        why.append(f"{len(s['来源'])} 类来源推荐，{s['不推荐类数']} 类来源说不好")
    return "；".join(why)


def classify(shops, home, meal, max_km, cover, by="来源"):
    g = {k: [] for k in GROUPS}
    for s in shops:
        if "pt" in s:
            s["_km"] = km(home, s["pt"])
        s["开门"] = open_value(s, meal)
        by_hours, why_closed = hours_value(s, meal)
        if not s["来源"] and not s["旧来源"]:
            s["分组原因"] = "；".join([s["核实结论"]] + ([f"依据待核：{'；'.join(s['problems'])}"] if s["problems"] else []))
            s["开门"] = None if s["开门"] else s["开门"]
            g["不进备选"].append(s)
            continue
        reasons = {}
        if s["problems"]:
            reasons["待核"] = "；".join(s["problems"])
        if s["营业状态"] and s["营业状态"] != "正常":
            reasons["暂停或搬迁"] = s["营业状态"]
        if "pt" not in s:
            reasons["待补坐标"] = "没有坐标"
        elif max_km is not None:
            sides = {km(home, p) > max_km for p in s["pts"]}
            if len(sides) > 1:
                reasons.setdefault("待核", "")
                reasons["待核"] = "；".join(x for x in (reasons["待核"], f"几条证据的坐标分在 {max_km:g} 公里上限两边") if x)
            elif s["_km"] > max_km:
                reasons["太远"] = f"超过 {max_km:g} 公里"
        if by_hours is False:
            reasons["饭点不开门"] = why_closed
        if dispute(s):
            reasons["有争议"] = dispute(s)
        if reasons:
            first = next(k for k in GROUPS if k in reasons)
            s["分组原因"] = "；".join(f"{k}：{v}" if k != first else v for k, v in
                                    sorted(reasons.items(), key=lambda kv: GROUPS.index(kv[0])))
            g[first].append(s)
            if s["开门"] and first == "待核":
                s["开门"] = None  # 证据还没核清的店，不在日志里写“开门”
        else:
            s["分组原因"] = "；".join(["按公示时间饭点开门" if s["开门"] else "营业时间未查到，没法确认饭点开门", backing(s, cover)] + ([s["_hold"]] if s["_hold"] else []))
            g["备选"].append(s)
    big = float("inf")
    g["备选"].sort(key=lambda s: (*((s["开门"] is not True, -len(s["来源"]), bool(s["不推荐"] or s["_hold"])) if by == "来源" else ()), round(s["_km"], 6),
                                -s["到访"], s["店名"], s["分店"]))
    for k in GROUPS[1:]:
        g[k].sort(key=lambda s: (round(s.get("_km", big), 6), s["店名"], s["分店"]))
    return g


# ---------- 输出 ----------

def cell(text):
    return (text or "—").replace("|", "／").replace("\r", " ").replace("\n", " ")


def band(d):
    return next(label for top, label in BANDS if d < top)


def proof_text(s):
    out = []
    for n, who, origin, mark, published, quote, score, count, bad, old, verdict in s["evidence"]:
        t = SOURCES[n]
        bits = [t + (f"·{who}" if blank(who) and who != t else ""), origin, mark, f"发布于 {published}" if published else "",
                f"{score} 分／{count + '条' if count else '条数未记'}" if score else ""]
        out.append(" ".join(b for b in bits if b) + (f"“{quote}”" if quote else "") + (f" 差评：{bad}" if bad else "") + f"（{verdict}{'，满两年，不算数' if old else ''}）")
    return "；".join(out)


def score_text(s, full=True):
    return "；".join(f"{t} {v} 分" + (f"（{c + '条' if c else '条数未记'}，{d or '日期未记'}）" if full else "") for t, v, c, d in s["评分"])


def compare_table(shops, cover):
    """放到一起比：每家店几类来源推荐、哪些来源没提到、评分、人均、差评。"""
    out = ["| 排序 | 店名 | 分店 | 几类来源推荐 | 查过但没提到它的来源 | 评分 | 人均 | 直线距离 | 饭点 | 差评集中在 |", "|" + "---|"*10]
    for n, s in enumerate(shops, start=1):
        silent = [t for t in checked(cover, "查了") if t not in s["提到"]]
        out.append("| " + " | ".join(cell(x) for x in [
            str(n), s["店名"], s["分店"], f"{len(s['来源'])} 类：{kinds_text(s)}{extras(s)}",
            "、".join(silent), score_text(s), "；".join(f"{t} {v}" for t, v in s["人均"]), f"{s['_km']:.1f} 公里",
            "按公示时间开门" if s["开门"] else "营业时间未查到", "；".join([f"{SOURCES[i]}：{x}" for i, x in s["差评"]] + (["同名的店有卫生投诉，看下面的判断"] if s["_hold"] else []))]) + " |")
    return "\n".join(out)


def cover_lines(cover, rows=None):
    """来源清单一节；rows 给了就写详细表（只进《备选单》）。"""
    done, part, lost, skip = (checked(cover, k) for k in CHECKED)
    out = [f"查了：{'、'.join(done) or '没有'}。" + (f"只查到一部分：{'、'.join(part)}。" if part else "") + (f"没查成：{'、'.join(lost)}。" if lost else "")
           + ("那里有没有更好的店，这份单子不知道。" if part or lost else "") + (f"没有查：{'、'.join(skip)}。" if skip else ""), ""]
    if rows is not None:
        out += ["| 来源 | 状态 | 怎么查的 | 日期 | 证据表里几行 | 说明 |", "|" + "---|"*6]
        out += ["| " + " | ".join(cell(x) for x in [t, cover[t]["状态"], cover[t]["怎么查的"], cover[t]["日期"],
                                                     str(sum(r["来源类型"] == t for r in rows)), cover[t]["说明"]]) + " |"
                for t in SOURCES if t in cover] + [""]
    return out


def private_table(shops, start=1):
    out = ["| 排序 | 店名 | 分店 | 地址（来源） | 直线距离 | 营业时间（来源，取数时间） | 判断 | 推荐菜 | 各来源怎么说 | 博主到访次数 | 备注 |",
           "|" + "---|"*11]
    for n, s in enumerate(shops, start=start):
        dist = f"{s['_km']:.3f} 公里" if "_km" in s else "—"
        hours = s["营业时间"] or "未查到"
        if s["营业时间"]:
            hours = s["_hours_display"]
        visits = f"{s['到访']} 次（{s['博主数']} 位博主）" if s["到访"] else "—"
        note = "；".join(x for x in [s["备注"]] + s["notes"] if x)
        out.append("| " + " | ".join(cell(x) for x in [str(n), s["店名"], s["分店"], s["地址显示"], dist, hours,
                                                         s.get("分组原因", ""), s["推荐菜"], proof_text(s), visits, note]) + " |")
    return "\n".join(out)


# 网址：http(s):// 或 www. 开头，以及“域名/路径”写法；碰到空白、中文或全角标点就停，不吞后面的正文
URL = re.compile(r"(?:https?://|www\.)[^\s()\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]*"
                 r"|(?<![a-z0-9.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:[a-z]{2,}/[^\s()\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]*"
                 r"|(?:com|cn|net|org|io|co|me|jp|hk|tw|gov|edu|app|top|xyz|vip|shop|site|cc|tv|info|link)(?![a-z0-9-]))", re.I)


def public_field(text):
    """可公开版的单个格子：去掉网址（逐格处理，不跨格子），去掉 Markdown 链接的网址部分只留文字。"""
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text or "")
    return URL.sub("［链接略］", t).strip()


def split_dishes(text):
    """按顿号、逗号、分号拆菜名；括号里的不拆。"""
    out, depth, cur = [], 0, ""
    for ch in text:
        depth = depth + 1 if ch in "（(" else max(0, depth - 1) if ch in "）)" else depth
        if ch in "、；;，," and not depth:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [d.strip() for d in out + [cur] if blank(d)]


NOTE = re.compile(r"推荐|说|力荐|安利|必点|必吃|好吃|朋友|同事|闺蜜|家人|老板")


def public_dishes(s):
    """分享稿里的菜名：括号里的口味、配料照留（“麻辣、番茄”也留），谁推荐的、怎么夸的去掉；写着谁推荐的、只有网址的不放。"""
    names = sorted((w for w in s["_writers"] if len(w) > 1), key=len, reverse=True)
    who, short = "|".join(map(re.escape, names)), "|".join(re.escape(w) for w in s["_writers"] if len(w) == 1)
    by = re.compile(rf"(?:{who})\s*(?:也|都|很|最|特别)*(?:推荐|说|力荐|安利|爱|喜欢|点|[:：])|(?:推荐|来自|据|@)\s*(?:{who})|^(?:{who})$", re.I) if who else None
    one = re.compile(rf"(?:{short})\s*(?:推荐|力荐|安利)") if short else None  # 单个字的称呼只认“某推荐”
    out = []
    for d in s["_dishes"]:
        d = re.sub(r"[（(]([^（）()]*)[）)]", lambda m: "" if NOTE.search(m.group(1)) or any(w.casefold() in m.group(1).casefold() for w in names) else m.group(0), d)
        d = public_field(d)
        if d.replace("［链接略］", "") and not (by and by.search(d) or one and one.search(d)):
            out.append(d)
    return list(dict.fromkeys(out))


def public_table(shops):
    out = ["| 店名 | 分店 | 几类来源推荐 | 评分 | 离住处（直线） | 营业时间 | 推荐菜 | 博主（视频时间点） |", "|" + "---|"*8]
    for s in sorted(shops, key=lambda s: (s["店名"], s["分店"])):
        who = "；".join(sorted({f"{public_field(e[1])}（{e[3]}）" for e in s["evidence"] if e[-1] == "吃过说好" and not e[-2]}))
        out.append("| " + " | ".join(cell(x) for x in [public_field(s["店名"]), public_field(s["分店"]), kinds_text(s) + extras(s),
                                                         score_text(s, full=False), band(s["_km"]),
                                                         s["营业时间"] or "未查到", "、".join(public_dishes(s)), who]) + " |")
    return "\n".join(out)


def private_report(g, meal, top, home_name, zone, cover, rows, by):
    when = meal.strftime("%Y-%m-%d %H:%M")
    n = min(top, len(g["备选"]))
    lines = ["# 备选单", "", f"住处：{home_name}。饭点：{when}（{zone}）。距离是两点坐标的直线距离，实际路程更长。", "",
             "AI 给的是备选，最后去哪家由你挑。备选里"
             + ("先列按公示时间饭点开门的，再列营业时间没查到的；各自按几类来源推荐从多到少，类数一样的先列没人说不好的，再按直线距离从近到远"
                if by == "来源" else "按直线距离从近到远，营业时间没查到的也排在里面，去之前先看“饭点”一栏")
             + "，再按同一博主到访次数、店名。点评和美团是同一家公司，算一类。营业时间是公示的，排队和临时店休当天再看。", "", "## 查了哪些来源", ""] + cover_lines(cover, rows)
    picks = g["备选"]
    if picks:
        lines += [f"## 放到一起比（前 {n} 名）", "", compare_table(picks[:top], cover), "", f"## 备选前 {n} 名", "", private_table(picks[:top]), ""]
    else:
        lines += ["## 备选", "", "没有。", ""]
    if picks[top:]:
        lines += [f"## 备选第 {top + 1} 名以后", "", private_table(picks[top:], start=top + 1), ""]
    for k in SHOWN:
        if g[k]:
            lines += [f"## {k}" + ("（有人推荐，也有人说不好，想去先看差评）" if k == "有争议" else ""), "", private_table(g[k]), ""]
    if g["不进备选"]:
        lines += ["## 不进备选（没有一条推荐，或还没核）", "", "| 店名 | 分店 | 地址 | 原因 | 证据 | 备注 |", "|---|---|---|---|---|---|"]
        for s in g["不进备选"]:
            lines.append("| " + " | ".join(cell(x) for x in [s["店名"], s["分店"], s["地址"], s["分组原因"],
                                                             proof_text(s), "；".join(x for x in [s["备注"]] + s["notes"] if x)]) + " |")
        lines.append("")
    return "\n".join(lines)


def public_report(g, meal, top, zone, cover):
    picks = [s for s in g["备选"][:top] if not s["_hold"]]
    argued = [s for k in GROUPS if k != "备选" for s in g[k] if s["来源"] and dispute(s) and not s["_unsure"]]  # 归到别的组的也数进来
    held = sum(not s["_guess"] for s in argued)
    unclear = len(g["备选"][:top]) - len(picks) + sum(s["_guess"] for s in argued)
    when = meal.strftime("%Y-%m-%d %H:%M")
    return "\n".join(["# 备选单（可公开版）", "",
                      f"饭点：{when}（{zone}）。距离是到住处的直线距离，只写大致范围；店按店名排列。"
                      "AI 给的是备选，最后去哪家由你挑。原话不放进这一版，要用时从《备选单》里挑，用前再核一遍隐私。", ""] + cover_lines(cover) + [
                      public_table(picks) if picks else "没有。", ""]
                     + ([f"另有 {held} 家有人推荐也有人说不好，没放进来。", ""] if held else [])
                     + ([f"另有 {unclear} 家，同名的店有差评，还没核清说的是不是它，先不列。", ""] if unclear else []))


TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>\n]*)?/?>")


def _plain(text, strip_tags):
    t = unquote(unquote(html.unescape(text)))
    if strip_tags:
        t = TAG.sub("", t)
    t = unicodedata.normalize("NFKC", t)
    return "".join(ch for ch in t if unicodedata.category(ch) != "Cf")  # 零宽字符一类


def visible(text, strip_tags=True):
    """查泄露用的可见文字：还原实体与网址编码、只去掉真正的 HTML 标签、统一全半角与大小写，删掉不可见字符、标点、符号和空白。"""
    t = _plain(text, strip_tags).casefold()
    return "".join(ch for ch in t if unicodedata.category(ch)[0] not in "CPSZ")


UNIT = re.compile(r"\s*(?:分(?![店号])|元|块|人民币|分钟|小时|公里|km|%|米(?![线饭粉粒糕酒浆]))")


def numbers(text):
    """找出可能是经纬度的小数：价格、时长、距离这类紧跟单位的数不算；句末的点不影响。"""
    out = []
    for variant in (_plain(text, True), _plain(text, False)):
        variant = variant.replace("\u2212", "-")
        t = variant.replace("。", ".") if re.search(r"\d。\d", variant) else variant
        for m in re.finditer(r"(?<![\d.])([¥￥]\s*)?(-?\d{1,3}\.\d+)(?!\d)(?!\.\d)", t):
            if m.group(1) or UNIT.match(t, m.end()):
                continue
            out.append(m.group(2))
    return sorted(set(out))


def privacy_check(text, terms, home_pts):
    flats = {visible(text, True), visible(text, False)}
    for t in terms:
        key = visible(t)
        if key:
            need(all(key not in f for f in flats), f"可公开版里出现了住处词“{t}”，已停止，没有写出任何文件")
    nums = numbers(text)
    vals = [(float(x), len(x.split(".")[1])) for x in nums]
    for (v, d) in vals:  # 单个经度或纬度，精度到 4 位小数以上且与住处同值
        for hp in home_pts:
            for h in hp:
                need(not (d >= 4 and abs(v - h) < 0.0015), "可公开版里出现了与住处相同的经度或纬度，已停止，没有写出任何文件")
    for (v1, d1), (v2, d2) in combinations(vals, 2):
        for lat, lng, dl, dg in ((v1, v2, d1, d2), (v2, v1, d2, d1)):
            if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                continue
            for hp in home_pts:
                exact = round(hp[0], dl) == lat and round(hp[1], dg) == lng
                near = (max(dl, dg) >= 3 or min(dl, dg) >= 2) and km((lat, lng), hp) <= 1.0
                need(not (exact or near), "可公开版里出现了离住处 1 公里内的坐标，已停止，没有写出任何文件")


def read_terms(path):
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        raise Stop(f"敏感词表不存在或不是文件：{path}")
    except UnicodeDecodeError:
        raise Stop("敏感词表不是 UTF-8 编码")
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#") and visible(l)]


def parse_meal(text):
    m = re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(Z|[+-](\d{2}):(\d{2}))", text.strip())
    need(m and (m.group(1) == "Z" or (int(m.group(2)) <= 14 and int(m.group(3)) < 60)),
         f"饭点写法不认识：{text}（写成 2026-12-21T12:00+08:00，必须带时区）")
    try:
        return datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        raise Stop(f"饭点不是真实时间：{text}")


def main(argv=None):
    p = argparse.ArgumentParser(description="找饭备选排序：几类来源合到一起比")
    p.add_argument("--shops", required=True, help="店铺证据.csv")
    p.add_argument("--sources", required=True, help="来源清单.csv：五类来源查没查、怎么查的、没查成的原因")
    p.add_argument("--home-lat", type=float, required=True)
    p.add_argument("--home-lng", type=float, required=True)
    p.add_argument("--home-system", choices=sorted(SYSTEMS), default="GCJ-02")
    p.add_argument("--home-name", required=True, help="只写进《备选单》，不进《可公开版》；必须已写进敏感词表")
    p.add_argument("--meal", required=True, help="饭点，带时区的 ISO 时间，如 2026-12-21T12:00+08:00")
    p.add_argument("--city-tz", default="Asia/Shanghai", help="店铺所在城市的时区，营业时间按它判断")
    p.add_argument("--max-km", type=float)
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--sort", choices=("来源", "距离"), default="来源", help="来源：几类来源推荐多的在前；距离：近的在前")
    p.add_argument("--terms", required=True, help="敏感词表（含住处的全称、简称、门牌、附近地铁站）；可公开版里出现任何一个词就停")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    try:
        need(a.home_name.strip(), "--home-name 不能为空")
        need(a.top > 0, "--top 要大于 0")
        if a.max_km is not None:
            need(math.isfinite(a.max_km) and a.max_km >= 0, "--max-km 要是不小于 0 的数")
        coord(a.home_lat, a.home_lng, "住处")
        try:
            zone = ZoneInfo(a.city_tz)
        except Exception:
            raise Stop(f"不认识的时区：{a.city_tz}")
        meal = parse_meal(a.meal).astimezone(zone)
        shops_path = Path(a.shops).resolve()
        need(shops_path.is_file(), f"证据表不存在：{shops_path}")
        cover_path = Path(a.sources).resolve()
        need(cover_path.is_file(), f"来源清单不存在：{cover_path}")
        terms_path = Path(a.terms).resolve()
        terms = read_terms(terms_path)
        need(terms, "敏感词表里没有有效的词（只有空行或注释），没法检查可公开版")
        need(any(visible(a.home_name) == visible(t) for t in terms),
             "敏感词表里没有本次住处名，先把住处的全称、简称、门牌、附近地铁站补进词表")
        out = Path(os.path.realpath(a.out))
        need(not out.exists() or (out.is_dir() and not any(out.iterdir())), f"输出目录已存在且非空，或不是目录：{out}")
        targets = [out / n for n in ("备选单.md", "可公开版.md", "rank-log.json")]
        for t in targets:
            need(t not in (shops_path, cover_path, terms_path), "输出文件与输入文件是同一个文件")
        before = (sha(shops_path), sha(cover_path), sha(terms_path))
        rows = load(shops_path)
        cover = load_cover(cover_path, rows)
        home = to_gcj(a.home_lat, a.home_lng, a.home_system)
        g = classify(merge(rows, meal), home, meal, a.max_km, cover, a.sort)
        private = private_report(g, meal, a.top, a.home_name, a.city_tz, cover, rows, a.sort)
        public = public_report(g, meal, a.top, a.city_tz, cover)
        privacy_check(public, terms + [a.home_name], [home, (a.home_lat, a.home_lng)])
        log = {"输入": str(shops_path), "输入哈希": before[0], "饭点": meal.isoformat(), "城市时区": a.city_tz,
               "说明": "饭点开门：true 按公示时间开门；false 不开（营业时间、休息日或暂停营业、已停业）；null 没法确认（营业时间未查到或写法不一、已搬迁待核、营业状态互相矛盾、证据还在待核、没有一条推荐的店不判开门）",
               "来源清单": {t: cover[t]["状态"] for t in SOURCES if t in cover}, "排序": a.sort,
               "分组": {k: [{"店名": s["店名"], "分店": s["分店"], "行": s["rows"], "原因": s.get("分组原因"),
                            "直线距离公里": round(s["_km"], 6) if "_km" in s else None,
                            "饭点开门": s.get("开门"), "几类来源推荐": s["来源"], "两年以前的推荐": s["旧来源"], "不推荐条数": len(s["不推荐"]),
                            "到访次数": s["到访"], "博主数": s["博主数"], "先不进可公开版": s["_hold"] or None}
                           for s in v] for k, v in g.items()}}
        need((sha(shops_path), sha(cover_path), sha(terms_path)) == before, "输入文件在处理中被改动")
        try:
            out.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            raise Stop(f"输出目录建不了（路径上有同名文件）：{out}")
        need(not any(out.iterdir()), f"输出目录在处理中被写入了别的文件：{out}")
        for t, body in zip(targets, (private, public, json.dumps(log, ensure_ascii=False, indent=2))):
            with open(t, "x", encoding="utf-8") as f:
                f.write(body + "\n")
        opened = sum(s["开门"] is True for s in g["备选"])
        print(f"备选 {len(g['备选'])} 家（按公示时间饭点开门 {opened} 家），有争议 {len(g['有争议'])} 家，待核 {len(g['待核'])} 家，输出在 {out}")
        lost = [t for t in SOURCES if t in cover and cover[t]["状态"] in ("只查到一部分", "没查成")]
        if lost:
            print(f"没查全或没查成的来源：{'、'.join(lost)}。跟用户说清楚；用户没说过不方便的，问一句能不能在手机上搜了截图发来")
        return 0
    except Stop as e:
        print(f"停止：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
