#!/usr/bin/env python3
"""Foto dei modelli per l'elenco Modello delle Impostazioni veicolo (20/11/2026, richiesta di Carlo).

Fonte: Wikimedia Commons, solo file con licenza libera (CC0, pubblico dominio, CC BY, CC BY-SA).
Per ogni marca e modello del catalogo (tabella veicoli) si cerca la pagina di Wikipedia (prima italiana, poi
inglese) e se ne prende l'immagine principale; poi si chiede a Commons licenza e autore. Le foto non libere
(es. "fair use" caricate solo su Wikipedia) o senza licenza leggibile si scartano: il modello resta senza foto.

- Foto in site/foto_modelli/<marca>__<modello>.<ext> (larghezza 480 px), pubblicate con il sito su GitHub Pages:
  l'app le scarica quando apre l'elenco e le tiene in memoria sul telefono.
- Registro in source/foto_modelli.json (pagina, file Commons, autore, licenza, data). Le pagine dei crediti
  (site/foto_modelli/crediti.html) si rigenerano a ogni giro: la licenza CC BY-SA chiede di citare l'autore.
- Si cercano solo i modelli nuovi; quelli senza foto si riprovano dopo 30 giorni. Con il file
  source/aggiorna_foto si riprova tutto.
- Nella tabella veicoli la colonna "foto" dice all'app quale file c'è (NULL = nessuna foto).
"""
import datetime as dt
import html
import io
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CARTELLA = os.path.join(ROOT, "site", "foto_modelli")
REGISTRO = os.path.join(ROOT, "source", "foto_modelli.json")
TRIGGER = os.path.join(ROOT, "source", "aggiorna_foto")
GIORNI_RIPROVA = 30
LARGHEZZA = 1280        # originale scaricato da Commons (per un ritaglio pulito); la foto pubblicata è 480x300
# Scelte a mano (5/12/2026, Carlo: opzione A): foto della serie attuale scelte guardando i provini
# (tools/candidati_foto.py), in source/foto_scelte.json: "Marca|Modello": "File:Nome del file su Commons".
# Si pubblicano con lo SFONDO ORIGINALE (niente studio), ritagliate 16:10 a 960x600, con un nome di file nuovo
# a ogni cambio di foto (l'app tiene in memoria le foto per nome).
SCELTE_FILE = os.path.join(ROOT, "source", "foto_scelte.json")
SCELTE = json.load(open(SCELTE_FILE, encoding="utf-8")) if os.path.exists(SCELTE_FILE) else {}
STILE_SCELTA = "originale-960"
AGENTE = "iVIAGGI-dati/1.0 (https://github.com/csantacroce/iviaggi-dati; app iVIAGGI Autostrade Italiane)"
LIBERE = re.compile(r"^(cc0|public domain|pd|cc[ -]by(-sa)?([ -]\d(\.\d)?)?.*)$", re.I)


