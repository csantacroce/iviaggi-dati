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
    ("area di servizio chius", "area"), ("problemi in area", "area"), ("carburante non disponibile", "area"),
    ("tratto chiuso", "chiusura"), ("uscita chiusa", "chiusura"), ("entrata chiusa", "chiusura"), ("chiuso", "chiusura"), ("chiusura", "chiusura"),
    ("incidente", "incidente"),
    ("coda", "coda"), ("code", "coda"), ("rallentat", "coda"),
    ("lavori", "cantiere"), ("cantiere", "cantiere"), ("personale su strada", "cantiere"),
    ("spargisale", "meteo"), ("neve", "meteo"), ("nebbia", "meteo"), ("vento", "meteo"), ("ghiaccio", "meteo"),
    ("pioggia", "meteo"), ("allagament", "meteo"), ("maltempo", "meteo"), ("grandine", "meteo"),
    ("veicolo", "veicolo"), ("avaria", "veicolo"), ("perdita di carico", "ostacolo"), ("oggetti", "ostacolo"),
    ("animali", "ostacolo"), ("pedoni", "ostacolo"), ("materiali", "ostacolo"), ("contromano", "pericolo"),
    ("fondo stradale", "pericolo"), ("illuminazione", "pericolo"), ("malore", "soccorso"), ("soccorso", "soccorso"),
]

MESI = "gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre"
RE_ORA = re.compile(rf"dalle (\d{{1,2}}):(\d{{2}}) del (\d{{1,2}})(?: ({MESI}))?(?: (\d{{4}}))?"
                    rf"(?: alle (\d{{1,2}}):(\d{{2}}) del (\d{{1,2}}) ({MESI}) (\d{{4}}))?", re.I)
RE_DIR = re.compile(r"\s+in direzione\s+(.+?)\s*$")
RE_TRA = re.compile(r"\btra\s+(.+?)\s+e\s+((?:\d|Svincolo|Allacciamento|Barriera|Area|Uscita|Stazione|Casello|Confine|Interconnessione|Bivio|Galleria|Km).+)$", re.I)
RE_A = re.compile(r"\s(?:a|al)\s+(Svincolo|Allacciamento|Barriera|Area|Uscita|Stazione|Casello|Km|Confine|Interconnessione|Galleria|Bivio)\b(.*)$", re.I)
RE_OFFSET = re.compile(r"^([\d.,]+)\s*(km|m)\s+(dopo|prima di|prima)\s+(.+)$", re.I)
RE_KM = re.compile(r"\bal\s+km\s+([\d.,]+)", re.I)


ABBREVIAZIONI = [(r"\bs\.\s*", "san "), (r"\bss\.\s*", "santi "), (r"\bv\.\s*le\b", "viale"),
                 (r"\bc\.\s*le\b", "centrale"), (r"\bp\.\s*le\b", "piazzale"), (r"\bmi\b", "milano"),
                 (r"\bto\b", "torino"), (r"\bge\b", "genova"), (r"\bbz\b", "bolzano")]


