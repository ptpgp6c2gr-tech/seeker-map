# Builds <id>.city and <id>.streets from Geofabrik extracts. Usage: python build/build_city.py dc
import sys, json, gzip, math, subprocess, io, urllib.request
import osmium
from shapely.geometry import shape, Point, LineString
from PIL import Image

MILES = 30
NE = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/'

def miles(a, b, c, d):
    return math.hypot((d-b)*math.cos(math.radians((a+c)/2))*69.17, (c-a)*69.05)

def tidy(pts):  # [(lat,lng)] -> simplified, rounded path
    if len(pts) < 2: return None
    return [[round(a, 4), round(b, 4)] for a, b in LineString(pts).simplify(0.0004).coords]

def places(t):
    a, to = t.get('amenity'), t.get('tourism')
    out = [k for k, ok in {
        'airport': t.get('aeroway') == 'aerodrome' and 'iata' in t and 'military' not in t,
        'hospital': a == 'hospital', 'library': a == 'library', 'cinema': a == 'cinema',
        'museum': to == 'museum', 'zoo': to == 'zoo', 'aquarium': to == 'aquarium', 'park': to == 'theme_park',
        'golf': t.get('leisure') == 'golf_course', 'consulate': 'consulate' in t.get('diplomatic', ''),
        'peak': t.get('natural') == 'peak' and 'name' in t,
        'parks': t.get('leisure') == 'park' and 'name' in t}.items() if ok]
    return out

