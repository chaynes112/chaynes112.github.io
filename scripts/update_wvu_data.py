"""Build wvu-data.json: the WVU data ESPN doesn't carry, pulled from the official sources.

  Rifle schedule, venue, field   wvusports.com (Sidearm schedule data embedded in the page)
  Rifle records (every team)     ncaarifle.org team results (the NCAA's official rifle scoring system)
  Rifle ranks                    ncaa.com CRCA Top 20
  GARC conference records/rank   conference-marked matches on the GARC schools' own schedules
  Baseball schedule              wvusports.com (used until ESPN posts the season)
  Soccer conference standings    sunbeltsports.org (men), big12sports.com (women)
  Soccer opponents' conf. ranks  the opponent's conference site (ESPN says which conference)
  Soccer national ranks          unitedsoccercoaches.org (ESPN's copy of the poll stopped updating)
  Team abbreviations/conference  ESPN
  Tournament names, Season Ended wvusports.com schedules (every sport ESPN covers), WVU rank from ESPN
  Basketball NET rankings        ncaa.com (every team; the AP and Coaches ranks come from ESPN on the page)
  Sissonville High School        MaxPreps' data API (schedules, scores, records, every sport)
  Sissonville broadcasts         nfhsnetwork.com and wvmetronewstv.com (games they stream)

Run by .github/workflows/update-wvu-data.yml. Any source that fails is left out of the file, and the
page falls back to the values typed into index.html for that part.
Usage: python scripts/update_wvu_data.py [output.json]
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'
NOW = datetime.now(timezone.utc)
TODAY = NOW.astimezone(ET).date()
SEASON_START = date(TODAY.year if TODAY.month >= 7 else TODAY.year - 1, 7, 1)   # rifle season: fall through March
log = lambda *a: print(*a, file=sys.stderr)


def get(url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=45) as r:
        return r.read().decode('utf-8', 'replace')


def get_json(url):
    return json.loads(get(url))


def text(s):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', s))).strip()


# ---------- Sidearm (Nuxt) schedule pages: data is in <script id="__NUXT_DATA__"> as a flattened array ----------
def nuxt_payload(page):
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    a = json.loads(m.group(1))
    memo = {}

    def r(i):
        if i in memo:
            return memo[i]
        v = a[i]
        if isinstance(v, list):
            if v and isinstance(v[0], str) and v[0] in ('Reactive', 'ShallowReactive', 'Ref', 'ShallowRef', 'EmptyRef', 'EmptyShallowRef'):
                out = r(v[1]) if len(v) > 1 else None
                memo[i] = out
                return out
            if v and v[0] == 'Set':
                return [r(x) for x in v[1:]]
            if v and v[0] == 'Date':
                return v[1]
            out = []
            memo[i] = out
            out.extend(r(x) if isinstance(x, int) else x for x in v)
            return out
        if isinstance(v, dict):
            out = {}
            memo[i] = out
            for k, x in v.items():
                out[k] = r(x) if isinstance(x, int) and x >= 0 else (None if x == -1 else x)
            return out
        return v
    return r(0)


def sidearm_games(url):
    """All games on a Sidearm Nuxt schedule page, plus the schedule's own conference abbreviation."""
    sch = nuxt_payload(get(url))['pinia']['schedule']['schedules']
    if not sch:
        raise RuntimeError('no schedule data in ' + url)
    s = next(iter(sch.values()))
    return s['games'], (s.get('conference') or {}).get('abbreviation')


# ---------- team names: every source spells them differently ----------
ALIASES = {
    'ga southern': 'georgia southern', 'uab': 'alabama birmingham', 'army west point': 'army', 'ohio st': 'ohio state',
    'murray': 'murray state', 'murray st': 'murray state', 'alaska': 'alaska fairbanks', 'uaf': 'alaska fairbanks',
    'jax state': 'jacksonville state', 'jacksonville st': 'jacksonville state', 'morehead': 'morehead state',
    'morehead st': 'morehead state', 'the citadel': 'citadel', 'john jay college': 'john jay', 'vmi (mixed)': 'vmi',
    'mississippi': 'ole miss', 'massachusetts institute of technology': 'mit', 'schreiner': 'schreiner university',
    'usafa': 'air force', 'usna': 'navy',
    'wvu': 'west virginia', 'jsu': 'jacksonville state', 'utm': 'ut martin',   # ncaa.com CRCA poll short names
    'charleston': 'college of charleston', 'st john s': 'st johns',
}


def norm(name):
    n = re.sub(r'^\s*(#\s*\d+|no\.\s*\d+)\s+', '', name or '', flags=re.I).lower().strip()   # "#13 Army", "No. 4 Nebraska"
    n = re.sub(r'[.’\'-]', ' ', n)
    n = re.sub(r'\s+', ' ', n).strip()
    return ALIASES.get(n, n)


# ---------- ESPN: abbreviations (WVU, UK, NEB, COFC) and baseball conferences ----------
def espn_teams(path='basketball/mens-college-basketball'):
    d = get_json(f'https://site.api.espn.com/apis/site/v2/sports/{path}/teams?limit=1000')
    out = {}
    for t in (x['team'] for x in d['sports'][0]['leagues'][0]['teams']):
        out[norm(t['location'])] = t
    return out


try:
    ESPN = espn_teams()
except Exception as e:  # abbreviations then fall back to school names
    log('ESPN teams failed:', e)
    ESPN = {}


# schools ESPN doesn't list (not Division I in basketball), as rifle results abbreviate them
SHORT = {'alaska fairbanks': 'UAF', 'mount aloysius': 'MAC', 'massachusetts institute of technology': 'MIT', 'mit': 'MIT',
         'john jay': 'JJAY', 'norwich': 'NOR', 'north georgia': 'UNG', 'schreiner university': 'SCH'}


def abbr(name):
    t = ESPN.get(norm(name))
    if t:
        return t['abbreviation'].upper()
    return SHORT.get(norm(name)) or re.sub(r'^\s*(#\s*\d+|no\.\s*\d+)\s+', '', name).strip()


# ---------- small formatting helpers ----------
AP_STATES = {'Ala.': 'AL', 'Alaska': 'AK', 'Ariz.': 'AZ', 'Ark.': 'AR', 'Calif.': 'CA', 'Colo.': 'CO', 'Conn.': 'CT', 'Del.': 'DE',
             'Fla.': 'FL', 'Ga.': 'GA', 'Hawaii': 'HI', 'Idaho': 'ID', 'Ill.': 'IL', 'Ind.': 'IN', 'Iowa': 'IA', 'Kan.': 'KS',
             'Ky.': 'KY', 'La.': 'LA', 'Maine': 'ME', 'Md.': 'MD', 'Mass.': 'MA', 'Mich.': 'MI', 'Minn.': 'MN', 'Miss.': 'MS',
             'Mo.': 'MO', 'Mont.': 'MT', 'Neb.': 'NE', 'Nev.': 'NV', 'N.H.': 'NH', 'N.J.': 'NJ', 'N.M.': 'NM', 'N.Y.': 'NY',
             'N.C.': 'NC', 'N.D.': 'ND', 'Ohio': 'OH', 'Okla.': 'OK', 'Ore.': 'OR', 'Pa.': 'PA', 'R.I.': 'RI', 'S.C.': 'SC',
             'S.D.': 'SD', 'Tenn.': 'TN', 'Texas': 'TX', 'Utah': 'UT', 'Vt.': 'VT', 'Va.': 'VA', 'Wash.': 'WA', 'W.Va.': 'WV',
             'Wis.': 'WI', 'Wyo.': 'WY', 'D.C.': 'DC'}


def place(loc):
    """'Morgantown, W.Va.' -> 'Morgantown, WV'"""
    if not loc or ',' not in loc:
        return loc or None
    city, st = loc.rsplit(',', 1)
    st = st.strip()
    return city.strip() + ', ' + AP_STATES.get(st, AP_STATES.get(st.replace(' ', ''), st))


def when(g):
    """Sidearm dates are local Eastern; returns (UTC ISO string, time TBA?)"""
    local = datetime.fromisoformat(g['date'])
    tba = bool(g.get('tbd')) or not (g.get('time') or '').strip() or (g.get('time') or '').strip().upper() == 'TBA'
    if tba:
        local = local.replace(hour=12, minute=0)   # noon ET keeps the date right in every US time zone
    return local.replace(tzinfo=ET).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), tba


def rec_str(w, l, t=0):
    return f'{w}-{l}' + (f'-{t}' if t else '')


def ordinal(n):
    return f'{n}' + ('th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th'))


def tba_or(v):
    return v if v and v.strip() else None


