#!/usr/bin/env python3
"""Mein TV – Programm-Küche.

Führt mehrere XMLTV-Dateien (Programmquellen) zu EINER kleinen Datei zusammen, die die
App schnell laden kann, und ergänzt bei Fußball-Übertragungen die Paarung
(„DFB-Pokal“ → „FC Bayern – Magdeburg“) aus dem Spielplan.

Aufruf:
  epg_kitchen.py --out guide.json.gz --report bericht.txt \
      [--fixtures spielplan.json] quelle1.xml[.gz] quelle2.xml[.gz] …

Die Quellen werden in der angegebenen Reihenfolge bevorzugt (erste = beste).
Nur Standardbibliothek – läuft ohne Installation bei GitHub.
"""
import argparse
import datetime as dt
import gzip
import json
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET

WINDOW_BEFORE_H = 3      # so weit zurück (laufende Sendungen)
WINDOW_AFTER_H = 54      # so weit voraus (heute + morgen bis in die Nacht)
SPORT_DAYS = 6           # Sport-Tagesprogramm: so viele Tage voraus (nur Sport-Übertragungen)
DESC_MAX = 220
MIN_PROGS = 4            # weniger Sendungen = Quelle für diesen Sender zu dünn

# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------

# Nur Bildqualität und „Deutschland“ zählen nicht – „Austria“, „CH“ usw. unterscheiden echte
# Sender (Sky Sport Austria 1 ≠ Sky Sport 1) und bleiben deshalb drin.
_NOISE = re.compile(r'\b(4k|8k|uhd|fhd|hd|sd|1080[pi]?|720p|hevc|raw|de|ger|germany|deutschland)\b')


def norm(s):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode().lower()
    s = s.replace('+', ' plus ').replace('&', ' ')
    s = re.sub(r'\.(de|at|ch|tv|com)\b', ' ', s)
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def chan_key(name):
    """Grober Schlüssel, um gleiche Sender aus verschiedenen Quellen zusammenzulegen."""
    k = _NOISE.sub(' ', norm(name))
    return re.sub(r'\s+', '', k)


_TIME = re.compile(r'^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?\s*([+-]\d{2}):?(\d{2})?')


def xmltv_time(s):
    if not s:
        return None
    m = _TIME.match(s.strip())
    if not m:
        return None
    g = [int(x) if x else 0 for x in m.groups()[:6]]
    t = dt.datetime(g[0], g[1], g[2], g[3], g[4], g[5], tzinfo=dt.timezone.utc)
    if m.group(7):
        sign = -1 if m.group(7).startswith('-') else 1
        t -= dt.timedelta(hours=sign * int(m.group(7)[1:]), minutes=sign * int(m.group(8) or 0))
    return t


def open_any(path):
    with open(path, 'rb') as f:
        head = f.read(2)
    return gzip.open(path, 'rb') if head == b'\x1f\x8b' else open(path, 'rb')


def text_of(el, tag):
    """Bevorzugt deutschen Text, sonst den ersten."""
    best = None
    for c in el.findall(tag):
        t = (c.text or '').strip()
        if not t:
            continue
        lang = (c.get('lang') or '').lower()
        if lang.startswith('de'):
            return t
        if best is None:
            best = t
    return best or ''


# ---------------------------------------------------------------------------
# Quellen lesen
# ---------------------------------------------------------------------------