def build(path, lat, lng):
    dy, dx = MILES/69.05, MILES/(69.17*math.cos(math.radians(lat)))
    s, n, w, e = lat-dy, lat+dy, lng-dx, lng+dx
    inbox = lambda pts: any(s <= a <= n and w <= b <= e for a, b in pts)
    D = {k: [] for k in 'airport hospital library cinema museum zoo aquarium park golf consulate peak parks green water coast hsr island bord4 bord6'.split()}
    stations, streets, divs, routes, wanted = [], {}, {}, [], {}

    def add_places(t, a, b):
        if s-0.3 <= a <= n+0.3 and w-0.3 <= b <= e+0.3:
            for k in places(t):
                D[k].append([round(a, 5), round(b, 5), t.get('name', 'Unnamed')])

    # first pass: note which ways the relations we care about are made of
    for r in osmium.FileProcessor(path, osmium.osm.RELATION):
        t = dict(r.tags)
        ids = [m.ref for m in r.members if m.type == 'w' and 'platform' not in m.role]
        kind = None
        if t.get('boundary') == 'administrative' and t.get('admin_level') in ('4', '6', '8', '9', '10'):
            divs[r.id] = {'id': r.id, 'name': t.get('name', 'Unnamed'), 'level': int(t['admin_level']), 'in': False, 'mid': [lat, lng]}
            kind = 'div'
        elif t.get('route') in ('subway', 'light_rail', 'train', 'tram', 'monorail'):
            routes.append((t, ids)); kind = 'route'
        elif t.get('natural') == 'water' and 'name' in t: kind = 'water'
        elif t.get('leisure') == 'park' and 'name' in t: kind = 'green'
        if kind:
            for i in ids: wanted.setdefault(i, []).append((kind, r.id))

    coords, members = {}, {}
    fp = osmium.FileProcessor(path).with_areas()
    geo = osmium.geom.GeoJSONFactory()
    for o in fp:
        t = dict(o.tags)
        if o.is_node():
            a, b = o.location.lat, o.location.lon
            add_places(t, a, b)
            if (t.get('railway') in ('station', 'halt', 'tram_stop') and 'name' in t and t.get('station') not in ('miniature', 'funicular')
                    and t.get('usage') != 'tourism' and miles(lat, lng, a, b) <= MILES
                    and not any(x[2] == t['name'] and miles(a, b, x[0], x[1]) < 0.3 for x in stations)):
                stations.append([round(a, 5), round(b, 5), t['name']])
        elif o.is_way():
            pts = [(x.location.lat, x.location.lon) for x in o.nodes if x.location.valid()]
            if not pts: continue
            add_places(t, sum(p[0] for p in pts)/len(pts), sum(p[1] for p in pts)/len(pts))
            if o.id in wanted: coords[o.id] = (pts, t.get('maritime') == 'yes')
            if not inbox(pts): continue
            line = tidy(pts)
            if not line: continue
            if 'highway' in t and 'name' in t: streets.setdefault(t['name'], []).append(line)
            if t.get('natural') == 'coastline': D['coast'].append(line)
            if t.get('highspeed') == 'yes': D['hsr'].append(line)
            if 'name' in t and (t.get('waterway') == 'river' or t.get('natural') == 'water'): D['water'].append(line)
            if 'name' in t and t.get('leisure') == 'park': D['green'].append(line)
            if t.get('place') == 'island': D['island'].append({'name': t.get('name', 'Unnamed'), 'lines': [line]})
        elif o.is_area() and not o.from_way():
            try: g = shape(json.loads(geo.create_multipolygon(o)))
            except Exception: continue
            oid = o.orig_id()
            if oid in divs:
                divs[oid]['in'] = g.contains(Point(lng, lat))
                continue
            c = g.representative_point()
            add_places(t, c.y, c.x)
            if t.get('place') == 'island':
                rings = [g] if g.geom_type == 'Polygon' else list(g.geoms)
                D['island'].append({'name': t.get('name', 'Unnamed'), 'lines': [tidy([(y, x) for x, y in p.exterior.coords]) for p in rings]})

    for wid, users in wanted.items():
        if wid not in coords: continue
        pts, sea = coords[wid]
        line = tidy(pts)
        if not line or not inbox(pts): continue
        for kind, rid in users:
            if kind == 'div':
                members.setdefault(rid, ([], []))[1 if sea else 0].append(line)
            elif kind in ('water', 'green'):
                D[kind].append(line)

    for rid, d in divs.items():
        d['lines'], d['wet'] = members.get(rid, ([], []))
    D['divs2'] = [d for d in divs.values() if d['in'] or d['lines'] or d['wet']]
    for lv in (4, 6):
        D[f'bord{lv}'] = [l for d in D['divs2'] if d['level'] == lv for l in d['lines']]

    lines = {}
    for t, ids in routes:
        got = [tidy(coords[i][0]) for i in ids if i in coords and inbox(coords[i][0])]
        got = [g for g in got if g]
        if got:
            name = f"{t.get('network') or t.get('operator') or ''} {t.get('ref') or t.get('name') or 'line'}".strip()
            x = lines.setdefault(name, {'name': name, 'metro': t['route'] in ('subway', 'light_rail'), 'lines': []})
            x['lines'] += got
    D['transit'] = list(lines.values())
    D['stations'] = stations
    return D, streets, (s, w, n, e)

def natural_earth(name, lat, lng):  # nearest stretch of a world-wide line file
    data = json.load(urllib.request.urlopen(NE + name + '.geojson'))
    out = []
    for f in data['features']:
        g = f['geometry']
        if not g: continue  # the source file has a feature with no shape
        out += [g['coordinates']] if g['type'] == 'LineString' else g['coordinates']
    near = min(miles(lat, lng, p[1], p[0]) for l in out for p in l) + 150
    res = []
    for l in out:
        run = []
        for x, y in l + [[0, 0]]:
            if miles(lat, lng, y, x) < near: run.append([round(y, 4), round(x, 4)])
            else:
                if len(run) > 1: res.append(run)
                run = []
    return res

def elevation(s, w, n, e, N=400, z=11):
    tiles, v = {}, []
    for i in range(N):
        a = n - (n-s)*i/(N-1)
        ty = (1 - math.asinh(math.tan(math.radians(a)))/math.pi)/2 * 2**z
        for j in range(N):
            tx = (w + (e-w)*j/(N-1) + 180)/360 * 2**z
            key = (int(tx), int(ty))
            if key not in tiles:
                url = f'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{key[0]}/{key[1]}.png'
                tiles[key] = Image.open(io.BytesIO(urllib.request.urlopen(url).read())).convert('RGB').load()
            r, g, b = tiles[key][int(tx % 1*256), int(ty % 1*256)]
            v.append(round(r*256 + g + b/256 - 32768))
    return {'s': s, 'w': w, 'n': n, 'e': e, 'N': N, 'v': v}

