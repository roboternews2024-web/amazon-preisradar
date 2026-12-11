"""RSS scanner: source evidence only, no Amazon scraping or paid API."""
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import urllib.request
import urllib.error
import urllib.robotparser
from urllib.parse import urljoin, urlsplit
from html.parser import HTMLParser
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

FEEDS = {
    "CamelCamelCamel DE Preisstürze": "https://de.camelcamelcamel.com/top_drops/feed?",
    "CamelCamelCamel DE beliebt": "https://de.camelcamelcamel.com/popular.xml?deal=1",
    "SnagZip Amazon DE": "https://snagzip.com/rss.xml?retailer=Amazon.de",
    "mydealz – neue Deals": "https://www.mydealz.de/rss/new?",
    "DealDoktor": "https://www.dealdoktor.de/feed/",
    "Preisfehler aktuell": "https://preisfehler-aktuell.de/feed.xml",
    "Aktuelle Preisfehler": "https://aktuelle-preisfehler.de/feed.xml",
    "Dealarmy": "https://www.dealarmy.de/feed.php",
    "Schnappradar": "https://schnappradar.de/feed.xml",
}
# Only discover explicitly advertised RSS/Atom links, not HTML product data.
DISCOVERY = {
    "ListCheck24": "https://www.listcheck24.de/preis-alarm/",
    "Preisfehler aktuell": "https://preisfehler-aktuell.de/preisfehler-radar/",
    "TrackPin DE": "https://trackpin.co/de/deals",
    "Preisfehlerradar": "https://preisfehlerradar.de/",
    "Aktuelle Preisfehler": "https://aktuelle-preisfehler.de/",
    "Dealarmy": "https://www.dealarmy.de/?haendler=amazon&sort=neu&tab=alle",
    "Schnappradar": "https://schnappradar.de/",
}
# PirateDeals discovery returned a guide feed, not a live deal feed; use ChatGPT web search instead.
# RiverPrice explicitly prohibits automated access without permission.
NOW = dt.datetime.now(dt.timezone.utc)
MONEY = r"(?:€\s*(\d+(?:[.,]\d{1,2})?)|(\d+(?:[.,]\d{1,2})?)\s*(?:€|EUR))"
ASIN = re.compile(r"(?:/dp/|/gp/product/|/product/)([A-Z0-9]{10})(?:[/?#\"<\s]|$)", re.I)

def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()

