#!/usr/bin/env python3
"""Prototipo (7/12/2026): dal feed pubblico del CCISS alle segnalazioni collocate sul tracciato.

Il feed https://www.cciss.it/rss (indicato dal MIT il 7/12/2026) descrive ogni evento solo a parole:
  title       "A1 Roma-Napoli"
  description "veicolo fermo o in avaria dalle 19:30 del 7 dicembre 2026 tra Svincolo Anagni - Fiuggi e
               Svincolo Ferentino in direzione Napoli <br/> (Fonte: www.cciss.it)"
Questo modulo:
  1. legge il feed e tiene le segnalazioni su autostrade, raccordi e tangenziali;
  2. separa evento, ora di inizio, punti ("tra X e Y", "a X", "1,8 km dopo X", "al Km 45") e verso;
  3. colloca i punti sulle carreggiate del database (tabella geometria) usando svincoli e barriere
     di OpenStreetMap (source/osm_svincoli.json.gz) e i nomi delle aree e dei capolinea;
  4. sceglie la carreggiata dal verso: ordine dei due punti, oppure il nome dopo "in direzione".
Uscita: per ogni segnalazione autostrada, carreggiata, metri e km di inizio e fine, tipo, testo.
È la stessa logica da portare in Swift nell'app (FonteTrafficoCCISS); qui serve a misurarla sui campioni.

Uso: python3 tools/traffico_cciss.py campioni/feed/*.xml   (stampa il riepilogo e i casi non riconosciuti)
"""
import difflib
import gzip
import html
import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
import xml.etree.ElementTree as ET

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DB = os.path.join(ROOT, "data", "iviaggi_database.sqlite")
OSM_SVINCOLI = os.path.join(ROOT, "source", "osm_svincoli.json.gz")

# ---------------------------------------------------------------- testo

TIPI = [  # (parola chiave nel testo, tipo per l'app) — il primo che compare vince
    ("tratto chiuso", "chiusura"), ("chiuso", "chiusura"), ("chiusura", "chiusura"),
    ("incidente", "incidente"),
    ("coda", "coda"), ("code", "coda"), ("rallentat", "coda"),
    ("lavori", "cantiere"), ("cantiere", "cantiere"), ("personale su strada", "cantiere"),
    ("spargisale", "meteo"), ("neve", "meteo"), ("nebbia", "meteo"), ("vento", "meteo"), ("ghiaccio", "meteo"),
    ("pioggia", "meteo"), ("allagament", "meteo"),
    ("veicolo", "veicolo"), ("avaria", "veicolo"), ("perdita di carico", "ostacolo"), ("oggetti", "ostacolo"),
    ("animali", "ostacolo"), ("pedoni", "ostacolo"), ("contromano", "pericolo"),
]

RE_ORA = re.compile(r"dalle (\d{1,2}):(\d{2}) del (\d{1,2}) (\w+) (\d{4})")
RE_DIR = re.compile(r"\s+in direzione\s+(.+?)\s*$")
RE_TRA = re.compile(r"\btra\s+(.+?)\s+e\s+((?:\d|Svincolo|Allacciamento|Barriera|Area|Uscita|Stazione|Casello|Confine|Interconnessione|Bivio|Galleria|Km).+)$", re.I)
RE_A = re.compile(r"\s(?:a|al)\s+(Svincolo|Allacciamento|Barriera|Area|Uscita|Stazione|Casello|Km|Confine|Interconnessione|Galleria|Bivio)\b(.*)$", re.I)
RE_OFFSET = re.compile(r"^([\d.,]+)\s*(km|m)\s+(dopo|prima di|prima)\s+(.+)$", re.I)
RE_KM = re.compile(r"\bal\s+km\s+([\d.,]+)", re.I)


