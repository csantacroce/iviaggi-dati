#!/usr/bin/env python3
"""Sorveglianza dei modelli d'auto nuovi o mancanti (5/12/2026, richiesta di Carlo).

Due controlli, che scrivono in novita_modelli.md una riga per ogni modello da segnalare, con una firma
stabile ("modello: <firma>"): il flusso di GitHub apre una segnalazione (etichetta "novita-dati") e, grazie
alla firma, non segnala mai due volte lo stesso modello (GIA_SEGNALATI = testo delle segnalazioni già aperte).

1. Modelli NUOVI nel catalogo: il catalogo si aggiorna da solo ogni 30 giorni (ADEME ed EEA, tools/veicoli.py).
   Ogni modello che non è in source/modelli_noti.json (elenco di partenza del 5/12/2026) viene segnalato:
   va scelta a mano la sua foto (provini: tools/candidati_foto.py, ramo "provini").
2. Modelli MOLTO VENDUTI IN ITALIA che mancano nel catalogo: classifica "Top 50 modelli" pubblicata ogni mese
   da UNRAE (https://www.unrae.it/dati-statistici/immatricolazioni, robots.txt senza divieti). Si legge solo
   la colonna dei mesi da inizio anno e si confrontano i nomi; nella segnalazione vanno solo marca, modello
   e posizione in classifica (non i numeri di UNRAE, che sono "tutti i diritti riservati").
   Si controlla nei giorni 5 e 20 del mese (UNRAE pubblica nei primi giorni) o quando si prova.

Non fa mai fallire la pubblicazione: se UNRAE non risponde scrive solo un avviso nel log.

Uso:  python3 tools/novita_modelli.py                      (controllo vero)
      MODELLI_PROVA=1 python3 tools/novita_modelli.py      (prova: controlla UNRAE subito e segnala anche
                                                            un modello già presente, per provare la segnalazione)
"""
import datetime as dt
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import unicodedata
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DB = os.path.join(ROOT, "data", "iviaggi_database.sqlite")
NOTI = os.path.join(ROOT, "source", "modelli_noti.json")
USCITA = os.path.join(ROOT, "novita_modelli.md")
ELENCO_UNRAE = "https://www.unrae.it/dati-statistici/immatricolazioni"
PROVA = os.environ.get("MODELLI_PROVA") == "1"
UA = {"User-Agent": "iVIAGGI-controllo/1.0 (+https://github.com/csantacroce/iviaggi-dati)"}

# Nomi di UNRAE diversi da quelli del catalogo (marca e modello già normalizzati)
MARCHE = {"mercedes": "mercedesbenz", "lynkco": "lynkco", "kgm": "kgmobility", "ssangyong": "kgmobility"}
MODELLI = {("mini", "mini"): "cooper", ("mg", "mg3"): "mg3", ("mg", "mg4"): "mg4"}


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", s)


def firma(testo):
    return hashlib.sha256(testo.encode()).hexdigest()[:12]


# Nelle prove la firma ha un altro nome, così una segnalazione di prova (chiusa subito) non impedisce
# la segnalazione vera dello stesso modello ai giri successivi.
ETICHETTA = "prova-modello" if PROVA else "modello"


def leggi(url, binario=False):
    url = urllib.parse.quote(url, safe=":/?=&%")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        dati = r.read()
    return dati if binario else dati.decode("utf-8", "replace")


def catalogo():
    con = sqlite3.connect(DB)
    try:
        return sorted(con.execute("SELECT DISTINCT marca, modello FROM veicoli").fetchall())
    finally:
        con.close()