def save(name, obj):
    with gzip.open(name, 'wt') as f:
        json.dump(obj, f, separators=(',', ':'))

def main(cid):
    c = json.load(open('build/cities.json'))[cid]
    lat, lng = c['lat'], c['lng']
    dy, dx = MILES/69.05, MILES/(69.17*math.cos(math.radians(lat)))
    parts = []
    for st in c['states']:
        subprocess.run(['curl', '-fsSL', '--retry', '3', '-o', f'{st}.pbf', f'https://download.geofabrik.de/north-america/us/{st}-latest.osm.pbf'], check=True)
        subprocess.run(['osmium', 'extract', '-b', f'{lng-dx},{lat-dy},{lng+dx},{lat+dy}', '-s', 'smart', '-S', 'types=multipolygon,boundary', f'{st}.pbf', '-o', f'part-{st}.osm.pbf', '--overwrite'], check=True)
        parts.append(f'part-{st}.osm.pbf')
    subprocess.run(['osmium', 'merge', *parts, '-o', 'city.osm.pbf', '--overwrite'], check=True)
    D, streets, box = build('city.osm.pbf', lat, lng)
    if not D['coast']: D['coast'] = natural_earth('ne_50m_coastline', lat, lng)
    if not D['bord4']: D['bord4'] = natural_earth('ne_10m_admin_1_states_provinces_lines', lat, lng)
    D['bord2'] = natural_earth('ne_50m_admin_0_boundary_lines_land', lat, lng)
    D['dem'] = elevation(*box)
    save(f'{cid}.city', {'r': 0.75, 'ring': [lat, lng, MILES], 'car': bool(c.get('car')), 'data': D})
    save(f'{cid}.streets', streets)
    print({k: len(v) for k, v in D.items() if k != 'dem'}, 'streets', len(streets))

if __name__ == '__main__':
    main(sys.argv[1])# Builds <id>.city and <id>.streets from Geofabrik extracts. Usage: python build/build_city.py dc
import sys, json, gzip, math, subprocess, io, urllib.request
import osmium
from shapely.geometry import shape, Point, LineString
from PIL import Image

MILES = 30
NE = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/'

def miles(a, b, c, d):
    return math.hypot((d-b)*math.cos(math.radians((a+c)/2))*69.17, (c-a)*69.05)

def tidy(pts):  # [(lat,lng)] -> simplified, rounded path
    if len(pts) < 2: return None
    return [[round(a, 4), round(b, 4)] for a, b in LineString(pts).simplify(0.0004).coords]

def places(t):
    a, to = t.get('amenity'), t.get('tourism')
    out = [k for k, ok in {
        'airport': t.get('aeroway') == 'aerodrome' and 'iata' in t and 'military' not in t,
        'hospital': a == 'hospital', 'library': a == 'library', 'cinema': a == 'cinema',
        'museum': to == 'museum', 'zoo': to == 'zoo', 'aquarium': to == 'aquarium', 'park': to == 'theme_park',
        'golf': t.get('leisure') == 'golf_course', 'consulate': 'consulate' in t.get('diplomatic', ''),
        'peak': t.get('natural') == 'peak' and 'name' in t,
        'parks': t.get('leisure') == 'park' and 'name' in t}.items() if ok]
    return out

