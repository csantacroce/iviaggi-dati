#!/usr/bin/env python3
"""Svincoli, barriere e allacciamenti delle autostrade da OpenStreetMap (7/12/2026).

Serve alla sezione Traffico: il feed del CCISS (https://www.cciss.it/rss) descrive le segnalazioni solo
con i nomi ("tra Svincolo Anagni - Fiuggi e Svincolo Ferentino in direzione Napoli"), senza coordinate.
Per collocarle sul tracciato servono le posizioni di svincoli e barriere, che il database non ha
(la tabella caselli contiene solo i capolinea).

Scarica l'estratto italiano di Geofabrik e tiene i nodi:
  - highway=motorway_junction (svincoli e allacciamenti: name, ref = numero o km, destination se c'è)
  - barrier=toll_booth (barriere e caselli: name)
e li salva in source/osm_svincoli.json.gz: [id, tipo, nome, ref, lat, lon].

Dati © OpenStreetMap contributors, licenza ODbL (https://www.openstreetmap.org/copyright).
"""
import datetime as dt
import gzip
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
USCITA = os.path.join(ROOT, "source", "osm_svincoli.json.gz")
GEOFABRIK = "https://download.geofabrik.de/europe/italy-latest.osm.pbf"


def main():
    try:
        import osmium
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "osmium"], check=True)
        import osmium
    from osmium.filter import TagFilter
    pbf = os.path.join(tempfile.mkdtemp(), "italia.osm.pbf")
    req = urllib.request.Request(GEOFABRIK, headers={"User-Agent": "iVIAGGI-dati (github.com/csantacroce/iviaggi-dati)"})
    with urllib.request.urlopen(req, timeout=900) as r, open(pbf, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
    print(f"Geofabrik: scaricati {os.path.getsize(pbf) / 1e6:.0f} MB")
    filtro = TagFilter(("highway", "motorway_junction"), ("barrier", "toll_booth")).enable_for(osmium.osm.NODE)
    nodi = []
    for o in osmium.FileProcessor(pbf, osmium.osm.NODE).with_filter(filtro):
        t = {k.k: k.v for k in o.tags}
        tipo = "svincolo" if t.get("highway") == "motorway_junction" else "barriera"
        nome = t.get("name") or t.get("name:it") or ""
        if not nome and tipo == "barriera":
            continue
        nodi.append([o.id, tipo, nome, t.get("ref", ""), round(o.location.lat, 6), round(o.location.lon, 6),
                     t.get("destination", "")])
    os.remove(pbf)
    nodi.sort(key=lambda n: n[0])
    if len(nodi) < 1000:
        raise SystemExit(f"troppo pochi nodi ({len(nodi)}): file non aggiornato")
    ora = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    with gzip.GzipFile(USCITA, "wb", mtime=0) as f:
        f.write(json.dumps({"scaricato": ora, "licenza": "© OpenStreetMap contributors, ODbL",
                            "campi": ["id", "tipo", "nome", "ref", "lat", "lon", "destination"],
                            "nodi": nodi}, ensure_ascii=False, separators=(",", ":")).encode())
    nominati = sum(1 for n in nodi if n[2])
    print(f"Svincoli e barriere OpenStreetMap: {len(nodi)} nodi ({nominati} con nome).")


if __name__ == "__main__":
    main()