# ======================================== RIFLE ========================================
def rifle_results(unfinished=()):
    """Every match on ncaarifle.org this season -> overall W-L-T per team (head-to-head inside each match).
    unfinished: MatchIds still being shot (last day today or later) -- their partial scores aren't results yet."""
    page = get('http://ncaarifle.org/Home/TeamResults', {
        'Filtered': 'True', 'SelectedTeamId': '0', 'SelectedSort': 'date',
        'DateFilterStart': SEASON_START.strftime('%m/%d/%Y'), 'DateFilterEnd': TODAY.strftime('%m/%d/%Y')})
    matches = defaultdict(list)
    for row in re.findall(r'<tr.*?</tr>', page, re.S):
        m = re.search(r'MatchId=(\d+)', row)
        if not m or m.group(1) in unfinished:
            continue
        c = [text(x) for x in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)]
        try:
            agg = int(c[5])
        except (IndexError, ValueError):
            continue
        if agg > 0:   # the site keeps some empty duplicate matches with 0 scores
            matches[m.group(1)].append((norm(c[0]), c[2], agg))
    if len(matches) < 3:
        raise RuntimeError('ncaarifle.org returned almost no matches')
    rec = defaultdict(lambda: [0, 0, 0])
    for teams in matches.values():
        for a in teams:
            for b in teams:
                if a is not b:
                    rec[a[0]][0 if a[2] > b[2] else 1 if a[2] < b[2] else 2] += 1
    return rec, matches


def crca_ranks():
    page = get('https://www.ncaa.com/rankings/rifle/nc/crca')
    t = re.search(r'<table.*?</table>', page, re.S)
    ranks = {}
    for row in re.findall(r'<tr.*?</tr>', t.group(0), re.S):
        c = [text(x) for x in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)]
        if len(c) >= 2 and c[0].isdigit():
            ranks[norm(c[1])] = int(c[0])
    if len(ranks) < 10:
        raise RuntimeError('CRCA table not found')
    return ranks


# GARC members and where each publishes its schedule with conference matches marked.
# Kentucky's site doesn't mark them, but every GARC match has at least one of these five in it.
GARC_SIDEARM = {'army': 'https://goarmywestpoint.com/sports/rifle/schedule',
                'memphis': 'https://gotigersgo.com/sports/rifle/schedule',
                'akron': 'https://gozips.com/sports/rifle/schedule'}
GARC_LEGACY = {'navy': 'https://navysports.com/sports/rifle/schedule'}
GARC = {'west virginia', 'navy', 'army', 'kentucky', 'memphis', 'akron'}
# other rifle conferences, for the opponent's Conference row and Conf. rank
# Patriot Rifle Conference members per alaskananooks.com (2026-27)
RIFLE_CONF = {t: 'PRC' for t in ('alaska fairbanks', 'air force', 'nebraska', 'ohio state', 'ole miss', 'tcu', 'utep')}
# PRC Championships (first day): left out of the PRC regular-season record. Ohio State's schedule, 2026-27. Update each season.
PRC_CHAMP = date(2027, 2, 5)

# Teams that withdrew from a WVU meet, by the meet's first day (ET). They stay in the Opponents list, marked (Withdrew).
WITHDREW = {
    '2026-11-14': ['Ole Miss'],   # WVU Fall Classic: FAA ground stop kept them from reaching Morgantown (sportsmississippi.com, Nov 14, 2026)
}


def legacy_conf_games(url):
    """Older Sidearm pages: (date, opponent) for each game marked with the conference badge."""
    page = get(url)
    out = []
    for li in re.split(r'<li[^>]*class="sidearm-schedule-game ', page)[1:]:
        conf = re.search(r'sidearm-schedule-game-conference-conference[^>]*>(.*?)</div>', li, re.S)
        if not conf or not text(conf.group(1)):
            continue
        d = re.search(r'sidearm-schedule-game-opponent-date[^>]*>\s*<span>([A-Z][a-z]{2}) (\d+)', li)
        o = re.search(r'sidearm-schedule-game-opponent-name[^>]*>(.*?)</div>', li, re.S)
        if d and o:
            mo = datetime.strptime(d.group(1), '%b').month
            yr = SEASON_START.year if mo >= 7 else SEASON_START.year + 1
            out.append((date(yr, mo, int(d.group(2))), norm(text(o.group(1)))))
    return out


def garc_standings(wvu_games, matches):
    """Conference W-L for every GARC team, from conference-marked games (scores from ncaarifle.org)."""
    pairs = set()

    def add(team, d, opp):
        if opp in GARC and team != opp:
            pairs.add((d, frozenset((team, opp))))
    for g in wvu_games:
        if g['conference']:
            add('west virginia', datetime.fromisoformat(g['date']).date(), norm((g['opponent'] or {}).get('title')))
    for team, url in GARC_SIDEARM.items():
        try:
            for g in sidearm_games(url)[0]:
                if g['conference']:
                    add(team, datetime.fromisoformat(g['date']).date(), norm((g['opponent'] or {}).get('title')))
        except Exception as e:
            log('GARC schedule failed:', team, e)
    for team, url in GARC_LEGACY.items():
        try:
            for d, opp in legacy_conf_games(url):
                add(team, d, opp)
        except Exception as e:
            log('GARC schedule failed:', team, e)
    # scores: the ncaarifle.org match on that date with both teams in it
    by_day = defaultdict(list)
    for teams in matches.values():
        day = teams[0][1]   # "Oct. 03"
        mo = datetime.strptime(day.split('.')[0][:3], '%b').month
        yr = SEASON_START.year if mo >= 7 else SEASON_START.year + 1
        by_day[date(yr, mo, int(re.sub(r'\D', '', day)))].append({t[0]: t[2] for t in teams})
    conf = {t: [0, 0, 0] for t in GARC}
    for d, pair in pairs:
        a, b = sorted(pair)
        m = next((x for x in by_day.get(d, []) if a in x and b in x), None)
        if not m:
            continue   # not played yet (or not scored yet)
        if m[a] == m[b]:
            conf[a][2] += 1
            conf[b][2] += 1
        else:
            win, lose = (a, b) if m[a] > m[b] else (b, a)
            conf[win][0] += 1
            conf[lose][1] += 1
    return conf


def match_day(day):
    """ncaarifle.org's 'Oct. 03' -> a date in this season."""
    mo = datetime.strptime(day.split('.')[0][:3], '%b').month
    return date(SEASON_START.year if mo >= 7 else SEASON_START.year + 1, mo, int(re.sub(r'\D', '', day)))


def prc_standings(matches):
    """PRC W-L-T for every member: head-to-head results between PRC teams in every ncaarifle.org match before the
    championships. The PRC publishes no standings; its members count every match against another member as a
    conference match (Ohio State's schedule marks them all), and coaches quote it as the PRC head-to-head record."""
    conf = {t: [0, 0, 0] for t in RIFLE_CONF}
    for teams in matches.values():
        if match_day(teams[0][1]) >= PRC_CHAMP:
            continue
        prc = [t for t in teams if t[0] in conf]
        for a in prc:
            for b in prc:
                if a is not b:
                    conf[a[0]][0 if a[2] > b[2] else 1 if a[2] < b[2] else 2] += 1
    return conf


def conf_rank(conf, team):
    pct = lambda r: (r[0] + r[2] / 2) / sum(r) if sum(r) else 0.5   # no conference matches yet counts as even
    return ordinal(1 + sum(pct(r) > pct(conf[team]) for r in conf.values())) + ' of ' + str(len(conf))


def rifle_schedule():
    """Every match on ncaarifle.org's schedule this season: [{id, start, end, teams}] (dates are ET calendar days)."""
    page = get('http://ncaarifle.org/Home/Schedule', {
        'Filtered': 'True', 'SelectedTeamId': '0',
        'DateFilterStart': SEASON_START.strftime('%m/%d/%Y'), 'DateFilterEnd': (TODAY + timedelta(days=200)).strftime('%m/%d/%Y')})
    out, start, end = [], None, None
    for row in re.findall(r'<tr class="Level[12]Item">.*?</tr>', page, re.S):
        if 'Level1Item' in row:
            # "November 14, 2026", "November 14 - 15, 2026" or "November 30 - December 1, 2026"
            m = re.search(r'([A-Z][a-z]+) (\d{1,2})(?: - (?:([A-Z][a-z]+) )?(\d{1,2}))?, (\d{4})', text(row))
            if not m:
                start = end = None
                continue
            mon1, d1, mon2, d2, yr = m.groups()
            start = datetime.strptime(f'{mon1} {d1} {yr}', '%B %d %Y').date()
            end = datetime.strptime(f'{mon2 or mon1} {d2 or d1} {yr}', '%B %d %Y').date()
            if end < start:   # "December 31 - January 1"
                end = end.replace(year=end.year + 1)
            continue
        results = re.search(r'Schedule_Results">(.*?)</td>', row, re.S)
        mid = re.search(r'Scorecard\?MatchId=(\d+)', row)
        if start and mid and results:
            # before scores: "Kentucky, Nebraska, ..."; once scores are in: "WVU: 1769, UK: 1756, ..." (short names)
            teams = [re.sub(r':\s*\d+\s*$', '', x).strip() for x in text(results.group(1)).split(', ')]
            out.append({'id': mid.group(1), 'start': start, 'end': end, 'teams': teams})
    if not out:
        raise RuntimeError('ncaarifle.org schedule returned no matches')
    return out