def modelli_nuovi(modelli, gia):
    noti = set(json.load(open(NOTI, encoding="utf-8"))) if os.path.exists(NOTI) else None
    if noti is None:   # primo giro: si fissa l'elenco di partenza, niente da segnalare
        json.dump([f"{m}|{n}" for m, n in modelli], open(NOTI, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
        print("Elenco dei modelli noti creato:", len(modelli))
        return []
    righe = []
    nuovi = [(m, n) for m, n in modelli if f"{m}|{n}" not in noti]
    if PROVA and modelli:
        nuovi.append(modelli[0])
    for m, n in nuovi:
        f = firma(f"nuovo|{m}|{n}")
        if f"{ETICHETTA}: {f}" in gia:
            continue
        righe.append(f"- **{m} {n}**: nuovo nel catalogo, va scelta la foto <!-- {ETICHETTA}: {f} -->")
    print(f"Modelli nuovi nel catalogo: {len(nuovi)}, da segnalare {len(righe)}")
    return righe


def top50_unrae():
    """(mese, [(posizione, MARCA MODELLO)]) dalla Top 50 più recente, colonna da inizio anno."""
    pagina = leggi(ELENCO_UNRAE)
    m = re.search(r'href="([^"]*immatricolazioni/\d+/[^"]*top-50-modelli[^"]*)"', pagina)
    if not m:
        raise RuntimeError("link alla Top 50 non trovato")
    scheda = leggi(urllib.parse.urljoin(ELENCO_UNRAE, m.group(1)))
    p = re.search(r'href="([^"]*/files/[^"]*Top[^"]*50[^"]*\.pdf)"', scheda, re.I)
    if not p:
        raise RuntimeError("PDF della Top 50 non trovato")
    from pypdf import PdfReader
    testo = "\n".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(leggi(urllib.parse.urljoin(ELENCO_UNRAE, p.group(1)), True))).pages)
    mese = re.search(r"TOP 50\s*-\s*([A-Za-z]+ \d{4})", testo)
    righe = []
    for riga in testo.splitlines():
        # stessa posizione a sinistra (mese) e a destra (da inizio anno): il riferimento \1 separa i due blocchi
        # anche quando il modello di sinistra finisce con un numero (BMW SERIE 1 427 50 HYUNDAI I20 6.519)
        r = re.match(r"^\s*(\d+)\s+(.+)\s+[\d.]+\s+\1\s+(.+?)\s+[\d.]+\s*$", riga)
        if r:
            righe.append((int(r.group(1)), r.group(3).strip()))
    return (mese.group(1) if mese else "?"), righe


def mancanti_unrae(modelli, gia):
    oggi = dt.date.today()
    if not PROVA and oggi.day not in (5, 20):
        print("UNRAE: si controlla il 5 e il 20 del mese")
        return []
    try:
        mese, classifica = top50_unrae()
    except Exception as e:
        print(f"Avviso: Top 50 UNRAE non letta ({e}). Riprovo al prossimo controllo.")
        return []
    marche = {norm(m): m for m, _ in modelli}
    per_marca = {}
    for m, n in modelli:
        per_marca.setdefault(norm(m), []).append(norm(n))
    righe = []
    for pos, nome in classifica:
        parole = nome.split()
        marca = None
        for k in range(min(3, len(parole) - 1), 0, -1):     # la marca può avere più parole (ALFA ROMEO)
            cand = MARCHE.get(norm(" ".join(parole[:k])), norm(" ".join(parole[:k])))
            if cand in marche:
                marca, modello = cand, norm(" ".join(parole[k:]))
                break
        if marca is None:
            mancante = nome
        else:
            modello = MODELLI.get((marca, modello), modello)

            def forme(x):   # col nome della marca davanti e senza (MG ZS / ZS, MG 3 / 3)
                return {x, x[len(marca):]} - {""} if x.startswith(marca) else {x}
            ok = any(c == u or c.startswith(u) or u.startswith(c)
                     for x in per_marca.get(marca, []) for c in forme(x) for u in forme(modello))
            if ok:
                continue
            mancante = nome
        f = firma(f"unrae|{norm(mancante)}")
        if f"{ETICHETTA}: {f}" in gia:
            continue
        righe.append(f"- **{mancante.title()}**: {pos}° tra le più vendute in Italia da inizio anno "
                     f"(UNRAE, Top 50 {mese}), non è nel catalogo <!-- {ETICHETTA}: {f} -->")
    print(f"UNRAE Top 50 {mese}: {len(classifica)} modelli letti, da segnalare {len(righe)}")
    return righe


def main():
    gia = ""
    if os.environ.get("GIA_SEGNALATI") and os.path.exists(os.environ["GIA_SEGNALATI"]):
        gia = open(os.environ["GIA_SEGNALATI"], encoding="utf-8").read()
    modelli = catalogo()
    righe = modelli_nuovi(modelli, gia) + mancanti_unrae(modelli, gia)
    with open(USCITA, "w", encoding="utf-8") as f:
        f.write("\n".join(righe))
    nuovi = [re.search(r"\*\*(.+?)\*\*: nuovo", r).group(1) for r in righe if ": nuovo nel catalogo" in r]
    with open(os.path.join(ROOT, "novita_modelli_filtri.txt"), "w", encoding="utf-8") as f:
        f.write(";".join(f"{m}|{n}" for m, n in modelli if f"{m} {n}" in nuovi))
    for r in righe:
        print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
