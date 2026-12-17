"""Read public product offers into a static, read-only USD feed.
No credentials, cookies, or browser sessions are sent to stores. No checkout access.
"""
import concurrent.futures as cf
import datetime as dt
import html.parser
import json
import math
import re
import sys
import time
import urllib.parse as up
import urllib.request as req
import urllib.error as err
import urllib.robotparser as robot
from collections import defaultdict
from pathlib import Path

BOT = "JackLabPriceCheck"
HEADERS = {"User-Agent": BOT + "/1.0 (+https://jacklittle4.github.io/lab/)", "Accept-Language":"en-US"}
def get(url):
    if up.urlsplit(url).scheme != 'https':
        raise ValueError("only HTTPS")
    with req.urlopen(req.Request(url, headers=HEADERS),timeout=12) as response:
        if up.urlsplit(response.geturl()).hostname.removeprefix("www.") != up.urlsplit(url).hostname.removeprefix("www."):
            raise ValueError("different store")
        return response.read(5_000_000).decode("utf-8",errors="replace")

class Page(html.parser.HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.attrs, self.docs, self.visible, self.mode = {}, [], [], None
        self.feed(body)
    def handle_starttag(self,t,pairs):
        a=dict(pairs)
        if t=="script" and "ld+json" in (a.get("type") or ""):
            self.mode="json"
        elif t in ("script","style"):
            self.mode="skip"
        if t=='meta' and a.get('content'):
            k=a.get("property") or a.get("itemprop")
            if k:
                self.attrs.setdefault(k,set()).add(a["content"])
    def handle_endtag(self,t):
        if t in ("script","style"):
            self.mode=None
    def handle_data(self,data):
        if self.mode=="json":
            try:
                self.docs.append(json.loads(data))
            except ValueError:
                pass
        if self.mode is None:
            self.visible.append(data.strip())

def seq(x):
    return x if isinstance(x,list) else [x]
def offer_value(price, currency):
    if str(currency).upper()!="USD":
        return None
    v=str(price).strip().replace(",","").lstrip("$")
    if not re.fullmatch(r"\d+(?:\.\d{1,4})?",v):
        return None
    return round(float(v),2)
def extract(body):
    page=Page(body)
    candidates=[]
    for doc in page.docs:
        for root in seq(doc):
            if not isinstance(root,dict):
                continue
            for obj in seq(root.get('@graph',root)):
                if not isinstance(obj,dict) or not set(seq(obj.get('@type'))).intersection({'Product','Book','IndividualProduct'}):
                    continue
                for off in seq(obj.get('offers')):
                    if not isinstance(off,dict):
                        continue
                    availability=str(off.get("availability","")).split("/")[-1].lower()
                    if availability in ('outofstock','soldout','discontinued','out_of_stock'):
                        return {"unavailable":True}
                    if off.get('@type')=='AggregateOffer' and off.get('lowPrice')!=off.get('highPrice'):
                        continue
                    cost=offer_value(off.get('price',off.get('lowPrice')),off.get("priceCurrency"))
                    if cost:
                        candidates.append(cost)
    if not candidates:
        for a,b in [('product:price:amount','product:price:currency'),('og:price:amount','og:price:currency'),('price','priceCurrency')]:
            if page.attrs.get(b)=={'USD'}:
                candidates.extend(offer_value(v,"USD") for v in page.attrs.get(a,[]))
    prices=set(filter(None,candidates))
    if len(prices)==1:
        return {"price":prices.pop()}
    return {}

def read_domain(work):
    host=up.urlsplit(work[0][0]).netloc
    policy=robot.RobotFileParser()
    try:
        policy.parse(get("https://"+host+"/robots.txt").splitlines())
    except err.HTTPError as ex:
        if ex.code!=404:
            return {}
        policy.parse([])
    except Exception:
        return {}
    pause=max(1.5,policy.crawl_delay(BOT) or policy.crawl_delay('*') or 0)
    if pause>15:
        return {}
    report={}
    for url, rows in work:
        if not policy.can_fetch(BOT,url):
            continue
        time.sleep(pause)
        try:
            result=extract(get(url))
            if not result:
                continue
            for row in rows:
                # Reject annual plans, accessories and unexpectedly different variants.
                ratio=result.get('price',row['price'])/row['price']
                if math.isfinite(ratio) and 0.35<=ratio<=2.3:
                    report[row['id']]={**result,"url":url}
        except err.HTTPError as ex:
            if ex.code in (401,403,429,503):
                break
        except Exception:
            continue
    print(host, len(report), "matches")
    return report

def main(src,dest):
    groups=defaultdict(lambda:defaultdict(list))
    for row in json.loads(Path(src).read_text()):
        if row.get('track') and row.get('price') and row.get('url'):
            for key, url in [(row['id'], row['url']), (row['id']+'-alt',row.get('compare',{}).get('url'))]:
                if url:
                    groups[up.urlsplit(url).hostname][url].append({**row,"id":key})
    entries={}
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for result in pool.map(read_domain,[list(v.items()) for v in groups.values()]):
            entries.update(result)
    print(len(entries),"verified entries")
    if entries:
        Path(dest).write_text(json.dumps({"checked":dt.datetime.now(dt.timezone.utc).isoformat(),"items":entries}))
    else:
        sys.exit("No usable offers. Keeping previous prices.")
if __name__=="__main__":
    main(*sys.argv[1:])