def get(url):
    request = urllib.request.Request(url, headers={"User-Agent":"Amazon-Preisradar-RSS/1.0","Accept":"application/rss+xml, application/atom+xml, application/xml, text/xml"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(2_000_000)

class FeedLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls=[]
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=="link" and "alternate" in (a.get("rel") or "").lower().split() and (a.get("type") or "").lower() in ("application/rss+xml","application/atom+xml") and a.get("href"):
            self.urls.append(a["href"])

def discover(page):
    parts=urlsplit(page)
    root=parts.scheme+"://"+parts.netloc
    robot=urllib.robotparser.RobotFileParser()
    try:
        robot.parse(get(root+"/robots.txt").decode("utf-8","replace").splitlines())
    except urllib.error.HTTPError as exc:
        if exc.code!=404: raise
        robot.parse([])
    agent="Amazon-Preisradar-RSS"
    if not robot.can_fetch(agent,page) or robot.crawl_delay(agent) or robot.request_rate(agent):
        raise ValueError("robots.txt untersagt oder begrenzt automatisierte Prüfung")
    req=urllib.request.Request(page,headers={"User-Agent":agent+"/1.0","Accept":"text/html"})
    with urllib.request.urlopen(req,timeout=8) as response:
        if urlsplit(response.geturl()).netloc!=parts.netloc:
            raise ValueError("Weiterleitung auf anderen Host")
        p=FeedLinks()
        p.feed(response.read(400_000).decode("utf-8","replace"))
    for link in p.urls:
        target=urljoin(page,link)
        q=urlsplit(target)
        if q.scheme=="https" and q.netloc==parts.netloc and robot.can_fetch(agent,target):
            return target
    raise ValueError("Kein öffentlich angekündigter RSS/Atom-Feed")

def entries(data):
    root = ET.fromstring(data)
    if root.tag.split("}")[-1].lower() not in ("rss","feed","rdf"):
        raise ValueError("Keine RSS/Atom-Antwort")
    for item in root.findall(".//item") or root.findall(".//{*}entry"):
        fields = {}
        for n in item:
            k=n.tag.split("}")[-1].lower()
            value=" ".join(n.itertext()).strip() or n.attrib.get("href","")
            fields[k]=fields.get(k,"")+" "+value
        yield {k:v.strip() for k,v in fields.items()}

def evaluate(f, source):
    title=clean(f.get("title",""))
    text=clean(title+" "+" ".join(f.get(k,"") for k in ("description","summary","content")))
    if re.search(r"\b(?:warehouse|gebraucht|refurbished|renewed|b-ware|generalüberholt|spar-abo|coupon|gutschein)\b",text,re.I):
        return None
    pair=re.search(MONEY+r"\s*(?:statt|from|vorher|zuvor|was)\s*[:(]?\s*"+MONEY,text,re.I)
    if not pair:
        pair=re.search(MONEY+r"\s*\(\s*(?:statt|was|vorher)\s*"+MONEY,text,re.I)
    if not pair: return None
    a,b,c,d=pair.groups()
    price,previous=[float(x.replace(",",".")) for x in (a or b,c or d)]
    if not 0<price<previous or (1-price/previous)*100<70: return None
    match=ASIN.search(" ".join(f.values()))
    if not match: return None
    asin=match.group(1).upper()
    direct=bool(re.fullmatch(r"Amazon(?:\.de| EU S\.?à?\.?r\.?l\.?)?",clean(f.get("seller","")),re.I) or re.search(r"(?:verkauf(?:t)? (?:durch|von)|verkäufer|sold by)\s*:?\s*Amazon(?:\.de| EU S\.?à?\.?r\.?l\.?)?(?=\s*(?:[.,;|]|$|versand))",text,re.I))
    new=bool(re.fullmatch(r"(?:neu|new|neuware)",clean(f.get("condition","")),re.I) or re.search(r"(?:zustand|condition)\s*:?\s*(?:neu|new|neuware)\b",text,re.I))
    available=bool(re.search(r"(?:auf lager|in stock|sofort lieferbar|sofort verfügbar)",text,re.I)) and not bool(re.search(r"(?:nicht verfügbar|nicht auf lager|out of stock|ausverkauft)",text,re.I))
    history=bool(re.search(r"(?:90.tage.durchschnitt|durchschnittspreis|average price|bisheriger verkaufspreis|vorheriger verkaufspreis|previous price)",text,re.I)) and not bool(re.search(r"\b(?:uvp|msrp|rrp)\b",text,re.I))
    recent=False
    for key in ("pubdate","published","updated","date"):
        if f.get(key):
            try:
                try: stamp=parsedate_to_datetime(f[key])
                except (ValueError,TypeError): stamp=dt.datetime.fromisoformat(f[key].replace("Z","+00:00"))
                if stamp.tzinfo is None: stamp=stamp.replace(tzinfo=dt.timezone.utc)
                recent=dt.timedelta(minutes=-5)<=NOW-stamp<=dt.timedelta(minutes=30)
                break
            except (ValueError,TypeError,OverflowError): pass
    checks=dict(seller=direct,new=new,availability=available,historical_price=history,recent=recent)
    return dict(asin=asin,title=title[:160],price=price,previous=previous,discount=round((1-price/previous)*100,1),source=source,checks=checks,complete=all(checks.values()))

def api(path,method="GET",body=None):
    req=urllib.request.Request("https://api.github.com/repos/"+os.environ["GITHUB_REPOSITORY"]+path,
        data=json.dumps(body).encode() if body is not None else None,method=method,
        headers={"Authorization":"Bearer "+os.environ["GH_TOKEN"],"Accept":"application/vnd.github+json","Content-Type":"application/json","X-GitHub-Api-Version":"2022-11-28"})
    with urllib.request.urlopen(req,timeout=20) as response: return json.load(response)

def report(d):
    return f"{d['title']} | {d['price']:.2f} EUR statt {d['previous']:.2f} EUR ({d['discount']} %) | {d['source']} | https://www.amazon.de/dp/{d['asin']}"

def main():
    candidates={}
    statuses=[]
    successful=0
    feeds=dict(FEEDS)
    # Probe unknown feed availability once per hour and on manual/push tests.
    # Parallelize across distinct hosts, never retry a blocked host.
    if NOW.minute<8 or os.environ.get("GITHUB_EVENT_NAME") in ("push","workflow_dispatch"):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs={name:pool.submit(discover,url) for name,url in DISCOVERY.items()}
            for name,job in jobs.items():
                try:
                    feeds[name]=job.result()
                    statuses.append(name+": öffentlicher Feed gefunden: "+feeds[name])
                except Exception as exc:
                    statuses.append(name+": kein nutzbarer Feed – "+str(exc)[:120])
    for name,url in feeds.items():
        try:
            items=list(entries(get(url)))
            successful+=1
            hits=0
            for f in items:
                # General deal feeds must explicitly reference Amazon Germany.
                if name not in ("CamelCamelCamel DE Preisstürze","CamelCamelCamel DE beliebt","SnagZip Amazon DE") and not re.search(r"(?:https?://(?:www\.)?amazon\.de/)", " ".join(f.values()),re.I):
                    continue
                d=evaluate(f,name)
                if d:
                    hits+=1
                    old=candidates.get(d["asin"])
                    if old is None or (d["complete"],d["discount"])>(old["complete"],old["discount"]): candidates[d["asin"]]=d
            statuses.append(f"{name}: {len(items)} Einträge, {hits} Kandidaten")
        except Exception as exc:
            statuses.append(f"{name}: FEHLER {type(exc).__name__}: {str(exc)[:120]}")
    lines=["# Amazon Preisradar",NOW.isoformat(),"## Quellen",*statuses,"## Kandidaten – nicht live bei Amazon verifiziert"]
    lines.extend(report(d)+" | "+str(d["checks"]) for d in candidates.values())
    if not candidates: lines.append("Keine auswertbaren Kandidaten.")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a",encoding="utf-8") as out: out.write("\n\n".join(lines)+"\n")
    print("\n".join(lines))
    if not successful: raise SystemExit("Keine Datenquelle erreichbar.")
    if not os.environ.get("GH_TOKEN"): return
    # Public repository: no personal information or credentials in issues.
    # Only report explicitly source-supported candidates; current Amazon checkout cannot be verified.
    owner=os.environ["GITHUB_REPOSITORY_OWNER"]
    for d in candidates.values():
        if not d["complete"]: continue
        key=hashlib.sha256(f"{d['asin']}:{d['price']:.2f}".encode()).hexdigest()[:16]
        if any(f"[{key}]" in i.get("title","") for i in api("/issues?state=all&per_page=100")): continue
        api("/issues","POST",{"title":f"[{key}] -{d['discount']}% laut Quelle – Amazon-Kandidat","body":report(d)+"\n\nQuelle nennt Amazon als Verkäufer, Neuware, Verfügbarkeit und historischen Vergleich. Nicht live bei Amazon geprüft. Vor Kauf prüfen.\n\nErfasst: "+NOW.isoformat(),"assignees":[owner]})
        break

def test():
    f={"title":"Test 9,00 € statt 100,00 €","description":"Verkäufer: Amazon.de; Zustand: neu; auf Lager; bisheriger Verkaufspreis","link":"https://www.amazon.de/dp/B012345678","pubdate":NOW.isoformat()}
    d=evaluate(f,"Test")
    assert d and d["complete"] and d["discount"]==91
    f["description"]="Versand durch Amazon; Zustand: neu; auf Lager; UVP"
    assert not evaluate(f,"Test")["complete"]
    f["title"]="Test 80,00 € statt 100,00 €"
    assert evaluate(f,"Test") is None
    assert len(list(entries(b"<rss><channel><item><title>Test</title></item></channel></rss>")))==1
    p=FeedLinks()
    p.feed('<link rel="alternate" type="application/rss+xml" href="/feed/">')
    assert p.urls==["/feed/"]
    print("Parser-Selbsttest erfolgreich")

if __name__=="__main__":
    test() if "--test" in sys.argv else main()