def read_source(path, t_from, t_to):
    """→ {xmltv_id: {'names': set, 'progs': [(start, stop, title, sub, desc)]}}"""
    chans = {}
    try:
        with open_any(path) as fh:
            for _ev, el in ET.iterparse(fh, events=('end',)):
                if el.tag == 'channel':
                    cid = (el.get('id') or '').strip()
                    if cid:
                        c = chans.setdefault(cid, {'names': set(), 'progs': []})
                        for dn in el.findall('display-name'):
                            if dn.text and dn.text.strip():
                                c['names'].add(dn.text.strip())
                    el.clear()
                elif el.tag == 'programme':
                    cid = (el.get('channel') or '').strip()
                    st, sp = xmltv_time(el.get('start')), xmltv_time(el.get('stop'))
                    if cid and st and sp and sp > t_from and st < t_to and sp > st:
                        title = text_of(el, 'title')
                        if title:
                            sub = text_of(el, 'sub-title')
                            desc = text_of(el, 'desc')
                            c = chans.setdefault(cid, {'names': set(), 'progs': []})
                            c['progs'].append((st, sp, title, sub, desc))
                    el.clear()
    except Exception as e:  # kaputte Datei: das Gelesene trotzdem nutzen
        print(f'  ! {os.path.basename(path)}: {e}', file=sys.stderr)
    for cid, c in chans.items():
        # Zusätze in Klammern („Heimatkanal (Sky)“, „ZDF select (Logo VOD)“) → auch ohne
        for n in list(c['names']):
            m = re.match(r'^(.*\S)\s*\((sky|logo vod|engl\.?|ger|de|deutsch|hd)\)$', n, re.I)
            if m:
                c['names'].add(m.group(1))
        # Schweizer Listen kennzeichnen die deutschsprachige Fassung mit „D“ („Sky Sport 1 D“)
        for n in list(c['names']):
            m = re.match(r'^(.*\S)\s+\(?D\)?$', n)
            if m:
                c['names'].add(m.group(1))
        if not c['names']:
            # ID als Name: "ZDF.de" → "ZDF"
            c['names'].add(re.sub(r'\.[a-z]{2,3}$', '', cid, flags=re.I))
    return chans


def tidy(progs):
    progs.sort(key=lambda p: p[0])
    out = []
    for p in progs:
        if out and p[0] < out[-1][1]:
            # Überschneidung (doppelte Einträge) → den späteren nur nehmen, wenn er wirklich neu ist
            if p[0] == out[-1][0]:
                continue
            out[-1] = (out[-1][0], p[0]) + out[-1][2:]
        out.append(p)
    return out


def dead(progs, now):
    """Programm unbrauchbar? (zu wenig, oder in den nächsten Stunden fast nur „Sendepause“)"""
    if len(progs) < 8:
        return True
    soon = [p for p in progs if p[1] > now and p[0] < now + dt.timedelta(hours=12)]
    if not soon:
        return True
    pause = sum(1 for p in soon if re.search(r'sendepause|kein programm|no programme|programmpause|off air', p[2], re.I))
    return pause > len(soon) * 0.6


# ---------------------------------------------------------------------------
# Fußball: Paarungen aus dem Spielplan ergänzen
# ---------------------------------------------------------------------------

SPORT_CHAN = re.compile(r'sky sport|dazn|sport1|sport 1|sportdigital|magenta ?sport|eurosport|das erste|^ard|zdf|sat ?1|rtl|prosieben maxx|servus|orf|srf|amazon|prime')
FOOTBALL = re.compile(r'bundesliga|3\. ?liga|dfb|pokal|fu(ss|ß)ball|konferenz|supercup|relegation', re.I)
FOREIGN = re.compile(r'premier league|champions league|europa league|conference league|la ?liga|serie a|ligue 1|'
                     r'eredivisie|super lig|primeira|mls|nfl|nba|nhl|tennis|golf|formel|handball|darts|eishockey|'
                     r'basketball|admiral|osterreich|österreich|schweiz|frauen|u ?21|u ?19|wm[- ]quali|em[- ]quali|'
                     r'klassiker der woche|highlights|zusammenfassung|magazin|goal rush', re.I)
GENERIC_TEAM_WORDS = {'fc', 'sv', 'vfb', 'vfl', 'tsg', 'sc', 'ssv', 'bv', 'borussia', 'eintracht', 'fortuna',
                      'union', 'sport', 'club', 'verein', 'spvgg', 'kickers', 'munchen', 'berlin', 'hamburg',
                      'stuttgart', 'koln', '1', '04', '05', '1860', '1899', '1909', '96', '98', 'ii'}


