#!/usr/bin/env python3
"""Svincoli, barriere e allacciamenti delle autostrade da OpenStreetMap (7/12/2026).

Serve alla sezione Traffico: il feed del CCISS (https://www.cciss.it/rss) descrive le segnalazioni solo
con i nomi ("tra Svincolo Anagni - Fiuggi e Svincolo Ferentino in direzione Napoli"), senza coordinate.
Per collocarle sul tracciato servono le posizioni di svincoli e barriere, che il database non ha
(la tabella caselli contiene solo i capolinea).

Chiede a Overpass (o, se non risponde, all'estratto italiano di Geofabrik) i nodi:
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
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
USCITA = os.path.join(ROOT, "source", "osm_svincoli.json.gz")
GEOFABRIK = "https://download.geofabrik.de/europe/italy-latest.osm.pbf"


SERVER = ["https://overpass-api.de/api/interpreter",
          "https://overpass.kumi.systems/api/interpreter",
          "https://overpass.private.coffee/api/interpreter"]
QUERY = """[out:json][timeout:300];
area["ISO3166-1"="IT"][admin_level=2]->.it;
(node["highway"="motorway_junction"](area.it); node["barrier"="toll_booth"](area.it););
out;"""


def riga(nid, t, lat, lon):
    tipo = "svincolo" if t.get("highway") == "motorway_junction" else "barriera"
    nome = t.get("name") or t.get("name:it") or ""
    if not nome and tipo == "barriera":
        return None
    return [nid, tipo, nome, t.get("ref", ""), round(lat, 6), round(lon, 6), t.get("destination", "")]


def da_overpass():
    """9/12/2026: i soli nodi che servono sono pochi (qualche migliaio): Overpass basta e fa prima."""
    ultimo = None
    for giro in range(2):
        for url in SERVER:
            try:
                r = subprocess.run(["curl", "-4", "-sS", "-f", "--max-time", "400",
                                    "-A", "iVIAGGI-dati (github.com/csantacroce/iviaggi-dati)",
                                    "--data-urlencode", "data=" + QUERY, url],
                                   capture_output=True, check=True)
                dati = json.loads(r.stdout)
                nodi = [riga(e["id"], e.get("tags", {}), e["lat"], e["lon"]) for e in dati["elements"]
                        if e.get("type") == "node"]
                nodi = [n for n in nodi if n]
                print(f"Overpass ({url}): {len(nodi)} nodi")
                if len(nodi) >= 1000:
                    return nodi
            except Exception as e:      # noqa: BLE001 - provo il server successivo
                ultimo = e
                print("Overpass:", url, e)
            time.sleep(15)
    raise RuntimeError(f"Overpass non risponde: {ultimo}")


def da_geofabrik():
    try:
        import osmium
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "osmium"], check=True)
        import osmium
    from osmium.filter import TagFilter
    pbf = os.path.join(tempfile.mkdtemp(), "italia.osm.pbf")
    # curl in IPv4; se il trasferimento resta sotto 200 kB/s per 2 minuti si ferma (il 7/12 restava appeso)
    subprocess.run(["curl", "-4", "-sS", "-L", "-f", "--retry", "3", "--retry-delay", "20", "--max-time", "1200",
                    "--speed-limit", "200000", "--speed-time", "120",
                    "-A", "iVIAGGI-dati (github.com/csantacroce/iviaggi-dati)", "-o", pbf, GEOFABRIK], check=True)
    print(f"Geofabrik: scaricati {os.path.getsize(pbf) / 1e6:.0f} MB")
    filtro = TagFilter(("highway", "motorway_junction"), ("barrier", "toll_booth")).enable_for(osmium.osm.NODE)
    nodi = []
    for o in osmium.FileProcessor(pbf, osmium.osm.NODE).with_filter(filtro):
        n = riga(o.id, {k.k: k.v for k in o.tags}, o.location.lat, o.location.lon)
        if n:
            nodi.append(n)
    os.remove(pbf)
    return nodi


def main():
    try:
        nodi = da_overpass()
    except RuntimeError as e:
        print(e, "- provo con Geofabrik")
        nodi = da_geofabrik()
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