def scorecard_teams(mid):
    """Team names on a match's ncaarifle.org scorecard, spelled the way the Cloudflare Worker reports them."""
    page = get(f'http://ncaarifle.org/Home/Scorecard?MatchId={mid}')
    names = [text(re.sub(r'<img[^>]*>', '', m)) for m in re.findall(r'class="teamName">(.*?)</div>', page, re.S)]
    if not names:
        raise RuntimeError(f'ncaarifle.org scorecard {mid} has no teams')
    return names


def rifle():
    games, conf_abbr = sidearm_games('https://wvusports.com/sports/rifle/schedule')
    try:
        schedule = rifle_schedule()
    except Exception as e:
        log('ncaarifle.org schedule failed:', e)
        schedule = []
    rec, matches = rifle_results({x['id'] for x in schedule if x['end'] >= TODAY})
    try:
        ranks = crca_ranks()
    except Exception as e:
        log('CRCA ranks failed:', e)
        ranks = {}
    conf = garc_standings(games, matches)
    prc = prc_standings(matches)
    # WVU's matches on ncaarifle.org, by first day, for the live scorecard link. The field comes from wvusports.com only:
    # ncaarifle.org keeps a team that withdrew (Ole Miss, 2026 Fall Classic, FAA ground stop) on the match listing.
    live = {x['start'].isoformat(): x for x in schedule if {'West Virginia', 'WVU'} & set(x['teams'])}
    known = set(rec) | set(ranks) | GARC   # real teams, as opposed to "GARC Championship (SB)" entries

    def team_rec(t, with_conf):
        r = rec.get(t, [0, 0, 0])
        s = rec_str(*r)
        cf = conf if t in conf else prc
        return s + (f' ({rec_str(*cf[t])})' if with_conf and t in cf else '')

    def field_line(name):
        t = norm(name)
        rk = ranks.get(t)
        return ' '.join(x for x in ['#' + str(rk) if rk else None, abbr(name.strip()), team_rec(t, True)] if x)

    # group: games of one tournament (or several opponents on the same day and site) are one event
    events = []
    for g in sorted(games, key=lambda g: g['date']):
        d = datetime.fromisoformat(g['date']).date()
        key = (g.get('tournament') or {}).get('title') or (g['date'][:10] + '|' + (g['location'] or ''))
        last = events[-1] if events else None
        if last and last['key'] == key and (d - last['last']).days <= 3:
            last['games'].append(g)
            last['last'] = max(last['last'], d)
        else:
            events.append({'key': key, 'games': [g], 'last': d})

    wv = {'rank': ranks.get('west virginia'), 'name': 'West Virginia', 'short': 'WVU', 'nick': 'Mountaineers',
          'logo': 'WVU_CARD_LOGO', 'record': team_rec('west virginia', True)}
    out = []
    for ev in events:
        first, gs = ev['games'][0], ev['games']
        start, tba = when(first)
        end = max(gs, key=lambda g: g.get('enddate') or g['date'])
        end_day = datetime.fromisoformat(end.get('enddate') or end['date']).date()
        through = None
        if end_day > datetime.fromisoformat(first['date']).date():
            t = datetime.fromisoformat(first['date']).time() if not tba else datetime.min.time().replace(hour=12)
            through = datetime.combine(end_day, t, ET).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        # kept as long as the page keeps it up: a multi-day meet until 15 h after 6 PM ET on its last day,
        # a one-day one until 15 h after its start (the page's FINAL_HOURS)
        over = (datetime.combine(end_day, datetime.min.time().replace(hour=18), ET) if through
                else datetime.fromisoformat(start.replace('Z', '+00:00'))) + timedelta(hours=15)
        if over < NOW:
            continue   # already over
        teams = []
        for g in gs:
            nm = ((g['opponent'] or {}).get('title') or '').strip()
            if norm(nm) in known and nm not in teams:
                teams.append(nm)
        nr = live.get(datetime.fromisoformat(first['date']).date().isoformat())
        venue = (first.get('facility') or {}).get('title')
        tv = tba_or((first.get('media') or {}).get('tv'))
        rows = [['Venue', venue or 'TBA']] + ([['Broadcast', tv]] if tv else [])
        # ncaarifle.org's live pages for this match; liveWindow: the card shows LIVE NOW on match days (see the page)
        mid = nr and nr['id']
        if mid:
            # the regular scorecard page: it updates during the match (the "Board" live pages stay blank)
            rows.append(['Live', {'text': 'Scorecard', 'href': f'http://ncaarifle.org/Home/Scorecard?MatchId={mid}'}])
        tourney = (first.get('tournament') or {}).get('title')
        game = {'date': start, 'where': place(first['location']), 'us': wv, 'rows': rows}
        if through:
            game['through'] = through
        if mid:
            game['liveWindow'] = True
            # live team scores (page asks the Cloudflare Worker, which reads ncaarifle.org's scorecard for this match);
            # names exactly as ncaarifle.org spells them, so the page can match the Worker's teams
            wd = WITHDREW.get(datetime.fromisoformat(first['date']).date().isoformat(), [])
            gone = {norm(t) for t in wd}
            on_card = scorecard_teams(mid)
            # ncaarifle.org drops a withdrawn team from the scorecard once scores post; keep it in the live line (N/A)
            on_card += [t for t in wd if norm(t) not in {norm(x) for x in on_card}]
            game['liveMatch'] = mid
            game['liveTeams'] = [{'name': t, 'short': abbr(t), **({'withdrew': True} if norm(t) in gone else {})} for t in on_card]
        if tba:
            game['timeTBA'] = True
        if tourney or len(teams) != 1:
            # a meet with a field: second column is headed Opponents, one team per row
            home = first.get('location_indicator') == 'H'
            game.update({'prefix': 'at' if home or tourney else first['at_vs'],
                         'them': {'name': tourney or ' / '.join(t.strip() for t in teams) or ((first['opponent'] or {}).get('title') or 'TBA').strip(),
                                  'logo': 'wvu-logo.png' if home else ((first['opponent'] or {}).get('image') or {}).get('fullpath'),
                                  'noOutline': home},
                         'noOpp': True, 'pairs': [['Conference', conf_abbr, None], ['Conf. rank', conf_rank(conf, 'west virginia'), None]]})
            out_teams = [t for t in WITHDREW.get(datetime.fromisoformat(first['date']).date().isoformat(), []) if norm(t) not in {norm(x) for x in teams}]
            if teams or out_teams:
                # by CRCA rank (unranked last, then by name), withdrawn teams included in their rank's place
                both = sorted([(t, False) for t in teams] + [(t, True) for t in out_teams],
                              key=lambda x: (ranks.get(norm(x[0])) or 999, norm(x[0])))
                game.update({'oppHead': 'Opponents', 'field': [{'text': field_line(t), 'note': '(Withdrew)'} if gone else field_line(t)
                                                               for t, gone in both]})
        else:
            o = first['opponent']
            t = norm(o['title'])
            game.update({'prefix': first['at_vs'],
                         'them': {'rank': ranks.get(t), 'name': o['title'].strip(), 'short': abbr(o['title'].strip()),
                                  'nick': o.get('mascot') or None, 'logo': (o.get('image') or {}).get('fullpath'),
                                  'record': team_rec(t, True)},
                         'pairs': [['Conference', conf_abbr, conf_abbr if t in GARC else RIFLE_CONF.get(t)],
                                   ['Conf. rank', conf_rank(conf, 'west virginia'), conf_rank(conf, t) if t in GARC else conf_rank(prc, t) if t in prc else None]]})
        out.append(game)
    return out


# ======================================== BASEBALL ========================================
BASEBALL_TEAMS = None


def espn_conference(name, season):
    global BASEBALL_TEAMS
    if BASEBALL_TEAMS is None:   # ESPN numbers teams separately per sport
        BASEBALL_TEAMS = espn_teams('baseball/college-baseball')
    t = BASEBALL_TEAMS.get(norm(name))
    if not t:
        return None
    for yr in (season, season - 1):   # next season's conference isn't posted until close to the season
        try:
            team = get_json(f'https://sports.core.api.espn.com/v2/sports/baseball/leagues/college-baseball/seasons/{yr}/teams/{t["id"]}')
            ref = (team.get('groups') or {}).get('$ref')
            if ref:
                g = get_json(ref.replace('http:', 'https:'))
                name = g.get('shortName') or g.get('name')
                return None if 'Division' in (name or '') else name   # a team listed under no conference
        except Exception:
            continue
    return None