def pulisci(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    for regola, sost in ABBREVIAZIONI:
        s = re.sub(regola, sost, s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def somiglianza(a, b):
    """1 - distanza di Levenshtein / lunghezza maggiore (stessa formula nell'app)."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    prec = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prec[j] + 1, cur[j - 1] + 1, prec[j - 1] + (ca != cb)))
        prec = cur
    return 1.0 - prec[-1] / max(len(a), len(b))


PAROLE_VUOTE = {"svincolo", "allacciamento", "barriera", "di", "del", "della", "dello", "dei", "degli", "delle", "d",
                "area", "servizio", "uscita", "stazione", "casello", "interconnessione", "per", "con", "la", "le", "il",
                "lo", "al", "a", "e", "via", "ss", "sp", "sr", "raccordo", "gra", "entrata", "direzione", "bivio",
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
    if re.search(r"\b(diramazione|raccordo|ramo)\b", tl):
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
    r["fine"] = None
    m = RE_ORA.search(testo)
    if m:
        g = m.groups()
        mese, anno = g[3] or g[8], g[4] or g[9]       # "dalle 22:30 del 8 alle 06:00 del 12 dicembre 2026"
        if mese and anno:
            r["inizio"] = f"{g[0].zfill(2)}:{g[1]} {g[2]} {mese} {anno}"
        if g[5]:
            r["fine"] = f"{g[5].zfill(2)}:{g[6]} {g[7]} {g[8]} {g[9]}"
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
        self.celle = {}
        for i in range(len(self.xy) - 1):
            (ax, ay), (bx, by) = self.xy[i], self.xy[i + 1]
            for cx in range(int(min(ax, bx) // 2000), int(max(ax, bx) // 2000) + 1):
                for cy in range(int(min(ay, by) // 2000), int(max(ay, by) // 2000) + 1):
                    self.celle.setdefault((cx, cy), []).append(i)
        self.cippi = sorted((float(a), float(b)) for a, b in (c.split(":") for c in cippi.split(";") if c)) if cippi else []

    def proietta(self, lat, lon):
        """(distanza dal tracciato in m, metri lungo il tracciato)."""
        x, y = lon * self.kx, lat * self.ky
        best = (1e18, 0.0)
        cx, cy = int(x // 2000), int(y // 2000)
        segmenti = {i for dx in (-1, 0, 1) for dy in (-1, 0, 1) for i in self.celle.get((cx + dx, cy + dy), ())}
        if not segmenti:
            return 1e9, 0.0
        for i in segmenti:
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

    def verso_km(self):
        """+1 se i km del cartello crescono percorrendo la carreggiata, -1 se calano, 0 se non si sa."""
        c = self.cippi
        if len(c) >= 2 and c[-1][1] != c[0][1]:
            return 1 if c[-1][1] > c[0][1] else -1
        return 0

    def avanti(self, m0, m1):
        """m1 viene dopo m0 percorrendo la carreggiata (sull'anello: entro mezzo giro)."""
        if self.anello:
            return 0 < (m1 - m0) % self.m[-1] < self.m[-1] / 2
        return m1 > m0

    def km(self, metri):
        c = self.cippi
        if not c:
            return None
        if metri <= c[0][0]:
            return c[0][1]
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
    def __init__(self, db=DB, osm=OSM_SVINCOLI, da_tabelle=None):
        c = db if isinstance(db, sqlite3.Connection) else sqlite3.connect(db)
        ci_sono = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('traffico_luoghi', "
                            "'traffico_incroci')").fetchone()[0] == 2
        # come farà l'app: luoghi e incroci letti dalle tabelle del database (se ci sono)
        self.da_tabelle = ci_sono if da_tabelle is None else da_tabelle
        self.aut = {}          # sigla -> [(id, nome)]
        for i, s, n in c.execute("SELECT id, sigla, nome FROM autostrade"):
            self.aut.setdefault(s, []).append((i, pulisci(n)))
        nomi_cas = dict(c.execute("SELECT id, nome FROM caselli"))
        self.carr = {}         # id_autostrada -> [Carreggiata]
        for gid, ia, idir, parte, punti, cippi, anello in c.execute(
                "SELECT id, id_autostrada, id_casello_direzione, parte, punti, cippi, anello FROM geometria"):
            cg = Carreggiata(gid, ia, idir, parte, decodifica(punti), cippi, nomi_cas.get(idir, ""))
            cg.anello = bool(anello)
            self.carr.setdefault(ia, []).append(cg)
        # luoghi con nome: svincoli e barriere OSM, aree di servizio, capolinea
        self.luoghi = []       # (chiave, nome, lat, lon, tipo)
        if os.path.exists(osm):
            with gzip.open(osm, "rt") as f:
                for _id, tipo, nome, ref, lat, lon, dest in json.load(f)["nodi"]:
                    if nome:
                        self.luoghi.append((chiave(nome), nome, lat, lon, tipo, ref))
        for nome, lat, lon in c.execute("SELECT nome, lat, lon FROM aree_servizio WHERE lat IS NOT NULL"):
            self.luoghi.append((chiave(nome), nome, lat, lon, "area", ""))
        for nome, lat, lon in c.execute("SELECT nome, lat, lon FROM caselli WHERE lat IS NOT NULL"):
            self.luoghi.append((chiave(nome), nome, lat, lon, "casello", ""))
        self._cache = {}
        if self.da_tabelle:
            def pos(t):
                return {int(a): float(b) for a, b in (x.split(":") for x in t.split(";") if x)}
            for ia, k, nome, ref, tipo, p in c.execute(
                    "SELECT id_autostrada, chiave, nome, ref, tipo, posizioni FROM traffico_luoghi ORDER BY id"):
                self._cache.setdefault(("luoghi", ia), []).append((k, nome, pos(p), tipo, ref or "", None, None))
            for ia, sig, p in c.execute("SELECT id_autostrada, sigla_altra, posizioni FROM traffico_incroci ORDER BY id"):
                self._cache.setdefault((ia, sig), []).append(pos(p))

    def autostrada(self, sigla, titolo_pulito):
        cand = self.aut.get(sigla) or []
        if len(cand) <= 1:
            return cand[0][0] if cand else None
        # stessa sigla per due autostrade (A12): scegli quella col nome più simile al titolo
        return max(cand, key=lambda x: somiglianza(x[1], titolo_pulito))[0]

    def luoghi_vicini(self, id_aut, raggio=400):
        """Luoghi con nome entro `raggio` m da una carreggiata dell'autostrada: [(chiave, nome, {carr.id: metri})]."""
        if ("luoghi", id_aut) in self._cache:
            return self._cache[("luoghi", id_aut)]
        carr = self.carr.get(id_aut, [])
        if not carr:
            self._cache[("luoghi", id_aut)] = []
            return []
        lat_min = min(p[0] for c in carr for p in c.p) - 0.01
        lat_max = max(p[0] for c in carr for p in c.p) + 0.01
        lon_min = min(p[1] for c in carr for p in c.p) - 0.01
        lon_max = max(p[1] for c in carr for p in c.p) + 0.01
        out = []
        for k, nome, lat, lon, tipo, ref in self.luoghi:
            if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max) or not k:
                continue
            pos = {}
            for cg in carr:
                d, m = cg.proietta(lat, lon)
                if d <= raggio:
                    pos[cg.id] = m
            if pos:
                out.append((k, nome, pos, tipo, ref, lat, lon))
        self._cache[("luoghi", id_aut)] = out
        return out

    def trova(self, id_aut, testo):
        """Il luogo dell'autostrada che corrisponde a 'Svincolo Anagni - Fiuggi' (punteggio >= 0.8)."""
        testo = re.sub(r"\(.*?\)", " ", testo)
        varianti = [(chiave(testo), 1.0)]
        for parte in re.split(r"\s*[:/]\s*|\s+-\s+|-", testo):
            k = chiave(re.sub(r"\b(SS|SP|SR|SGC)\s?\d*\w*\b", " ", parte, flags=re.I))
            if len(k) >= 4 and k != varianti[0][0]:
                varianti.append((k, 0.95))
        numero = re.match(r"^\s*(?:Svincolo|Uscita)\s+(\d+)\s*:", testo, re.I)
        best, voto = None, 0.0
        for kk, nome, pos, tipo, ref, lat, lon in self.luoghi_vicini(id_aut):
            for k, peso in varianti:
                if not k:
                    continue
                if kk == k:
                    v = 1.0
                else:
                    v = somiglianza(k, kk)
                    q, o = set(k.split()), set(kk.split())
                    if q <= o:
                        v = max(v, 0.9)
                    elif o <= q and len(kk) >= 5:
                        v = max(v, 0.85)
                v *= peso
                if v > voto:
                    best, voto = (kk, nome, self.su_tutte(id_aut, pos, lat, lon), tipo), v
            if numero and ref == numero.group(1) and voto < 0.97:
                best, voto = (kk, nome, self.su_tutte(id_aut, pos, lat, lon), tipo), 0.97
        return best if voto >= 0.8 else None

    def su_tutte(self, id_aut, pos, lat, lon, raggio=2500):
        """Un punto trovato su una carreggiata va riportato anche sull'altra (svincoli e barriere
        di OSM a volte stanno su un lato solo, e i due sensi possono distare qualche centinaio di metri)."""
        pos = dict(pos)
        if lat is None:
            return pos
        for cg in self.carr.get(id_aut, []):
            if cg.id not in pos:
                d, m = cg.proietta(lat, lon)
                if d <= raggio:
                    pos[cg.id] = m
        return pos

    BERSAGLI = [  # parole nel nome dell'allacciamento -> sigla dell'altra autostrada nel database
        (r"diramazione roma nord", "Dir Roma Nord"), (r"diramazione roma sud", "Dir Roma Sud"),
        (r"predosa", "Dir A26-A7"), (r"ravenna", "Dir A14"), (r"stroppiana|santhia", "Dir A26-A4"),
        (r"g\.?r\.?a\b|raccordo anulare", "A90"), (r"tangenziale ovest di milano", "A50"),
        (r"tangenziale nord di milano", "A52"), (r"tangenziale est di milano", "A51"),
        (r"tessera", "A57"), (r"lucca", "Dir A11-A12"),
    ]

    def bersaglio(self, testo, sigla_propria):
        low = testo.lower()
        for regola, sig in self.BERSAGLI:
            if re.search(regola, low) and sig != sigla_propria and sig in self.aut:
                return sig
        for n in re.findall(r"\bA\s?0*(\d{1,2})\b", testo):
            sig = "A" + n
            if sig != sigla_propria and sig in self.aut:
                return sig
        return None


    def incrocio(self, id_aut, sigla_altra):
        """Punti in cui le carreggiate di id_aut passano a meno di 1,5 km dall'altra autostrada
        (possono essere più d'uno: la Tangenziale Nord di Milano tocca l'A4 a Rho e a Sesto).
        Restituisce una lista di {carr.id: metri}."""
        chiave_c = (id_aut, sigla_altra)
        if chiave_c in self._cache:
            return self._cache[chiave_c]
        if self.da_tabelle:
            return []
        punti = [p for ia, _ in self.aut[sigla_altra] for cg in self.carr.get(ia, []) for p in cg.p]
        contatti = []   # (distanza, lat, lon)
        for cg in self.carr.get(id_aut, []):
            vicini = []
            for lat, lon in punti:
                d, m = cg.proietta(lat, lon)
                if d < 1500:
                    vicini.append((m, d, lat, lon))
            vicini.sort()
            gruppo = []
            for x in vicini + [(1e12, 0, 0, 0)]:
                if gruppo and x[0] - gruppo[-1][0] > 3000:
                    _, d, lat, lon = min(gruppo, key=lambda g: g[1])
                    contatti.append((d, lat, lon))
                    gruppo = []
                gruppo.append(x)
        risultati = []
        for d, lat, lon in sorted(contatti):
            pos = self.su_tutte(id_aut, {}, lat, lon, raggio=3000)
            if pos and not any(all(abs(pos[k] - r[k]) < 3000 for k in pos if k in r) and set(pos) & set(r)
                               for r in risultati):
                risultati.append(pos)
        self._cache[chiave_c] = risultati
        return risultati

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
        candidati = []   # per ogni punto: (scostamento, [possibili {carr.id: metri}])
        for p in r["punti"]:
            off, nome = scostamento(p)
            opzioni = []
            if nome.lower().startswith("km"):
                try:
                    km = float(re.sub(r"[^\d,.]", "", nome).replace(",", "."))
                except ValueError:
                    km = None
                pos = {cg.id: cg.metri_da_km(km) for cg in self.carr[ia]} if km is not None else {}
                opzioni = [{k: v for k, v in pos.items() if v is not None}]
            else:
                allacc = re.match(r"^(Allacciamento|Interconnessione|Interscambio)\b", nome, re.I)
                altra = self.bersaglio(nome, sigla) if allacc or re.search(r"\bA\s?\d", nome) else None
                if altra:
                    opzioni = self.incrocio(ia, altra)
                if not opzioni:
                    t = self.trova(ia, nome)
                    opzioni = [dict(t[2])] if t else []
                if not opzioni and not allacc:
                    altra = self.bersaglio(nome, sigla)
                    opzioni = self.incrocio(ia, altra) if altra else []
            opzioni = [o for o in opzioni if o]
            if not opzioni:
                r["esito"] = f"punto non trovato: {nome}"
                return r
            candidati.append((off, opzioni))
        for i, (off, opzioni) in enumerate(candidati):
            scelta_o = opzioni[0]
            if len(opzioni) > 1 and len(candidati) > 1:
                altro = candidati[1 - i][1][0] if i < 2 else candidati[0][1][0]
                scelta_o = min(opzioni, key=lambda o: min((abs(o[k] - altro[k]) for k in o if k in altro),
                                                          default=1e12))
            # "N km prima/dopo X" segue la progressiva dei km dell'autostrada, non il senso di marcia
            posizioni.append({k: v + off * (self.cg(ia, k).verso_km() or 1) for k, v in scelta_o.items()})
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
            avanti = [c for c in comuni if self.cg(ia, c).avanti(posizioni[0][c], posizioni[1][c])]
            if len(avanti) == 1:
                scelta = avanti[0]
        if scelta is None and r["direzione"]:
            scelta = self.da_direzione(ia, comuni, posizioni[0], r["direzione"])
        if scelta is None and len(comuni) == 1:
            scelta = next(iter(comuni))
        if scelta is None and len(posizioni) == 1 and len(comuni) > 1 and not self.ha_verso(r["direzione"]):
            r.update(esito="ok", verso="entrambe le direzioni", carreggiate=sorted(comuni),
                     km=tuple(self.cg(ia, c).km(posizioni[0][c]) for c in sorted(comuni))[:1] * 2)
            return r
        if scelta is None:
            r["esito"] = "verso non riconosciuto" if comuni else "punti su carreggiate diverse"
            r["carreggiate_possibili"] = sorted(comuni)
            return r
        cg = self.cg(ia, scelta)
        ms = sorted(p[scelta] for p in posizioni)
        r.update(esito="ok", carreggiata=scelta, verso=cg.nome_dir, metri=(round(ms[0]), round(ms[-1])),
                 km=(cg.km(ms[0]), cg.km(ms[-1])))
        return r

    @staticmethod
    def ha_verso(direzione):
        """'In Uscita', 'In Entrata' o niente: il CCISS non dice la carreggiata."""
        return bool(direzione) and not re.match(r"^in\s+(uscita|entrata)$", direzione, re.I)

    def cg(self, ia, gid):
        return next(c for c in self.carr[ia] if c.id == gid)

    def da_direzione(self, ia, comuni, pos0, direzione):
        """'in direzione Napoli': la carreggiata il cui capolinea, o un luogo più avanti, si chiama così."""
        opposta = bool(re.match(r"^da\s", direzione, re.I))
        if opposta:
            direzione = direzione[3:]
            if len(comuni) == 2:
                una = self.da_direzione(ia, comuni, pos0, direzione)
                return next(iter(comuni - {una})) if una else None
        k = chiave(direzione)
        if not k:
            return None
        for c in self.carr[ia]:
            if c.id in comuni and (k in chiave(c.nome_dir) or chiave(c.nome_dir) in k):
                return c.id
        t = self.trova(ia, direzione)
        bersagli = [dict(t[2])] if t else []
        altra = self.bersaglio(direzione, None)
        if altra and self.aut_sigla(ia) != altra:
            bersagli.append(self.incrocio(ia, altra))
        for pos in bersagli:
            avanti = [c for c in comuni if c in pos and abs(pos[c] - pos0[c]) > 300
                      and self.cg(ia, c).avanti(pos0[c], pos[c])]
            if len(avanti) == 1:
                return avanti[0]
        return None

    def aut_sigla(self, ia):
        return next((s for s, lst in self.aut.items() if any(i == ia for i, _ in lst)), None)


SCHEMA = """
CREATE TABLE traffico_luoghi (
  id INTEGER PRIMARY KEY,
  id_autostrada INTEGER NOT NULL,
  chiave TEXT NOT NULL,      -- nome normalizzato (vedi chiave()): è quello che si confronta col testo del CCISS
  nome TEXT NOT NULL,        -- nome come in OpenStreetMap o nel database
  ref TEXT,                  -- numero dell'uscita (GRA, tangenziali) se c'è
  tipo TEXT NOT NULL,        -- svincolo, barriera, area, casello
  posizioni TEXT NOT NULL    -- "id_geometria:metri;..." posizione lungo ogni carreggiata vicina
);
CREATE TABLE traffico_incroci (
  id INTEGER PRIMARY KEY,
  id_autostrada INTEGER NOT NULL,
  sigla_altra TEXT NOT NULL, -- l'altra autostrada (sigla come in autostrade.sigla)
  posizioni TEXT NOT NULL    -- "id_geometria:metri;..." dove le carreggiate passano più vicino all'altra
);
CREATE INDEX traffico_luoghi_aut ON traffico_luoghi (id_autostrada);
CREATE INDEX traffico_incroci_aut ON traffico_incroci (id_autostrada, sigla_altra);
"""


def costruisci(con, osm=OSM_SVINCOLI, log=print):
    """Tabelle traffico_luoghi e traffico_incroci (9/12/2026) per collocare nell'app le segnalazioni del CCISS.
    Richiede la tabella geometria già costruita nello stesso database."""
    con.executescript("DROP TABLE IF EXISTS traffico_luoghi; DROP TABLE IF EXISTS traffico_incroci;")
    if not os.path.exists(osm):
        log("Traffico: manca source/osm_svincoli.json.gz, salto.")
        return None
    col = Collocatore(con, osm, da_tabelle=False)
    con.executescript(SCHEMA)

    def testo(pos):
        return ";".join(f"{k}:{round(v)}" for k, v in sorted(pos.items()))
    n_luoghi = n_incroci = 0
    for sigla, lst in sorted(col.aut.items()):
        for ia, _ in lst:
            if not col.carr.get(ia):
                continue
            tenuti = []
            for k, nome, pos, tipo, ref, lat, lon in col.luoghi_vicini(ia):
                pos = col.su_tutte(ia, pos, lat, lon)
                doppio = any(t[0] == k and t[3] == ref and all(abs(pos[c] - t[2][c]) < 1000 for c in pos if c in t[2])
                             and set(pos) & set(t[2]) for t in tenuti)
                if not doppio:
                    tenuti.append((k, nome, pos, ref, tipo))
            for k, nome, pos, ref, tipo in tenuti:
                con.execute("INSERT INTO traffico_luoghi (id_autostrada, chiave, nome, ref, tipo, posizioni) "
                            "VALUES (?,?,?,?,?,?)", (ia, k, nome, ref or None, tipo, testo(pos)))
            n_luoghi += len(tenuti)
    # incroci tra autostrade i cui tracciati si avvicinano (riquadri sovrapposti)
    riquadri = {}
    for ia, cgs in col.carr.items():
        pts = [p for cg in cgs for p in cg.p]
        riquadri[ia] = (min(p[0] for p in pts) - 0.02, max(p[0] for p in pts) + 0.02,
                        min(p[1] for p in pts) - 0.03, max(p[1] for p in pts) + 0.03)
    sigla_di = {ia: s for s, lst in col.aut.items() for ia, _ in lst}
    for ia in sorted(col.carr):
        for altra in sorted({sigla_di[j] for j in col.carr if sigla_di.get(j) != sigla_di.get(ia)}):
            r0 = riquadri[ia]
            if not any(r0[0] <= riquadri[j][1] and riquadri[j][0] <= r0[1] and r0[2] <= riquadri[j][3]
                       and riquadri[j][2] <= r0[3] for j, _ in col.aut[altra] if j in riquadri):
                continue
            for pos in col.incrocio(ia, altra):
                con.execute("INSERT INTO traffico_incroci (id_autostrada, sigla_altra, posizioni) VALUES (?,?,?)",
                            (ia, altra, testo(pos)))
                n_incroci += 1
    con.commit()
    msg = f"Traffico: {n_luoghi} svincoli, barriere e aree sulle carreggiate; {n_incroci} incroci tra autostrade."
    log(msg)
    return msg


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


def casi_di_prova(percorsi, uscita):
    """Segnalazioni vere dei campioni con il risultato atteso, per i test dell'app (FonteTrafficoCCISS)."""
    col = Collocatore()
    con = sqlite3.connect(DB)
    righe = {r[0]: r[1:] for r in con.execute("SELECT id, id_autostrada, id_casello_direzione, parte FROM geometria")}
    versione = json.load(open(os.path.join(ROOT, "data", "manifest.json")))["version"]
    casi, viste = [], set()
    for p in percorsi:
        for v in leggi_feed(p):
            if (v["titolo"], v["testo"]) in viste:
                continue
            viste.add((v["titolo"], v["testo"]))
            r = col.colloca(v)
            if r["esito"] == "strada non gestita" and not re.match(r"^(A\d|RA\d)", v["titolo"]):
                continue
            atteso = {"esito": r["esito"].split(":")[0], "tipo": r["tipo"], "inizio": r["inizio"], "fine": r["fine"],
                      "direzione": r["direzione"], "punti": r["punti"]}
            if r["esito"] == "ok":
                gids = r.get("carreggiate") or [r["carreggiata"]]
                atteso["carreggiate"] = [{"id_autostrada": righe[g][0], "id_casello_direzione": righe[g][1],
                                          "parte": righe[g][2]} for g in gids]
                atteso["verso"] = r["verso"]
                if "metri" in r:
                    atteso["metri"] = list(r["metri"])
                atteso["km"] = list(r["km"]) if r.get("km") else None
            casi.append({"titolo": v["titolo"], "testo": v["testo"], "atteso": atteso})
    with open(uscita, "w") as f:
        json.dump({"versione_database": versione, "nota": "metri lungo la carreggiata: tolleranza 300 m",
                   "casi": casi}, f, ensure_ascii=False, indent=1)
    print(f"{len(casi)} casi in {uscita}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--casi"]:            # python3 tools/traffico_cciss.py --casi uscita.json campioni/*.xml
        casi_di_prova(sys.argv[3:], sys.argv[2])
    elif sys.argv[1:2] == ["--costruisci"]:      # prova: python3 tools/traffico_cciss.py --costruisci copia.sqlite
        c = sqlite3.connect(sys.argv[2])
        costruisci(c)
    else:
        main(sys.argv[1:])