def pulisci(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


PAROLE_VUOTE = {"svincolo", "allacciamento", "barriera", "di", "del", "della", "dello", "dei", "degli", "delle", "d",
                "area", "servizio", "uscita", "stazione", "casello", "interconnessione", "per", "con", "la", "le", "il",
                "lo", "al", "a", "e", "via", "ss", "sp", "sr", "nord", "sud", "est", "ovest", "raccordo", "bivio",
                "galleria", "confine", "aut", "autostrada"}


def chiave(nome):
    """Parole che contano di un nome di svincolo ('Svincolo Anagni - Fiuggi' -> 'anagni fiuggi')."""
    p = [w for w in pulisci(nome).split() if w not in PAROLE_VUOTE and not w.isdigit()]
    return " ".join(p)


def leggi_feed(percorso):
    root = ET.parse(percorso).getroot()
    out = []
    for it in root.iter("item"):
        titolo = (it.findtext("title") or "").strip()
        d = html.unescape(it.findtext("description") or "")
        d = re.sub(r"\s*<br\s*/?>\s*\(Fonte:[^)]*\)\s*", " ", d)
        d = " ".join(d.split())
        if d.startswith(titolo):
            d = d[len(titolo):].strip()
        out.append({"titolo": titolo, "testo": d, "data": it.findtext("{http://purl.org/dc/elements/1.1/}date")
                    or it.findtext("pubDate")})
    return out


def sigla_da_titolo(titolo):
    """'A1 Roma-Napoli' -> ('A1', 'roma napoli'); 'A90-GRA ...' -> A90; diramazioni e raccordi."""
    t = titolo.strip()
    tl = pulisci(t)
    if re.search(r"\bdiramazione roma sud\b", tl):
        return "Dir Roma Sud", tl
    if re.search(r"\bdiramazione roma nord\b", tl):
        return "Dir Roma Nord", tl
    if re.match(r"^a5 raccordo a4", tl) or "ivrea santhia" in tl:
        return "Racc A5-A4", tl
    if re.search(r"\bdiramazione predosa\b", tl):
        return "Dir A26-A7", tl
    if re.search(r"\bstroppiana|\bdiramazione santhia", tl):
        return "Dir A26-A4", tl
    if re.search(r"\bdiramazione ravenna\b", tl):
        return "Dir A14", tl
    if re.search(r"\bdiramazione.*gattico|gallarate gattico", tl):
        return "Dir A8", tl
    if re.search(r"\bviareggio lucca\b|\bdiramazione lucca", tl):
        return "Dir A11-A12", tl
    if re.search(r"\b(diramazione|raccordo)\b", tl):
        return None, tl          # altre diramazioni e raccordi che il database non ha
    m = re.match(r"^(A\d+|RA\d+)\b", t, re.I)
    if m:
        return m.group(1).upper(), tl
    if "tangenziale di catania" in tl:
        return "RA15", tl
    return None, tl


def scomponi(testo):
    """Separa tipo, ora d'inizio, punti e verso."""
    r = {"tipo": "altro", "inizio": None, "punti": [], "direzione": None, "km": None}
    low = testo.lower()
    for parola, tipo in TIPI:
        if parola in low:
            r["tipo"] = tipo
            break
    m = RE_ORA.search(testo)
    if m:
        r["inizio"] = f"{m.group(1).zfill(2)}:{m.group(2)} {m.group(3)} {m.group(4)} {m.group(5)}"
    resto = testo
    m = RE_DIR.search(resto)
    if m:
        r["direzione"] = m.group(1).strip()
        resto = resto[:m.start()]
    m = RE_KM.search(resto)
    if m:
        try:
            r["km"] = float(m.group(1).replace(".", "").replace(",", ".")) if m.group(1).count(",") else float(m.group(1))
        except ValueError:
            pass
    m = RE_TRA.search(resto)
    if m:
        r["punti"] = [m.group(1).strip(), m.group(2).strip()]
    else:
        m = RE_A.search(" " + resto)
        if m:
            r["punti"] = [(m.group(1) + m.group(2)).strip()]
    # "al Km 45" dentro il nome del punto
    r["punti"] = [re.sub(r"\s+al\s+km\s+[\d.,]+$", "", p, flags=re.I).strip() for p in r["punti"]]
    return r


def scostamento(punto):
    """'1,804 km dopo Svincolo X' -> (+1804, 'Svincolo X'); '767 m prima di Svincolo Y' -> (-767, ...)."""
    m = RE_OFFSET.match(punto)
    if not m:
        return 0.0, punto
    v = float(m.group(1).replace(".", "").replace(",", ".")) if "," in m.group(1) else float(m.group(1))
    if m.group(2).lower() == "km":
        v *= 1000
    return (v if m.group(3).lower() == "dopo" else -v), m.group(4).strip()


# ---------------------------------------------------------------- geometria

def decodifica(s, prec=5):
    f = 10 ** prec
    punti, i, lat, lon = [], 0, 0, 0
    while i < len(s):
        for k in range(2):
            shift = res = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                res |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            d = ~(res >> 1) if res & 1 else res >> 1
            if k == 0:
                lat += d
            else:
                lon += d
        punti.append((lat / f, lon / f))
    return punti


class Carreggiata:
    def __init__(self, id_, id_aut, id_dir, parte, punti, cippi, nome_dir):
        self.id, self.id_aut, self.id_dir, self.parte, self.nome_dir = id_, id_aut, id_dir, parte, nome_dir
        self.p = punti
        lat0 = sum(p[0] for p in punti) / len(punti)
        self.kx = 111320 * math.cos(math.radians(lat0))
        self.ky = 110540
        self.xy = [(lo * self.kx, la * self.ky) for la, lo in punti]
        self.m = [0.0]
        for a, b in zip(self.xy, self.xy[1:]):
            self.m.append(self.m[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
        self.cippi = sorted((float(a), float(b)) for a, b in (c.split(":") for c in cippi.split(";") if c)) if cippi else []

    def proietta(self, lat, lon):
        """(distanza dal tracciato in m, metri lungo il tracciato)."""
        x, y = lon * self.kx, lat * self.ky
        best = (1e18, 0.0)
        for i in range(len(self.xy) - 1):
            ax, ay = self.xy[i]
            bx, by = self.xy[i + 1]
            dx, dy = bx - ax, by - ay
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / l2))
            px, py = ax + t * dx, ay + t * dy
            d2 = (x - px) ** 2 + (y - py) ** 2
            if d2 < best[0]:
                best = (d2, self.m[i] + t * math.sqrt(l2))
        return math.sqrt(best[0]), best[1]

    def km(self, metri):
        c = self.cippi
        if not c:
            return None
        if len(c) == 1:
            return c[0][1]
        for (m0, k0), (m1, k1) in zip(c, c[1:]):
            if metri <= m1 or (m1, k1) == c[-1]:
                if m1 == m0:
                    return k0
                return round(k0 + (k1 - k0) * (metri - m0) / (m1 - m0), 1)
        return c[-1][1]

    def metri_da_km(self, km):
        c = self.cippi
        for (m0, k0), (m1, k1) in zip(c, c[1:]):
            if min(k0, k1) <= km <= max(k0, k1) and k1 != k0:
                return m0 + (m1 - m0) * (km - k0) / (k1 - k0)
        return None


class Collocatore:
    def __init__(self, db=DB, osm=OSM_SVINCOLI):
        c = sqlite3.connect(db)
        self.aut = {}          # sigla -> [(id, nome)]
        for i, s, n in c.execute("SELECT id, sigla, nome FROM autostrade"):
            self.aut.setdefault(s, []).append((i, pulisci(n)))
        nomi_cas = dict(c.execute("SELECT id, nome FROM caselli"))
        self.carr = {}         # id_autostrada -> [Carreggiata]
        for gid, ia, idir, parte, punti, cippi in c.execute(
                "SELECT id, id_autostrada, id_casello_direzione, parte, punti, cippi FROM geometria"):
            self.carr.setdefault(ia, []).append(Carreggiata(gid, ia, idir, parte, decodifica(punti), cippi,
                                                            nomi_cas.get(idir, "")))
        # luoghi con nome: svincoli e barriere OSM, aree di servizio, capolinea
        self.luoghi = []       # (chiave, nome, lat, lon, tipo)
        if os.path.exists(osm):
            with gzip.open(osm, "rt") as f:
                for _id, tipo, nome, ref, lat, lon, dest in json.load(f)["nodi"]:
                    if nome:
                        self.luoghi.append((chiave(nome), nome, lat, lon, tipo))
        for nome, lat, lon in c.execute("SELECT nome, lat, lon FROM aree_servizio WHERE lat IS NOT NULL"):
            self.luoghi.append((chiave(nome), nome, lat, lon, "area"))
        for nome, lat, lon in c.execute("SELECT nome, lat, lon FROM caselli"):
            self.luoghi.append((chiave(nome), nome, lat, lon, "casello"))
        self._cache = {}

    def autostrada(self, sigla, titolo_pulito):
        cand = self.aut.get(sigla) or []
        if len(cand) <= 1:
            return cand[0][0] if cand else None
        # stessa sigla per due autostrade (A12): scegli quella col nome più simile al titolo
        return max(cand, key=lambda x: difflib.SequenceMatcher(None, x[1], titolo_pulito).ratio())[0]

    def luoghi_vicini(self, id_aut, raggio=400):
        """Luoghi con nome entro `raggio` m da una carreggiata dell'autostrada: [(chiave, nome, {carr.id: metri})]."""
        if id_aut in self._cache:
            return self._cache[id_aut]
        carr = self.carr.get(id_aut, [])
        if not carr:
            self._cache[id_aut] = []
            return []
        lat_min = min(p[0] for c in carr for p in c.p) - 0.01
        lat_max = max(p[0] for c in carr for p in c.p) + 0.01
        lon_min = min(p[1] for c in carr for p in c.p) - 0.01
        lon_max = max(p[1] for c in carr for p in c.p) + 0.01
        out = []
        for k, nome, lat, lon, tipo in self.luoghi:
            if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max) or not k:
                continue
            pos = {}
            for cg in carr:
                d, m = cg.proietta(lat, lon)
                if d <= raggio:
                    pos[cg.id] = m
            if pos:
                out.append((k, nome, pos, tipo))
        self._cache[id_aut] = out
        return out

    def trova(self, id_aut, testo):
        """Il luogo dell'autostrada che corrisponde a 'Svincolo Anagni - Fiuggi'."""
        k = chiave(testo)
        if not k:
            return None
        best, voto = None, 0.0
        for kk, nome, pos, tipo in self.luoghi_vicini(id_aut):
            if kk == k:
                v = 1.0
            else:
                v = difflib.SequenceMatcher(None, k, kk).ratio()
                parole = set(k.split())
                if parole and parole <= set(kk.split()):
                    v = max(v, 0.9)
            if v > voto:
                best, voto = (kk, nome, pos, tipo), v
        return best if voto >= 0.8 else None

    def colloca(self, voce):
        sigla, tl = sigla_da_titolo(voce["titolo"])
        r = dict(voce, **scomponi(voce["testo"]), sigla=sigla, esito=None)
        if not sigla:
            r["esito"] = "strada non gestita"
            return r
        ia = self.autostrada(sigla, tl)
        if ia is None or not self.carr.get(ia):
            r["esito"] = "autostrada senza tracciato"
            return r
        r["id_autostrada"] = ia
        posizioni = []   # per ogni punto: {carr.id: metri}
        for p in r["punti"]:
            off, nome = scostamento(p)
            if nome.lower().startswith("km"):
                try:
                    km = float(re.sub(r"[^\d,.]", "", nome).replace(",", "."))
                except ValueError:
                    km = None
                pos = {cg.id: cg.metri_da_km(km) for cg in self.carr[ia]} if km is not None else {}
                pos = {k: v for k, v in pos.items() if v is not None}
            else:
                t = self.trova(ia, nome)
                pos = dict(t[2]) if t else {}
            if not pos:
                r["esito"] = f"punto non trovato: {nome}"
                return r
            posizioni.append({k: v + off for k, v in pos.items()})
        if not posizioni and r["km"] is not None:
            pos = {cg.id: cg.metri_da_km(r["km"]) for cg in self.carr[ia]}
            posizioni.append({k: v for k, v in pos.items() if v is not None})
        if not posizioni:
            r["esito"] = "nessun punto nel testo"
            return r
        # carreggiata: con due punti, quella in cui il primo viene prima del secondo
        scelta = None
        comuni = set(posizioni[0]).intersection(*posizioni[1:]) if len(posizioni) > 1 else set(posizioni[0])
        if len(posizioni) > 1:
            avanti = [c for c in comuni if posizioni[0][c] < posizioni[1][c]]
            if len(avanti) == 1:
                scelta = avanti[0]
        if scelta is None and r["direzione"]:
            scelta = self.da_direzione(ia, comuni, posizioni[0], r["direzione"])
        if scelta is None and len(comuni) == 1:
            scelta = next(iter(comuni))
        if scelta is None:
            r["esito"] = "verso non riconosciuto" if comuni else "punti su carreggiate diverse"
            r["carreggiate_possibili"] = sorted(comuni)
            return r
        cg = next(c for c in self.carr[ia] if c.id == scelta)
        ms = sorted(p[scelta] for p in posizioni)
        r.update(esito="ok", carreggiata=scelta, verso=cg.nome_dir, metri=(round(ms[0]), round(ms[-1])),
                 km=(cg.km(ms[0]), cg.km(ms[-1])))
        return r

    def da_direzione(self, ia, comuni, pos0, direzione):
        """'in direzione Napoli': la carreggiata il cui capolinea, o un luogo più avanti, si chiama così."""
        k = chiave(direzione)
        if not k:
            return None
        for c in self.carr[ia]:
            if c.id in comuni and (k in chiave(c.nome_dir) or chiave(c.nome_dir) in k):
                return c.id
        t = self.trova(ia, direzione)
        if t:
            avanti = [c for c in comuni if c in t[2] and t[2][c] > pos0[c]]
            if len(avanti) == 1:
                return avanti[0]
        return None