def team_tokens(team):
    names = {norm(team.get('n', '')), norm(team.get('s', ''))}
    toks = set()
    for n in names:
        if len(n) >= 3:
            toks.add(n)
        for w in n.split():
            if len(w) >= 4 and w not in GENERIC_TEAM_WORDS:
                toks.add(w)
    return toks


def mentions(text, team):
    t = ' ' + norm(text) + ' '
    return any(f' {tok} ' in t for tok in team_tokens(team))


def competition_of(title):
    t = title.lower()
    if 'champions league' in t:
        return 'cl'
    if 'europa league' in t:
        return 'el'
    if 'conference league' in t:
        return 'ecl'
    if 'pokal' in t or 'dfb' in t:
        return 'pokal'
    if '3. liga' in t or '3.liga' in t:
        return 'bl3'
    if '2. bundesliga' in t or '2.bundesliga' in t or 'zweite liga' in t:
        return 'bl2'
    if 'bundesliga' in t:
        return 'bl1'
    return None


def team_name(t):
    """Kurzname, außer er ist ein Kürzel wie „S04“ – dann der volle Name ohne „FC“ usw."""
    short, full = (t.get('s') or '').strip(), (t.get('n') or '').strip()
    if short and not (len(short) <= 4 and short.upper() == short):
        return short
    full = re.sub(r'^(1\. )?(FC|SV|VfL|VfB|TSG|SC|SpVgg|BV|TSV|FSV)\s+', '', full)
    return full or short


def label(m):
    return f"{team_name(m['a'])} – {team_name(m['b'])}"


def sport_line(cname, title, sub, desc, start, stop, fixtures):
    if not fixtures or not SPORT_CHAN.search(norm(cname)):
        return None
    head = title + ' ' + (sub or '')
    if not FOOTBALL.search(head) or FOREIGN.search(head) or FOREIGN.search(cname):
        return None
    # Nur bei erkennbar deutschem Wettbewerb – sonst lieber nichts als etwas Falsches
    comp = competition_of(head)
    if comp is None:
        return None
    cands = []
    for m in fixtures:
        if comp and m['c'] != comp:
            continue
        k = m['k']
        # Sendung beginnt meist vor dem Anpfiff (Vorberichte), endet nach dem Spiel
        if start - dt.timedelta(minutes=15) <= k <= start + dt.timedelta(minutes=90) and k < stop:
            cands.append(m)
    if not cands:
        return None
    text = f'{title} {sub or ""} {desc or ""}'
    # Steht die Paarung schon im Titel, nichts ergänzen
    for m in cands:
        if mentions(title, m['a']) and mentions(title, m['b']):
            return None
    if 'konferenz' in text.lower():
        same = [m for m in cands if abs((m['k'] - cands[0]['k']).total_seconds()) < 1800]
        return 'Konferenz: ' + ' · '.join(label(m) for m in same[:9])
    hits = [m for m in cands if mentions(text, m['a']) or mentions(text, m['b'])]
    both = [m for m in hits if mentions(text, m['a']) and mentions(text, m['b'])]
    if both:
        return label(both[0])
    if len(hits) == 1:
        return label(hits[0])
    if len(cands) == 1:
        return label(cands[0])
    return 'Eines dieser Spiele: ' + ' · '.join(label(m) for m in cands[:5])


# ---------------------------------------------------------------------------
# Sport-Tagesprogramm: alle Live-Übertragungen der Sportsender (für „Heute im Sport“)
# ---------------------------------------------------------------------------

SPORT_TV = re.compile(r'sky sport|sky bundesliga|dazn|sport ?1|eurosport|sportdigital|magenta ?sport|more than sports|'
                      r'servus|das erste|^ard$|^zdf$|^rtl$|^sat ?1$|prosieben maxx|nitro|dmax|^one$|motorvision|red bull')