def baseball():
    games, conf_abbr = sidearm_games('https://wvusports.com/sports/baseball/schedule')
    played = [g for g in games if (g.get('result') or {}).get('status') in ('W', 'L', 'T')]
    w = sum(g['result']['status'] == 'W' for g in played)
    l = sum(g['result']['status'] == 'L' for g in played)
    cw = sum(g['result']['status'] == 'W' and g['conference'] for g in played)
    cl = sum(g['result']['status'] == 'L' and g['conference'] for g in played)
    season = datetime.fromisoformat(games[0]['date']).year if games else TODAY.year
    out = []
    for g in sorted(games, key=lambda g: g['date']):
        start, tba = when(g)
        if datetime.fromisoformat(start.replace('Z', '+00:00')) < NOW - timedelta(hours=4):
            continue
        o = g['opponent'] or {}
        nm = (o.get('title') or 'TBA').strip()
        tv = tba_or((g.get('media') or {}).get('tv'))
        game = {'date': start, 'where': place(g['location']), 'prefix': g['at_vs'],
                'us': {'name': 'West Virginia', 'short': 'WVU', 'nick': 'Mountaineers', 'logo': 'WVU_CARD_LOGO',
                       'record': f'{w}-{l} ({cw}-{cl})'},
                'them': {'name': nm, 'short': abbr(nm), 'nick': o.get('mascot') or None,
                         'logo': (o.get('image') or {}).get('fullpath')},
                'pairs': [['Conference', conf_abbr, espn_conference(nm, season)]],
                'rows': [['Venue', (g.get('facility') or {}).get('title') or 'TBA']] + ([['Broadcast', tv]] if tv else [])}
        if not played:
            game['them']['record'] = '0-0 (0-0)'   # opponents' records only matter before ESPN takes over the card
        if tba:
            game['timeTBA'] = True
        out.append(game)
        if len(out) == 5:
            break
    return out


# ======================================== SOCCER STANDINGS ========================================
def sidearm_standings(url):
    page = get(url)
    table = []
    for row in re.findall(r'<tr.*?</tr>', page, re.S):
        c = [text(x) for x in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)]
        if not c or not c[0]:
            continue
        rec = next((x for x in c[1:] if re.fullmatch(r'\d+-\d+(-\d+)?', x)), None)
        if rec and c[0] not in (n for n, _ in table):
            table.append([c[0], rec if rec.count('-') == 2 else rec + '-0'])   # W-L-T, like the page counts them
    if len(table) < 4:
        raise RuntimeError('standings table not found: ' + url)
    return table


def soccer():
    out = {}
    try:
        out['usa.ncaa.m.1'] = sidearm_standings('https://sunbeltsports.org/standings.aspx?path=msoc')
    except Exception as e:
        log('Sun Belt standings failed:', e)
    try:
        # Big 12's standings page needs this season's id, which its soccer page links to
        sport = get('https://big12sports.com/sports/wsoc')
        sid = re.search(r'standings\.aspx\?standings=(\d+)&(?:amp;)?path=soc', sport).group(1)
        out['usa.ncaa.w.1'] = sidearm_standings(f'https://big12sports.com/standings.aspx?standings={sid}&path=soc')
    except Exception as e:
        log('Big 12 standings failed:', e)
    return out



# Opponents' conference ranks: ESPN says which conference each soccer team is in (its conference groups list
# their teams) but has no soccer standings, so the standings come from the conference's own site. Nearly every
# conference site is Sidearm (standings.aspx?path=msoc / wsoc); the SEC's is its own JSON API. Keyed by ESPN group abbreviation.
CONF_SITES = {'ACC': 'theacc.com', 'AEAST': 'americaeast.com', 'American': 'theamerican.org', 'ATL10': 'atlantic10.com',
              'ASUN': 'asunsports.org', 'BIGE': 'bigeast.com', 'BSOU': 'bigsouthsports.com', 'BIG10': 'bigten.org',
              'BIGW': 'bigwest.org', 'COLN': 'caasports.com', 'HORIZ': 'horizonleague.org', 'IVY': 'ivyleague.com',
              'Metro': 'maacsports.com', 'MVC': 'mvc-sports.com', 'MWEST': 'themw.com', 'NEC': 'northeastconference.org',
              'OVC': 'ovcsports.com', 'PAC12': 'pac-12.com', 'PATR': 'patriotleague.org', 'SOUTH': 'soconsports.com',
              'SUMM': 'thesummitleague.org', 'SBELT': 'sunbeltsports.org', 'WCC': 'wccsports.com', 'BSKY': 'bigskyconf.com',
              'CUSA': 'conferenceusa.com', 'MIDAM': 'getsomemaction.com', 'SLAND': 'southland.org', 'SWAC': 'swac.org',
              'UAC': 'uacsports.com'}
CONF_NAMES = {'SEC': 'SEC', 'ACC': 'ACC', 'Big 12': 'Big 12', 'AEAST': 'America East', 'American': 'American', 'ATL10': 'Atlantic 10',
              'ASUN': 'ASUN', 'BIGE': 'Big East', 'BSOU': 'Big South', 'BIG10': 'Big Ten', 'BIGW': 'Big West', 'COLN': 'CAA',
              'HORIZ': 'Horizon', 'IVY': 'Ivy League', 'Metro': 'MAAC', 'MVC': 'MVC', 'MWEST': 'Mountain West', 'NEC': 'NEC',
              'OVC': 'OVC', 'PAC12': 'Pac-12', 'PATR': 'Patriot', 'SOUTH': 'SoCon', 'SUMM': 'Summit', 'SBELT': 'Sun Belt',
              'WCC': 'WCC', 'BSKY': 'Big Sky', 'CUSA': 'CUSA', 'MIDAM': 'MAC', 'SLAND': 'Southland', 'SWAC': 'SWAC', 'UAC': 'UAC',
              'INDP': 'Independent'}
SOCCER_LEAGUES = {'usa.ncaa.m.1': ('5658', 'msoc'), 'usa.ncaa.w.1': ('20382', 'wsoc')}   # WVU's ESPN team id, Sidearm path
ESPN_CORE = 'https://sports.core.api.espn.com/v2/sports/soccer/leagues/'


def sec_standings():
    api = 'https://www.secsports.com/api/schedules'
    sid = next(x['id'] for x in get_json(api + '?per_page=100&filter%5Bsport_id%5D=9')['data'] if x.get('current'))
    rows = get_json(f'{api}/{sid}/standings?include=school')['data']
    return [[r['school']['name'], f"{r['conference_wins']}-{r['conference_loses']}-{r['conference_ties']}"] for r in rows]


def conf_table(abbr, path):
    if abbr == 'SEC':
        return sec_standings(), 'https://www.secsports.com/standings/soccer'
    if abbr == 'Big 12':
        sport = get('https://big12sports.com/sports/' + path)
        sid = re.search(r'standings\.aspx\?standings=(\d+)&(?:amp;)?path=soc', sport).group(1)
        url = f'https://big12sports.com/standings.aspx?standings={sid}&path=soc'
        return sidearm_standings(url), url
    url = f'https://{CONF_SITES[abbr]}/standings.aspx?path={path}'
    return sidearm_standings(url), url


def table_spot(table, team):
    """Row of an ESPN team in a conference table (names differ: 'FGCU *', 'App State', 'Vanderbilt Commodores')."""
    def n(x):
        x = re.sub(r'\s+-[a-z]+$|[*#!^]+', '', x.lower()).replace('st.', 'state')
        return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9 ]', '', x)).strip()
    names = [n(r[0]) for r in table]
    cands = {n(team.get(k) or '') for k in ('location', 'displayName', 'shortDisplayName', 'abbreviation', 'nickname')} - {''}
    hit = [i for i, x in enumerate(names) if x in cands]
    if not hit:   # school name then mascot (SEC): the shortest such name, so 'Texas' finds Texas Longhorns, not Texas A&M Aggies
        hit = [i for _, i in sorted((len(x), i) for i, x in enumerate(names) for c in cands if x.startswith(c + ' '))]
    return hit[0] if hit else None


def soccer_teams(league, wvu):
    """WVU's ESPN team and the opponents in its games from 15 hours ago on (the games the card can show), by ESPN id."""
    base = f'https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/teams/{wvu}/schedule'
    events = {e['id']: e for u in (base, base + '?fixture=true') for e in get_json(u).get('events', [])}
    cutoff = NOW - timedelta(hours=15)
    me, opps = None, {}
    for e in events.values():
        for c in e['competitions'][0]['competitors']:
            if c['id'] == wvu:
                me = c['team']
            elif datetime.fromisoformat(e['date'].replace('Z', '+00:00')) >= cutoff and not re.match(r'TBD\b', c['team'].get('location') or ''):
                opps[c['id']] = c['team']
    return me, opps