def build(path, lat, lng):
    dy, dx = MILES/69.05, MILES/(69.17*math.cos(math.radians(lat)))
    s, n, w, e = lat-dy, lat+dy, lng-dx, lng+dx
    inbox = lambda pts: any(s <= a <= n and w <= b <= e for a, b in pts)
    D = {k: [] for k in 'airport hospital library cinema museum zoo aquarium park golf consulate peak parks green water coast hsr island bord4 bord6'.split()}
    stations, streets, divs, routes, wanted = [], {}, {}, [], {}

    def add_places(t, a, b):
        if s-0.3 <= a <= n+0.3 and w-0.3 <= b <= e+0.3:
            for k in places(t):
                D[k].append([round(a, 5), round(b, 5), t.get('name', 'Unnamed')])

    # first pass: note which ways the relations we care about are made of
    for r in osmium.FileProcessor(path, osmium.osm.RELATION):
        t = dict(r.tags)
        ids = [m.ref for m in r.members if m.type == 'w' and 'platform' not in m.role]
        kind = None
        if t.get('boundary') == 'administrative' and t.get('admin_level') in ('4', '6', '8', '9', '10'):
            divs[r.id] = {'id': r.id, 'name': t.get('name', 'Unnamed'), 'level': int(t['admin_level']), 'in': False, 'mid': [lat, lng]}
            kind = 'div'
        elif t.get('route') in ('subway', 'light_rail', 'train', 'tram', 'monorail'):
            routes.append((t, ids)); kind = 'route'
        elif t.get('natural') == 'water' and 'name' in t: kind = 'water'
        elif t.get('leisure') == 'park' and 'name' in t: kind = 'green'
        if kind:
            for i in ids: wanted.setdefault(i, []).append((kind, r.id))

    coords, members = {}, {}
    fp = osmium.FileProcessor(path).with_areas()
    geo = osmium.geom.GeoJSONFactory()
    for o in fp:
        t = dict(o.tags)
        if o.is_node():
            a, b = o.location.lat, o.location.lon
            add_places(t, a, b)
            if (t.get('railway') in ('station', 'halt', 'tram_stop') and 'name' in t and t.get('station') not in ('miniature', 'funicular')
                    and t.get('usage') != 'tourism' and miles(lat, lng, a, b) <= MILES
                    and not any(x[2] == t['name'] and miles(a, b, x[0], x[1]) < 0.3 for x in stations)):
                stations.append([round(a, 5), round(b, 5), t['name']])
        elif o.is_way():
            pts = [(x.location.lat, x.location.lon) for x in o.nodes if x.location.valid()]
            if not pts: continue
            add_places(t, sum(p[0] for p in pts)/len(pts), sum(p[1] for p in pts)/len(pts))
            if o.id in wanted: coords[o.id] = (pts, t.get('maritime') == 'yes')
            if not inbox(pts): continue
            line = tidy(pts)
            if not line: continue
            if 'highway' in t and 'name' in t: streets.setdefault(t['name'], []).append(line)
            if t.get('natural') == 'coastline': D['coast'].append(line)
            if t.get('highspeed') == 'yes': D['hsr'].append(line)
            if 'name' in t and (t.get('waterway') == 'river' or t.get('natural') == 'water'): D['water'].append(line)
            if 'name' in t and t.get('leisure') == 'park': D['green'].append(line)
            if t.get('place') == 'island': D['island'].append({'name': t.get('name', 'Unnamed'), 'lines': [line]})
        elif o.is_area() and not o.from_way():
            try: g = shape(json.loads(geo.create_multipolygon(o)))
            except Exception: continue
            oid = o.orig_id()
            if oid in divs:
                divs[oid]['in'] = g.contains(Point(lng, lat))
                continue
            c = g.representative_point()
            add_places(t, c.y, c.x)
            if t.get('place') == 'island':
                rings = [g] if g.geom_type == 'Polygon' else list(g.geoms)
                D['island'].append({'name': t.get('name', 'Unnamed'), 'lines': [tidy([(y, x) for x, y in p.exterior.coords]) for p in rings]})

    for wid, users in wanted.items():
        if wid not in coords: continue
        pts, sea = coords[wid]
        line = tidy(pts)
        if not line or not inbox(pts): continue
        for kind, rid in users:
            if kind == 'div':
                members.setdefault(rid, ([], []))[1 if sea else 0].append(line)
            elif kind in ('water', 'green'):
                D[kind].append(line)

    for rid, d in divs.items():
        d['lines'], d['wet'] = members.get(rid, ([], []))
    D['divs2'] = [d for d in divs.values() if d['in'] or d['lines'] or d['wet']]
    for lv in (4, 6):
        D[f'bord{lv}'] = [l for d in D['divs2'] if d['level'] == lv for l in d['lines']]

    lines = {}
    for t, ids in routes:
        got = [tidy(coords[i][0]) for i in ids if i in coords and inbox(coords[i][0])]
        got = [g for g in got if g]
        if got:
            name = f"{t.get('network') or t.get('operator') or ''} {t.get('ref') or t.get('name') or 'line'}".strip()
            x = lines.setdefault(name, {'name': name, 'metro': t['route'] in ('subway', 'light_rail'), 'lines': []})
            x['lines'] += got
    D['transit'] = list(lines.values())
    D['stations'] = stations
    return D, streets, (s, w, n, e)