LIVE = re.compile(r'(^|\W)live(\W|$)', re.I)
NOT_LIVE = re.compile(r'highlights|zusammenfassung|magazin|wiederholung|classics|klassiker|re-live|relive|'
                      r'news|vorbericht|countdown|doku|reportage|talk|der tag|spieltag kompakt|best of', re.I)
SPORTS = [
    ('Darts', r'darts|\bpdc\b|world darts'),
    ('Snooker', r'snooker'),
    ('Fußball', r'fu(ss|ß)ball|bundesliga|pokal|champions league|europa league|conference league|premier league|\bpl\b|'
                r'la ?liga|serie a|ligue 1|uefa|dfb|\b(wm|em)\b|länderspiel|eredivisie|supercup|3\. liga|2\. liga|mls'),
    ('Tennis', r'tennis|atp|wta|davis cup|wimbledon|open\b'),
    ('Motorsport', r'formel|\bf1\b|\bf2\b|motogp|moto gp|nascar|dtm|rallye|rally|indycar|\bwec\b|le mans|superbike|motorsport'),
    ('Handball', r'handball|\bhbl\b|\behf\b'),
    ('Basketball', r'basketball|\bnba\b|\bbbl\b|euroleague'),
    ('Eishockey', r'eishockey|\bnhl\b|\bdel\b|ice hockey'),
    ('Darts', r'darts|\bpdc\b'),
    ('Golf', r'golf|\bpga\b|ryder cup'),
    ('Wintersport', r'\bski|biathlon|skispringen|rodeln|\bbob\b|langlauf|eisschnelllauf|eiskunstlauf|snowboard|nordische'),
    ('Radsport', r'radsport|\brad\b|tour de france|giro d|vuelta|cycling'),
    ('Kampfsport', r'boxen|\bufc\b|\bmma\b|\bwwe\b|wrestling|kampf'),
    ('American Football', r'\bnfl\b|american football|super bowl'),
    ('Volleyball', r'volleyball'),
    ('Snooker', r'snooker'),
    ('Leichtathletik', r'leichtathletik|marathon|athletics'),
]
SPORTS = [(n, re.compile(p, re.I)) for n, p in SPORTS]


def sport_kind(text):
    for name, rx in SPORTS:
        if rx.search(text):
            return name
    return 'Sport'


def nice_channel(names):
    """Den gängigsten Sendernamen wählen („Sky Sport 1“ statt „SKY SPORT 1 HD“ oder Kennungen)."""
    cands = [n for n in names if not re.search(r'\.(de|at|ch)$|@|^\d+$', n)] or list(names)
    cands.sort(key=lambda n: (n.isupper(), len(n)))
    return cands[0]


GENERAL_TV = re.compile(r'^(das erste|ard|zdf|rtl|sat ?1|servus|dmax|one|nitro|rtl nitro|prosieben maxx)')
EXTRA_NOT_LIVE = re.compile(r'analyse|interview|pressekonferenz|fahrerparade|notebook|highlight|skylights|es folgt|'
                            r'tactical feed|multiview|alle tore|show|gottesdienst|wetten,? dass|vorschau|studio\b(?!.*live)|'
                            r'\(lang=|debatte|doppelpass|sport ?talk|stammtisch|warm-?up|vor dem spiel|nach dem spiel', re.I)


def teams_key(text):
    """„Hannover 96 - Hertha BSC“ und „Hannover – Hertha“ → ('hannover', 'hertha')."""
    t = re.sub(r'^.*?:\s*', '', text or '')
    m = re.search(r'([^\W\d][\w.\' ]+?)\s+[-–]\s+([^\W\d][\w.\' ]+)', t)
    if not m:
        return None
    def first(side):
        words = [w for w in norm(side).split() if len(w) >= 4 and w not in {'fc', 'vfl', 'tsv', 'eintracht', 'borussia'}]
        return words[0] if words else norm(side)[:6]
    return first(m.group(1)), first(m.group(2))