def soccer_opponent_ranks():
    out = {}
    for league, (wvu, path) in SOCCER_LEAGUES.items():
        try:
            opps = soccer_teams(league, wvu)[1]
            ranks = {}
            if opps:
                season = NOW.year
                groups = f'{ESPN_CORE}{league}/seasons/{season}/types/1/groups'
                for g in get_json(groups + '?limit=100')['items']:
                    gid = g['$ref'].split('/groups/')[1].split('?')[0]
                    if gid == '0':
                        continue
                    members = {t['$ref'].split('/teams/')[1].split('?')[0] for t in get_json(f'{groups}/{gid}/teams?limit=100').get('items', [])}
                    mine = [o for o in opps if o in members]
                    if not mine:
                        continue
                    abbr = get_json(f'{groups}/{gid}')['abbreviation']
                    for o in mine:
                        ranks[o] = {'conf': CONF_NAMES.get(abbr, abbr)}
                    try:
                        table, url = conf_table(abbr, path)
                    except Exception as e:
                        log('standings failed for', abbr, path, e)
                        continue
                    for o in mine:
                        i = table_spot(table, opps[o])
                        if i is None:
                            log('not in', abbr, 'standings:', opps[o].get('location'))
                        else:
                            ranks[o].update(rank=i + 1, of=len(table), url=url)
            out[league] = ranks
        except Exception as e:
            log('opponent ranks failed for', league, e)
    return out



# National rank: the United Soccer Coaches poll, the current one (the page's active tab). The poll lists schools
# by their full names ("West Virginia University", "University of Washington"), matched to ESPN's school names.
POLL_URLS = {'usa.ncaa.m.1': 'https://unitedsoccercoaches.org/rankings/college-rankings/ncaa-di-men/',
             'usa.ncaa.w.1': 'https://unitedsoccercoaches.org/rankings/college-rankings/ncaa-di-women/'}
# poll name -> ESPN's, where they differ beyond University / University of
POLL_NAMES = {'southern methodist': 'smu', 'umkc': 'kansas city', 'brigham young': 'byu', 'north carolina wilmington': 'unc wilmington',
              'north carolina greensboro': 'unc greensboro', 'north carolina asheville': 'unc asheville', 'north carolina charlotte': 'charlotte',
              'california los angeles': 'ucla', 'southern california': 'usc', 'california berkeley': 'california', 'connecticut': 'uconn',
              'louisiana state': 'lsu', 'texas christian': 'tcu', 'central florida': 'ucf', 'virginia commonwealth': 'vcu',
              'massachusetts': 'umass', 'nevada las vegas': 'unlv', 'alabama birmingham': 'uab'}


def soccer_poll():
    out = {}
    plain = lambda x: re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9 ]', ' ', re.sub(r'\b(the|university|of)\b', ' ', x.lower()))).strip()
    for league, (wvu, _) in SOCCER_LEAGUES.items():
        try:
            page = get(POLL_URLS[league])
            m = re.search(r'<div class="poll_table active"[^>]*>\s*<h2>(.*?)</h2>(.*?)</table>', page, re.S)
            title, table = text(m.group(1)), m.group(2)
            rows = [(int(text(r)), text(n)) for r, n in re.findall(r'<td class="tdRank">(.*?)</td>\s*<td class="tdSchool">(.*?)</td>', table, re.S)]
            if len(rows) < 20:
                raise RuntimeError('poll table not found')
            me, opps = soccer_teams(league, wvu)
            teams = {**opps, wvu: me}
            ranks = {}
            for rank, school in rows:
                name = plain(school)
                name = POLL_NAMES.get(name, name)
                for tid, t in teams.items():
                    if t and name in {plain(t.get(k) or '') for k in ('location', 'displayName', 'shortDisplayName')}:
                        ranks[tid] = rank
            out[league] = {'poll': title, 'url': POLL_URLS[league], 'ranks': ranks}
        except Exception as e:
            log('soccer poll failed for', league, e)
    return out


# ---------- NCAA NET rankings: {league: {plain school name: rank}}. The page looks teams up by ESPN's school name ----------
NET_URLS = {'mens-college-basketball': 'https://www.ncaa.com/rankings/basketball-men/d1/ncaa-mens-basketball-net-rankings',
            'womens-college-basketball': 'https://www.ncaa.com/rankings/basketball-women/d1/ncaa-womens-basketball-net-rankings'}

# the NCAA's spellings that differ from ESPN's: shortened words, then whole names
NET_WORDS = {'Ky.': 'Kentucky', 'Fla.': 'Florida', 'Ark.': 'Arkansas', 'Ark.-Pine': 'Arkansas-Pine', 'Mich.': 'Michigan', 'Tenn.': 'Tennessee', 'Ill.': 'Illinois',
             'Ariz.': 'Arizona', 'Caro.': 'Carolina', 'Wash.': 'Washington', 'Ala.': 'Alabama', 'Colo.': 'Colorado', 'Ind.': 'Indiana', 'Ga.': 'Georgia',
             'Mo.': 'Missouri', 'Conn.': 'Connecticut', 'N.C.': 'North Carolina', 'Val.': 'Valley State', 'So.': 'Southern', 'U.': 'University', 'St.': 'State'}
NET_NAMES = {"St. John's (NY)": "St. John's", 'Miami (FL)': 'Miami', 'Southern California': 'USC', "Saint Mary's (CA)": "Saint Mary's", 'UNCW': 'UNC Wilmington',
             'Cal St. Fullerton': 'Cal State Fullerton', 'NIU': 'Northern Illinois', 'Penn': 'Pennsylvania', 'CSU Bakersfield': 'Cal State Bakersfield',
             'SFA': 'Stephen F. Austin', 'ETSU': 'East Tennessee State', 'St. Thomas (MN)': 'St. Thomas', 'Lamar University': 'Lamar', 'Queens (NC)': 'Queens University',
             'FIU': 'Florida International', 'American': 'American University', 'CSUN': 'Cal State Northridge', 'A&M-Corpus Christi': 'Texas A&M-Corpus Christi',
             'Col. of Charleston': 'Charleston', 'LMU (CA)': 'Loyola Marymount', 'UTRGV': 'UT Rio Grande Valley', 'FGCU': 'Florida Gulf Coast', 'IU Indy': 'IU Indianapolis',
             'UNI': 'Northern Iowa', 'FDU': 'Fairleigh Dickinson', 'Southeastern La.': 'SE Louisiana', 'SIUE': 'SIU Edwardsville', 'LIU': 'Long Island University',
             'ULM': 'UL Monroe', 'Southern U.': 'Southern', 'Central Conn. St.': 'Central Connecticut', 'Army West Point': 'Army', 'Prairie View': 'Prairie View A&M',
             'UIW': 'Incarnate Word', 'USC Upstate': 'South Carolina Upstate', 'Alcorn': 'Alcorn State', 'UMES': 'Maryland Eastern Shore'}


def net_key(school):
    """'Iowa St.' -> 'iowastate', to match ESPN's 'Iowa State' (a 'St.' that isn't last is Saint and stays)"""
    words = school.split()
    name = NET_NAMES.get(school) or ' '.join(w if w == 'St.' and i < len(words) - 1 else NET_WORDS.get(w, w) for i, w in enumerate(words))
    return re.sub('[^a-z0-9]', '', name.lower())


def net_rankings():
    out = {}
    for league, url in NET_URLS.items():
        try:
            ranks = {}
            for row in re.findall(r'<tr[^>]*>(.*?)</tr>', get(url), re.S):
                cells = [text(c) for c in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)]
                n = next((i for i, c in enumerate(cells) if re.search('[A-Za-z]', c)), None)
                if n and cells[0].isdigit():
                    ranks[net_key(cells[n])] = int(cells[0])
            if len(ranks) < 300:
                raise RuntimeError(f'only {len(ranks)} teams found')
            out[league] = ranks
        except Exception as e:
            log('NET rankings failed for', league, repr(e))
    return out


# ======================================== WVU: SEASON ENDED CARDS AND TOURNAMENT NAMES ========================================
# From wvusports.com's schedule for each sport (the same Sidearm data as rifle and baseball): the tournament or event
# each game belongs to (Holiday Hoopfest, NCAA Second Round), and once a season is over, its Season Ended summary.
# Keyed by the page's card label (data-fallback) and ESPN league.
WVU_SPORTS = [  # card label, ESPN sport, ESPN league, wvusports.com path
    ('Football', 'football', 'college-football', 'football'),
    ("Men's Soccer", 'soccer', 'usa.ncaa.m.1', 'mens-soccer'),
    ("Women's Soccer", 'soccer', 'usa.ncaa.w.1', 'womens-soccer'),
    ("Men's Basketball", 'basketball', 'mens-college-basketball', 'mens-basketball'),
    ("Women's Basketball", 'basketball', 'womens-college-basketball', 'womens-basketball'),
    ('Volleyball', 'volleyball', 'womens-college-volleyball', 'womens-volleyball'),
    ('Baseball', 'baseball', 'college-baseball', 'baseball'),
]
ESPN_WVU_ID = {'college-baseball': '136'}   # every other ESPN league: 277 (soccer's ids aren't needed here)