def natural_earth(name, lat, lng):  # nearest stretch of a world-wide line file
    data = json.load(urllib.request.urlopen(NE + name + '.geojson'))
    out = []
    for f in data['features']:
        g = f['geometry']
        if not g: continue  # the source file has a feature with no shape
        out += [g['coordinates']] if g['type'] == 'LineString' else g['coordinates']
    near = min(miles(lat, lng, p[1], p[0]) for l in out for p in l) + 150
    res = []
    for l in out:
        run = []
        for x, y in l + [[0, 0]]:
            if miles(lat, lng, y, x) < near: run.append([round(y, 4), round(x, 4)])
            else:
                if len(run) > 1: res.append(run)
                run = []
    return res

def elevation(s, w, n, e, N=400, z=11):
    tiles, v = {}, []
    for i in range(N):
        a = n - (n-s)*i/(N-1)
        ty = (1 - math.asinh(math.tan(math.radians(a)))/math.pi)/2 * 2**z
        for j in range(N):
            tx = (w + (e-w)*j/(N-1) + 180)/360 * 2**z
            key = (int(tx), int(ty))
            if key not in tiles:
                url = f'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{key[0]}/{key[1]}.png'
                tiles[key] = Image.open(io.BytesIO(urllib.request.urlopen(url).read())).convert('RGB').load()
            r, g, b = tiles[key][int(tx % 1*256), int(ty % 1*256)]
            v.append(round(r*256 + g + b/256 - 32768))
    return {'s': s, 'w': w, 'n': n, 'e': e, 'N': N, 'v': v}

def save(name, obj):
    with gzip.open(name, 'wt') as f:
        json.dump(obj, f, separators=(',', ':'))

def main(cid):
    c = json.load(open('build/cities.json'))[cid]
    lat, lng = c['lat'], c['lng']
    dy, dx = MILES/69.05, MILES/(69.17*math.cos(math.radians(lat)))
    parts = []
    for st in c['states']:
        subprocess.run(['curl', '-fsSL', '--retry', '3', '-o', f'{st}.pbf', f'https://download.geofabrik.de/north-america/us/{st}-latest.osm.pbf'], check=True)
        subprocess.run(['osmium', 'extract', '-b', f'{lng-dx},{lat-dy},{lng+dx},{lat+dy}', '-s', 'smart', '-S', 'types=multipolygon,boundary', f'{st}.pbf', '-o', f'part-{st}.osm.pbf', '--overwrite'], check=True)
        parts.append(f'part-{st}.osm.pbf')
    subprocess.run(['osmium', 'merge', *parts, '-o', 'city.osm.pbf', '--overwrite'], check=True)
    D, streets, box = build('city.osm.pbf', lat, lng)
    if not D['coast']: D['coast'] = natural_earth('ne_50m_coastline', lat, lng)
    if not D['bord4']: D['bord4'] = natural_earth('ne_10m_admin_1_states_provinces_lines', lat, lng)
    D['bord2'] = natural_earth('ne_50m_admin_0_boundary_lines_land', lat, lng)
    D['dem'] = elevation(*box)
    save(f'{cid}.city', {'r': 0.75, 'ring': [lat, lng, MILES], 'car': bool(c.get('car')), 'data': D})
    save(f'{cid}.streets', streets)
    print({k: len(v) for k, v in D.items() if k != 'dem'}, 'streets', len(streets))

if __name__ == '__main__':
    main(sys.argv[1])
