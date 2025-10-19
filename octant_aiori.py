"""
Octant-style manual-entry geolocation app (single-file) - updated
Features added in this version:
- Single "Location" input field accepts formats like: (12.8630352, 77.43797789999999) or 12.8630352,77.43797789999999
- Persistent storage in data.json (probes saved permanently)
- Reuse saved probe entries via a dropdown (auto-fill form)
- Paste raw AIORI Ping / DNS / Traceroute reports; the app extracts RTTs automatically
- Map updates whenever probes are added/deleted; stored map at static/maps/map.html
- Delete per-probe and Clear All

Run:
  python octant_aiori_manual_entry_app_with_location_input.py

Dependencies:
  pip install flask folium

"""

import os
import re
import json
import math
import time
from pathlib import Path
from statistics import mean
from flask import Flask, render_template, request, redirect, url_for, jsonify
import folium

# ----------------- Config -----------------
APP_ROOT = Path(__file__).parent.resolve()
TEMPLATES_DIR = APP_ROOT / "templates"
STATIC_DIR = APP_ROOT / "static"
MAPS_DIR = STATIC_DIR / "maps"
DATA_FILE = APP_ROOT / "data.json"

for d in (TEMPLATES_DIR, MAPS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# ----------------- Write template if missing -----------------
INDEX_HTML = '''<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Octant Manual Probe Entry (location input)</title>
  <style>
    body { font-family: Arial, sans-serif; margin: 12px; }
    .grid { display: grid; grid-template-columns: 1fr 480px; gap: 12px; }
    textarea { width: 100%; height: 120px; font-family: monospace; }
    input[type=text], input[type=number], select { width: 100%; padding:6px; box-sizing: border-box; }
    button { padding:8px 12px; }
    table { width:100%; border-collapse: collapse; margin-top: 12px; }
    th, td { border:1px solid #ddd; padding:6px; text-align:left; }
    .small { font-size:0.9rem; color:#555; }
    iframe { width:100%; height:520px; border:1px solid #ccc; }
    label { font-weight: bold; }
  </style>
</head>
<body>
  <h2>Octant-style IP Geolocation — Manual Probe Entry</h2>
  <p class="small">Paste AIORI raw reports (Ping / DNS / Traceroute) for each probe, enter probe name and <b>Location</b> in form <code>(lat, lon)</code>, then click <b>Add Probe</b>. Probes are saved to <code>data.json</code>.</p>

  <div class="grid">
    <div>
      <form method="post" action="/add_probe">
        <label>Use saved probe (auto-fill):</label>
        <select id="saved_select">
          <option value="">-- choose saved probe --</option>
          {% for p in probes %}
            <option value="{{p['id']}}">{{p['name']}} ({{p['lat']}}, {{p['lon']}})</option>
          {% endfor %}
        </select>
        <br><br>

        <label>Probe name:</label>
        <input name="name" id="name" type="text" required>

        <label>Location (lat,lng) — single field (example: (12.8630352, 77.43797789999999))</label>
        <input name="location" id="location" type="text" placeholder="(12.8630352, 77.43797789999999)" required>

        <h4>Ping report (paste whole report)</h4>
        <textarea name="ping_report" id="ping_report" placeholder="Paste ping output here..."></textarea>

        <h4>DNS report (paste whole report)</h4>
        <textarea name="dns_report" id="dns_report" placeholder="Paste DNS report here..."></textarea>

        <h4>Traceroute report (paste whole report)</h4>
        <textarea name="trace_report" id="trace_report" placeholder="Paste traceroute output here..."></textarea>

        <p style="margin-top:8px;"><button type="submit">Add Probe</button>
        <a href="/clear_all" onclick="return confirm('Remove ALL probes?')">Clear all probes</a></p>
      </form>

      <h3>Saved probes</h3>
      {% if probes %}
      <table>
        <thead><tr><th>Name</th><th>Lat</th><th>Lon</th><th>Ping ms</th><th>DNS ms</th><th>Trace ms</th><th>Avg ms</th><th>Actions</th></tr></thead>
        <tbody>
        {% for p in probes %}
          <tr>
            <td>{{p['name']}}</td>
            <td>{{p['lat']}}</td>
            <td>{{p['lon']}}</td>
            <td>{{p.get('ping_ms','-')}}</td>
            <td>{{p.get('dns_ms','-')}}</td>
            <td>{{p.get('trace_ms','-')}}</td>
            <td>{{'%.2f' % p['avg_latency']}}</td>
            <td><a href="/delete/{{p['id']}}" onclick="return confirm('Delete probe {{p['name']}}?')">Delete</a></td>
          </tr>
        {% endfor %}
        </tbody>
      </table>
      {% else %}
        <p><em>No probes yet. Add one using the form.</em></p>
      {% endif %}

    </div>

    <div>
      <h3>Live Map</h3>
      <iframe src="/map" id="mapframe"></iframe>
      <p class="small">Map updates when probes are added or deleted. Select a saved probe to auto-fill the form.</p>
    </div>
  </div>

<script>
// Wire up saved probe dropdown to autofill form
const savedSelect = document.getElementById('saved_select');
const probes = {{ probes|tojson }};
savedSelect.addEventListener('change', function(){
  const id = this.value;
  if(!id){ document.getElementById('name').value=''; document.getElementById('location').value=''; return; }
  const p = probes.find(x => x.id === id);
  if(p){
    document.getElementById('name').value = p.name;
    document.getElementById('location').value = '(' + p.lat + ', ' + p.lon + ')';
    document.getElementById('ping_report').value = p._raw_ping || '';
    document.getElementById('dns_report').value = p._raw_dns || '';
    document.getElementById('trace_report').value = p._raw_trace || '';
  }
});
</script>
</body>
</html>
'''

index_path = TEMPLATES_DIR / 'index.html'
if not index_path.exists():
    index_path.write_text(INDEX_HTML, encoding='utf8')

# ----------------- Parsers -----------------

def parse_ping_report(text: str):
    if not text:
        return None
    m = re.search(r'RTT\s*\(AVG\.?\)\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    m = re.search(r'rtt\s+[^=]+=\s*[0-9\.]+/([0-9\.]+)/[0-9\.]+', text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    m = re.search(r'RTT\s*\(AVG\.?\).*?([0-9]+\.[0-9]+)', text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    # Linux ping 'min/avg/max/mdev = 1.234/2.345/3.456/0.123 ms'
    m = re.search(r'min/avg/max(?:/mdev)?\s*=\s*[0-9\.]+/([0-9\.]+)/[0-9\.]+', text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


def parse_dns_report(text: str):
    if not text:
        return None
    m = re.search(r'Authoritative Zone\s*(.*?)(?:\n\s*\n|TLD Zone|TLD Zone:|Root Zone|$)', text, re.IGNORECASE | re.DOTALL)
    auth = m.group(1) if m else text
    vals = []
    for line in auth.splitlines():
        line = line.strip()
        if not line:
            continue
        m2 = re.search(r'([0-9]+(?:\.[0-9]+)?)\s*$', line)
        if m2:
            try:
                vals.append(float(m2.group(1)))
            except:
                pass
    if vals:
        return float(mean(vals))
    all_floats = re.findall(r'([0-9]+\.[0-9]+)', text)
    cand = [float(x) for x in all_floats if 0.1 < float(x) < 2000]
    if cand:
        return float(mean(cand))
    return None


def parse_traceroute_report(text: str):
    if not text:
        return None
    vals = []
    for line in text.splitlines():
        parts = re.findall(r'([0-9]+\.[0-9]+)', line)
        if len(parts) >= 3:
            for i in range(len(parts)-2):
                try:
                    maxv = float(parts[i])
                    avgv = float(parts[i+1])
                    minv = float(parts[i+2])
                    if minv - 0.0001 <= avgv <= maxv + 0.0001:
                        vals.append(avgv)
                except:
                    continue
    if vals:
        return float(mean(vals))
    m = re.findall(r'Rtt\s*Avg\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
    if m:
        return float(mean([float(x) for x in m]))
    return None

# ----------------- Persistence -----------------

def load_probes():
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding='utf8'))
        except Exception:
            return []
    return []


def save_probes(probes):
    DATA_FILE.write_text(json.dumps(probes, indent=2), encoding='utf8')

# ----------------- Utility: parse combined location string -----------------

def parse_location_field(s: str):
    """Accept formats:
       (lat, lon)
       lat, lon
       lat lon
       returns (lat, lon) or raises ValueError
    """
    if not s:
        raise ValueError('empty location')
    # remove parentheses
    s2 = s.strip()
    s2 = s2.strip('()')
    # replace multiple separators with single comma
    s2 = re.sub(r'\s*,\s*', ',', s2)
    s2 = re.sub(r'\s+', ' ', s2)
    # now accept comma or space
    if ',' in s2:
        parts = [p.strip() for p in s2.split(',') if p.strip()]
    else:
        parts = s2.split()
    if len(parts) < 2:
        raise ValueError('need two coords')
    lat = float(parts[0])
    lon = float(parts[1])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError('coords out of range')
    return lat, lon

# ----------------- Geolocation math -----------------

def compute_avg_latency(ping_ms, dns_ms, trace_ms):
    vals = [x for x in (ping_ms, dns_ms, trace_ms) if x is not None]
    if not vals:
        return 0.0
    return float(mean(vals))


def latency_to_distance_km(latency_ms, speed_km_per_ms=100.0):
    return (latency_ms / 2.0) * speed_km_per_ms


def compute_weighted_center(probes):
    lat_sum = lon_sum = total_w = 0.0
    for p in probes:
        d = p.get('distance_km')
        if not d or d <= 0:
            continue
        w = 1.0 / d
        lat_sum += p['lat'] * w
        lon_sum += p['lon'] * w
        total_w += w
    if total_w == 0:
        return None
    return {'lat': lat_sum / total_w, 'lon': lon_sum / total_w}

# ----------------- Map drawing -----------------

def draw_map(probes, center, out_path):
    if center:
        m = folium.Map(location=[center['lat'], center['lon']], zoom_start=5)
    elif probes:
        m = folium.Map(location=[probes[0]['lat'], probes[0]['lon']], zoom_start=5)
    else:
        m = folium.Map(location=[20.5937, 78.9629], zoom_start=5)

    for p in probes:
        popup = f"{p['name']}\nPing:{p.get('ping_ms','-')} ms\nDNS:{p.get('dns_ms','-')} ms\nTrace:{p.get('trace_ms','-')} ms\nAvg:{p.get('avg_latency',0):.2f} ms"
        folium.Marker([p['lat'], p['lon']], popup=popup, icon=folium.Icon(color='blue')).add_to(m)
        if p.get('distance_km'):
            folium.Circle([p['lat'], p['lon']], radius=max(500, p['distance_km']*1000), color='blue', fill=False).add_to(m)

    if center:
        folium.Marker([center['lat'], center['lon']], popup='Estimated center', icon=folium.Icon(color='red')).add_to(m)

    m.save(str(out_path))

# ----------------- Flask app -----------------
app = Flask(__name__)

@app.route('/')
def home():
    probes = load_probes()
    center = compute_weighted_center(probes)
    map_path = MAPS_DIR / 'map.html'
    draw_map(probes, center, map_path)
    return render_template('index.html', probes=probes)

@app.route('/map')
def map_frame():
    map_file = MAPS_DIR / 'map.html'
    if not map_file.exists():
        draw_map([], None, map_file)
    return map_file.read_text(encoding='utf8')

@app.route('/add_probe', methods=['POST'])
def add_probe():
    name = request.form.get('name')
    location = request.form.get('location')
    ping_report = request.form.get('ping_report', '')
    dns_report = request.form.get('dns_report', '')
    trace_report = request.form.get('trace_report', '')

    try:
        lat, lon = parse_location_field(location)
    except Exception as e:
        return f"Invalid location: {e}", 400

    ping_ms = parse_ping_report(ping_report)
    dns_ms = parse_dns_report(dns_report)
    trace_ms = parse_traceroute_report(trace_report)

    avg_latency = compute_avg_latency(ping_ms, dns_ms, trace_ms)
    distance_km = latency_to_distance_km(avg_latency)

    probes = load_probes()
    new = {
        'id': str(int(time.time()*1000)),
        'name': name,
        'lat': lat,
        'lon': lon,
        'ping_ms': ping_ms,
        'dns_ms': dns_ms,
        'trace_ms': trace_ms,
        'avg_latency': avg_latency,
        'distance_km': distance_km,
        # store raw reports so we can reuse them in the dropdown autofill
        '_raw_ping': ping_report,
        '_raw_dns': dns_report,
        '_raw_trace': trace_report
    }
    probes.append(new)
    save_probes(probes)
    return redirect('/')

@app.route('/delete/<probe_id>')
def delete_probe(probe_id):
    probes = load_probes()
    probes = [p for p in probes if p.get('id') != probe_id]
    save_probes(probes)
    return redirect('/')

@app.route('/clear_all')
def clear_all():
    save_probes([])
    return redirect('/')

if __name__ == '__main__':
    print('Starting Octant manual-entry app — templates written to:', TEMPLATES_DIR)
    app.run(debug=True, port=5002)
