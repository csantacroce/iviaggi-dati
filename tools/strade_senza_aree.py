#!/usr/bin/env python3
"""Tabella "strade_senza_aree" (19/12/2026): i tratti autostradali che non hanno un tracciato in "geometria".

La tabella geometria nasce dalle aree di servizio: un raccordo o un'autostrada senza aree (Diramazione per
Moncalieri, Raccordo Torino-Caselle, A33, A18, Pedemontana...) non ce l'ha, e l'app diceva "Non risulti in
autostrada" (Carlo, 19/12/2026, uscendo da Torino verso l'A21).

Qui si prendono da OpenStreetMap (source/osm_autostrade.json.gz) le carreggiate "motorway" lontane da ogni
tracciato della tabella geometria, si uniscono in tratti continui (un senso di marcia per riga) e per ognuno
si cerca dove porta: seguendo la rete in avanti (anche sugli svincoli) fino alla prima carreggiata con aree.
Se tutte le strade possibili portano nella stessa carreggiata (stessa autostrada e stesso senso), si salva
dove si entra; se si può andare in più autostrade (un bivio), niente: l'app mostra solo il nome della strada.

Colonne:
  sigla, nome        dalla via OSM più lunga del tratto (es. "A55", "Diramazione per Moncalieri")
  punti              polyline di Google (precisione 1e-5), semplificata a ~8 m, nel senso di marcia
  lunghezza_m
  dopo_autostrada, dopo_direzione, dopo_parte   la riga di geometria in cui si entra (o NULL)
  dopo_metri         metri lungo quella riga nel punto d'ingresso
  dopo_distanza_m    metri dalla fine del tratto al punto d'ingresso
  dopo_da_m          metri dall'inizio del tratto da cui la destinazione è certa (dopo l'ultimo svincolo
                     del tratto che porta in un'altra autostrada); prima l'app mostra solo il nome

Uso da solo (prova):  python3 tools/strade_senza_aree.py copia.sqlite
"""
import heapq
import math
import os
import sqlite3
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from osm import decodifica, codifica, leggi_cache, CACHE  # noqa: E402
from geometria import Rete, dist, rotta, svolta, rdp  # noqa: E402

CELLA_FINE = 0.0003      # ~33 m in latitudine: griglia dei tracciati esistenti
PASSO = 12.0             # m tra i punti campionati sui tracciati esistenti
COPERTO_M = 45.0         # un tratto OSM è "coperto" se a meno di 45 m c'è un tracciato con la stessa direzione
COPERTO_GRADI = 45.0
MINIMO_M = 500.0         # tratti più corti: pezzi agli svincoli, non servono
LIMITE_AVANTI = 40000.0  # m di ricerca in avanti per trovare dove porta la strada
TOLL_RDP = 8.0

SCHEMA = """CREATE TABLE strade_senza_aree (
  id INTEGER PRIMARY KEY,
  sigla TEXT,
  nome TEXT,
  punti TEXT NOT NULL,
  lunghezza_m INTEGER NOT NULL,
  dopo_autostrada INTEGER,
  dopo_direzione INTEGER,
  dopo_parte INTEGER,
  dopo_metri INTEGER,
  dopo_distanza_m INTEGER,
  dopo_da_m INTEGER          -- la destinazione è certa solo da qui (metri dall'inizio del tratto): prima
                             -- c'è uno svincolo verso un'altra autostrada
);"""


def metri_cumulati(pts):
    """Come l'app (MotorePosizione.tratto): kx col coseno della latitudine media di ogni segmento."""
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        kx = 111_320.0 * math.cos((a[0] + b[0]) / 2 * math.pi / 180)
        cum.append(cum[-1] + math.hypot((b[1] - a[1]) * kx, (b[0] - a[0]) * 110_540.0))
    return cum


