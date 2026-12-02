"""Download TfL station IDs for every line that has live arrivals -> tfl_stops.json.
Run again only if TfL adds stations: python3 tfl_stops.py
"""
import json
import re
import urllib.request

LINES = ["bakerloo", "central", "circle", "district", "hammersmith-city", "jubilee", "metropolitan", "northern",
         "piccadilly", "victoria", "waterloo-city", "dlr", "elizabeth", "liberty", "lioness", "mildmay",
         "suffragette", "weaver", "windrush", "tram"]

stops = {}
for line in LINES:
    req = urllib.request.Request(f"https://api.tfl.gov.uk/Line/{line}/StopPoints", headers={"User-Agent": "london-map/1.0"})
    with urllib.request.urlopen(req) as r:
        for sp in json.load(r):
            name = re.sub(r" (Underground|DLR|Rail|Tram|ELL) (Station|Stop)$", "", sp["commonName"])
            s = stops.setdefault(sp["naptanId"], {"id": sp["naptanId"], "name": name, "lines": []})
            s["lines"].append(line)
    print(line, "ok")

json.dump(sorted(stops.values(), key=lambda s: s["name"]), open("tfl_stops.json", "w"), indent=0)
print(len(stops), "stations -> tfl_stops.json")