def sport_events(order, fixtures, t_from, t_to, base_min):
    """Live-Sport aller Sportarten. Wiederholungen, Magazine, Talk und Platzhalter fliegen raus,
    dieselbe Übertragung auf mehreren Sendern wird zusammengefasst."""
    events = []
    for e in order:
        cname = nice_channel(e['names'])
        n = norm(' '.join(e['names']))
        if not SPORT_TV.search(n) or re.search(r'austria|osterreich|schweiz|\bch\b|\bat\b|\buk\b|italia|france|espa|blue sport|\borf\b', n):
            continue
        general = bool(GENERAL_TV.search(norm(cname)))
        for st, sp, title, sub, desc in e['progs']:
            if sp <= t_from or st >= t_to:
                continue
            head = f'{title} {sub or ""}'
            if not LIVE.search(head) or NOT_LIVE.search(head) or EXTRA_NOT_LIVE.search(head):
                continue
            if (sp - st).total_seconds() < 25 * 60:
                continue
            if norm(title) in {norm(x) for x in e['names']}:
                continue  # Platzhalter („blue Sport 10 Live“)
            # Sportart zuerst aus Titel/Untertitel; die Beschreibung nur bei reinen Sportsendern
            kind = sport_kind(head)
            if kind == 'Sport' and not general:
                kind = sport_kind(f'{head} {desc or ""}')
            if kind == 'Sport':
                continue  # unklar, was das ist (Shows, Gottesdienst …) – lieber weglassen
            clean = re.sub(r'^\s*live\s*(pl|bl)?\s*[:\-–]?\s*', '', title, flags=re.I).strip() or title
            clean = re.sub(r'\s*live\s*$', '', clean, flags=re.I).strip() or clean
            pair = sport_line(cname, title, sub, desc, st, sp, fixtures) or ''
            s_min = int(st.timestamp() // 60)
            ident = norm(pair) if pair else norm(clean)
            teams = teams_key(pair) or teams_key(clean)

            def is_same(ev):
                if abs(ev['_s'] - s_min) > 45:
                    return False
                if ev['_id'] == ident or (teams and ev['_tk'] == teams):
                    return True
                a, b = sorted((ev['_id'], ident), key=len)
                return len(a) >= 15 and b.startswith(a)

            same = next((ev for ev in events if is_same(ev)), None)
            if same is None:
                same = {'_s': s_min, '_id': ident, '_tk': teams,
                        's': s_min - base_min, 'd': int((sp - st).total_seconds() // 60),
                        't': clean, 'x': (sub or '')[:120], 'k': kind, 'c': [], 'p': pair}
                events.append(same)
            elif s_min < same['_s'] and not general:
                same['_s'] = s_min
                same['s'] = s_min - base_min
            if cname not in same['c'] and len(same['c']) < 3:
                same['c'].append(cname)
    for ev in events:
        ev.pop('_s', None)
        ev.pop('_id', None)
        ev.pop('_tk', None)
    return sorted(events, key=lambda v: (v['s'], v['k'] != 'Fußball', v['t']))


# ---------------------------------------------------------------------------
# Fußball-Spielplan in das Sport-Tagesprogramm einbauen: JEDES Spiel der 1./2./3. Liga und des
# DFB-Pokals erscheint – auch wenn ein Sender (z. B. DAZN) kein Fernsehprogramm liefert.
# ---------------------------------------------------------------------------

LEAGUE_LABEL = {'bl1': '1. Bundesliga', 'bl2': '2. Bundesliga', 'bl3': '3. Liga', 'pokal': 'DFB-Pokal',
                'cl': 'Champions League', 'el': 'Europa League', 'ecl': 'Conference League'}
BERLIN = dt.timezone(dt.timedelta(hours=1))  # Winterzeit genügt für die Wochentags-/Uhrzeit-Regeln grob


def _local(k):
    # Sommerzeit (letzter So im März bis letzter So im Oktober) grob berücksichtigen
    off = 2 if 4 <= k.month <= 9 or (k.month == 3 and k.day >= 25) or (k.month == 10 and k.day < 25) else 1
    return k.astimezone(dt.timezone(dt.timedelta(hours=off)))


def rights_channels(comp, k, conference):
    """Übliche Sender laut Rechtevergabe 2025–2029 – nur, wenn das Fernsehprogramm nichts liefert."""
    t = _local(k)
    wd, h = t.weekday(), t.hour + t.minute / 60  # Mo=0 … So=6
    if comp == 'bl1':
        if wd == 4:
            return ['Sky Sport Bundesliga']
        if wd == 5:
            if h < 17:
                return ['DAZN'] if conference else ['Sky Sport Bundesliga']
            return ['Sky Sport Bundesliga', 'Sky Sport Top Event']
        if wd == 6:
            return ['DAZN']  # DAZN 1 oder 2 – steht vorher nicht sicher fest
        return ['DAZN'] if conference else ['Sky Sport Bundesliga / DAZN']
    if comp == 'bl2':
        return ['Sky Sport Bundesliga']
    if comp == 'bl3':
        return ['MagentaSport']
    if comp == 'pokal':
        return ['Sky Sport']
    # Saison 2026/27: Champions League bei DAZN, das Dienstag-Topspiel (21 Uhr) bei Prime Video
    if comp == 'cl':
        if wd == 1 and h >= 20.5 and not conference:
            return ['DAZN', 'Prime Video']
        return ['DAZN']
    # Europa League / Conference League: alle Spiele bei RTL+ (einzelne auch bei RTL/Nitro, Sky)
    if comp in ('el', 'ecl'):
        return ['RTL+']
    return []


def nice_league_channels(comp, chans):
    """3. Liga: „Sport 1 – myTeamTV“ & Co. als „MagentaSport“ zeigen (dort laufen alle Spiele);
    Free-TV-Sender (ARD, MDR …) bleiben dabei."""
    if comp != 'bl3':
        return chans
    out = []
    for c in chans:
        n = norm(c)
        name = 'MagentaSport' if ('myteam' in n or 'magenta' in n or 'sport 1' in n or 'sport1' in n) else c
        if name not in out:
            out.append(name)
    if 'MagentaSport' not in out:
        out.insert(0, 'MagentaSport')
    return out


def football_program(events, fixtures, base_min):
    """Ersetzt die Fußball-Einträge der deutschen Ligen durch den vollständigen Spielplan
    (mit Sendern aus dem Fernsehprogramm, sonst laut Rechtevergabe) und fügt Konferenzen hinzu."""
    if not fixtures:
        return events

    def ev_start(ev):
        return dt.datetime.fromtimestamp((base_min + ev['s']) * 60, dt.timezone.utc)

    used = set()
    out = []
    # Spiele mit gleichem Anpfiff in derselben Liga → Konferenz
    groups = {}
    for m in fixtures:
        groups.setdefault((m['c'], m['k']), []).append(m)
    for (comp, k), ms in sorted(groups.items(), key=lambda x: x[0][1]):
        league = LEAGUE_LABEL.get(comp, '')
        if not league:
            continue
        s_min = int(k.timestamp() // 60) - base_min
        if len(ms) >= 2:
            chans = []
            for i, ev in enumerate(events):
                if ev['k'] != 'Fußball' or i in used:
                    continue
                txt = f"{ev['t']} {ev['x']} {ev['p']}".lower()
                if 'konferenz' in txt and abs((ev_start(ev) - k).total_seconds()) <= 45 * 60 and \
                        (competition_of(txt) in (None, comp)):
                    used.add(i)
                    chans += [c for c in ev['c'] if c not in chans]
            out.append({'s': s_min, 'd': 120, 't': 'Konferenz', 'x': '',
                        'k': 'Fußball', 'c': nice_league_channels(comp, chans or rights_channels(comp, k, True))[:3],
                        'p': ' · '.join(label(m) for m in ms[:9]), 'g': league, 'o': 0,
                        'r': 0 if chans else 1})
        for m in ms:
            chans = []
            for i, ev in enumerate(events):
                if ev['k'] != 'Fußball' or i in used:
                    continue
                if abs((ev_start(ev) - k).total_seconds()) > 60 * 60:
                    continue
                txt = f"{ev['t']} {ev['x']} {ev['p']}"
                if 'konferenz' in txt.lower():
                    continue
                if mentions(txt, m['a']) and mentions(txt, m['b']):
                    used.add(i)
                    chans += [c for c in ev['c'] if c not in chans]
            out.append({'s': s_min, 'd': 115, 't': label(m), 'x': '',
                        'k': 'Fußball', 'c': nice_league_channels(comp, chans or rights_channels(comp, k, False))[:3],
                        'p': '', 'g': league, 'o': 1, 'r': 0 if chans else 1})
    rest = [ev for i, ev in enumerate(events) if i not in used]
    return out + rest


def load_fixtures(path):
    if not path or not os.path.exists(path):
        return []
    try:
        raw = json.load(open(path, encoding='utf-8'))
    except Exception as e:
        print(f'  ! Spielplan unlesbar: {e}', file=sys.stderr)
        return []
    out = []
    for m in raw:
        try:
            k = dt.datetime.fromisoformat(m['k'].replace('Z', '+00:00'))
            if k.tzinfo is None:
                k = k.replace(tzinfo=dt.timezone.utc)
            out.append({'c': m['c'], 'k': k, 'a': m['a'], 'b': m['b'], 'l': m.get('l', '')})
        except Exception:
            pass
    return out


# ---------------------------------------------------------------------------
# Hauptteil
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--report', required=True)
    ap.add_argument('--fixtures')
    ap.add_argument('sources', nargs='+')
    a = ap.parse_args()

    now = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
    t_from = now - dt.timedelta(hours=WINDOW_BEFORE_H)
    t_to = now + dt.timedelta(hours=WINDOW_AFTER_H)
    t_sport = now + dt.timedelta(days=SPORT_DAYS)
    base_min = int(t_from.timestamp() // 60)

    report = [f'Programm-Küche {now.isoformat()}']
    merged = {}   # chan_key → {'names', 'ids', 'progs', 'src'}
    merged_ids = {}
    order = []
    for prio, path in enumerate(a.sources):
        src = os.path.basename(path).split('.xml')[0]
        if not os.path.exists(path) or os.path.getsize(path) < 200:
            report.append(f'- {src}: fehlt/leer')
            continue
        chans = read_source(path, t_from, t_sport)
        used = added = improved = 0
        for cid, c in chans.items():
            progs = tidy(c['progs'])
            if len(progs) < MIN_PROGS:
                continue
            keys = [k for k in [chan_key(cid)] + [chan_key(n) for n in sorted(c['names'])] if k]
            # Nur über eine genau gleiche Kennung bzw. einen genau gleichen Namen zusammenlegen
            hit = merged_ids.get(cid.lower()) or next((merged[k] for k in keys if k in merged), None)
            if hit is None:
                entry = {'names': set(), 'ids': set(), 'progs': progs, 'src': src}
                order.append(entry)
                added += 1
            else:
                entry = hit
                # Eine spätere Quelle ersetzt das Programm nur, wenn das bisherige unbrauchbar ist
                if dead(entry['progs'], now) and not dead(progs, now):
                    entry['progs'] = progs
                    entry['src'] = src
                    improved += 1
            # Kennung nur bei eindeutigen Einträgen übernehmen (nicht bei Sammel-Einträgen)
            if hit is None or len(set(keys)) <= 2:
                entry['ids'].add(cid)
                merged_ids.setdefault(cid.lower(), entry)
            # Namen nur übernehmen, wenn sie nicht schon einem ANDEREN Sender gehören –
            # sonst verschmelzen z. B. Sammel-Einträge („Sky Sport 1/3/5 …“) fremde Sender
            for n in c['names']:
                k = chan_key(n)
                if not k:
                    continue
                owner = merged.get(k)
                # Beim Zusammenlegen nur Namen übernehmen, die dieser Sender schon trägt –
                # weitere Namen eines Sammel-Eintrags („Sky Sport Austria 1“) gehören nicht dazu
                if owner is entry or (owner is None and hit is None):
                    merged[k] = entry
                    entry['names'].add(n)
            used += 1
        diag = []
        for cid, c in chans.items():
            if any(re.match(r'^sky sport (\d+|bundesliga 1|news|mix)\b', norm(n)) for n in c['names']):
                cur = next((p for p in c['progs'] if p[0] <= now < p[1]), None)
                diag.append(f"    {sorted(c['names'])[0]}: {cur[2] if cur else '-'}")
        report.extend(sorted(diag)[:14])
        report.append(f'- {src}: {len(chans)} Sender gelesen, {used} mit Programm, {added} neu, {improved} verbessert')

    fixtures = load_fixtures(a.fixtures)
    report.append(f'Spielplan: {len(fixtures)} Spiele')

    out_ch = []
    total = sport_hits = 0
    for e in order:
        cname = sorted(e['names'], key=len)[0]
        progs = []
        for st, sp, title, sub, desc in e['progs']:
            if st >= t_to:
                continue  # Fernsehzeitung nur heute + morgen; weiter voraus nur fürs Sport-Programm
            d = (desc or '').strip()
            if len(d) > DESC_MAX:
                d = d[:DESC_MAX].rsplit(' ', 1)[0] + ' …'
            line = sport_line(' '.join(e['names']), title, sub, desc, st, sp, fixtures)
            if line:
                sport_hits += 1
            row = [int(st.timestamp() // 60) - base_min, int((sp - st).total_seconds() // 60), title, sub or '', d]
            if line:
                row.append(line)
            progs.append(row)
        total += len(progs)
        out_ch.append({'n': sorted(e['names'])[:8], 'i': sorted(e['ids'])[:6], 's': e['src'], 'p': progs})

    sport = [
        {'c': m['c'], 'l': m['l'], 'k': int(m['k'].timestamp() // 60), 'a': label(m).split(' – ')[0],
         'b': label(m).split(' – ')[1]}
        for m in fixtures if t_from <= m['k'] <= t_to
    ]
    events = sport_events(order, fixtures, t_from, t_sport, base_min)
    events = football_program(events, [f for f in fixtures if t_from <= f['k'] <= t_sport], base_min)
    events.sort(key=lambda v: (v['s'], v.get('o', 2), v['t']))
    report.append(f'Sport-Tagesprogramm: {len(events)} Live-Übertragungen '
                  f'({", ".join(sorted({e["k"] for e in events}))})')
    for ev in events[:400]:
        st = dt.datetime.fromtimestamp((base_min + ev['s']) * 60, dt.timezone.utc) + dt.timedelta(hours=1)
        report.append(f"  SPORT {st:%a %H:%M} {ev['d']:>3}m {(ev.get('g') or ev['k'])[:13]:<13} {ev['t'][:55]:<55} "
                      f"{ev['p'][:40]:<40} {' / '.join(ev['c'])}")
    doc = {'v': 1, 'ts': int(now.timestamp()), 'base': base_min, 'ch': out_ch, 'sport': sport, 'events': events}
    raw = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    with gzip.open(a.out, 'wb', compresslevel=9) as f:
        f.write(raw)
    report.append(f'Ergebnis: {len(out_ch)} Sender, {total} Sendungen, {sport_hits} Fußball-Paarungen ergänzt, '
                  f'{len(sport)} Spiele im Zeitraum, {len(raw) // 1024} KB roh, {os.path.getsize(a.out) // 1024} KB gepackt')
    open(a.report, 'w', encoding='utf-8').write('\n'.join(report) + '\n')
    print('\n'.join(report))


if __name__ == '__main__':
    main()