def slug(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return "_".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def norm(t):
    return " ".join(slug(t).split("_"))


def leggi(url, binario=False):
    req = urllib.request.Request(url, headers={"User-Agent": AGENTE, "Accept": "*/*" if binario else "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        dati = r.read()
    time.sleep(0.25)   # gentile con i server di Wikimedia
    return dati if binario else json.loads(dati)


def titoli(marca, modello):
    """Titoli da provare: "Toyota Yaris Cross"; per l'inglese anche "BMW 4 Series", "Mercedes-Benz A-Class"."""
    base = f"{marca} {modello}"
    it = [base]
    en = [base]
    m = re.match(r"^Serie (\w+)$", modello, re.I)
    if m:
        en.insert(0, f"{marca} {m.group(1)} Series")
    m = re.match(r"^Classe (\w+)$", modello, re.I)
    if m:
        en.insert(0, f"{marca} {m.group(1)}-Class")
    return [("en", t) for t in en] + [("it", t) for t in it]


def pagina(lingua, titolo, marca):
    """Riassunto della pagina (REST di Wikipedia); None se non c'è, è una disambigua o non parla della marca."""
    url = f"https://{lingua}.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(titolo.replace(" ", "_"))
    try:
        p = leggi(url)
    except urllib.error.HTTPError:
        return None
    if p.get("type") != "standard" or not p.get("originalimage"):
        return None
    testo = norm(p.get("title", "") + " " + p.get("description", "") + " " + p.get("extract", "")[:300])
    if norm(marca).split()[0] not in testo:
        return None
    return p


def cerca(lingua, testo, marca):
    """Ricerca libera (opensearch) quando il titolo esatto non esiste."""
    url = (f"https://{lingua}.wikipedia.org/w/api.php?action=opensearch&format=json&limit=3&namespace=0&search="
           + urllib.parse.quote(testo))
    try:
        r = leggi(url)
    except Exception:
        return None
    for t in (r[1] if len(r) > 1 else []):
        p = pagina(lingua, t, marca)
        if p:
            return p
    return None


def licenza_commons(nome_file, larghezza=None):
    """Licenza, autore e miniatura da Commons; None se il file non è su Commons o non è libero."""
    url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&prop=imageinfo"
           f"&iiprop=url|extmetadata|mime&iiurlwidth={larghezza or LARGHEZZA}&titles=" + urllib.parse.quote("File:" + nome_file))
    r = leggi(url)
    for p in r.get("query", {}).get("pages", {}).values():
        if "missing" in p or not p.get("imageinfo"):
            return None
        info = p["imageinfo"][0]
        meta = info.get("extmetadata", {})
        if info.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
            return None
        lic = (meta.get("LicenseShortName", {}).get("value") or "").strip()
        if meta.get("NonFree", {}).get("value") or not LIBERE.match(lic):
            return None
        autore = re.sub(r"<[^>]+>", "", html.unescape(meta.get("Artist", {}).get("value") or "")).strip()
        return {"licenza": lic, "url_licenza": meta.get("LicenseUrl", {}).get("value"), "autore": autore or "sconosciuto",
                "file_commons": "File:" + nome_file, "pagina_commons": info.get("descriptionurl"),
                "miniatura": info.get("thumburl") or info.get("url"), "mime": info.get("mime")}
    return None


OPENVERSE = "https://api.openverse.org/v1/images/"
NOMI_LICENZE_OV = {"by": "CC BY", "by-sa": "CC BY-SA", "cc0": "CC0", "pdm": "Public domain"}


def licenza_openverse(ident):
    """10/12/2026: foto trovate con Openverse (Flickr e altri archivi con licenze Creative Commons), stessi campi
    di licenza_commons. Solo licenze che permettono l'uso commerciale e le modifiche (il ritaglio)."""
    try:
        r = leggi(OPENVERSE + urllib.parse.quote(ident) + "/")
    except Exception:
        return None
    lic = NOMI_LICENZE_OV.get((r.get("license") or "").lower())
    if not lic or not r.get("url"):
        return None
    if r.get("license_version") and lic.startswith("CC BY"):
        lic += " " + r["license_version"]
    return {"licenza": lic, "url_licenza": r.get("license_url"), "autore": r.get("creator") or "sconosciuto",
            "file_commons": "openverse:" + ident, "pagina_commons": r.get("foreign_landing_url") or r.get("url"),
            "miniatura": r["url"], "mime": "image/jpeg", "titolo": r.get("title"), "archivio": r.get("source")}


def licenza_scelta(scelta, larghezza=None):
    """Foto scelta a mano: un file di Commons ("File:…") o una foto di Openverse ("openverse:<id>")."""
    if scelta.startswith("openverse:"):
        return licenza_openverse(scelta.split(":", 1)[1])
    return licenza_commons(scelta.replace("File:", ""), larghezza=larghezza)


def nome_da_url(url):
    """https://upload.wikimedia.org/wikipedia/commons/a/ab/Nome.jpg → Nome.jpg (anche dalle miniature)."""
    parti = urllib.parse.unquote(urllib.parse.urlparse(url).path).split("/")
    if "thumb" in parti:
        return parti[parti.index("thumb") + 3]
    return parti[-1]


# Nomi da cercare su Commons quando quello del catalogo non basta (gruppi ADEME, nomi francesi).
NOMI_COMMONS = {
    "Mini|Mini": "Mini Cooper", "BMW|Serie X": "BMW X3", "BMW|Serie Z": "BMW Z4", "MG|MG ZS": "MG ZS EV",
    "Mercedes-Benz|Classe Eqa": "Mercedes-Benz EQA", "Mercedes-Benz|Classe Eqb": "Mercedes-Benz EQB",
    "Hyundai|I 10": "Hyundai i10", "Hyundai|I 30": "Hyundai i30", "Nissan|LEAF 40kWh": "Nissan Leaf",
    "Nissan|LEAF 62kWh": "Nissan Leaf", "Honda|Honda E": "Honda e", "Audi|A3 40 Tfsie": "Audi A3 Sportback",
    "Audi|A3 45 Tfsie": "Audi A3 Sportback", "Citroën|Jumpy Space Tourer": "Citroën SpaceTourer",
    "Peugeot|Expert Traveller": "Peugeot Traveller", "DS|DS 9": "DS 9",
    "Lancia|Ypsilon (2011–2024)": "Lancia Ypsilon",
    "Seat|Leon SP": "Cupra Leon Sportstourer", "Lynk & Co|1": "Lynk & Co 01", "Mercedes-Benz|GT": "Mercedes-AMG GT 63",
    "KG Mobility|Ssangyong Korando": "SsangYong Korando", "KG Mobility|Korando": "SsangYong Korando",
    "KG Mobility|Ssangyong Tivoli": "SsangYong Tivoli", "KG Mobility|Ssangyong Torres": "SsangYong Torres",
}
SCARTA = re.compile(r"interior|innenraum|innen|interieur|cockpit|dashboard|armaturen|engine|motor\b|motorraum|"
                    r"rear|heck|back\b|badge|logo|emblem|wheel|felge|rad\b|seat|sitz|lenkrad|steering|detail|"
                    r"light|leuchte|scheinwerfer|trunk|kofferraum|grill|tail|collage|montage|mosaic|"
                    r"\s[-–]\s?r\b|\(r\)|_r_|\bri\b|mirror|spiegel|key|schlüssel|display|screen|charging port", re.I)
# foto che non sono l'auto di serie di oggi (20/11/2026: provino con auto da rally, moto, modelli d'epoca)
NON_DI_SERIE = re.compile(r"rally|racing|\brace\b|dtm|wrc|gt3|gt4|\bcup\b|motorsport|festival|grand final|tour de|"
                          r"polic|polit|polizei|polizia|carabinieri|guardia|handhaving|taxi|ambulan|\brtw\b|johanniter|"
                          r"rettung|feuerwehr|tuning|classic|oldtimer|vintage|concept|prototyp|museum|wreck|crash|unfall|"
                          r"topolino|motorrad|motorcycle|motorbike|scooter|ducati|steering|volant|instrument|dashboard|"
                          r"compartment|frunk|panzer|\btank\b|bundesarchiv|rendering|model car|modellauto|\btoys?\b|"
                          r"pace car|safety car|gazoo|livery|lego|\b(19\d\d|200\d|201[0-4])\b", re.I)
# foto già viste e sbagliate (provino del 20/11/2026): non si usano più, si prende la successiva
SCARTATE = {
    "File:BMW M3, BAS 24, Brussels (P1170489).jpg",  # BMW|M3 (secondo provino)
    "File:Fiat 500, EMS 2023, Essen (P1090537).jpg",  # Fiat|500 (secondo provino)
    "File:Lamborghini Aventador SV Roadster MS Motors.jpg",  # Lamborghini|Aventador (secondo provino)
    "File:Lancia Ypsilon no Pino.jpg",  # Lancia|Ypsilon (secondo provino)
    "File:Mitsubishi Colt 600 Convertible replica.jpg",  # Mitsubishi|Colt (secondo provino)
    "File:Nissan Micra 1.3 Super S 02.jpg",  # Nissan|Micra (secondo provino)
    "File:Opel Astra F Cabrio.jpg",  # Opel|Astra (secondo provino)
    "File:Discos de freno de Renault Clio - (1).jpg",  # Renault|Clio (secondo provino)
    "File:Renault Mégane 174451.jpg",  # Renault|Megane (secondo provino)
    "File:Renault Zoe 142726.jpg",  # Renault|Zoe (secondo provino)
    "File:2026 The LiUNA! Toyota Camry Pace Car.jpg",  # Toyota|Camry (secondo provino)
    "File:2025 Focused Health 302 Toyota Supra Pace Car.jpg",  # Toyota|Supra (secondo provino)
    "File:Volkswagen Kombi (17336625046).jpg",  # Volkswagen|Kombi (secondo provino)
    "File:Volkswagen Transporter T4.jpg",  # Volkswagen|Transporter Caravelle (secondo provino)
    "File:BMW M3 (E30) of Peter Brock at the 2025 Adelaide Grand Final.jpg",  # BMW|M3
    "File:Fiat 500 BW 2025-04-27 11-02-15.jpg",  # Fiat|500
    "File:Fiat 600 181407808.jpg",  # Fiat|600
    "File:2023 Ford Mustang Mach-E GT Front Compartment.jpg",  # Ford|Mustang Mach-E
    "File:Golczewo - Tour de Pologne - Kia Ceed III SW - HPW-A922 - 04.08.2026 13-41-20.jpg",  # Kia|Ceed
    "File:MB_W124_million_miles.jpg",  # Mercedes-Benz|GT
    "File:DSC05462 2x RTW Johanniter Wien, Mercedes-Benz Sprinter, Front Left, 2023-10.jpg",  # Mercedes-Benz|Sprinter
    "File:MERCEDES-BENZ E-CLASS SEDAN LWB (V212) China (14).jpg",  # Mercedes-Benz|Classe E
    "File:Mitsubishi Colt at the 2026 Adelaide Motorsport Festival (DSCF2572).jpg",  # Mitsubishi|Colt
    "File:Opel Astra F 182833.jpg",  # Opel|Astra
    "File:Opel Corsa en Vilanova de Arousa.jpg",  # Opel|Corsa
    "File:Opel Frontera A 090458144.jpg",  # Opel|Frontera
    "File:Nissan Micra 1.3 GX.jpg",  # Nissan|Micra
    "File:Renault CAPTUR espirt ALPINE MILD HYBRID (3AA-HJBH5HH) (5).jpg",  # Renault|Captur
    "File:2015 Renault Clio Expression DCi Grandtour (Front ).png",  # Renault|Clio
    "File:Renault Mégane (third generation).jpg",  # Renault|Megane
    "File:2023 Renault Zoe Handhaving (54564687249).jpg",  # Renault|Zoe
    "File:Mat_Jackson_2006_SEAT_Cupra_Oulton_Park.jpg",  # Seat|Leon SP
    "File:Skoda Fabia 1.0T Ambition 2024 (54783080361).jpg",  # Skoda|Fabia
    "File:Suzuki Ignis HYBRID MV 2022 JAPAN Instrument panel.jpg",  # Suzuki|Ignis
    "File:Bundesarchiv_Bild_101I-299-1805-16,_Nordfrankreich,_Panzer_VI_(Tiger_I).2.jpg",  # Tiger|Six
    "File:Volkswagen Kombi rose.jpg",  # Volkswagen|Kombi
    "File:Volkswagen Transporter Caravelle from Germany.jpg",  # Volkswagen|Transporter Caravelle
    "File:97. Feier Buchwoche, Posta MPL Volkswagen Caddy, 2026 Belváros-Lipótváros.jpg",  # Volkswagen|Caddy
    "File:Lamborghini Aventador LP 700-4.jpg",  # Lamborghini|Aventador
    "File:Volvo XC90 B6 AWD Ultra SPA FL Crystal White (5).jpg",  # Volvo|XC90
    "File:Lancia Ypsilon (2024) Front 1 (cropped) (cropped).jpg",  # Lancia|Ypsilon
    "File:VOLKSWAGEN TOUAREG (7P) China (18).jpg",  # Volkswagen|Touareg
}
FRONTE = re.compile(r"front|vorn|\s[-–]\s?f\b|\(f\)|frontansicht|vorderansicht|\bfl\b", re.I)


def nomi_da_cercare(marca, modello):
    """"Mazda|Mazda CX-5" → "Mazda CX-5"; "BMW|Serie 3" → "BMW 3 Series"; "Porsche|911 Carrera 4 Gts" → … "Porsche 911"."""
    chiave = f"{marca}|{modello}"
    if chiave in NOMI_COMMONS:
        return [NOMI_COMMONS[chiave]]
    m = modello
    if norm(m).startswith(norm(marca) + " "):
        m = m[len(marca):].strip()
    nomi = []
    r = re.match(r"^Serie (\w+)$", m, re.I)
    if r:
        nomi.append(f"{marca} {r.group(1)} Series")
    r = re.match(r"^Classe (\w+)$", m, re.I)
    if r:
        nomi.append(f"{marca} {r.group(1).upper()}-Class")
    parole = m.split()
    for n in range(len(parole), 0, -1):          # 911 Carrera 4 Gts → 911 Carrera 4 → 911 Carrera → 911
        if n < len(parole) and parole[n - 1].lower() in ("serie", "classe", "e-tech", "plug-in", "space"):
            continue                             # mai "BMW Serie" o "Renault Megane E-Tech" da solo
        nomi.append(f"{marca} {' '.join(parole[:n])}")
    return list(dict.fromkeys(nomi))


def anno(meta, titolo):
    for testo in ((meta.get("DateTimeOriginal", {}).get("value") or ""), titolo):
        r = re.search(r"(19[89]\d|20[0-3]\d)", re.sub(r"<[^>]+>", "", testo))
        if r:
            return int(r.group(1))
    return None


def cerca_commons(nome):
    """Foto più recente e frontale di Commons con "nome" nel titolo del file; None se non ce n'è una adatta."""
    url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=6"
           "&gsrlimit=50&gsrsearch=" + urllib.parse.quote(f'intitle:"{nome}" filetype:bitmap')
           + f"&prop=imageinfo&iiprop=url|extmetadata|mime|size&iiurlwidth={LARGHEZZA}"
           + "&iiextmetadatafilter=LicenseShortName|LicenseUrl|Artist|DateTimeOriginal|NonFree")
    r = leggi(url)
    migliori = []
    for p in r.get("query", {}).get("pages", {}).values():
        if not p.get("imageinfo"):
            continue
        info = p["imageinfo"][0]
        titolo = p.get("title", "")[5:]
        meta = info.get("extmetadata", {})
        lic = (meta.get("LicenseShortName", {}).get("value") or "").strip()
        w, h = info.get("width", 0), info.get("height", 1)
        if (info.get("mime") not in ("image/jpeg", "image/png") or meta.get("NonFree", {}).get("value")
                or not LIBERE.match(lic) or w < 1000 or not 1.25 <= w / h <= 2.1 or SCARTA.search(titolo)
                or NON_DI_SERIE.search(titolo) or ("File:" + titolo) in SCARTATE):
            continue
        if norm(nome) not in norm(titolo):
            continue
        a = anno(meta, titolo)
        r_t = re.search(r"\b(20[12]\d)\b", titolo)
        # l'anno nel titolo dice la generazione dell'auto; la data dello scatto no (una 500 del 1957 fotografata
        # nel 2024): senza anno nel titolo la foto conta come se fosse di 6 anni prima
        anno_auto = int(r_t.group(1)) if r_t else (a or 2005) - 6
        punti = anno_auto + (3 if FRONTE.search(titolo) else 0)
        autore = re.sub(r"<[^>]+>", "", html.unescape(meta.get("Artist", {}).get("value") or "")).strip()
        migliori.append((punti, {"licenza": lic, "url_licenza": meta.get("LicenseUrl", {}).get("value"),
                                 "autore": autore or "sconosciuto", "file_commons": "File:" + titolo,
                                 "pagina_commons": info.get("descriptionurl"), "anno": a,
                                 "miniatura": info.get("thumburl") or info.get("url"), "mime": info.get("mime")}))
    migliori.sort(key=lambda t: -t[0])
    return [c for _, c in migliori if (c["anno"] or 0) >= 2015][:8]


def trova(marca, modello):
    """Foto candidate in ordine di preferenza (le prova aggiorna() finché il ritaglio ha la forma di un'auto)."""
    scelta = SCELTE.get(f"{marca}|{modello}")
    if scelta:
        lic = licenza_scelta(scelta)
        if lic:
            lic["cercato"] = "scelta a mano"
            return [lic], None
    for nome in nomi_da_cercare(marca, modello):
        candidate = cerca_commons(nome)
        if candidate:
            for c in candidate:
                c["cercato"] = nome
            return candidate, None
    # riserva: immagine principale della pagina Wikipedia
    provati = []
    for lingua, titolo in titoli(marca, modello):
        p = pagina(lingua, titolo, marca)
        provati.append(f"{lingua}:{titolo}")
        if p:
            break
    else:
        p = cerca("it", f"{marca} {modello}", marca) or cerca("en", f"{marca} {modello}", marca)
        if not p:
            return [], "nessuna pagina (" + ", ".join(provati) + ")"
    nome = nome_da_url(p["originalimage"]["source"])
    if NON_DI_SERIE.search(nome) or ("File:" + nome) in SCARTATE:
        return [], f"foto di Wikipedia non adatta ({nome})"
    lic = licenza_commons(nome)
    if not lic:
        return [], f"immagine non libera o non su Commons ({nome})"
    lic["pagina_wikipedia"] = p.get("content_urls", {}).get("desktop", {}).get("page")
    return [lic], None


def prepara(url, nome_file, verifica=False):
    """Scarica l'originale e lo mette in stile studio (studio_foto.py). Se il ritaglio non è disponibile
    (rembg non installato) o non riesce, pubblica la foto ridotta così com'è. Restituisce lo stile usato."""
    import tempfile
    dati = leggi(url, binario=True)
    dest = os.path.join(CARTELLA, nome_file)
    with tempfile.NamedTemporaryFile(suffix=".img", delete=False) as t:
        t.write(dati)
        sorgente = t.name
    try:
        try:
            import studio_foto
            esito = studio_foto.studio(sorgente, dest, verifica=verifica)
            if esito:
                return studio_foto.STILE
            if verifica:
                return None          # la sagoma non ha la forma di un'auto: si prova la foto successiva
        except Exception as e:
            print(f"Stile studio non riuscito per {nome_file}: {e}")
        try:
            from PIL import Image
            im = Image.open(sorgente).convert("RGB")
            im.thumbnail((480, 300))
            im.save(dest, quality=88)
        except Exception:
            with open(dest, "wb") as f:
                f.write(dati)
        return "originale"
    finally:
        os.remove(sorgente)


def ritaglio_originale(dati, dest):
    """Foto con lo sfondo originale: ritaglio 16:10 al centro (un po' più in basso, dove sta l'auto), 960x600."""
    from PIL import Image
    im = Image.open(io.BytesIO(dati)).convert("RGB")
    W, H = 960, 600
    if im.width / im.height > W / H:
        w = int(im.height * W / H)
        x = (im.width - w) // 2
        im = im.crop((x, 0, x + w, im.height))
    else:
        h = int(im.width * H / W)
        y = min(im.height - h, max(0, int((im.height - h) * 0.6)))
        im = im.crop((0, y, im.width, y + h))
    im = im.resize((W, H), Image.LANCZOS)
    im.save(dest, quality=86, optimize=True, progressive=True)


def applica_scelta(chiave, registro):
    """Pubblica la foto scelta a mano per il modello. True se il registro è cambiato."""
    scelta = SCELTE[chiave]
    voce = registro.get(chiave) or {}
    if (voce.get("file_commons") == scelta and voce.get("stile") == STILE_SCELTA and voce.get("file")
            and os.path.exists(os.path.join(CARTELLA, voce["file"]))):
        return False
    lic = licenza_scelta(scelta, larghezza=1600)
    if not lic:
        raise RuntimeError(f"licenza non libera o file assente: {scelta}")
    import hashlib
    marca, modello = chiave.split("|", 1)
    nome = f"{slug(marca)}__{slug(modello)}__{hashlib.sha1(scelta.encode()).hexdigest()[:6]}.jpg"
    ritaglio_originale(leggi(lic.pop("miniatura"), binario=True), os.path.join(CARTELLA, nome))
    lic.pop("mime", None)
    registro[chiave] = {**{k: v for k, v in voce.items() if k in ("anno",)}, **lic, "file": nome,
                        "stile": STILE_SCELTA, "cercato": "scelta a mano", "provato": dt.date.today().isoformat()}
    return True


def aggiorna(con):
    """Cerca le foto mancanti, aggiorna il registro e la colonna veicoli.foto. Restituisce un riassunto."""
    os.makedirs(CARTELLA, exist_ok=True)
    registro = {}
    if os.path.exists(REGISTRO):
        registro = json.load(open(REGISTRO, encoding="utf-8"))
    forza = os.path.exists(TRIGGER)
    oggi = dt.date.today()
    modelli = con.execute("SELECT DISTINCT marca, modello FROM veicoli ORDER BY marca, modello").fetchall()
    nuove = errori = 0
    try:
        import studio_foto
        stile_attuale = studio_foto.STILE
        import rembg  # noqa: F401  (solo per sapere se il ritaglio è disponibile)
    except Exception:
        stile_attuale = None
    attuali = {f"{m}|{n}" for m, n in modelli}
    for chiave in [k for k in registro if k not in attuali]:   # modelli non più nel catalogo
        del registro[chiave]
    rifatte = 0
    scelte_fatte = 0
    for marca, modello in modelli:
        chiave = f"{marca}|{modello}"
        if chiave in SCELTE:
            try:
                scelte_fatte += applica_scelta(chiave, registro)
            except Exception as e:
                errori += 1
                print(f"Foto scelta {chiave}: {e}")
            continue
        voce = registro.get(chiave)
        if voce and not forza and voce.get("file") and os.path.exists(os.path.join(CARTELLA, voce["file"])):
            if stile_attuale and voce.get("stile") != stile_attuale and not SCELTE.get(chiave):
                # stessa foto di Commons, rifatta nello stile attuale dall'originale grande
                try:
                    lic = licenza_commons(voce["file_commons"].replace("File:", ""))
                    if lic:
                        nuovo = f"{slug(marca)}__{slug(modello)}.jpg"
                        stile = prepara(lic.pop("miniatura"), nuovo)
                        lic.pop("mime", None)
                        if nuovo != voce["file"] and os.path.exists(os.path.join(CARTELLA, voce["file"])):
                            os.remove(os.path.join(CARTELLA, voce["file"]))
                        registro[chiave] = {**voce, **lic, "file": nuovo, "stile": stile}
                        rifatte += 1
                except Exception as e:
                    errori += 1
                    print(f"Foto {marca} {modello} (stile): {e}")
            if not SCELTE.get(chiave) or voce.get("cercato") == "scelta a mano":
                continue
        if voce and not forza and not SCELTE.get(chiave):
            if not voce.get("file"):
                provato = dt.date.fromisoformat(voce.get("provato", "2000-01-01"))
                if (oggi - provato).days < GIORNI_RIPROVA:
                    continue
        try:
            candidate, motivo = trova(marca, modello)
            nome_file = f"{slug(marca)}__{slug(modello)}.jpg"
            lic = None
            for c in candidate:
                c = dict(c)
                c.pop("mime", None)
                stile = prepara(c.pop("miniatura"), nome_file, verifica=bool(stile_attuale))
                if stile:
                    lic = c
                    break
            if candidate and not lic:
                motivo = f"nessuna delle {len(candidate)} foto ha la forma di un'auto dopo il ritaglio"
            if lic:
                registro[chiave] = {"file": nome_file, "provato": oggi.isoformat(), "stile": stile, **lic}
                nuove += 1
            else:
                registro[chiave] = {"file": None, "provato": oggi.isoformat(), "motivo": motivo}
        except Exception as e:   # rete, Wikimedia lento: si riprova al giro dopo
            errori += 1
            print(f"Foto {marca} {modello}: {e}")
            if errori >= 15:
                print("Foto: troppi errori di rete, mi fermo e riprovo al prossimo giro")
                break
    usati = {v.get("file") for v in registro.values()}
    for f in os.listdir(CARTELLA):
        if f not in usati and f not in ("crediti.html", ".gitkeep"):
            os.remove(os.path.join(CARTELLA, f))
    if forza:
        try:
            os.remove(TRIGGER)
        except OSError:
            pass
    tmp = REGISTRO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(registro, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, REGISTRO)
    # colonna foto nella tabella veicoli
    con.execute("ALTER TABLE veicoli ADD COLUMN foto TEXT")
    for chiave, voce in registro.items():
        if voce.get("file") and os.path.exists(os.path.join(CARTELLA, voce["file"])):
            marca, modello = chiave.split("|", 1)
            con.execute("UPDATE veicoli SET foto = ? WHERE marca = ? AND modello = ?", (voce["file"], marca, modello))
    con.commit()
    scrivi_crediti(registro)
    con_foto = con.execute("SELECT COUNT(DISTINCT marca || modello) FROM veicoli WHERE foto IS NOT NULL").fetchone()[0]
    riassunto = {"modelli": len(modelli), "con_foto": con_foto, "nuove": nuove, "rifatte_in_stile": rifatte,
                 "scelte_a_mano": scelte_fatte,
                 "stile": stile_attuale or "originale (rembg non disponibile)", "errori": errori}
    print("Foto dei modelli:", json.dumps(riassunto))
    return riassunto


def scrivi_crediti(registro):
    """Pagina pubblica con autore e licenza di ogni foto (attribuzione chiesta da CC BY / CC BY-SA)."""
    righe = []
    for chiave in sorted(registro):
        v = registro[chiave]
        if not v.get("file"):
            continue
        marca, modello = chiave.split("|", 1)
        lic = html.escape(v["licenza"])
        if v.get("url_licenza"):
            lic = f'<a href="{html.escape(v["url_licenza"])}">{lic}</a>'
        righe.append(f'<tr><td>{html.escape(marca)} {html.escape(modello)}</td>'
                     f'<td><a href="{html.escape(v.get("pagina_commons") or "")}">{html.escape(v["file_commons"][5:])}</a></td>'
                     f'<td>{html.escape(v["autore"])}</td><td>{lic}</td></tr>')
    pagina_html = f"""<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>iVIAGGI – crediti delle foto dei modelli</title>
<style>body{{font:15px -apple-system,Helvetica,Arial,sans-serif;margin:16px;color:#222;background:#fff}}
table{{border-collapse:collapse;width:100%}}td{{border-bottom:1px solid #ddd;padding:6px 8px;vertical-align:top}}
@media (prefers-color-scheme:dark){{body{{background:#111;color:#eee}}td{{border-color:#333}}a{{color:#6af}}}}</style></head><body>
<h1>Foto dei modelli</h1>
<p>Le foto delle automobili mostrate nell'app iVIAGGI Autostrade Italiane vengono da Wikimedia Commons, con le licenze
indicate qui sotto. Sono state modificate: l'auto è ritagliata e messa su uno sfondo uniforme con l'ombra, e la foto è ridotta di dimensione. I marchi appartengono ai rispettivi proprietari.</p>
<table><tr><td><b>Modello</b></td><td><b>File</b></td><td><b>Autore</b></td><td><b>Licenza</b></td></tr>
{chr(10).join(righe)}
</table></body></html>
"""
    with open(os.path.join(CARTELLA, "crediti.html"), "w", encoding="utf-8") as f:
        f.write(pagina_html)
