"""RSS scanner: source evidence only, no Amazon scraping or paid API."""
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import statistics
from pathlib import Path
from urllib.parse import urlencode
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

HISTORY_FILE=Path(".radar-state/history.json")
QUERIES=("Werkzeug","Haushalt","Elektronik","Bekleidung","Schuhe","Spielzeug","Sport","Garten","Drogerie","Bürobedarf","Autozubehör","Tierbedarf","Küche","Beleuchtung","Computer","Baumarkt")

def load_history():
    if not HISTORY_FILE.exists(): return {"observations":{},"slots":{}}
    data=json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    if not isinstance(data.get("observations"),dict) or not isinstance(data.get("slots"),dict):
        raise ValueError("Ungültiger gespeicherter Verlauf")
    return data

def save_history(state):
    # Only public price observations and request markers; never keys, raw API data or personal details.
    cutoff=(NOW.date()-dt.timedelta(days=90)).isoformat()
    rows=state["observations"]
    for key in list(rows):
        rows[key]={day:p for day,p in rows[key].items() if day>=cutoff}
        if not rows[key]: del rows[key]
    if len(rows)>20000:
        ordered=sorted(rows,key=lambda k:max(rows[k]),reverse=True)
        state["observations"]={k:rows[k] for k in ordered[:20000]}
    state["slots"]={k:v for k,v in state["slots"].items() if v[:10]>=cutoff}
    HISTORY_FILE.parent.mkdir(exist_ok=True)
    tmp=HISTORY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state,separators=(",",":")),encoding="utf-8")
    tmp.replace(HISTORY_FILE)

def observe(state, lane, asin, price):
    if not re.fullmatch(r"[A-Z0-9]{10}",asin) or not isinstance(price,(int,float)) or isinstance(price,bool) or not 0<price<1000000:
        return None
    day=NOW.date().isoformat()
    rows=state["observations"].setdefault(lane+":"+asin,{})
    old=[p for d,p in rows.items() if d<day and d>=(NOW.date()-dt.timedelta(days=90)).isoformat()]
    # Minimum three distinct days. No UVP or advertised reference enters the baseline.
    reference=statistics.median(old) if len(old)>=3 else None
    rows[day]=min(price,rows.get(day,price))
    if reference and price<=0.3*reference:
        return round(reference,2),len(old)
    return None

def request_json(host,path,params,key):
    # No credential in URL, no redirects to another origin.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs): return None
    req=urllib.request.Request(host+path+"?"+urlencode(params),headers={"Authorization":"Bearer "+key,"Accept":"application/json","User-Agent":"Amazon-Preisradar/1.0"})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=20) as response:
        return json.loads(response.read(2_000_000))

def product_row(row,provider):
    if not isinstance(row,dict): return None
    asin=row.get("asin")
    if not isinstance(asin,str) or not re.fullmatch(r"[A-Z0-9]{10}",asin): return None
    url=row.get("url" if provider=="Clair" else "link","")
    if urlsplit(url).hostname not in ("www.amazon.de","amazon.de"): return None
    price=row.get("price" if provider=="Clair" else "extracted_price")
    if not isinstance(price,(int,float)) or isinstance(price,bool) or not 0<price<1000000: return None
    if provider=="Clair" and (row.get("currency")!="EUR" or row.get("sponsored") or row.get("coupon")): return None
    if provider=="SearchAPI" and not re.search(r"€|\bEUR\b",str(row.get("price",""))): return None
    previous=row.get("original_price" if provider=="Clair" else "extracted_original_price")
    if not isinstance(previous,(int,float)) or isinstance(previous,bool) or previous<=price: previous=None
    return asin,price,previous

