#!/usr/bin/env python3
"""抓各家國際媒體 RSS，整理成 data/headlines.json。只用 Python 標準函式庫。"""
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

TW = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (compatible; intl-media-radar/1.0; +https://github.com/)"
OUT = Path(__file__).resolve().parent.parent / "data" / "headlines.json"


def gnews(site, tw=False):
    q = urllib.parse.quote(f"site:{site} when:2d")
    if tw:
        return f"https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"

CNA_CATS = ["politics", "intworld", "mainland", "finance", "technology", "social", "local",
            "lifehealth", "culture", "sport", "stars"]
# 自由時報、ETtoday 單一 RSS 只有最新 40～50 則（約 1～2 小時），所以合併各分類
LTN_CATS = ["all", "politics", "society", "local", "life", "world", "business", "sports", "entertainment", "def", "art"]  # 不含 opinion（評論、投書）
ETTODAY_CATS = ["realtime", "news", "society", "local", "finance", "global", "china", "law", "health", "lifestyle",
                "sport", "star", "teck", "consuming", "travel"]
TRENDS_URL = "https://trends.google.com/trending/rss?geo=TW"


GN_NOTE = "經 Google News 整理，可能不完整"

# id, 名稱, 網址, 保留小時數, 付費牆, 備註, Google News 標題尾巴（要去掉的來源名）
SOURCES = [
    dict(id="bbc", name="BBC News", url="https://feeds.bbci.co.uk/news/world/rss.xml"),
    dict(id="cnn", name="CNN", url=gnews("cnn.com"), note=GN_NOTE, gn=True),
    dict(id="nyt", name="The New York Times", url="https://rss.nytimes.com/services/xml/rss/nyt/World.xml", paywall=True),
    dict(id="guardian", name="The Guardian", url="https://www.theguardian.com/world/rss"),
    dict(id="reuters", name="Reuters", url=gnews("reuters.com"), note=GN_NOTE, gn=True),
    dict(id="ap", name="AP", url=gnews("apnews.com"), note=GN_NOTE, gn=True),
    dict(id="afp", name="AFP", url=gnews("afp.com"), note=GN_NOTE, gn=True),
    dict(id="nhk", name="NHK World", url=gnews("www3.nhk.or.jp/nhkworld"), note=GN_NOTE, gn=True),
    dict(id="aljazeera", name="Al Jazeera", url="https://www.aljazeera.com/xml/rss/all.xml"),
    dict(id="dw", name="DW", url="https://rss.dw.com/rdf/rss-en-all"),
    dict(id="france24", name="France 24", url="https://www.france24.com/en/rss"),
    dict(id="economist", name="The Economist", url="https://www.economist.com/latest/rss.xml",
         hours=24 * 7, paywall=True, note="週刊・多數文章需訂閱"),
    # ---- 台灣媒體 ----
    dict(id="cna", group="tw", name="中央社", url=[f"https://feeds.feedburner.com/rsscna/{c}" for c in CNA_CATS]),
    dict(id="pts", group="tw", name="公視新聞網", url="https://news.pts.org.tw/xml/newsfeed.xml"),
    dict(id="ltn", group="tw", name="自由時報", url=[f"https://news.ltn.com.tw/rss/{c}.xml" for c in LTN_CATS]),
    dict(id="udn", group="tw", name="聯合新聞網", url=gnews("udn.com/news/story", tw=True), note=GN_NOTE, gn=True),
    # 官方 https://udn.com/rssfeed/news/2/... 網址還在，但 2026-12 實測每則都是空白，所以改用 Google News。
    # 只搜 udn.com/news/story（新聞文章路徑），排除部落格、女子漾、寵物部落、遊戲、房地產等子網站
    dict(id="ettoday", group="tw", name="ETtoday", url=[f"https://feeds.feedburner.com/ettoday/{c}" for c in ETTODAY_CATS]),
    dict(id="setn", group="tw", name="三立新聞", url=gnews("setn.com", tw=True), note=GN_NOTE, gn=True),
    dict(id="tvbs", group="tw", name="TVBS", url=gnews("news.tvbs.com.tw", tw=True), note=GN_NOTE, gn=True),
    dict(id="mirror", group="tw", name="鏡週刊", url="https://www.mirrormedia.mg/rss/rss.xml"),
    dict(id="twreporter", group="tw", name="報導者", url="https://www.twreporter.org/a/rss2.xml"),
]


def local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def child_text(el, *names):
    for c in el:
        if local(c.tag) in names:
            if local(c.tag) == "link" and c.get("href"):
                return c.get("href")
            if c.text and c.text.strip():
                return c.text.strip()
    return ""


def find_image(el):
    """RSS 本來就有的縮圖：media:thumbnail、media:content、enclosure，或摘要裡的第一張 <img>。"""
    for c in el.iter():
        tag = local(c.tag)
        url = c.get("url") or ""
        if tag == "thumbnail" and url:
            return url
        if tag == "content" and url and (c.get("medium") == "image" or re.search(r"\.(jpe?g|png|webp)(\?|$)", url, re.I)):
            return url
        if tag == "enclosure" and url and (c.get("type") or "").startswith("image"):
            return url
    for c in el:
        if local(c.tag) in ("description", "encoded", "summary") and c.text:
            m = re.search(r'<img[^>]+src=["\']([^"\']+)', c.text)
            if m:
                return html.unescape(m.group(1))
    return ""


def parse_date(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def clean(s, limit=None):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    if limit and len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def get_xml(url, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return ET.fromstring(r.read())
        except urllib.error.HTTPError as e:
            if e.code != 429 or i == tries - 1:
                raise
            time.sleep(20 * (i + 1))  # 太多請求：等一下再試


def fetch(src, now):
    urls = src["url"] if isinstance(src["url"], list) else [src["url"]]
    roots, errors = [], []
    for u in urls:
        try:
            roots.append(get_xml(u))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{type(e).__name__}: {e}")
    if not roots:
        raise RuntimeError("；".join(errors))
    cutoff = now - timedelta(hours=src.get("hours", 48))
    items, seen = [], set()
    for el in (e for root in roots for e in root.iter()):
        if local(el.tag) not in ("item", "entry"):
            continue
        title = clean(child_text(el, "title"))
        link = child_text(el, "link")
        pub = parse_date(child_text(el, "pubDate", "date", "published", "updated"))
        if not title or not link or not pub or pub < cutoff or link in seen:
            continue
        seen.add(link)
        summary = ""
        if src.get("gn"):
            host = ""
            for c in el:
                if local(c.tag) == "source":
                    host = urllib.parse.urlparse(c.get("url", "")).netloc.lower()
            if re.search(r"(^|\.)(blog|classic-blog|podcasts?)\.", host):
                continue  # 部落格、podcast 不是新聞
            # Google News 標題結尾是「 - 媒體名」，摘要只是連結清單，不放
            title = re.sub(r"\s+-\s+[^-]+$", "", title)
            # 去掉「| 全球財經| 全球」「｜TVBS新聞 @TVBSNEWS01」這類網站尾巴
            short = re.split(r"\s*[|｜│]\s*", title)[0].strip()
            if len(short) >= 8:
                title = short
            if re.search(r"(關鍵字|相關報導|相關新聞|搜尋標籤)$", title):
                continue  # 標籤彙整頁，不是單則新聞
        else:
            summary = clean(child_text(el, "description", "summary", "encoded"), 200)
            if summary == title:
                summary = ""
        img = "" if src.get("gn") else find_image(el)
        if img.startswith("//"):
            img = "https:" + img
        if not img.startswith("https://"):
            img = ""  # 只用 https，避免混合內容警告
        items.append(dict(
            title=title, summary=summary, link=link, image=img,
            published=pub.astimezone(TW).isoformat(timespec="minutes"),
            source=src["name"],
        ))
    items.sort(key=lambda x: x["published"], reverse=True)
    return items


def url_date(url):
    m = re.search(r"(20\d\d)[/-]?(0[1-9]|1[0-2])[/-]?(0[1-9]|[12]\d|3[01])(?!\d)", url)
    if not m:
        return None
    try:
        return datetime(int(m[1]), int(m[2]), int(m[3])).date()
    except ValueError:
        return None


def fetch_trends():
    root = get_xml(TRENDS_URL)
    out = []
    for el in root.iter("item"):
        title = clean(child_text(el, "title"))
        if not title:
            continue
        news = []
        for c in el:
            if local(c.tag) != "news_item":
                continue
            n = dict(title=clean(child_text(c, "news_item_title"), 120),
                     url=child_text(c, "news_item_url"), source=clean(child_text(c, "news_item_source")))
            # 只留中文新聞；RSS 沒有新聞日期，只能從網址裡的日期排除 3 天以前的
            if (not n["url"] or not re.search(r"[\u4e00-\u9fff]", n["title"])
                    or re.search(r"[\u3040-\u30ff]", n["title"])):  # 有假名＝日文
                continue
            ud = url_date(n["url"])
            if ud and ud < (datetime.now(TW) - timedelta(days=3)).date():
                continue
            news.append(n)
        pub = parse_date(child_text(el, "pubDate"))
        out.append(dict(
            title=title,
            link="https://www.google.com/search?q=" + urllib.parse.quote(title),
            published=pub.astimezone(TW).isoformat(timespec="minutes") if pub else "",
            news=news[:3],
        ))
    return out


def load_previous():
    """上一次的資料：同一家媒體、仍在保留期限內的新聞會留下來，讓資料隨每次抓取累積。"""
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
        return {s["id"]: s.get("items", []) for s in old.get("sources", [])}
    except (OSError, ValueError, KeyError):
        return {}


def main():
    now = datetime.now(timezone.utc)
    previous = load_previous()
    out = dict(updated=now.astimezone(TW).isoformat(timespec="minutes"), sources=[])
    for src in SOURCES:
        entry = dict(id=src["id"], group=src.get("group", "intl"), name=src["name"], paywall=src.get("paywall", False),
                     note=src.get("note", ""), ok=True, error="", items=[])
        try:
            items = fetch(src, now)
            cutoff = now - timedelta(hours=src.get("hours", 48))
            seen = {i["link"] for i in items}
            for i in previous.get(src["id"], []):
                if i["link"] not in seen and datetime.fromisoformat(i["published"]) >= cutoff:
                    items.append(i); seen.add(i["link"])
            items.sort(key=lambda x: x["published"], reverse=True)
            entry["items"] = items
            # 有回應但時間內沒新文章，不算失敗（例如報導者不是每天出刊）
        except Exception as e:  # noqa: BLE001 — 任何錯誤都只影響這一家
            entry["ok"], entry["error"] = False, f"{type(e).__name__}: {e}"
        if src.get("gn"):
            time.sleep(2)  # Google News 連續請求放慢一點
        print(f"{src['name']:20s} {'OK ' if entry['ok'] else 'ERR'} {len(entry['items']):3d} {entry['error']}")
        out["sources"].append(entry)
    trends = dict(ok=True, error="", items=[])
    try:
        trends["items"] = fetch_trends()
    except Exception as e:  # noqa: BLE001
        trends.update(ok=False, error=f"{type(e).__name__}: {e}")
    print(f"{'Google 熱搜':20s} {'OK ' if trends['ok'] else 'ERR'} {len(trends['items']):3d} {trends['error']}")
    out["trends"] = trends
    # 目前沒有任何一家台灣媒體提供官方熱門排行 RSS；有的話加在這裡
    out["rankings"] = []
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