# A season counts as over once nothing is left on the schedule and the last game is old enough that no tournament
# game can still be added: 3 days after a loss or tie, 10 days after a win (a winner usually plays again).
def season_over(last_day, result):
    return (TODAY - last_day).days >= (10 if result == 'W' else 3)


def score_str(r):
    s = f"{r['status']} {r['team_score']}-{r['opponent_score']}"
    extra = (r.get('postscore_info') or '').strip()
    return s + (f' ({extra.strip("()")})' if extra else '')


def wvu_rank(sport, league):
    try:
        team = get_json(f'https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/teams/{ESPN_WVU_ID.get(league, "277")}')['team']
        r = team.get('rank')
        return f'#{r}' if r and r < 99 else None
    except Exception as e:
        log('WVU rank failed for', league, e)
        return None


def wvu_extras():
    notes, ended = {}, {}
    for label, sport, league, path in WVU_SPORTS:
        try:
            games, _ = sidearm_games(f'https://wvusports.com/sports/{path}/schedule')
        except Exception as e:
            log('wvusports schedule failed for', path, e)
            continue
        day = lambda g: datetime.fromisoformat(g['date'][:19]).date()
        n = {}
        for g in games:
            t = ((g.get('tournament') or {}).get('title') or '').strip()
            if t and g.get('date'):
                n[day(g).strftime('%Y%m%d')] = t
        if n:
            notes[league] = n
        # type S/E: scrimmages and exhibitions, which don't count in the record
        played = sorted((g for g in games if (g.get('result') or {}).get('status') in ('W', 'L', 'T') and g.get('type') not in ('S', 'E')),
                        key=lambda g: g['date'])
        unplayed = [g for g in games if g not in played and g.get('date') and day(g) >= TODAY]
        if unplayed or not played:
            continue
        last = played[-1]
        r = last['result']
        if not season_over(day(last), r['status']):
            continue
        cnt = lambda s, conf=False: sum(g['result']['status'] == s and (not conf or bool(g.get('conference'))) for g in played)
        soccer = sport == 'soccer'
        rec = lambda conf=False: '-'.join(str(cnt(s, conf)) for s in (('W', 'L', 'T') if soccer else ('W', 'L')))
        o = last.get('opponent') or {}
        # the rank in front of the name: "#5", or "No. 2/2" (AP/Coaches) shown as #2
        m = re.match(r'^\s*(?:#\s*(\d+)|no\.\s*(\d+)(?:/\d+)?)\s+(.*)$', o.get('title') or '', flags=re.I)
        prefix, opp = (f'#{m.group(1) or m.group(2)}', m.group(3).strip()) if m else ('', (o.get('title') or '').strip())
        start, _ = when(last)
        rows = [['Last game', ((last.get('tournament') or {}).get('title') or '').strip() or 'Regular-season finale'],
                ['Last opponent', (prefix + ' ' if prefix else '') + opp]]
        rank = wvu_rank(sport, league)
        if rank:
            rows.append(['WVU rank', rank])
        rows.append(['WVU record', f'{rec()} ({rec(True)})'])
        ended[label] = {'league': league, 'last': start, 'result': score_str(r), 'rows': rows}
    return notes, ended


# ======================================== SISSONVILLE HIGH SCHOOL (MaxPreps) ========================================
# MaxPreps' data API (the one its own pages use): every Sissonville schedule, score and record. Each sport is found from
# any season's id: schedule-seasons lists that sport's seasons newest first, so a new season is picked up by itself.
# MaxPreps turns away requests that claim to be a browser, so these go out with a plain User-Agent.
MP = 'https://production.api.maxpreps.com/'
SVILLE_ID = 'cc2d65e6-6cae-440c-b54f-61919399928d'
SVILLE_SPORTS = {   # card label -> any season of that sport (from its MaxPreps schedule page)
    'Football': '2286cd80-c46d-4739-8dd1-92a67ca8daa7',
    'Girls Soccer': 'cf0a49ca-ee08-43c3-b26d-050cdcbd1b8e',
    'Boys Soccer': 'ca5a6045-d072-443c-85de-08ce0e287273',
    'Volleyball': '9f2e0dd1-c299-4f3e-8e0e-744d108b6db7',
    'Boys Basketball': 'a5dadf08-21fb-4889-bd84-1d0c6816e29a',
    'Girls Basketball': 'e3e91f97-0b3e-4627-9b25-52d957e3aad5',
    'Baseball': '0e872276-ae3c-4868-8b66-cb53e9727cfb',
    'Softball': 'a6ccb887-0c63-4341-99f6-bb65454b4b99',
}
# opponents with a cleaned-up logo in the repo (name, mascot as MaxPreps spells them); the rest use MaxPreps' mascot
# image, which has a white background that the page removes
SVILLE_LOGOS = {
    ('Herbert Hoover', 'Huskies'): 'herbert-hoover-logo.png', ('Lewis County', 'Minutemen'): 'lewis-county-logo.png',
    ('Lincoln', 'Cougars'): 'lincoln-logo.png', ('Logan', 'Wildcats'): 'logan-logo.png',
    ('Mingo Central', 'Miners'): 'mingo-central-logo.png', ('Ravenswood', 'Red Devils'): 'ravenswood-logo.png',
    ('Ripley', 'Vikings'): 'ripley-logo.png', ('Roane County', 'Raiders'): 'roane-county-logo.png',
    ('Wayne', 'Pioneers'): 'wayne-logo.png', ('Wheeling Central Catholic', 'Maroon Knights'): 'wheeling-central-logo.png',
    ('Williamstown', 'Yellowjackets'): 'williamstown-logo.png',
}
SVILLE_OPP_RECORDS = 3   # opponents' records for the next few games (one extra request each)


def mp(path):
    req = urllib.request.Request(MP + path, headers={'User-Agent': 'chuckhaynes.com schedule'})
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.loads(r.read().decode('utf-8'))['data']


def mp_schedule(team, season):
    return mp(f'gatewayapp/team-schedule/v1?teamId={team}&sportSeasonId={season}')


def mp_when(c):
    """MaxPreps dates are local (Eastern) time; returns UTC ISO, plus date/time TBA flags."""
    calc = c['calculatedFields']
    local = datetime.fromisoformat(c['contest']['date'][:19]).replace(tzinfo=ET)
    return local.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), bool(calc.get('isDateTba')), bool(calc.get('isTimeTba'))


def playoff_name(t):
    b = (t.get('bracketName') or '').strip()
    if b:
        return (b if b.lower().startswith('class') else 'Class ' + b) + ' Playoffs'
    return t.get('name') or 'Playoffs'


def blank(v):
    return not v or str(v).strip().lower() in ('', 'none', 'tba', 'null')


OFFSEASON_DAYS = 30   # a new season's opener further off than this: the card keeps the last season's Season Ended summary

# Class (WVSSAC: AAAA, AAA, AA, A; soccer etc. AAAA, AAA, AA/A) and MaxPreps computer rankings for the game cards:
# rank in the team's class and in the state. These come from MaxPreps' web pages (the data inside them); a team
# needs 5 games before MaxPreps ranks it. Class ranks are the state list narrowed to that class (the same order
# MaxPreps' own class lists show).
MPW = 'https://www.maxpreps.com/wv/'
SVILLE_MP_PATHS = {'Football': 'football', 'Girls Soccer': 'soccer/girls', 'Boys Soccer': 'soccer', 'Volleyball': 'volleyball',
                   'Boys Basketball': 'basketball', 'Girls Basketball': 'basketball/girls', 'Baseball': 'baseball', 'Softball': 'softball'}


def mp_page(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'chuckhaynes.com schedule'})
    with urllib.request.urlopen(req, timeout=45) as r:
        return r.read().decode('utf-8').replace('\\"', '"').replace('\\u0026', '&')


def mp_rank_list(url, season):
    """A MaxPreps rankings list, every page ({n} in url): {schoolId: rank}, plus the first page; None if the list
    isn't this season's."""
    ranks, first = {}, None
    for n in range(1, 20):
        s = mp_page(url.format(n=n))
        first = first or s
        m = re.search(r'"rankingsListData":\{.*?"sportSeasonId":"([^"]+)".*?"totalCount":(\d+).*?"rankings":\[(.*?)\]\}', s)
        if not m or m.group(1) != season:
            return None, first
        rows = re.findall(r'\{"rank":(\d+),"schoolId":"([^"]+)"', m.group(3))
        ranks.update((sid, int(r)) for r, sid in rows)
        if not rows or len(ranks) >= int(m.group(2)):
            break
    return ranks, first


_class_pages = {}