def main(percorsi):
    col = Collocatore()
    tot, esiti, viste = 0, {}, set()
    esempi = {}
    for p in percorsi:
        for v in leggi_feed(p):
            firma = (v["titolo"], v["testo"])
            if firma in viste:
                continue
            viste.add(firma)
            r = col.colloca(v)
            if r["esito"] == "strada non gestita" and not re.match(r"^(A\d|RA\d)", v["titolo"]):
                continue     # strade statali e città: fuori dall'app
            tot += 1
            chiave_esito = r["esito"].split(":")[0]
            esiti[chiave_esito] = esiti.get(chiave_esito, 0) + 1
            esempi.setdefault(chiave_esito, []).append(r)
    print(f"Segnalazioni su autostrade e raccordi (senza doppioni): {tot}")
    for k, n in sorted(esiti.items(), key=lambda x: -x[1]):
        print(f"  {k}: {n} ({100 * n / max(tot, 1):.0f} %)")
    for k, lst in esempi.items():
        print(f"\n== {k} (primi 12)")
        for r in lst[:12]:
            extra = f" -> {r.get('verso')} km {r.get('km')}" if r["esito"] == "ok" else f" [{r['esito']}]"
            print(f"  {r['titolo']} | {r['testo'][:140]}{extra}")


if __name__ == "__main__":
    main(sys.argv[1:])