def api_discovery(state,statuses):
    # Strictly optional: only free-tier keys, no paid signup.
    # Clair: one request per six-hour slot, at most 124 scheduled requests/month.
    # SearchAPI: one request per explicitly launched workflow, not on recurring schedule.
    event=os.environ.get("GITHUB_EVENT_NAME","")
    key=os.environ.get("CLAIR_API_KEY","")
    slot=NOW.date().isoformat()+"T"+str(NOW.hour//6)
    if not key:
        statuses.append("Clair: deaktiviert (kostenloser API-Schlüssel fehlt)")
    elif event=="schedule" and state["slots"].get("clair")!=slot:
        state["slots"]["clair"]=slot
        save_history(state)
        try:
            query=QUERIES[(NOW.date().toordinal()*4+NOW.hour//6)%len(QUERIES)]
            data=request_json("https://api.clair.im","/v1/amazon/search",{"q":query,"country":"de","condition":"new","deals":"all_discounts","page":1},key)
            rows=data["results"]
            n=0; drops=0
            for row in rows:
                item=product_row(row,"Clair")
                if not item: continue
                asin,price,previous=item
                # Search rows have no reliable seller. Separate lane; never alert as Amazon-direct.
                change=observe(state,"clair-search-unverified",asin,price)
                n+=1
                if change or (previous and price<=previous*0.3):
                    drops+=1
                    statuses.append(f"Clair: ungeprüfter Kandidat {asin}, {price:.2f} EUR, Verkäufer/Verfügbarkeit nicht bestätigt; https://www.amazon.de/dp/{asin}")
            statuses.append(f"Clair: {query}, {n} Preisbeobachtungen, {drops} ungeprüfte Kandidaten")
        except Exception as exc:
            statuses.append("Clair: Abruf fehlgeschlagen ("+type(exc).__name__+")")
    else:
        statuses.append("Clair: nächster 6-Stunden-Zeitslot oder kein planmäßiger Lauf")
    key=os.environ.get("SEARCHAPI_KEY","")
    if not key:
        statuses.append("SearchAPI: deaktiviert (Test-API-Schlüssel fehlt)")
    elif event=="workflow_dispatch" and os.environ.get("RUN_SEARCHAPI_TRIAL")=="true":
        try:
            data=request_json("https://www.searchapi.io","/api/v1/search",{"engine":"amazon_deals","amazon_domain":"amazon.de","discount_min":70,"page":1},key)
            n=0
            for row in data["deals"]:
                item=product_row(row,"SearchAPI")
                if not item: continue
                asin,price,previous=item
                n+=1
                statuses.append(f"SearchAPI: ungeprüfter Kandidat {asin}, {price:.2f} EUR, Verkäufer/Verfügbarkeit nicht bestätigt; https://www.amazon.de/dp/{asin}")
            statuses.append(f"SearchAPI: {n} Kandidaten, keine automatische Folgeabfrage")
        except Exception as exc:
            statuses.append("SearchAPI: Abruf fehlgeschlagen ("+type(exc).__name__+")")
    else:
        statuses.append("SearchAPI: nur manuelle Testabfrage zum Schutz des einmaligen Guthabens")

def evaluate(f, source, state=None):
    title=clean(f.get("title",""))
    text=clean(title+" "+" ".join(f.get(k,"") for k in ("description","summary","content")))
    if re.search(r"\b(?:warehouse|gebraucht|refurbished|renewed|b-ware|generalüberholt|spar-abo|coupon|gutschein)\b",text,re.I):
        return None
    pair=re.search(MONEY+r"\s*(?:statt|from|vorher|zuvor|was)\s*[:(]?\s*"+MONEY,text,re.I)
    if not pair:
        pair=re.search(MONEY+r"\s*\(\s*(?:statt|was|vorher)\s*"+MONEY,text,re.I)
    previous=None
    if pair:
        a,b,c,d=pair.groups()
        price,previous=[float(x.replace(",",".") ) for x in (a or b,c or d)]
    else:
        # Explicit current price only; do not interpret arbitrary prices in titles.
        p=re.search(r"(?:aktueller preis|jetzt|current price|now)\s*:?\s*"+MONEY,text,re.I)
        if not p: return None
        a,b=p.groups()
        price=float((a or b).replace(",","."))
    if not 0<price<1000000: return None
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
    # Own baseline uses only current prices with seller, condition, availability and recency evidence.
    # Keep each source separate to avoid combining different offers.
    own=observe(state,"feed-"+source,asin,price) if state is not None and all((direct,new,available,recent)) else None
    if own:
        previous,days=own
        history=True
        source += f" (eigener Median, {days} Beobachtungstage)"
    if previous is None or not 0<price<previous or (1-price/previous)*100<70: return None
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
    state=load_history()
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
                d=evaluate(f,name,state)
                if d:
                    hits+=1
                    old=candidates.get(d["asin"])
                    if old is None or (d["complete"],d["discount"])>(old["complete"],old["discount"]): candidates[d["asin"]]=d
            statuses.append(f"{name}: {len(items)} Einträge, {hits} Kandidaten")
        except Exception as exc:
            statuses.append(f"{name}: FEHLER {type(exc).__name__}: {str(exc)[:120]}")
    api_discovery(state,statuses)
    save_history(state)
    statuses.append(f"Eigener Verlauf: {len(state['observations'])} quellenspezifische Artikelreihen")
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
    h={"observations":{},"slots":{}}
    h["observations"]["test:B012345678"]={(NOW.date()-dt.timedelta(days=i)).isoformat():100 for i in (1,2,3)}
    assert observe(h,"test","B012345678",20)==(100,3)
    assert observe(h,"other","B012345678",20) is None
    assert product_row({"asin":"B012345678","url":"https://www.amazon.de/dp/B012345678","price":12,"currency":"EUR"},"Clair")==("B012345678",12,None)
    assert product_row({"asin":"B012345678","url":"https://www.amazon.com/dp/B012345678","price":12,"currency":"USD"},"Clair") is None
    print("Parser- und Verlaufs-Selbsttest erfolgreich")

if __name__=="__main__":
    test() if "--test" in sys.argv else main()