def mp_class_pages(path):
    """Every WVSSAC school in the sport, from each class page's standings table: ({schoolId: class},
    {class: rankings url}, [(plain name, MaxPreps team page, schoolId)]). The sport's home page links every class (the
    rankings page only links the classes that have a ranked team yet); the newest season's links."""
    if path in _class_pages:
        return _class_pages[path]
    classes, class_urls, schools = {}, {}, []
    links = set(re.findall(r'/wv/' + re.escape(path) + r'/(\d\d-\d\d)/class/(class-[a-z-]+)/\?statedivisionid=([0-9a-f-]{36})', mp_page(f'{MPW}{path}/')))
    year = max((y for y, _, _ in links), default=None)
    for y, slug, did in sorted(links):
        if y != year:
            continue
        cls = slug[len('class-'):].upper().replace('-', '/')
        url = f'{MPW}{path}/{y}/class/{slug}/?statedivisionid={did}'
        for name, team_url, sid in re.findall(r'"schoolName":"([^"]+)","teamCanonicalUrl":"([^"]+)"[^{}]*?"schoolId":"([^"]+)"[^{}]*?"context":"stateDivision"', mp_page(url)):
            classes[sid] = cls
            schools.append((plain_name(name), team_url, sid))
        class_urls[cls] = url.replace('/?statedivisionid', '/rankings/1/?statedivisionid')
    _class_pages[path] = classes, class_urls, schools
    return _class_pages[path]


def plain_name(s):
    """lowercase words only: 'St. Albans' -> 'st albans', 'Wirt County High School' -> 'wirt county high school'"""
    return ' '.join(re.sub(r"[.'\u2019]", '', s.lower()).replace('&', ' and ').split()).replace('-', ' ')


_school_pages = {}


def mp_school_page(url):
    if url not in _school_pages:
        _school_pages[url] = mp_page(url)
    return _school_pages[url]


def mp_town(url):
    """'Elizabeth, WV': the school's town from its MaxPreps team page (schema.org address), else None"""
    s = mp_school_page(url)
    city, st = re.search(r'"addressLocality":"([^"]+)"', s), re.search(r'"addressRegion":"([^"]+)"', s)
    return f'{city.group(1)}, {st.group(1) if st else "WV"}' if city else None


def venue_town(label, loc, them):
    """The town a game is played in, from MaxPreps' location text (which never has a town): the opponent's own gym
    (its name is in the text) -> the opponent's town; another WVSSAC school named in it (Wirt County High School,
    Cabell Midland Christmas Classic) -> that school's town, from its MaxPreps page; anything else -> None."""
    p = ' ' + plain_name(loc) + ' '
    if them.get('city') and ' ' + plain_name(them['name']) + ' ' in p:
        return f"{them['city']}, {them.get('state') or 'WV'}"
    try:
        _, _, schools = mp_class_pages(SVILLE_MP_PATHS[label])
        hits = [(len(n), url) for n, url, _ in schools if ' ' + n + ' ' in p]
        return mp_town(max(hits)[1]) if hits else None
    except Exception as e:
        log('MaxPreps venue town failed for', loc, repr(e))
        return None


def sville_rank_rows(label, season, games):
    path = SVILLE_MP_PATHS[label]
    state_url = f'{MPW}{path}/rankings/{{n}}/'
    state, _ = mp_rank_list(state_url, season)
    if state is None:
        return
    classes, class_urls, _ = mp_class_pages(path)
    if SVILLE_ID not in classes:
        return
    class_rank = {}
    for cls in set(classes.values()):
        order = sorted((r, sid) for sid, r in state.items() if classes.get(sid) == cls)
        class_rank.update((sid, i + 1) for i, (_, sid) in enumerate(order))
    link = lambda r, url: {'text': f'#{r}', 'href': url}
    state_link = state_url.format(n=1)

    def side(sid, wv, url=None):
        cls = classes.get(sid)
        if not wv:   # out of state: no WV class or state rank
            return [None, None, None]
        nr = '*N/A'   # MaxPreps doesn't rank a team until it has played 5 games (footnote on the card)
        if not cls and url and non_member(url):   # a WV school outside the WVSSAC (Calvary Baptist: WV Christian league)
            return ['Not WVSSAC', 'N/A', link(state[sid], state_link) if sid in state else nr]
        return [cls,
                link(class_rank[sid], class_urls[cls]) if sid in class_rank else nr if cls else None,
                link(state[sid], state_link) if sid in state else nr]
    us = side(SVILLE_ID, True)
    for g in games:
        tid = g.get('_tid')
        wv = (g.get('_st') or 'WV') == 'WV'
        them = side(tid, wv, g.get('_url'))
        g['pairs'] = [[k, a, b] for k, a, b in zip(['Class', 'Class rank', 'State rank'], us, them)]
        if any(v == '*N/A' for p in g['pairs'] for v in p[1:]):
            g['footnote'] = '*Ranks require a minimum of 5 games played'


def non_member(url):
    """True if the school's MaxPreps page puts it in no state division (not a WVSSAC member)"""
    try:
        return '"stateDivisionId":"00000000-0000-0000-0000-000000000000"' in mp_school_page(url)
    except Exception as e:
        log('MaxPreps school page failed for', url, repr(e))
        return False


def sville_sport(label, any_season, season=None):
    seasons = mp(f'gatewayweb/react/schedule-seasons/v1?teamId={SVILLE_ID}&sportSeasonId={any_season}')
    season = season or seasons[0]['sportSeasonId']
    d = mp_schedule(SVILLE_ID, season)
    record = d['overallStanding']['overallWinLossTies']
    games, opp_records = [], {}
    contests = []
    for c in d['contests']:
        x = c['contest']
        if x.get('isDeleted'):
            continue
        us = next((t for t in x['teams'] if t['teamId'] == SVILLE_ID and not t.get('isDeleted')), None)
        them = next((t for t in x['teams'] if t['teamId'] != SVILLE_ID and not t.get('isDeleted')), None)
        if us and them:
            contests.append((mp_when(c), c, us, them))
    contests.sort(key=lambda z: z[0][0])
    done = [z for z in contests if z[2].get('result') in ('W', 'L', 'T') and z[2].get('score') is not None]
    for (start, date_tba, time_tba), c, us, them in contests:
        if datetime.fromisoformat(start.replace('Z', '+00:00')) < NOW - timedelta(hours=24):
            continue
        x = c['contest']
        home = us.get('homeAwayType')   # 0 home, 1 away, 2 neutral
        name, nick = them['name'].strip(), (them.get('mascot') or '').strip()
        loc = '' if blank(x.get('location')) else re.sub(r'^(@|at)\s+', '', x['location'].strip(), flags=re.I)
        # the town: MaxPreps gives a venue name but no town, so venue_town() finds the school it names
        listed = None if blank(x.get('city')) else f"{x['city']}, {x.get('state') or 'WV'}"
        if home == 0:
            # a "home" game played somewhere else (Cabell Midland): that school's town
            where = 'Charleston, WV' if not loc or 'sissonville' in loc.lower() else listed or venue_town(label, loc, them)
            venue = loc or 'Sissonville High School'
        elif home == 1:
            # at the opponent's gym, or another school's (Calhoun at Wirt County High School: Elizabeth)
            where = (f"{them['city']}, {them['state']}" if them.get('city') else None) if not loc else listed or venue_town(label, loc, them)
            venue = loc or (name if re.search(r'academy|school|christian', name, re.I) else name + ' High School')
        else:
            where = listed or (venue_town(label, loc, them) if loc else None)
            venue = (loc + ' (neutral site)') if loc else None
        logo = SVILLE_LOGOS.get((name, nick))
        g = {'date': start, 'prefix': 'at' if home == 1 else 'vs',
             'us': {'name': 'Sissonville', 'nick': 'Indians', 'logo': 'sissonville-logo.png', 'record': record},
             'them': {'name': name, 'nick': nick or None,
                      'logo': logo or re.sub(r'width=\d+&height=\d+', 'width=256&height=256', them.get('mascotUrl') or '') or None},
             'rows': [['Venue', venue]] if venue else [],
             'mp': {'c': c['contestId'], 's': season}}
        g['_tid'], g['_st'], g['_url'] = them['teamId'], them.get('state'), them.get('teamCanonicalUrl')   # for the class and rank rows (taken out again below)
        if not logo and g['them']['logo']:
            g['them']['knockout'] = True
        if where:
            g['where'] = where
        if date_tba:
            g['dateTBA'] = True
        if time_tba:
            g['timeTBA'] = True
        if label == 'Football':
            g['live'] = 'Sissonville'   # MetroNews scoreboard name (football only)
        t = c.get('tournamentInfo') or {}
        if c.get('contestTypeName') == 'Playoff':
            g['subtitle'] = playoff_name(t)
        if us.get('result') in ('W', 'L', 'T') and us.get('score') is not None and them.get('score') is not None:
            g['final'] = {'us': us['score'], 'them': them['score'], 'result': us['result']}   # result: a level score can still be a W or L (soccer penalty kicks)
        elif len(opp_records) < SVILLE_OPP_RECORDS or them['teamId'] in opp_records:
            if them['teamId'] not in opp_records:
                try:
                    opp_records[them['teamId']] = mp_schedule(them['teamId'], season)['overallStanding']['overallWinLossTies']
                except Exception as e:
                    log('MaxPreps record failed for', name, e)
                    opp_records[them['teamId']] = None
            if opp_records[them['teamId']]:
                g['them']['record'] = opp_records[them['teamId']]
        games.append(g)
    # Class and MaxPreps computer ranks, only while the season is on (a game within OFFSEASON_DAYS)
    if any(datetime.fromisoformat(g['date'].replace('Z', '+00:00')) <= NOW + timedelta(days=OFFSEASON_DAYS) for g in games):
        try:
            sville_rank_rows(label, season, games)
        except Exception as e:
            log('MaxPreps ranks failed for', label, repr(e))
    for g in games:
        g.pop('_tid', None)
        g.pop('_st', None)
        g.pop('_url', None)
    out = {'record': record, 'games': games}
    upcoming = [z for z in contests if z not in done and datetime.fromisoformat(z[0][0].replace('Z', '+00:00')) >= NOW - timedelta(hours=24)]
    if not upcoming and done:
        (start, _, _), c, us, them = done[-1]
        if season_over(datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(ET).date(), us['result']):
            t = c.get('tournamentInfo') or {}
            kind = c.get('contestTypeName')
            last_game = playoff_name(t) if kind == 'Playoff' \
                else (t.get('name') or 'Tournament') if kind == 'Tournament' else 'Regular-season finale'
            out['ended'] = {'last': start, 'result': f"{us['result']} {us['score']}-{them['score']}",
                            'rows': [['Last game', last_game], ['Last opponent', them['name'].strip()], ['Sissonville record', record]]}
    # a season that hasn't started yet, opener more than OFFSEASON_DAYS away: also send the season before's summary,
    # which the page shows until then
    if not done and upcoming and season == seasons[0]['sportSeasonId'] and len(seasons) > 1 and \
            datetime.fromisoformat(upcoming[0][0][0].replace('Z', '+00:00')) > NOW + timedelta(days=OFFSEASON_DAYS):
        prev = sville_sport(label, any_season, seasons[1]['sportSeasonId'])
        if prev.get('ended'):
            out['ended'] = prev['ended']
    return out


