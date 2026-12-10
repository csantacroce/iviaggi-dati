#!/usr/bin/env python3
"""Provini per scegliere a mano le foto dei modelli (5/12/2026, Carlo: opzione A).

Per ogni modello del registro (source/foto_modelli.json) cerca su Wikimedia Commons le foto libere più recenti
(serie attuale) e prepara dei provini: una riga per modello con la foto pubblicata oggi (colonna 0) e fino a
6 candidate numerate. Le foto si scelgono guardando i provini e si scrivono in source/foto_scelte.json
("Marca|Modello": "File:…"); poi foto_modelli.py le scarica con lo sfondo originale.

Uscita in provini/ (non pubblicata): provino_NN.jpg e candidati.json. Uso:
  python tools/candidati_foto.py               tutti i modelli
  python tools/candidati_foto.py "Jeep" "Fiat|Panda"   solo le marche o i modelli indicati
"""
import io
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import foto_modelli as fm  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

ROOT = fm.ROOT
USCITA = os.path.join(ROOT, "provini")
TW, TH = 300, 188           # miniature 16:10
ETI = 210                   # colonna con il nome del modello
PER_PROVINO = 8
CANDIDATE = 6


def cerca(testo, limite=50):
    url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=6"
           f"&gsrlimit={limite}&gsrsearch=" + urllib.parse.quote(testo)
           + "&prop=imageinfo&iiprop=url|extmetadata|mime|size&iiurlwidth=480"
           + "&iiextmetadatafilter=LicenseShortName|LicenseUrl|Artist|DateTimeOriginal|NonFree")
    try:
        r = fm.leggi(url)
    except Exception as e:
        print("  ricerca non riuscita:", testo, e)
        return []
    uscita = []
    for p in r.get("query", {}).get("pages", {}).values():
        if not p.get("imageinfo"):
            continue
        info = p["imageinfo"][0]
        titolo = p.get("title", "")[5:]
        meta = info.get("extmetadata", {})
        lic = (meta.get("LicenseShortName", {}).get("value") or "").strip()
        w, h = info.get("width", 0), info.get("height", 1)
        if (info.get("mime") not in ("image/jpeg", "image/png") or meta.get("NonFree", {}).get("value")
                or not fm.LIBERE.match(lic) or w < 1200 or not 1.3 <= w / h <= 2.0
                or fm.SCARTA.search(titolo) or fm.NON_DI_SERIE.search(titolo)):
            continue
        uscita.append({"file_commons": "File:" + titolo, "licenza": lic, "larghezza": w,
                       "anno_scatto": fm.anno(meta, ""), "miniatura": info.get("thumburl") or info.get("url")})
    return uscita


def cerca_openverse(testo, limite=20):
    """10/12/2026: anche fuori da Commons (Flickr e altri archivi) con Openverse, solo licenze che permettono
    l'uso commerciale e il ritaglio."""
    url = (fm.OPENVERSE + "?q=" + urllib.parse.quote(testo) + "&license_type=commercial,modification"
           f"&page_size={limite}&mature=false")
    try:
        r = fm.leggi(url)
    except Exception as e:
        print("  Openverse non riuscito:", testo, e)
        return []
    uscita = []
    for x in r.get("results", []):
        titolo = x.get("title") or ""
        w, h = x.get("width") or 0, x.get("height") or 1
        if (x.get("source") == "wikimedia" or (w and w < 1000) or (w and not 1.2 <= w / h <= 2.2)
                or fm.SCARTA.search(titolo) or fm.NON_DI_SERIE.search(titolo)):
            continue
        lic = fm.NOMI_LICENZE_OV.get((x.get("license") or "").lower())
        if not lic:
            continue
        uscita.append({"file_commons": "openverse:" + x["id"], "licenza": lic + " " + (x.get("license_version") or ""),
                       "larghezza": w, "anno_scatto": None, "titolo": titolo, "archivio": x.get("source"),
                       "pagina": x.get("foreign_landing_url"), "miniatura": x.get("thumbnail") or x.get("url")})
    return uscita


def candidate(marca, modello, anno_catalogo):
    nomi = fm.nomi_da_cercare(marca, modello)
    viste, tutte = set(), []
    for nome in nomi[:2]:
        for testo in (f'intitle:"{nome}" filetype:bitmap',
                      f'intitle:"{nome}" {anno_catalogo} filetype:bitmap',
                      f'intitle:"{nome}" {anno_catalogo - 1} filetype:bitmap'):
            for c in cerca(testo):
                if c["file_commons"] in viste or fm.norm(nome) not in fm.norm(c["file_commons"]):
                    continue
                viste.add(c["file_commons"])
                tutte.append(c)
            time.sleep(0.3)
        if len(tutte) >= CANDIDATE:
            break

    def punti(c):
        t = c["file_commons"] + " " + (c.get("titolo") or "")
        r = re.search(r"\b(20[12]\d)\b", t)
        anno_auto = int(r.group(1)) if r else (c["anno_scatto"] or 2010) - 4
        return (anno_auto + (2 if fm.FRONTE.search(t) else 0) + (1 if c["larghezza"] >= 2500 else 0))
    tutte.sort(key=lambda c: -punti(c))
    tutte = tutte[:CANDIDATE]
    if len(tutte) < CANDIDATE:       # poche foto su Commons: si cerca anche fuori (Openverse)
        nome = nomi[0]
        for testo in (f"{nome} {anno_catalogo}", nome):
            for c in cerca_openverse(testo):
                if c["file_commons"] in viste or fm.norm(nome.split()[-1]) not in fm.norm(c["titolo"]):
                    continue
                viste.add(c["file_commons"])
                tutte.append(c)
            time.sleep(1)
            if len(tutte) >= CANDIDATE:
                break
    return tutte[:CANDIDATE]


