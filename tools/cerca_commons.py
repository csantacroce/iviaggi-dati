"""10/12/2026: cerca file su Wikimedia Commons e ne salva anteprime PNG + licenza nella cartella provini/commons.
Uso: python tools/cerca_commons.py "Lancia logo" [altro termine ...]"""
import json, sys, os, urllib.request, urllib.parse

UA = "iVIAGGI-dati/1.0 (https://csantacroce.github.io/iviaggi-dati; info_iviaggi@c3sdesign.it)"
API = "https://commons.wikimedia.org/w/api.php"
OUT = os.path.join("provini", "commons")
os.makedirs(OUT, exist_ok=True)

def chiedi(params):
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

elenco = []
for termine in sys.argv[1:]:
    d = chiedi({"action": "query", "format": "json", "generator": "search", "gsrsearch": termine,
                "gsrnamespace": 6, "gsrlimit": 12, "prop": "imageinfo",
                "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 600})
    for p in (d.get("query", {}).get("pages", {}) or {}).values():
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        voce = {"termine": termine, "titolo": p.get("title"), "url": ii.get("url"),
                "licenza": meta.get("LicenseShortName", {}).get("value"),
                "uso": meta.get("UsageTerms", {}).get("value"),
                "restrizioni": meta.get("Restrictions", {}).get("value"),
                "data": meta.get("DateTimeOriginal", {}).get("value")}
        nome = "".join(c if c.isalnum() else "_" for c in p.get("title", "x"))[:80]
        for chiave, suff in (("thumburl", ".png"), ("url", os.path.splitext(ii.get("url") or "")[1])):
            u = ii.get(chiave)
            if not u:
                continue
            try:
                req = urllib.request.Request(u, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=60) as r, open(os.path.join(OUT, nome + ("_orig" if chiave == "url" else "") + suff), "wb") as f:
                    f.write(r.read())
            except Exception as e:
                voce["errore_" + chiave] = str(e)
        voce["file"] = nome
        elenco.append(voce)
with open(os.path.join(OUT, "elenco.json"), "w") as f:
    json.dump(elenco, f, ensure_ascii=False, indent=1)
print(len(elenco), "file")