# Sissonville games streamed on NFHS Network, from the school's page there: varsity games it lists get a Broadcast row
NFHS = 'https://www.nfhsnetwork.com/schools/sissonville-high-school-charleston-wv'
NFHS_SPORTS = {('Football', 'Boys'): 'Football', ('Soccer', 'Girls'): 'Girls Soccer', ('Soccer', 'Boys'): 'Boys Soccer',
               ('Volleyball', 'Girls'): 'Volleyball', ('Basketball', 'Boys'): 'Boys Basketball', ('Basketball', 'Girls'): 'Girls Basketball',
               ('Baseball', 'Boys'): 'Baseball', ('Softball', 'Girls'): 'Softball'}


def et_day(iso):
    return datetime.fromisoformat(iso[:19] + '+00:00').astimezone(ET).date()


def nfhs_games():
    """{(card label, Eastern date)} of every varsity game on the page; raises if the page has no events at all"""
    found, seen, stack = set(), set(), [nuxt_payload(get(NFHS))]
    while stack:
        o = stack.pop()
        if not isinstance(o, (dict, list)) or id(o) in seen:
            continue
        seen.add(id(o))
        stack.extend(o.values() if isinstance(o, dict) else o)
        # games have a status and a game_type; highlight clips don't
        if isinstance(o, dict) and o.get('status') and 'game_type' in o and o.get('date') and o.get('level') == 'Varsity' \
                and not re.search('cancel|postpone|delete', str(o['status']), re.I):
            label = NFHS_SPORTS.get((o.get('activity_or_sport'), o.get('gender')))
            if label:
                found.add((label, et_day(o['date'])))
    if not found:
        raise ValueError('no games found on the page')
    return found


# MetroNews Television's upcoming games. A script fills the list in after the page loads, so it's read with headless Chrome
# (already on GitHub's machines). Titles look like 'East Fairmont at Fairmont Senior | Boys | 1/7/27 | 7:30 PM'.
METRONEWS = 'https://www.wvmetronewstv.com/live'


def chrome_page(url):
    exe = next((p for p in map(shutil.which, ('google-chrome', 'google-chrome-stable', 'chromium', 'chrome')) if p),
               r'C:\Program Files\Google\Chrome\Application\chrome.exe')
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        r = subprocess.run([exe, '--headless=new', '--disable-gpu', '--user-data-dir=' + os.path.join(profile, 'p'),
                            '--virtual-time-budget=15000', '--timeout=30000', '--dump-dom', url],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90)
    return r.stdout.decode('utf-8', 'replace')


def metronews_games(page=None):
    """[(lowercase title, 'boys'/'girls'/None, date)] of the Sissonville games listed; raises if the list didn't load"""
    page = html.unescape(page or chrome_page(METRONEWS))
    if '/events/' not in page:
        raise ValueError('the event list did not load')
    found = set()
    for title in re.findall(r'[^"<>\n]*Sissonville[^"<>\n]*', page, re.I):
        d = re.search(r'\b(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b', title)
        if d:
            kind = re.search(r'\b(boys|girls)\b', title, re.I)
            found.add((title.lower(), kind and kind.group(1).lower(), date(int(d.group(3)) % 100 + 2000, int(d.group(1)), int(d.group(2)))))
    return found


def sville_broadcasts(cards, old):
    """adds a Broadcast row to the games MetroNews or NFHS Network streams; if one can't be read, keeps what the last file
    had from it"""
    def nfhs():
        found = nfhs_games()
        return lambda label, g: (label, et_day(g['date'])) in found

    def metronews():
        found = metronews_games()
        # the same day, the opponent in the title, and boys/girls agreeing with the card when both say
        return lambda label, g: any(day == et_day(g['date']) and g['them']['name'].lower() in title
                                    and not (kind and re.match('Boys|Girls', label) and not label.lower().startswith(kind))
                                    for title, kind, day in found)

    had = {g['mp']['c']: ' '.join(r[1] for r in g['rows'] if r[0] == 'Broadcast')
           for c in ((old or {}).get('sville') or {}).values() for g in c.get('games', [])}
    sources = []
    for name, read in (('MetroNews TV', metronews), ('NFHS Network', nfhs)):
        try:
            sources.append((name, read()))
        except Exception as e:
            log(name, 'failed:', repr(e))
            sources.append((name, lambda label, g, name=name: name in had.get(g['mp']['c'], '')))
    for label, card in cards.items():
        for g in card['games']:
            on = [] if g.get('dateTBA') else [name for name, shows in sources if shows(label, g)]
            if on:
                g['rows'].append(['Broadcast', ', '.join(on)])


def sville():
    out = {}
    for label, any_season in SVILLE_SPORTS.items():
        try:
            out[label] = sville_sport(label, any_season)
        except Exception as e:
            log('MaxPreps failed for', label, repr(e))
    return out


def main():
    data = {}
    for key, fn in (('Rifle', rifle), ('Baseball', baseball)):
        try:
            data.setdefault('manual', {})[key] = fn()
        except Exception as e:
            log(key, 'failed:', repr(e))
    try:
        data['soccerStandings'] = soccer()
    except Exception as e:
        log('soccer failed:', e)
    try:
        data['soccerPoll'] = soccer_poll()
    except Exception as e:
        log('soccer poll failed:', e)
    data['net'] = net_rankings()
    try:
        data['soccerOppRanks'] = soccer_opponent_ranks()
    except Exception as e:
        log('opponent ranks failed:', e)
    try:
        data['gameNotes'], data['ended'] = wvu_extras()
    except Exception as e:
        log('WVU notes/ended failed:', e)
    try:
        data['sville'] = sville()
    except Exception as e:
        log('Sissonville failed:', e)
    path = sys.argv[1] if len(sys.argv) > 1 else 'wvu-data.json'
    old = None
    try:
        old = json.load(open(path, encoding='utf-8'))
    except Exception:
        pass
    if data.get('sville'):
        sville_broadcasts(data['sville'], old)
    # only rewrite (and bump "updated") when something actually changed, so the job doesn't commit every run
    if old and {k: v for k, v in old.items() if k != 'updated'} == data:
        log('no change')
        return
    data = {'updated': NOW.strftime('%Y-%m-%dT%H:%M:%SZ'), **data}
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write('\n')
    log('wrote', path)


if __name__ == '__main__':
    main()