class Copertura:
    """Punti dei tracciati di geometria su una griglia fine: (chiave della riga, metri, rotta)."""

    def __init__(self, con):
        self.celle = defaultdict(list)
        self.righe = []
        self.aree = []          # per riga: metri delle aree, in ordine
        for a, d, parte, punti, aree in con.execute(
                "SELECT id_autostrada, id_casello_direzione, parte, punti, aree FROM geometria"):
            pts = decodifica(punti, 5)
            cum = metri_cumulati(pts)
            k = len(self.righe)
            self.righe.append((a, d, parte))
            self.aree.append(sorted(float(x.split(":")[1]) for x in (aree or "").split(";") if ":" in x))
            for i in range(len(pts) - 1):
                p, q = pts[i], pts[i + 1]
                L = cum[i + 1] - cum[i]
                if L <= 0:
                    continue
                r = int(round(rotta(p, q)))
                n = max(1, int(L / PASSO))
                for s in range(n + 1):
                    t = s / n
                    la, lo = p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])
                    self.celle[(int(la / CELLA_FINE), int(lo / CELLA_FINE))].append(
                        (k, cum[i] + t * L, r, la, lo))

    def trova(self, p, r):
        """Il punto di tracciato più vicino entro COPERTO_M con direzione compatibile, o None."""
        ci, cj = int(p[0] / CELLA_FINE), int(p[1] / CELLA_FINE)
        best = None
        for i in (ci - 1, ci, ci + 1):
            for j in (cj - 2, cj - 1, cj, cj + 1, cj + 2):
                for k, m, rr, la, lo in self.celle.get((i, j), ()):
                    if svolta(rr, r) > COPERTO_GRADI:
                        continue
                    d = dist(p, (la, lo))
                    if d <= COPERTO_M and (best is None or d < best[0]):
                        best = (d, k, m)
        return best


