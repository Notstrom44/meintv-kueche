#!/usr/bin/env python3
"""Holt den Fußball-Spielplan (Bundesliga, 2. und 3. Liga, DFB-Pokal) von OpenLigaDB
(freie Datenbank, ohne Anmeldung) und schreibt ihn kompakt für die Programm-Küche.

Aufruf: fixtures.py spielplan.json
Fehler sind nicht schlimm – dann gibt es eben keine Paarungen.
"""
import datetime as dt
import json
import sys
import urllib.request

API = 'https://api.openligadb.de'


def get(path):
    req = urllib.request.Request(API + path, headers={'Accept': 'application/json', 'User-Agent': 'MeinTV-Kueche/1'})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode('utf-8'))


def main():
    out_path = sys.argv[1]
    today = dt.date.today()
    season = today.year if today.month >= 7 else today.year - 1
    wanted = {'bl1': ('bl1', 'Bundesliga'), 'bl2': ('bl2', '2. Bundesliga'), 'bl3': ('bl3', '3. Liga')}
    leagues = []
    try:
        for lg in get('/getavailableleagues'):
            if int(lg.get('leagueSeason') or 0) != season:
                continue
            sc = (lg.get('leagueShortcut') or '').lower()
            name = lg.get('leagueName') or ''
            if sc in wanted:
                leagues.append((lg['leagueShortcut'], wanted[sc][0], wanted[sc][1]))
            elif 'pokal' in name.lower() and 'dfb' in name.lower() and 'frauen' not in name.lower():
                leagues.append((lg['leagueShortcut'], 'pokal', 'DFB-Pokal'))
    except Exception as e:
        print(f'Ligen nicht abrufbar: {e}', file=sys.stderr)
    if not leagues:  # Rückfall auf die üblichen Kürzel
        leagues = [('bl1', 'bl1', 'Bundesliga'), ('bl2', 'bl2', '2. Bundesliga'), ('bl3', 'bl3', '3. Liga'),
                   ('dfb', 'pokal', 'DFB-Pokal')]

    lo = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)
    hi = lo + dt.timedelta(days=8)  # eine Woche voraus (Sport-Seite)
    out = []
    for shortcut, comp, label in leagues:
        try:
            matches = get(f'/getmatchdata/{shortcut}/{season}')
        except Exception as e:
            print(f'{label}: {e}', file=sys.stderr)
            continue
        n = 0
        for m in matches:
            raw = m.get('matchDateTimeUTC') or ''
            try:
                k = dt.datetime.fromisoformat(raw.replace('Z', '+00:00'))
            except Exception:
                continue
            if k.tzinfo is None:
                k = k.replace(tzinfo=dt.timezone.utc)
            if not (lo <= k <= hi):
                continue
            t1, t2 = m.get('team1') or {}, m.get('team2') or {}
            out.append({'c': comp, 'l': label, 'k': k.isoformat(),
                        'a': {'n': t1.get('teamName', ''), 's': t1.get('shortName', '')},
                        'b': {'n': t2.get('teamName', ''), 's': t2.get('shortName', '')}})
            n += 1
        print(f'{label} ({shortcut}/{season}): {n} Spiele im Zeitraum')
    out += europe(lo, hi)
    json.dump(out, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False)


# Europapokal (Champions League, Europa League, Conference League) – OpenLigaDB hat die nicht
# zuverlässig, deshalb der freie Spielplan von ESPN. DAZN/Prime/RTL+ liefern kein Fernsehprogramm,
# ohne Spielplan fehlten diese Spiele auf der Sport-Seite komplett.
EUROPE = [('uefa.champions', 'cl', 'Champions League'),
          ('uefa.europa', 'el', 'Europa League'),
          ('uefa.europa.conf', 'ecl', 'Conference League')]


def europe(lo, hi):
    out = []
    days = []
    d = lo.date() - dt.timedelta(days=1)
    while d <= hi.date():
        days.append(d.strftime('%Y%m%d'))
        d += dt.timedelta(days=1)
    for path, comp, label in EUROPE:
        seen = set()
        n = 0
        for day in days:
            url = f'https://site.api.espn.com/apis/site/v2/sports/soccer/{path}/scoreboard?dates={day}'
            try:
                req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'MeinTV-Kueche/1'})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.loads(r.read().decode('utf-8'))
            except Exception as e:
                print(f'{label} {day}: {e}', file=sys.stderr)
                continue
            for ev in data.get('events') or []:
                eid = ev.get('id')
                if eid in seen:
                    continue
                try:
                    k = dt.datetime.fromisoformat((ev.get('date') or '').replace('Z', '+00:00'))
                except Exception:
                    continue
                if not (lo <= k <= hi):
                    continue
                comp_ = ((ev.get('competitions') or [{}])[0].get('competitors')) or []
                home = next((c for c in comp_ if c.get('homeAway') == 'home'), None)
                away = next((c for c in comp_ if c.get('homeAway') == 'away'), None)
                if not home or not away:
                    continue

                def team(c):
                    t = c.get('team') or {}
                    return {'n': t.get('displayName', ''), 's': t.get('shortDisplayName', '')}

                seen.add(eid)
                out.append({'c': comp, 'l': label, 'k': k.isoformat(), 'a': team(home), 'b': team(away)})
                n += 1
        print(f'{label} (ESPN): {n} Spiele im Zeitraum')
    return out


if __name__ == '__main__':
    main()