def miniatura(url_o_file):
    try:
        if url_o_file.startswith("http"):
            im = Image.open(io.BytesIO(fm.leggi(url_o_file, binario=True))).convert("RGB")
        else:
            im = Image.open(url_o_file).convert("RGB")
    except Exception:
        return None
    r = max(TW / im.width, TH / im.height)
    im = im.resize((max(TW, int(im.width * r)), max(TH, int(im.height * r))), Image.LANCZOS)
    x, y = (im.width - TW) // 2, (im.height - TH) // 2
    return im.crop((x, y, x + TW, y + TH))


def main(filtri):
    os.makedirs(USCITA, exist_ok=True)
    registro = json.load(open(fm.REGISTRO, encoding="utf-8"))
    chiavi = sorted(registro)
    if filtri:
        # "Marca|Modello@anno" per un modello che non è ancora nel registro (nuovo nel catalogo)
        for f in filtri:
            if "|" in f:
                k, _, anno = f.partition("@")
                if k not in registro:
                    registro[k] = {"anno": int(anno) if anno.isdigit() else 2025}
                    chiavi.append(k)
        nomi = [f.partition("@")[0] for f in filtri]
        chiavi = [k for k in chiavi if any(k == f or k.split("|")[0] == f for f in nomi)]
        if any(f == "senza-foto" for f in filtri):
            chiavi = list(dict.fromkeys(chiavi + [k for k in sorted(registro) if not registro[k].get("file")]))
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 17)
        piccolo = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 13)
    except Exception:
        font = piccolo = ImageFont.load_default()
    risultati = {}
    righe = []
    for k in chiavi:
        marca, modello = k.split("|", 1)
        voce = registro[k]
        anno_cat = int(voce.get("anno") or 2025)
        cand = candidate(marca, modello, anno_cat)
        risultati[k] = {"anno": anno_cat, "attuale": voce.get("file_commons"), "candidate": cand}
        print(f"{k}: {len(cand)} candidate")
        righe.append((k, voce, cand))
    json.dump(risultati, open(os.path.join(USCITA, "candidati.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    for n in range(0, len(righe), PER_PROVINO):
        gruppo = righe[n:n + PER_PROVINO]
        W = ETI + (CANDIDATE + 1) * (TW + 8)
        H = len(gruppo) * (TH + 10) + 10
        foglio = Image.new("RGB", (W, H), (24, 24, 26))
        d = ImageDraw.Draw(foglio)
        for i, (k, voce, cand) in enumerate(gruppo):
            y = 10 + i * (TH + 10)
            marca, modello = k.split("|", 1)
            d.text((10, y + 10), marca, font=font, fill=(235, 235, 230))
            d.text((10, y + 34), modello, font=font, fill=(235, 235, 230))
            d.text((10, y + 62), f"catalogo {voce.get('anno', '')}", font=piccolo, fill=(170, 170, 170))
            d.text((10, y + 80), f"#{n + i:03d}", font=piccolo, fill=(170, 170, 170))
            att = os.path.join(fm.CARTELLA, voce["file"]) if voce.get("file") else None
            celle = [("0", att)] + [(str(j + 1), c["miniatura"]) for j, c in enumerate(cand)]
            for j, (eti, sorgente) in enumerate(celle):
                x = ETI + j * (TW + 8)
                im = miniatura(sorgente) if sorgente and (sorgente.startswith("http") or os.path.exists(sorgente)) else None
                if im:
                    foglio.paste(im, (x, y))
                else:
                    d.rectangle((x, y, x + TW, y + TH), outline=(80, 80, 80))
                d.rectangle((x, y, x + 30, y + 26), fill=(0, 0, 0) if j else (120, 20, 20))
                d.text((x + 9, y + 4), eti, font=font, fill=(255, 255, 255))
                if j:
                    c = cand[j - 1]
                    t = (c.get("archivio", "") + ": " + c["titolo"]) if c["file_commons"].startswith("openverse:") else c["file_commons"][5:]
                    d.rectangle((x, y + TH - 18, x + TW, y + TH), fill=(0, 0, 0))
                    d.text((x + 4, y + TH - 17), t[:44], font=piccolo, fill=(220, 220, 220))
                time.sleep(0.1)
        foglio.save(os.path.join(USCITA, f"provino_{n // PER_PROVINO:02d}.jpg"), quality=82)
    print("Provini:", (len(righe) + PER_PROVINO - 1) // PER_PROVINO)


if __name__ == "__main__":
    main(sys.argv[1:])