def costruisci(con, log=print):
    con.execute("DROP TABLE IF EXISTS strade_senza_aree")
    if not os.path.exists(CACHE):
        log("Strade senza aree: manca source/osm_autostrade.json.gz, salto.")
        return None
    if not con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'geometria'").fetchone()[0]:
        log("Strade senza aree: manca la tabella geometria, salto.")
        return None
    cache = leggi_cache()
    rete = Rete(cache["vie"])
    cop = Copertura(con)

    # 1. archi "motorway" (non svincoli) scoperti
    scoperti = {}                      # (u, v) -> via
    coperto = {}                       # (u, v) -> (chiave riga, metri) per gli archi coperti (servono al punto 4)
    for u, lst in rete.out.items():
        for v, L, w in lst:
            a, b = rete.pt[u], rete.pt[v]
            mezzo = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            t = cop.trova(mezzo, rotta(a, b))
            if t:
                coperto[(u, v)] = (t[1], t[2])
            elif rete.vie[w]["hw"] == "motorway":
                scoperti[(u, v)] = w

    # 2. catene: si segue l'arco scoperto successivo finché ce n'è uno solo (o uno con la stessa sigla)
    succ = defaultdict(list)
    pred = defaultdict(list)
    for (u, v), w in scoperti.items():
        succ[u].append((v, w))
        pred[v].append((u, w))
    usati = set()
    catene = []

    def segui(u0, v0, w0):
        nodi, vie = [u0, v0], [w0]
        usati.add((u0, v0))
        cur = v0
        while True:
            dopo = [(x, w) for x, w in succ.get(cur, ()) if (cur, x) not in usati]
            if not dopo:
                break
            if len(dopo) > 1:
                stessi = [(x, w) for x, w in dopo if rete.vie[w]["ref"] == rete.vie[vie[-1]]["ref"]]
                if len(stessi) != 1:
                    break
                dopo = stessi
            x, w = dopo[0]
            if svolta(rotta(rete.pt[nodi[-2]], rete.pt[cur]), rotta(rete.pt[cur], rete.pt[x])) > 60:
                break
            usati.add((cur, x))
            nodi.append(x)
            vie.append(w)
            cur = x
        return nodi, vie

    # prima dai nodi d'inizio (nessun arco scoperto in ingresso o più d'uno), poi gli anelli rimasti
    inizi = [(u, v, w) for (u, v), w in scoperti.items() if len(pred.get(u, ())) != 1]
    for u, v, w in inizi + [(u, v, w) for (u, v), w in scoperti.items()]:
        if (u, v) in usati:
            continue
        catene.append(segui(u, v, w))

    # 3. tratti lunghi abbastanza, semplificati
    n_tratti = n_dopo = 0
    con.executescript(SCHEMA)
    tot_m = 0.0
    for nodi, vie in catene:
        pts = [rete.pt[n] for n in nodi]
        L = sum(dist(a, b) for a, b in zip(pts, pts[1:]))
        if L < MINIMO_M:
            continue
        peso = Counter()
        for (a, b), w in zip(zip(nodi, nodi[1:]), vie):
            peso[w] += dist(rete.pt[a], rete.pt[b])
        wmax = peso.most_common(1)[0][0]
        via = rete.vie[wmax]
        sigla_osm = next((v for v in cache_vie_ref(cache, via["id"])), "")
        tieni = rdp(pts, TOLL_RDP, [])
        pts_s = [pts[i] for i in tieni]

        # 4. dove porta: Dijkstra in avanti dalla fine del tratto su tutta la rete (svincoli compresi).
        #    Entrati in una carreggiata con tracciato si continua a seguirla fino alla sua prima area: se prima
        #    di quell'area uno svincolo porta in un'altra autostrada (es. la Diramazione per Moncalieri entra
        #    nell'A6 ma subito dopo si può prendere la Tangenziale), la prossima area non è certa.
        arrivi = destinazioni(rete, cop, coperto, nodi[-1])
        dopo = (None,) * 6
        if len(arrivi) == 1:
            (k, (dd, riga, metri)), = arrivi.items()
            a_, d_, p_ = cop.righe[riga]
            # svincoli lungo il tratto: se uno porta in un'altra autostrada, la destinazione è certa solo dopo
            cum = [0.0]
            for a, b in zip(nodi, nodi[1:]):
                cum.append(cum[-1] + dist(rete.pt[a], rete.pt[b]))
            da = 0.0
            for i in range(len(nodi) - 1):
                for y, Lxy, w in rete.out.get(nodi[i], ()):
                    if y == nodi[i + 1]:
                        continue
                    altre = destinazioni(rete, cop, coperto, y)
                    if any(kk != k for kk in altre):
                        da = cum[i] + 100
                        break
            dopo = (a_, d_, p_, int(round(metri)), int(round(dd)), int(round(min(da, L))))
            n_dopo += 1
        con.execute("INSERT INTO strade_senza_aree (sigla, nome, punti, lunghezza_m, dopo_autostrada, dopo_direzione,"
                    " dopo_parte, dopo_metri, dopo_distanza_m, dopo_da_m) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (sigla_osm or None, via["name"] or None, codifica(pts_s, 5), int(round(L))) + dopo)
        n_tratti += 1
        tot_m += L
    con.commit()
    msg = (f"Strade senza aree: {n_tratti} tratti, {tot_m / 1000:.0f} km di carreggiate; "
           f"{n_dopo} portano in una sola autostrada con aree.")
    log(msg)
    return msg


def destinazioni(rete, cop, coperto, partenza):
    """Carreggiate con tracciato raggiungibili in avanti dal nodo "partenza":
    {(autostrada, direzione): (distanza, riga, metri d'ingresso)}."""
    arrivi = {}                       # (autostrada, direzione) -> (distanza, chiave riga, metri)
    dmin = {(partenza, None): 0.0}
    coda = [(0.0, partenza, None, 0.0)]   # distanza, nodo, riga in cui si è entrati, metri d'ingresso
    while coda:
        d0, x, riga0, m0 = heapq.heappop(coda)
        if d0 > dmin.get((x, riga0), math.inf) or d0 > LIMITE_AVANTI:
            continue
        for y, Lxy, w in rete.out.get(x, ()):
            c = coperto.get((x, y))
            riga, m_in = riga0, m0
            if c:
                k = cop.righe[c[0]][:2]
                if riga0 is None or cop.righe[riga0][:2] != k:
                    if k not in arrivi or d0 < arrivi[k][0]:
                        arrivi[k] = (d0, c[0], c[1])
                    riga, m_in = c[0], c[1]
                elif c[0] == riga0:
                    prossima = next((m for m in cop.aree[riga0] if m > m0 + 50), None)
                    if prossima is not None and c[1] >= prossima:
                        continue          # raggiunta la prima area: oltre non conta
            nd = d0 + Lxy
            if nd < dmin.get((y, riga), math.inf):
                dmin[(y, riga)] = nd
                heapq.heappush(coda, (nd, y, riga, m_in))
    return arrivi


_REF = {}


def cache_vie_ref(cache, vid):
    """La sigla OSM originale della via (Rete la normalizza in un insieme)."""
    if not _REF:
        for v in cache["vie"]:
            _REF[v[0]] = v[2]
    r = _REF.get(vid) or ""
    return [r] if r else []


if __name__ == "__main__":
    c = sqlite3.connect(sys.argv[1])
    costruisci(c)
