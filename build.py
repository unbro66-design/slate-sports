#!/usr/bin/env python3
"""
SLATE Sports Data builder.
Pulls live schedules, DraftKings overseas odds, team/player form, leaders,
injuries, predictor probabilities, recent/confirmed lineups (soccer/NBA/MLB),
and UFC Fight Night / numbered cards with recent win methods from ESPN's
public APIs, then generates sports-bluezone/index.html.
"""
import datetime
import html
import json
import os
import re
import urllib.request
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
API = "https://site.api.espn.com/apis/site/v2/sports"
WEB_API = "https://site.web.api.espn.com/apis/common/v3/sports"
CORE_API = "https://sports.core.api.espn.com/v2/sports"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; SlateSports/1.0)"}

UFC_ALLOWED_RE = re.compile(r"^UFC\s+(?:Fight\s+Night|\d+)", re.IGNORECASE)

# Per-run in-memory caches to keep builds fast and polite
SUMMARY_CACHE = {}
TEAM_LAST_MLB_CACHE = {}
FIGHTER_HISTORY_CACHE = {}
ATHLETE_NAME_CACHE = {}


def fetch_json(url, timeout=10):
    if isinstance(url, str) and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_summary_cached(path, event_id):
    key = f"{path}:{event_id}"
    if key not in SUMMARY_CACHE:
        try:
            SUMMARY_CACHE[key] = fetch_json(f"{API}/{path}/summary?event={event_id}", timeout=10)
        except Exception:
            SUMMARY_CACHE[key] = None
    return SUMMARY_CACHE[key]


def american_to_decimal(odds_val):
    if odds_val is None or odds_val == "":
        return None
    s = str(odds_val).strip().upper()
    if s in ("EVEN", "EV"):
        return 2.0
    try:
        n = float(s.replace("+", ""))
    except ValueError:
        return None
    if n == 0:
        return None
    if n > 0:
        return round(1.0 + n / 100.0, 2)
    return round(1.0 + 100.0 / abs(n), 2)


def dec_to_pct(dec):
    if not dec or dec <= 1.0:
        return None
    return round((1.0 / dec) * 100.0, 1)


def parse_odds(comp):
    odds_list = [o for o in (comp.get("odds") or []) if isinstance(o, dict)]
    if not odds_list:
        return None
    o = odds_list[0]
    provider = (o.get("provider") or {}).get("displayName") or (o.get("provider") or {}).get("name") or "DraftKings"
    ml = o.get("moneyline") or {}

    def pick_ml(side):
        node = ml.get(side) or {}
        close = (node.get("close") or {}).get("odds")
        if close is not None:
            return str(close)
        open_ = (node.get("open") or {}).get("odds")
        if open_ is not None:
            return str(open_)
        return None

    h_am = pick_ml("home")
    a_am = pick_ml("away")
    d_am = pick_ml("draw")
    if d_am is None and (o.get("drawOdds") or {}).get("moneyLine") is not None:
        dv = o["drawOdds"]["moneyLine"]
        d_am = f"+{dv}" if isinstance(dv, (int, float)) and dv > 0 else str(dv)

    h_dec = american_to_decimal(h_am)
    a_dec = american_to_decimal(a_am)
    d_dec = american_to_decimal(d_am)
    ou = o.get("overUnder")
    spread = o.get("spread")
    details = o.get("details") or ""

    if not any([h_dec, a_dec, d_dec, ou is not None, details]):
        return None

    return {
        "provider": provider,
        "details": details,
        "overUnder": ou,
        "spread": spread,
        "home": {"am": h_am, "dec": h_dec, "pct": dec_to_pct(h_dec)} if h_dec else None,
        "draw": {"am": d_am, "dec": d_dec, "pct": dec_to_pct(d_dec)} if d_dec else None,
        "away": {"am": a_am, "dec": a_dec, "pct": dec_to_pct(a_dec)} if a_dec else None,
    }


def parse_last_five(summary, home_id, away_id):
    out = {"home": [], "away": []}
    for item in summary.get("lastFiveGames") or []:
        tid = str((item.get("team") or {}).get("id") or "")
        events = item.get("events") or []
        seq = []
        for g in events[:5]:
            res = (g.get("gameResult") or "").upper()
            score = g.get("score") or ""
            opp = (g.get("opponent") or {}).get("abbreviation") or ""
            seq.append({"r": res[:1] if res else "?", "score": score, "opp": opp, "id": str(g.get("id") or "")})
        if tid == str(home_id):
            out["home"] = seq
        elif tid == str(away_id):
            out["away"] = seq
    return out


def extract_lineup_from_summary(summary, kind, team_id):
    """Extract confirmed starters for a team from a single game summary."""
    if not summary or not team_id:
        return []
    tid = str(team_id)
    if kind == "football":
        for r in summary.get("rosters") or []:
            rtid = str((r.get("team") or {}).get("id") or "")
            if rtid != tid:
                continue
            players = []
            for p in r.get("roster") or []:
                if not p.get("starter"):
                    continue
                ath = p.get("athlete") or {}
                name = ath.get("shortName") or ath.get("displayName") or ""
                pos = (p.get("position") or {}).get("abbreviation") or ""
                if name:
                    players.append(f"{name} ({pos})" if pos else name)
            return players[:11]
    elif kind == "basketball":
        for bp in (summary.get("boxscore") or {}).get("players") or []:
            if str((bp.get("team") or {}).get("id") or "") != tid:
                continue
            aths = ((bp.get("statistics") or [{}])[0]).get("athletes") or []
            starters = []
            for a in aths:
                if not a.get("starter"):
                    continue
                ath = a.get("athlete") or {}
                name = ath.get("shortName") or ath.get("displayName") or ""
                pos = (ath.get("position") or {}).get("abbreviation") or ""
                if name:
                    starters.append(f"{name} ({pos})" if pos else name)
            return starters[:5]
    elif kind == "baseball":
        for bp in (summary.get("boxscore") or {}).get("players") or []:
            if str((bp.get("team") or {}).get("id") or "") != tid:
                continue
            batters = []
            sp = []
            for grp in bp.get("statistics") or []:
                gtype = grp.get("type")
                if gtype == "batting":
                    for a in grp.get("athletes") or []:
                        if not a.get("starter"):
                            continue
                        ath = a.get("athlete") or {}
                        name = ath.get("shortName") or ath.get("displayName") or ""
                        pos = (a.get("position") or {}).get("abbreviation") or ""
                        if name:
                            batters.append(f"{name} ({pos})" if pos else name)
                elif gtype == "pitching":
                    for a in grp.get("athletes") or []:
                        if not a.get("starter"):
                            continue
                        ath = a.get("athlete") or {}
                        name = ath.get("shortName") or ath.get("displayName") or ""
                        if name:
                            sp.append(f"선발 P: {name}")
            return (sp + batters[:9])
    return []


def get_mlb_last_completed(team_id):
    tid = str(team_id)
    if tid in TEAM_LAST_MLB_CACHE:
        return TEAM_LAST_MLB_CACHE[tid]
    result = None
    now_year = datetime.datetime.now(KST).year
    for yr in (now_year, now_year - 1):
        try:
            sched = fetch_json(f"{API}/baseball/mlb/teams/{tid}/schedule?season={yr}", timeout=10)
            evs = sched.get("events") or []
            done = [
                e for e in evs
                if ((e.get("competitions") or [{}])[0].get("status") or {}).get("type", {}).get("state") == "post"
            ]
            if done:
                last_ev = done[-1]
                dt_str = (last_ev.get("date") or "")[:10]
                short_name = last_ev.get("shortName") or last_ev.get("name") or ""
                result = {"id": str(last_ev.get("id")), "ref": f"{dt_str} {short_name}".strip()}
                break
        except Exception:
            continue
    TEAM_LAST_MLB_CACHE[tid] = result
    return result


def resolve_team_lineup(kind, path, curr_summary, team_id, last_five_seq):
    """
    Prefer confirmed official lineup from curr_summary;
    otherwise fall back to the team's most recent completed game lineup.
    """
    confirmed = extract_lineup_from_summary(curr_summary, kind, team_id)
    if confirmed:
        return {"status": "CONFIRMED", "label": "발표 라인업", "ref": "공식 선발 발표", "players": confirmed}

    if kind in ("football", "basketball") and last_five_seq:
        last_g = next((g for g in last_five_seq if g.get("id")), None)
        if last_g:
            ls = fetch_summary_cached(path, last_g["id"])
            recent = extract_lineup_from_summary(ls, kind, team_id)
            if recent:
                opp = last_g.get("opp") or "직전 상대"
                return {"status": "RECENT", "label": "최근 라인업", "ref": f"직전 경기 vs {opp}", "players": recent}

    if kind == "baseball" and team_id:
        last_mlb = get_mlb_last_completed(team_id)
        if last_mlb:
            ls = fetch_summary_cached("baseball/mlb", last_mlb["id"])
            recent = extract_lineup_from_summary(ls, "baseball", team_id)
            if recent:
                return {"status": "RECENT", "label": "최근 라인업", "ref": f"최근 종료 ({last_mlb['ref']})", "players": recent}

    return None


def parse_leaders(summary, comp, home_id, away_id):
    out = {"home": [], "away": []}
    for c in comp.get("competitors") or []:
        tid = str((c.get("team") or {}).get("id") or c.get("id") or "")
        side = "home" if tid == str(home_id) else "away" if tid == str(away_id) else None
        if not side:
            continue
        for grp in (c.get("leaders") or [])[:3]:
            top = (grp.get("leaders") or [None])[0]
            if not top:
                continue
            ath = top.get("athlete") or {}
            name = ath.get("shortName") or ath.get("displayName") or ""
            val = top.get("displayValue") or ""
            lbl = grp.get("abbreviation") or grp.get("shortDisplayName") or ""
            if name and val:
                out[side].append({"stat": lbl, "name": name, "value": val})

    if not out["home"] and not out["away"]:
        for grp in summary.get("leaders") or []:
            tid = str((grp.get("team") or {}).get("id") or "")
            side = "home" if tid == str(home_id) else "away" if tid == str(away_id) else None
            if not side:
                continue
            for cat in (grp.get("leaders") or [])[:3]:
                top = (cat.get("leaders") or [None])[0]
                if not top:
                    continue
                ath = top.get("athlete") or {}
                name = ath.get("shortName") or ath.get("displayName") or ""
                val = top.get("displayValue") or ""
                lbl = cat.get("displayName") or cat.get("shortDisplayName") or ""
                if name and val:
                    out[side].append({"stat": lbl, "name": name, "value": val})
    return out


def parse_injuries(summary, home_id, away_id):
    out = {"home": [], "away": []}
    for grp in summary.get("injuries") or []:
        tid = str((grp.get("team") or {}).get("id") or "")
        side = "home" if tid == str(home_id) else "away" if tid == str(away_id) else None
        if not side:
            continue
        for inj in (grp.get("injuries") or [])[:4]:
            ath = inj.get("athlete") or {}
            name = ath.get("shortName") or ath.get("displayName") or ""
            status = inj.get("status") or ""
            if name:
                out[side].append({"name": name, "status": status})
    return out


def parse_predictor(summary):
    p = summary.get("predictor") or {}
    h = (p.get("homeTeam") or {}).get("gameProjection")
    a = (p.get("awayTeam") or {}).get("gameProjection")
    if h is None and a is None:
        return None
    try:
        return {"home": round(float(h), 1), "away": round(float(a), 1)}
    except (TypeError, ValueError):
        return None


def safe_https(url):
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        return url
    return "https://www.espn.com/"


def fmt_kst(iso_str):
    if not iso_str:
        return "일정 미정", ""
    try:
        dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(KST)
        weekdays = ["월", "화", "수", "목", "금", "토", "일"]
        wd = weekdays[dt.weekday()]
        return f"{dt.month}/{dt.day}({wd}) {dt.strftime('%H:%M')} KST", dt.isoformat()
    except Exception:
        return "일정 미정", iso_str


def map_state(ev):
    st = ((ev.get("status") or {}).get("type") or {}).get("state") or "pre"
    if st == "in":
        return "LIVE"
    if st == "post":
        return "FINAL"
    return "UPCOMING"


def get_record(comp_team):
    for r in comp_team.get("records") or []:
        if r.get("type") in ("total", "overall") or r.get("name") in ("overall", "All Splits"):
            return r.get("summary") or ""
    recs = comp_team.get("records") or []
    return recs[0].get("summary", "") if recs else ""


def build_insight(match):
    parts = []
    pred = match.get("predictor")
    odds = match.get("odds")
    home = match["home"]["name"]
    away = match["away"]["name"]
    if pred:
        if pred["home"] >= pred["away"]:
            parts.append(f"예측 {home} {pred['home']}%")
        else:
            parts.append(f"예측 {away} {pred['away']}%")
    if odds and odds.get("home") and odds.get("away"):
        hd, ad = odds["home"]["dec"], odds["away"]["dec"]
        fav = home if hd < ad else away
        fav_dec = min(hd, ad)
        parts.append(f"정배 {fav} {fav_dec:.2f}")
    if odds and odds.get("overUnder") is not None:
        parts.append(f"O/U {odds['overUnder']}")
    lu = match.get("lineups") or {}
    lh, la = lu.get("home"), lu.get("away")
    if (lh and lh.get("status") == "CONFIRMED") or (la and la.get("status") == "CONFIRMED"):
        parts.append("공식 라인업 발표")
    elif lh or la:
        parts.append("최근 라인업 수록")
    if match.get("status") == "FINAL":
        hs, as_ = match["home"].get("score"), match["away"].get("score")
        if hs is not None and as_ is not None:
            parts.append(f"종료 {hs}:{as_}")
    if not parts:
        return "최근 전적·선수 지표 기준 업데이트 대기 중."
    return " · ".join(parts)


def translate_ufc_method(raw_name, raw_display):
    s = (raw_name or "").lower()
    disp = (raw_display or "").strip()
    if "ko/tko" in s or "tko" in s or "knockout" in s or re.search(r"\bko\b", s):
        if "punch" in s:
            return "KO/TKO (펀치)"
        if "kick" in s:
            return "KO/TKO (킥)"
        if "knee" in s:
            return "KO/TKO (니킥)"
        if "elbow" in s:
            return "KO/TKO (엘보)"
        return "KO/TKO"
    if "submission" in s or "sub" in s:
        if "choke" in s:
            return "서브미션 (초크)"
        if "armbar" in s:
            return "서브미션 (암바)"
        if "triangle" in s:
            return "서브미션 (트라이앵글)"
        if "kimura" in s:
            return "서브미션 (기무라)"
        if "guillotine" in s:
            return "서브미션 (길로틴)"
        return "서브미션"
    if "unanimous" in s:
        return "만장일치 판정"
    if "split" in s:
        return "스플릿 판정"
    if "majority" in s:
        return "머조리티 판정"
    if "decision" in s:
        return "판정"
    if "draw" in s:
        return "무승부"
    if "disqualification" in s or "dq" in s:
        return "실격승(DQ)"
    return disp or raw_name or "결과 정보 없음"


def get_athlete_name(ref_url, fallback_id=""):
    key = ref_url or fallback_id
    if key in ATHLETE_NAME_CACHE:
        return ATHLETE_NAME_CACHE[key]
    name = "상대"
    if ref_url:
        try:
            data = fetch_json(ref_url, timeout=8)
            name = data.get("displayName") or data.get("shortName") or name
        except Exception:
            pass
    ATHLETE_NAME_CACHE[key] = name
    return name


def fetch_fighter_recent_win(fighter_id):
    """Fetch fighter's last fight and most recent win method from ESPN core API."""
    fid = str(fighter_id or "")
    if not fid:
        return None
    if fid in FIGHTER_HISTORY_CACHE:
        return FIGHTER_HISTORY_CACHE[fid]

    info = {"lastWin": None, "lastFight": None}
    try:
        ov = fetch_json(f"{WEB_API}/mma/athletes/{fid}/overview", timeout=10)
        fh = ov.get("fightHistory") or []
        for uid in fh[:4]:
            if not isinstance(uid, str):
                continue
            m_ev = re.search(r"~e:(\d+)~c:(\d+)", uid)
            if not m_ev:
                continue
            ev_id, comp_id = m_ev.group(1), m_ev.group(2)
            try:
                comp = fetch_json(f"{CORE_API}/mma/leagues/ufc/events/{ev_id}/competitions/{comp_id}", timeout=8)
                st_ref = (comp.get("status") or {}).get("$ref")
                st = fetch_json(st_ref, timeout=8) if st_ref else {}
                res = st.get("result") or {}
                method = translate_ufc_method(res.get("name"), res.get("displayName"))
                rnd = st.get("period")
                clk = st.get("displayClock") or ""
                rnd_txt = f"{rnd}R {clk}".strip() if rnd else ""

                my_won = None
                opp_name = "상대"
                for c in comp.get("competitors") or []:
                    cid = str(c.get("id") or "")
                    if cid == fid:
                        my_won = bool(c.get("winner"))
                    else:
                        opp_name = get_athlete_name((c.get("athlete") or {}).get("$ref"), cid)

                rec = {
                    "won": my_won,
                    "opponent": opp_name,
                    "method": method,
                    "roundTime": rnd_txt,
                    "summary": f"vs {opp_name} · {'승' if my_won else '패'} ({method}{f', {rnd_txt}' if rnd_txt else ''})",
                }
                if info["lastFight"] is None:
                    info["lastFight"] = rec
                if my_won and info["lastWin"] is None:
                    info["lastWin"] = rec
                    break
            except Exception:
                continue
    except Exception:
        pass

    FIGHTER_HISTORY_CACHE[fid] = info
    return info


def fetch_team_league(kind, league, path, days_ahead=5, max_summaries=8, max_lineups=8):
    seen = {}
    errors = []
    now_kst = datetime.datetime.now(KST)
    if days_ahead <= 0:
        urls = [f"{API}/{path}/scoreboard"]
    else:
        urls = [f"{API}/{path}/scoreboard"]
        for d in range(0, days_ahead + 1):
            day = (now_kst + datetime.timedelta(days=d)).strftime("%Y%m%d")
            urls.append(f"{API}/{path}/scoreboard?dates={day}")

    for url in urls:
        try:
            data = fetch_json(url, timeout=10)
            for ev in data.get("events") or []:
                eid = str(ev.get("id") or "")
                if eid and eid not in seen:
                    seen[eid] = ev
        except Exception as e:
            errors.append(str(e))

    matches = []
    evs = list(seen.values())
    evs.sort(key=lambda e: (
        0 if map_state(e) == "LIVE" else 1 if map_state(e) == "UPCOMING" else 2,
        e.get("date") or "9999"
    ))
    evs = evs[:12] if league == "MLB" else evs[:16]

    sum_count = 0
    lineup_count = 0
    for ev in evs:
        comp = (ev.get("competitions") or [{}])[0]
        comps = comp.get("competitors") or []
        home_c = next((c for c in comps if c.get("homeAway") == "home"), comps[0] if comps else {})
        away_c = next((c for c in comps if c.get("homeAway") == "away"), comps[1] if len(comps) > 1 else {})

        home_t = home_c.get("team") or {}
        away_t = away_c.get("team") or {}
        home_id = str(home_t.get("id") or home_c.get("id") or "")
        away_id = str(away_t.get("id") or away_c.get("id") or "")

        odds = parse_odds(comp)
        status = map_state(ev)
        date_kst, date_iso = fmt_kst(ev.get("date"))
        status_detail = ((ev.get("status") or {}).get("type") or {}).get("shortDetail") or ""

        last_five = {"home": [], "away": []}
        leaders = {"home": [], "away": []}
        injuries = {"home": [], "away": []}
        lineups = {"home": None, "away": None}
        predictor = None
        curr_summ = None

        if sum_count < max_summaries and league != "MLB":
            curr_summ = fetch_summary_cached(path, ev["id"])
            if curr_summ:
                last_five = parse_last_five(curr_summ, home_id, away_id)
                leaders = parse_leaders(curr_summ, comp, home_id, away_id)
                injuries = parse_injuries(curr_summ, home_id, away_id)
                predictor = parse_predictor(curr_summ)
                sum_count += 1
        elif league == "MLB" and lineup_count < max_lineups:
            curr_summ = fetch_summary_cached(path, ev["id"])
            leaders = parse_leaders(curr_summ or {}, comp, home_id, away_id)
        else:
            leaders = parse_leaders({}, comp, home_id, away_id)

        if lineup_count < max_lineups:
            lh = resolve_team_lineup(kind, path, curr_summ, home_id, last_five["home"])
            la = resolve_team_lineup(kind, path, curr_summ, away_id, last_five["away"])
            if lh or la:
                lineups = {"home": lh, "away": la}
                lineup_count += 1

        # Clean internal id field out of lastFive before serializing
        clean_lf = {
            "home": [{"r": g["r"], "score": g["score"], "opp": g["opp"]} for g in last_five["home"]],
            "away": [{"r": g["r"], "score": g["score"], "opp": g["opp"]} for g in last_five["away"]],
        }

        m = {
            "id": str(ev.get("id")),
            "kind": kind,
            "league": league,
            "name": ev.get("name") or "",
            "status": status,
            "statusDetail": status_detail,
            "date": date_iso,
            "dateKst": date_kst,
            "venue": ((comp.get("venue") or {}).get("fullName")) or "",
            "link": safe_https(((ev.get("links") or [{}])[0]).get("href")),
            "home": {
                "name": home_t.get("shortDisplayName") or home_t.get("displayName") or "HOME",
                "fullName": home_t.get("displayName") or "HOME",
                "abbr": home_t.get("abbreviation") or "—",
                "score": home_c.get("score"),
                "record": get_record(home_c),
            },
            "away": {
                "name": away_t.get("shortDisplayName") or away_t.get("displayName") or "AWAY",
                "fullName": away_t.get("displayName") or "AWAY",
                "abbr": away_t.get("abbreviation") or "—",
                "score": away_c.get("score"),
                "record": get_record(away_c),
            },
            "odds": odds,
            "predictor": predictor,
            "lastFive": clean_lf,
            "leaders": leaders,
            "injuries": injuries,
            "lineups": lineups,
        }
        m["insight"] = build_insight(m)
        matches.append(m)

    return matches, (len(errors) if not matches else 0)


def fetch_ufc():
    matches = []
    errors = 0
    try:
        root = fetch_json(f"{API}/mma/ufc/scoreboard", timeout=10)
    except Exception:
        return [], 1

    today_utc = datetime.datetime.now(datetime.timezone.utc).date()
    cal_items = []
    for l in root.get("leagues") or []:
        for c in l.get("calendar") or []:
            if not isinstance(c, dict):
                continue
            label = c.get("label") or ""
            sd = c.get("startDate") or ""
            if not UFC_ALLOWED_RE.search(label):
                continue
            try:
                dt = datetime.datetime.fromisoformat(sd.replace("Z", "+00:00"))
                if dt.date() >= today_utc - datetime.timedelta(days=1):
                    cal_items.append((dt, label))
            except Exception:
                continue

    cal_items.sort(key=lambda x: x[0])
    seen_ids = set()

    for dt, label in cal_items[:8]:
        candidates = [
            (dt - datetime.timedelta(days=1)).strftime("%Y%m%d"),
            dt.strftime("%Y%m%d"),
        ]
        found_ev = None
        for dstr in candidates:
            try:
                sb = fetch_json(f"{API}/mma/ufc/scoreboard?dates={dstr}", timeout=10)
                for ev in sb.get("events") or []:
                    ename = ev.get("name") or ""
                    if UFC_ALLOWED_RE.search(ename) and str(ev.get("id")) not in seen_ids:
                        found_ev = ev
                        break
            except Exception:
                continue
            if found_ev:
                break

        if not found_ev:
            continue
        eid = str(found_ev.get("id"))
        seen_ids.add(eid)
        comps = found_ev.get("competitions") or []
        bouts = []
        main_odds = None
        ordered_comps = list(reversed(comps))
        for idx, c in enumerate(ordered_comps[:6]):
            cs = c.get("competitors") or []
            if len(cs) < 2:
                continue
            f1, f2 = cs[0], cs[1]
            a1 = f1.get("athlete") or {}
            a2 = f2.get("athlete") or {}
            f1_id = str(f1.get("id") or "")
            f2_id = str(f2.get("id") or "")
            r1 = (f1.get("records") or [{}])[0].get("summary", "")
            r2 = (f2.get("records") or [{}])[0].get("summary", "")
            wt = (c.get("type") or {}).get("abbreviation") or ""
            b_odds = parse_odds(c)
            if not main_odds and b_odds:
                main_odds = b_odds

            # Fetch recent win methods for Main & Co-main (top 2 bouts) to stay fast
            f1_hist = fetch_fighter_recent_win(f1_id) if idx < 2 else None
            f2_hist = fetch_fighter_recent_win(f2_id) if idx < 2 else None

            bouts.append({
                "f1": a1.get("displayName") or "TBD",
                "r1": r1,
                "f1Hist": f1_hist,
                "f2": a2.get("displayName") or "TBD",
                "r2": r2,
                "f2Hist": f2_hist,
                "weight": wt,
                "odds": b_odds,
            })

        ename = found_ev.get("name") or label
        is_numbered = bool(re.match(r"^UFC\s+\d+", ename, re.I))
        event_type = "넘버링 대회" if is_numbered else "파이트 나이트 (Fight Night)"
        date_kst, date_iso = fmt_kst(found_ev.get("date"))
        main_bout = bouts[0] if bouts else None

        insight_parts = [event_type]
        if main_bout:
            w1 = (main_bout.get("f1Hist") or {}).get("lastWin")
            w2 = (main_bout.get("f2Hist") or {}).get("lastWin")
            if w1:
                insight_parts.append(f"{main_bout['f1']} 직전승: {w1['method']}")
            if w2:
                insight_parts.append(f"{main_bout['f2']} 직전승: {w2['method']}")
            if not w1 and not w2:
                insight_parts.append(f"메인: {main_bout['f1']} vs {main_bout['f2']}")
        if not main_odds:
            insight_parts.append("배당 미공개")

        m = {
            "id": eid,
            "kind": "mma",
            "league": "UFC",
            "eventType": event_type,
            "name": ename,
            "status": map_state(found_ev),
            "statusDetail": event_type,
            "date": date_iso,
            "dateKst": date_kst,
            "venue": ((comps[0].get("venue") or {}).get("fullName")) if comps else "",
            "link": safe_https(((found_ev.get("links") or [{}])[0]).get("href")),
            "home": {
                "name": main_bout["f1"] if main_bout else ename,
                "fullName": main_bout["f1"] if main_bout else ename,
                "abbr": "MAIN" if main_bout else "UFC",
                "score": None,
                "record": main_bout["r1"] if main_bout else "",
            },
            "away": {
                "name": main_bout["f2"] if main_bout else "카드 공개 예정",
                "fullName": main_bout["f2"] if main_bout else "카드 공개 예정",
                "abbr": main_bout["weight"][:3].upper() if main_bout and main_bout.get("weight") else "UFC",
                "score": None,
                "record": main_bout["r2"] if main_bout else "",
            },
            "odds": main_odds,
            "predictor": None,
            "lastFive": {"home": [], "away": []},
            "leaders": {"home": [], "away": []},
            "injuries": {"home": [], "away": []},
            "lineups": {"home": None, "away": None},
            "bouts": bouts,
            "insight": " · ".join(insight_parts),
        }
        matches.append(m)

    return matches, errors


def build_html(payload):
    data_json = json.dumps(payload, ensure_ascii=False).replace("</script>", "<\/script>")
    updated = html.escape(payload["updatedAtKst"])
    total_games = str(sum(1 for x in payload.get("matches", []) if x.get("status") != "FINAL"))
    odds_games = str(payload["counts"]["withOdds"])
    live_games = payload["counts"]["live"]
    live_on = "on" if live_games else ""
    live_label = f"실시간 (LIVE) {live_games}경기" if live_games else "자동 갱신"

    tpl = r"""<!DOCTYPE html>
<html lang="ko" data-wide>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>SLATE SPORTS</title>
<style>
:root {
  --bg: #070707;
  --panel: #111111;
  --panel-2: #181818;
  --surface: #0b0b0b;
  --line: #2c2c2c;
  --line-top: #454545;
  --line-soft: #1f1f1f;
  --line-strong: #d8d8d8;
  --accent: #f3f3f3;
  --accent-soft: #bcbcbc;
  --green: #46a758;
  --amber: #e5a000;
  --red: #e5484d;
  --text: #f5f5f5;
  --muted: #9e9e9e;
  --dim: #737373;
}
* { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  background: var(--bg);
  color: var(--text);
  font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, sans-serif;
  line-height: 1.45;
  overflow-x: hidden;
}
.hidden { display: none !important; }

/* Auth Entry Screen */
.auth-gate {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 20px 16px calc(40px + env(safe-area-inset-bottom));
  background: linear-gradient(180deg, rgba(7,7,7,.78) 0%, rgba(7,7,7,.95) 65%, #070707 100%), url('banner.png') center top / cover no-repeat;
}
.auth-card {
  width: 100%;
  max-width: 400px;
  background: rgba(16, 16, 16, 0.94);
  border: 1px solid var(--line);
  border-top-color: var(--line-top);
  border-radius: 4px;
  padding: 24px 20px;
}
.auth-brand {
  font-family: 'Barlow Condensed', 'Pretendard', sans-serif;
  font-weight: 800;
  font-size: 32px;
  letter-spacing: 2px;
  color: var(--text);
  margin: 0 0 4px;
}
.auth-brand span { color: #8c8c8c; font-weight: 600; }
.auth-sub { font-size: 12.5px; color: var(--muted); margin: 0 0 18px; line-height: 1.45; }
.auth-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  margin-bottom: 16px;
}
.auth-tab {
  appearance: none;
  min-height: 42px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--muted);
  font-size: 13.5px;
  font-weight: 700;
  font-family: inherit;
  cursor: pointer;
}
.auth-tab.active {
  border-color: var(--accent);
  background: var(--accent);
  color: #070707;
}
.auth-form { display: flex; flex-direction: column; gap: 10px; }
.auth-label { display: block; font-size: 11.5px; color: var(--muted); margin-bottom: 4px; }
.auth-err { font-size: 12px; color: #f8b4b4; min-height: 16px; }
.auth-foot { margin-top: 14px; font-size: 11px; color: var(--dim); text-align: center; line-height: 1.45; }

/* Inputs & Buttons */
.inq-input, .inq-textarea, .adm-select {
  width: 100%;
  min-width: 0;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--text);
  padding: 11px 12px;
  font-size: 14px;
  font-family: inherit;
  outline: none;
}
.inq-input::placeholder, .inq-textarea::placeholder { color: var(--dim); }
.inq-input:focus, .inq-textarea:focus, .adm-select:focus { border-color: var(--line-strong); }
.inq-textarea { min-height: 130px; resize: vertical; line-height: 1.5; }
.btn-primary {
  appearance: none;
  width: 100%;
  min-height: 44px;
  border: 0;
  border-radius: 3px;
  background: var(--accent);
  color: #070707;
  font-weight: 800;
  font-size: 14px;
  font-family: inherit;
  cursor: pointer;
}
.btn-primary:disabled { opacity: 0.55; cursor: default; }
.btn-ghost {
  appearance: none;
  min-height: 38px;
  padding: 0 12px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--text);
  font-weight: 700;
  font-size: 12px;
  font-family: inherit;
  cursor: pointer;
}

/* Main App Shell */
.wrap {
  width: 100%;
  max-width: 1120px;
  margin: 0 auto;
  padding: 0 14px calc(76px + env(safe-area-inset-bottom));
}
header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
  position: sticky;
  top: 0;
  background: rgba(7, 7, 7, 0.96);
  z-index: 25;
}
.brand {
  font-family: 'Barlow Condensed', 'Pretendard', sans-serif;
  font-weight: 800;
  font-size: 23px;
  letter-spacing: 1.8px;
  display: flex;
  align-items: baseline;
  gap: 6px;
}
.brand b { color: #8a8a8a; font-weight: 600; }
.header-right { display: flex; align-items: center; gap: 6px; flex: 0 0 auto; }
.user-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 3px;
  padding: 5px 8px;
}
.cv-badge {
  font-family: 'Barlow Condensed', 'Pretendard', sans-serif;
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  font-weight: 800;
  color: var(--accent);
  border-right: 1px solid var(--line);
  padding-right: 6px;
}
.logout-btn {
  appearance: none;
  background: transparent;
  border: 0;
  border-left: 1px solid var(--line);
  color: var(--muted);
  font-size: 11px;
  font-family: inherit;
  cursor: pointer;
  padding: 2px 0 2px 6px;
}

/* Main Navigation Tabs */
.nav-tabs {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  margin: 12px 0 14px;
}
.nav-tabs.has-admin {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.nav-tab {
  appearance: none;
  min-width: 0;
  min-height: 44px;
  padding: 0 6px;
  border-radius: 4px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--muted);
  font-size: 12.5px;
  font-weight: 700;
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.nav-tab.active {
  border-color: var(--accent);
  background: var(--accent);
  color: #070707;
}
.nav-tab.admin-tab {
  border-color: #555;
  color: #e5e5e5;
}
.nav-tab.admin-tab.active {
  background: #f5f5f5;
  color: #070707;
}

/* Hero Banner */
.banner-hero {
  position: relative;
  border: 1px solid var(--line);
  border-top-color: var(--line-top);
  border-radius: 4px;
  overflow: hidden;
  margin-bottom: 14px;
  background: #0d0d0d;
}
.banner-hero img {
  width: 100%;
  height: 150px;
  object-fit: cover;
  display: block;
  filter: contrast(1.06) brightness(0.72);
}
.banner-overlay {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(0,0,0,.15) 0%, rgba(7,7,7,.92) 100%);
  padding: 14px;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
}
.banner-overlay h1 {
  margin: 0 0 4px;
  font-size: clamp(20px, 5vw, 28px);
  font-weight: 800;
  letter-spacing: -0.3px;
  word-break: keep-all;
}
.banner-overlay h1 small {
  font-family: 'Barlow Condensed', sans-serif;
  font-size: 0.62em;
  color: #bdbdbd;
  letter-spacing: 1px;
  margin-left: 6px;
}
.banner-overlay p {
  margin: 0;
  font-size: 12px;
  color: #c8c8c8;
  word-break: keep-all;
}

/* KPI Strip */
.meta-bar {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin: 0 0 14px;
}
.kpi {
  min-width: 0;
  background: var(--panel);
  border: 1px solid var(--line-soft);
  border-top-color: #323232;
  border-radius: 4px;
  padding: 10px;
}
.kpi b {
  display: block;
  font-family: 'Barlow Condensed', 'Pretendard', sans-serif;
  font-variant-numeric: tabular-nums;
  font-size: 22px;
  line-height: 1.05;
}
.kpi span { font-size: 11px; color: var(--muted); display: block; margin-top: 2px; }

/* Sports Tab Controls */
.sport-cards {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 6px;
  margin-bottom: 10px;
}
.sport-card {
  appearance: none;
  min-width: 0;
  background: var(--panel);
  border: 1px solid var(--line-soft);
  border-radius: 4px;
  padding: 9px 4px;
  min-height: 54px;
  color: var(--muted);
  font-family: 'Pretendard', sans-serif;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
}
.sport-card.active {
  border-color: var(--accent);
  background: var(--accent);
  color: #070707;
}
.sport-card strong { font-size: 16px; line-height: 1; }
.chips {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
  scrollbar-width: none;
  margin-bottom: 10px;
}
.chips::-webkit-scrollbar { display: none; }
.chip {
  appearance: none;
  flex: 0 0 auto;
  min-height: 38px;
  padding: 0 12px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.chip.active { border-color: var(--accent); color: #070707; background: var(--accent); }
.search-row { margin-bottom: 10px; }
.status-line {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 6px;
  margin: 4px 0 10px;
  font-size: 12px;
  color: var(--muted);
}

/* Match Cards */
.games {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: 10px;
}
@media (min-width: 760px) {
  .games { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .banner-hero img { height: 190px; }
}
.card {
  width: 100%;
  min-width: 0;
  background: linear-gradient(180deg, #141414 0%, #0f0f0f 100%);
  border: 1px solid var(--line);
  border-top-color: var(--line-top);
  border-radius: 4px;
  padding: 14px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.card:hover { border-color: var(--line-strong); }
.card-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}
.league-lbl { font-weight: 700; font-size: 12px; color: var(--accent-soft); word-break: keep-all; }
.badge {
  flex: 0 0 auto;
  font-size: 10.5px;
  font-weight: 700;
  padding: 3px 7px;
  border-radius: 2px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--accent-soft);
}
.badge.LIVE { border-color: rgba(229,72,77,.8); color: #f8b4b4; background: rgba(229,72,77,.14); }
.badge.FINAL { border-color: #2b2b2b; color: var(--dim); }
.badge.confirmed { border-color: var(--accent); background: var(--accent); color: #070707; }

.matchup {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center;
  gap: 8px;
  text-align: center;
}
.team-box { min-width: 0; display: flex; flex-direction: column; align-items: center; gap: 3px; }
.abbr {
  min-width: 44px;
  height: 32px;
  padding: 0 8px;
  border-radius: 3px;
  border: 1px solid #3c3c3c;
  background: #1b1b1b;
  color: var(--text);
  font-family: 'Barlow Condensed', sans-serif;
  font-weight: 800;
  font-size: 14px;
  display: grid;
  place-items: center;
}
.tname { font-weight: 700; font-size: 13.5px; line-height: 1.25; word-break: keep-all; overflow-wrap: anywhere; }
.trec { font-size: 11px; color: var(--muted); }
.score-box { font-family: 'Barlow Condensed', sans-serif; font-size: 20px; font-weight: 800; white-space: nowrap; }
.score-box.vs { font-size: 12px; color: var(--dim); letter-spacing: 1px; }

.odds-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(58px, 1fr));
  gap: 6px;
}
.odd-cell {
  min-width: 0;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 3px;
  padding: 6px 4px;
  text-align: center;
}
.odd-cell small { display: block; font-size: 10px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.odd-cell b { font-family: 'Barlow Condensed', sans-serif; font-variant-numeric: tabular-nums; font-size: 16px; }
.no-odds {
  font-size: 11.5px;
  color: var(--dim);
  background: var(--surface);
  border: 1px dashed var(--line);
  border-radius: 3px;
  padding: 6px 10px;
  text-align: center;
}
.ufc-win-preview {
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 3px;
  padding: 8px 10px;
  font-size: 11.5px;
  color: #d4d4d4;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ufc-win-row { display: flex; justify-content: space-between; gap: 8px; line-height: 1.35; word-break: keep-all; }
.ufc-win-row span:first-child { color: var(--muted); flex: 0 0 auto; }
.ufc-win-row span:last-child { text-align: right; color: var(--text); font-weight: 600; }
.insight-line {
  font-size: 12px;
  color: #c2c2c2;
  border-top: 1px solid var(--line-soft);
  padding-top: 8px;
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}
.insight-line span:first-child { min-width: 0; word-break: keep-all; overflow-wrap: anywhere; }
.more-tag { flex: 0 0 auto; font-size: 11px; font-weight: 700; color: var(--text); }

/* Section Panels (Points, Inquiry, Admin) */
.panel-box {
  background: var(--panel);
  border: 1px solid var(--line);
  border-top-color: var(--line-top);
  border-radius: 4px;
  padding: 16px;
  margin-bottom: 12px;
}
.panel-box h2 { margin: 0 0 8px; font-size: 16px; font-weight: 800; }
.panel-sub { margin: 0 0 12px; font-size: 12.5px; color: var(--muted); line-height: 1.45; }
.mini-row {
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 3px;
  padding: 11px 12px;
  margin-bottom: 8px;
  font-size: 12.5px;
}
.mini-row-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-weight: 700; margin-bottom: 4px; }
.st-tag { font-size: 10.5px; padding: 2px 6px; border-radius: 2px; border: 1px solid var(--line); color: var(--muted); }
.st-tag.WON { border-color: var(--green); color: #86efac; }
.st-tag.LOST { border-color: var(--red); color: #fca5a5; }
.st-tag.PENDING { border-color: var(--accent-soft); color: var(--text); }
.st-tag.ADMIN { border-color: var(--accent); background: var(--accent); color: #070707; font-weight: 800; }
.st-tag.VIP { border-color: var(--amber); color: #fcd34d; }
.list-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  padding: 7px 0;
  border-bottom: 1px solid var(--line-soft);
}
.list-row:last-child { border-bottom: 0; }
.inq-status { font-size: 12.5px; margin-top: 8px; min-height: 18px; color: #86efac; }
.inq-status.err { color: #f8b4b4; }

/* Distinct Admin Console */
.admin-shell {
  background: #0a0a0a;
  border: 1px solid #4a4a4a;
  border-top: 3px solid var(--accent);
  border-radius: 4px;
  padding: 16px;
}
.admin-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}
.admin-head h2 { margin: 0; font-size: 17px; font-weight: 800; }
.admin-subtabs {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
  margin-bottom: 12px;
}
.admin-subtab {
  appearance: none;
  min-height: 38px;
  padding: 0 4px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 700;
  font-family: inherit;
  cursor: pointer;
}
.admin-subtab.active { border-color: var(--accent); background: var(--accent); color: #070707; }
.admin-inline {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.admin-inline input, .admin-inline select {
  flex: 1 1 85px;
  min-width: 0;
  height: 36px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text);
  padding: 0 8px;
  font-size: 12px;
}
.admin-inline button {
  appearance: none;
  min-height: 36px;
  padding: 0 11px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--accent);
  color: #070707;
  font-size: 12px;
  font-weight: 800;
  cursor: pointer;
}
.admin-inline button.sec-btn { background: var(--panel-2); color: var(--text); }
.admin-inline button.danger-btn { border-color: rgba(229,72,77,.6); background: rgba(229,72,77,.15); color: #fca5a5; }
.pw-note { font-size: 11px; color: var(--dim); margin-top: 4px; }

/* Betting Inside Modal */
.bet-box {
  background: var(--surface);
  border: 1px solid var(--line);
  border-top-color: var(--line-top);
  border-radius: 4px;
  padding: 12px;
}
.bet-picks { display: grid; grid-template-columns: repeat(auto-fit, minmax(76px, 1fr)); gap: 6px; margin-bottom: 10px; }
.bet-pick {
  appearance: none;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--muted);
  padding: 8px 6px;
  text-align: center;
  cursor: pointer;
  font-family: inherit;
}
.bet-pick strong { display: block; font-size: 15px; font-family: 'Barlow Condensed', sans-serif; color: var(--text); }
.bet-pick span { font-size: 11px; display: block; }
.bet-pick.active { border-color: var(--accent); background: var(--accent); color: #070707; }
.bet-pick.active strong { color: #070707; }
.bet-quick { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0; }
.bet-quick button {
  appearance: none;
  flex: 1 1 56px;
  min-height: 34px;
  border-radius: 3px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.bet-summary { display: flex; justify-content: space-between; font-size: 12.5px; color: var(--muted); margin: 8px 0 10px; }
.bet-summary b { color: var(--text); }

/* Detail Modal */
.backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.84);
  display: none;
  align-items: flex-end;
  justify-content: center;
  z-index: 100;
  padding: 12px 0 0;
}
.backdrop.open { display: flex; }
@media (min-width: 700px) { .backdrop { align-items: center; padding: 20px; } }
.sheet {
  width: 100%;
  max-width: 640px;
  max-height: 88vh;
  overflow-y: auto;
  background: #101010;
  border: 1px solid #3c3c3c;
  border-radius: 8px 8px 0 0;
  padding: 18px 16px calc(32px + env(safe-area-inset-bottom));
}
@media (min-width: 700px) { .sheet { border-radius: 6px; padding: 20px 20px 28px; } }
.sheet-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 14px; }
.close-btn {
  appearance: none;
  width: 42px;
  height: 42px;
  border-radius: 4px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text);
  font-size: 20px;
  cursor: pointer;
}
.sec { border-top: 1px solid var(--line-soft); padding-top: 14px; margin-top: 14px; }
.sec h3 { margin: 0 0 10px; display: flex; justify-content: space-between; font-size: 13px; font-weight: 800; }
.sec h3 small { font-size: 11px; font-weight: 600; color: var(--muted); }
.pred-bar { height: 8px; border-radius: 1px; background: #242424; overflow: hidden; display: flex; margin: 8px 0; }
.pred-h { background: var(--accent); height: 100%; }
.pred-a { background: #5a5a5a; height: 100%; }
.pred-labels { display: flex; justify-content: space-between; font-size: 13px; font-weight: 700; }
.two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
@media (max-width: 420px) { .two-col.stack-sm { grid-template-columns: minmax(0, 1fr); } }
.mini-box { min-width: 0; background: var(--surface); border: 1px solid var(--line-soft); border-radius: 4px; padding: 10px; }
.mini-box strong { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 12px; margin-bottom: 6px; }
.lu-ref { font-size: 10.5px; color: var(--dim); margin-bottom: 6px; }
.lu-item { font-size: 12px; color: #dcdcdc; padding: 3px 0; border-bottom: 1px solid #1a1a1a; word-break: keep-all; }
.lu-item:last-child { border-bottom: 0; }
.form-row { display: flex; gap: 4px; flex-wrap: wrap; }
.fdot { width: 22px; height: 22px; border-radius: 2px; display: grid; place-items: center; font-size: 11px; font-weight: 800; color: #fff; }
.fdot.W { background: var(--green); }
.fdot.L { background: var(--red); }
.fdot.D, .fdot.T { background: var(--amber); color: #111; }
.fdot.other { background: #3f3f3f; }
.bout-item { background: var(--surface); border: 1px solid var(--line-soft); border-radius: 4px; padding: 10px 12px; margin-bottom: 8px; }
.bout-wt { font-size: 11px; color: var(--accent-soft); font-weight: 600; margin-bottom: 4px; }
.bout-vs { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; font-weight: 700; }
.bout-hist { margin-top: 8px; padding-top: 7px; border-top: 1px solid #1d1d1d; font-size: 11.5px; color: #c8c8c8; display: flex; flex-direction: column; gap: 3px; }
.ext-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 44px;
  width: 100%;
  margin-top: 14px;
  border-radius: 3px;
  border: 1px solid var(--line-strong);
  color: var(--text);
  text-decoration: none;
  font-weight: 700;
  font-size: 14px;
}
.empty {
  grid-column: 1 / -1;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 4px;
  padding: 28px 16px;
  text-align: center;
  color: var(--muted);
  font-size: 13.5px;
}
footer {
  margin-top: 22px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  color: var(--dim);
}
</style>
</head>
<body>
<!-- 1. Entry Auth Gate -->
<div class="auth-gate" id="authGate">
  <div class="auth-card">
    <div class="auth-brand">SLATE <span>SPORTS</span></div>
    <p class="auth-sub">스포츠 경기 분석 · 라인업 · 해외 배당 보드<br>신규 가입 시 <b style="color:var(--text);">10,000 C.V</b> 자동 지급</p>
    <div class="auth-tabs">
      <button type="button" class="auth-tab active" id="tabLogin">로그인</button>
      <button type="button" class="auth-tab" id="tabRegister">회원가입</button>
    </div>

    <form class="auth-form" id="loginForm">
      <div>
        <label class="auth-label" for="loginId">아이디</label>
        <input class="inq-input" id="loginId" type="text" autocomplete="username" placeholder="아이디 입력" required>
      </div>
      <div>
        <label class="auth-label" for="loginPw">비밀번호</label>
        <input class="inq-input" id="loginPw" type="password" autocomplete="current-password" placeholder="비밀번호 입력" required>
      </div>
      <div class="auth-err" id="loginErr"></div>
      <button type="submit" class="btn-primary" id="loginBtn">로그인</button>
    </form>

    <form class="auth-form hidden" id="registerForm">
      <div>
        <label class="auth-label" for="regId">아이디 (영문·숫자·_ 4~24자)</label>
        <input class="inq-input" id="regId" type="text" autocomplete="username" placeholder="예: sinseungyu" required>
      </div>
      <div>
        <label class="auth-label" for="regNick">닉네임 (2~20자)</label>
        <input class="inq-input" id="regNick" type="text" placeholder="화면에 표시될 이름" maxlength="20" required>
      </div>
      <div>
        <label class="auth-label" for="regPw">비밀번호 (6자 이상)</label>
        <input class="inq-input" id="regPw" type="password" autocomplete="new-password" placeholder="6자 이상 입력" required>
      </div>
      <div>
        <label class="auth-label" for="regPw2">비밀번호 확인</label>
        <input class="inq-input" id="regPw2" type="password" autocomplete="new-password" placeholder="비밀번호 다시 입력" required>
      </div>
      <div class="auth-err" id="regErr"></div>
      <button type="submit" class="btn-primary" id="regBtn">회원가입하고 시작하기</button>
    </form>
    <div class="auth-foot">비밀번호는 솔트 해시로 암호화되어 보관되며<br>평문으로 저장하거나 열람할 수 없습니다.</div>
  </div>
</div>

<!-- 2. Main App Shell -->
<div class="wrap hidden" id="appShell">
  <header>
    <div class="brand">SLATE <b>SPORTS</b></div>
    <div class="header-right">
      <div class="user-chip" id="userChip">
        <span class="cv-badge" id="userCv">0 C.V</span>
        <span id="userNick"></span>
        <button type="button" class="logout-btn" id="logoutBtn">로그아웃</button>
      </div>
    </div>
  </header>

  <nav class="nav-tabs" id="navTabs">
    <button type="button" class="nav-tab active" data-tab="sports">스포츠 경기</button>
    <button type="button" class="nav-tab" data-tab="points">내 포인트 내역</button>
    <button type="button" class="nav-tab" data-tab="inquiry">문의하기</button>
    <button type="button" class="nav-tab admin-tab hidden" data-tab="admin" id="adminTabBtn">관리자 화면</button>
  </nav>

  <!-- Tab 1: Sports Matches -->
  <section id="viewSports">
    <div class="banner-hero">
      <img src="banner.png" alt="SLATE SPORTS 배너">
      <div class="banner-overlay">
        <h1>스포츠 경기 보드 <small>(MATCH BOARD)</small></h1>
        <p>프리미어리그 (EPL) · 챔피언스리그 (UCL) · 라리가 · 프로농구 (NBA) · 메이저리그 (MLB) · 격투기 (UFC)</p>
      </div>
    </div>

    <div class="meta-bar">
      <div class="kpi"><b>__TOTAL__</b><span>수록 경기·대회</span></div>
      <div class="kpi"><b>__ODDS__</b><span>해외 배당 연동</span></div>
      <div class="kpi"><b>1시간</b><span>자동 갱신 (1H)</span></div>
    </div>

    <div class="sport-cards" id="sportCards">
      <button class="sport-card active" data-kind="all"><strong>◈</strong><span>전체</span></button>
      <button class="sport-card" data-kind="football"><strong>⚽</strong><span>축구</span></button>
      <button class="sport-card" data-kind="basketball"><strong>🏀</strong><span>농구</span></button>
      <button class="sport-card" data-kind="baseball"><strong>⚾</strong><span>야구</span></button>
      <button class="sport-card" data-kind="mma"><strong>🥊</strong><span>UFC</span></button>
    </div>

    <div class="chips" id="leagueChips"></div>
    <div class="search-row">
      <input id="searchInput" class="inq-input" type="search" placeholder="팀명, 선수명, 라인업, UFC 대회 검색">
    </div>

    <div class="status-line">
      <span id="countText">불러오는 중…</span>
      <span>업데이트 __UPDATED__</span>
    </div>

    <div class="games" id="games"></div>
  </section>

  <!-- Tab 2: My Points & Bets -->
  <section id="viewPoints" class="hidden">
    <div class="panel-box">
      <h2>내 보유 포인트 <small style="color:var(--muted);font-weight:600;">(C.V)</small></h2>
      <div style="font-family:'Barlow Condensed',sans-serif;font-size:36px;font-weight:800;letter-spacing:0.5px;" id="myPointBig">0 C.V</div>
      <p class="panel-sub" style="margin-top:4px;margin-bottom:0;">경기 목록에서 배당이 공개된 예정 경기를 선택해 C.V 예측 베팅을 진행할 수 있습니다.</p>
    </div>
    <div class="panel-box" id="myBetsBox">불러오는 중…</div>
    <div class="panel-box" id="myLogsBox">불러오는 중…</div>
  </section>

  <!-- Tab 3: Text-Only Inquiry -->
  <section id="viewInquiry" class="hidden">
    <div class="panel-box">
      <h2>문의하기 <small style="color:var(--muted);font-weight:600;">(INQUIRY)</small></h2>
      <p class="panel-sub">내용만 작성해서 보내시면 현재 로그인된 계정 정보와 함께 운영자 문의함에 바로 등록됩니다.</p>
      <form id="inquiryForm">
        <textarea class="inq-textarea" id="inqMsg" maxlength="1500" placeholder="추가 원하는 리그, 기능 요청, 오류 제보 등을 자유롭게 적어 주세요." required></textarea>
        <div style="margin-top:10px;">
          <button type="submit" class="btn-primary" id="inqSubmitBtn">문의함에 넣기</button>
        </div>
        <div class="inq-status" id="inqStatus" role="status"></div>
      </form>
    </div>
  </section>

  <!-- Tab 4: Dedicated Admin Screen -->
  <section id="viewAdmin" class="hidden">
    <div class="admin-shell">
      <div class="admin-head">
        <h2>관리자 콘솔 <small style="color:var(--muted);font-size:12px;">(ADMIN · sinseungyu)</small></h2>
        <button type="button" class="btn-ghost" id="adminRefreshBtn">새로고침</button>
      </div>
      <div class="admin-subtabs" id="adminSubTabs">
        <button type="button" class="admin-subtab active" data-sub="members">회원 관리</button>
        <button type="button" class="admin-subtab" data-sub="logs">포인트 내역</button>
        <button type="button" class="admin-subtab" data-sub="bets">베팅 정산</button>
        <button type="button" class="admin-subtab" data-sub="inquiries">문의함</button>
      </div>
      <div id="adminBody">관리자 데이터를 불러오는 중…</div>
    </div>
  </section>

  <footer>
    <span>SLATE SPORTS</span>
    <span>데이터 출처: ESPN 공개 API · 드래프트킹스 (DraftKings)</span>
  </footer>
</div>

<div class="backdrop" id="backdrop" role="dialog" aria-modal="true">
  <div class="sheet" id="sheet"></div>
</div>

<script>
const DATA = __DATA_JSON__;
const SESSION_KEY = 'slate_session_token';
const LEAGUES = [
  { kind: 'all', league: 'all', label: '전체 리그' },
  { kind: 'football', league: 'EPL', label: '프리미어리그 (EPL)' },
  { kind: 'football', league: 'UCL', label: '챔피언스리그 (UCL)' },
  { kind: 'football', league: 'LA LIGA', label: '라리가 (La Liga)' },
  { kind: 'basketball', league: 'NBA', label: '프로농구 (NBA)' },
  { kind: 'baseball', league: 'MLB', label: '메이저리그 (MLB)' },
  { kind: 'mma', league: 'UFC', label: '종합격투기 (UFC)' }
];
const LEAGUE_KO = {
  'EPL': '프리미어리그 (EPL)',
  'UCL': '챔피언스리그 (UCL)',
  'LA LIGA': '라리가 (La Liga)',
  'NBA': '프로농구 (NBA)',
  'MLB': '메이저리그 (MLB)',
  'UFC': '종합격투기 (UFC)'
};

let currentUser = null;
let activeSport = 'all';
let activeLeague = 'all';
let searchTerm = '';
let activeAdminSub = 'members';
let cachedAdminData = null;

function esc(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function safeUrl(u) {
  return typeof u === 'string' && /^https?:\/\//i.test(u) ? u : 'https://www.espn.com/';
}
function fmtCv(n) {
  return Number(n || 0).toLocaleString('ko-KR') + ' C.V';
}
function authHeaders(extra) {
  const tok = sessionStorage.getItem(SESSION_KEY) || '';
  return Object.assign({}, extra || {}, tok ? { 'Authorization': 'Bearer ' + tok } : {});
}
function updateCvUi() {
  if (!currentUser) return;
  document.getElementById('userCv').textContent = fmtCv(currentUser.points);
  const big = document.getElementById('myPointBig');
  if (big) big.textContent = fmtCv(currentUser.points);
}

/* ----- Navigation Tabs ----- */
function switchTab(tab) {
  document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('viewSports').classList.toggle('hidden', tab !== 'sports');
  document.getElementById('viewPoints').classList.toggle('hidden', tab !== 'points');
  document.getElementById('viewInquiry').classList.toggle('hidden', tab !== 'inquiry');
  document.getElementById('viewAdmin').classList.toggle('hidden', tab !== 'admin');
  if (tab === 'points') loadPointsView();
  if (tab === 'admin') loadAdminData();
}
document.querySelectorAll('.nav-tab').forEach(btn => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

/* ----- Auth Gate ----- */
const authGate = document.getElementById('authGate');
const appShell = document.getElementById('appShell');
const tabLogin = document.getElementById('tabLogin');
const tabRegister = document.getElementById('tabRegister');
const loginForm = document.getElementById('loginForm');
const registerForm = document.getElementById('registerForm');
const loginErr = document.getElementById('loginErr');
const regErr = document.getElementById('regErr');
const navTabs = document.getElementById('navTabs');
const adminTabBtn = document.getElementById('adminTabBtn');

function showAuth(mode) {
  currentUser = null;
  authGate.classList.remove('hidden');
  appShell.classList.add('hidden');
  if (mode === 'register') {
    tabRegister.classList.add('active'); tabLogin.classList.remove('active');
    registerForm.classList.remove('hidden'); loginForm.classList.add('hidden');
  } else {
    tabLogin.classList.add('active'); tabRegister.classList.remove('active');
    loginForm.classList.remove('hidden'); registerForm.classList.add('hidden');
  }
}
function enterApp(user) {
  currentUser = user;
  authGate.classList.add('hidden');
  appShell.classList.remove('hidden');
  document.getElementById('userNick').textContent = user.nickname || user.username;
  updateCvUi();
  const isAdm = !!user.is_admin;
  adminTabBtn.classList.toggle('hidden', !isAdm);
  navTabs.classList.toggle('has-admin', isAdm);
  switchTab('sports');
}
tabLogin.addEventListener('click', () => { loginErr.textContent = ''; showAuth('login'); });
tabRegister.addEventListener('click', () => { regErr.textContent = ''; showAuth('register'); });

loginForm.addEventListener('submit', async e => {
  e.preventDefault();
  loginErr.textContent = '';
  const username = document.getElementById('loginId').value.trim();
  const password = document.getElementById('loginPw').value;
  const btn = document.getElementById('loginBtn');
  btn.disabled = true;
  try {
    const res = await fetch('api/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || '로그인에 실패했습니다.');
    sessionStorage.setItem(SESSION_KEY, data.token);
    loginForm.reset();
    enterApp(data.user);
  } catch (err) {
    loginErr.textContent = err.message;
  } finally { btn.disabled = false; }
});

registerForm.addEventListener('submit', async e => {
  e.preventDefault();
  regErr.textContent = '';
  const username = document.getElementById('regId').value.trim();
  const nickname = document.getElementById('regNick').value.trim();
  const password = document.getElementById('regPw').value;
  const password2 = document.getElementById('regPw2').value;
  if (password !== password2) { regErr.textContent = '비밀번호 확인이 일치하지 않습니다.'; return; }
  const btn = document.getElementById('regBtn');
  btn.disabled = true;
  try {
    const res = await fetch('api/auth/register', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, nickname, password })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || '회원가입에 실패했습니다.');
    sessionStorage.setItem(SESSION_KEY, data.token);
    registerForm.reset();
    enterApp(data.user);
  } catch (err) {
    regErr.textContent = err.message;
  } finally { btn.disabled = false; }
});

document.getElementById('logoutBtn').addEventListener('click', () => {
  fetch('api/auth/logout', { method: 'POST', headers: authHeaders() }).catch(() => {});
  sessionStorage.removeItem(SESSION_KEY);
  showAuth('login');
});

/* ----- Sports Rendering ----- */
function renderLeagueChips() {
  const box = document.getElementById('leagueChips');
  const opts = LEAGUES.filter(l => l.league === 'all' || activeSport === 'all' || l.kind === activeSport);
  box.innerHTML = opts.map(o =>
    `<button class="chip ${activeLeague === o.league ? 'active' : ''}" data-league="${esc(o.league)}">${esc(o.label)}</button>`
  ).join('');
  box.querySelectorAll('.chip').forEach(btn => {
    btn.addEventListener('click', () => {
      activeLeague = btn.dataset.league;
      renderLeagueChips();
      renderGames();
    });
  });
}
function oddsStripHtml(m) {
  const o = m.odds;
  if (!o) return '<div class="no-odds">해외 배당률 미공개 (경기 임박 시 반영)</div>';
  const cells = [];
  if (o.home) cells.push(`<div class="odd-cell"><small>${esc(m.home.abbr)} 승</small><b>${o.home.dec.toFixed(2)}</b></div>`);
  if (o.draw) cells.push(`<div class="odd-cell"><small>무승부</small><b>${o.draw.dec.toFixed(2)}</b></div>`);
  if (o.away) cells.push(`<div class="odd-cell"><small>${esc(m.away.abbr)} 승</small><b>${o.away.dec.toFixed(2)}</b></div>`);
  if (o.overUnder != null) cells.push(`<div class="odd-cell"><small>기준점 (O/U)</small><b>${esc(o.overUnder)}</b></div>`);
  return `<div class="odds-strip">${cells.join('')}</div>`;
}
function ufcCardPreview(m) {
  if (m.kind !== 'mma' || !m.bouts || !m.bouts.length) return '';
  const b = m.bouts[0];
  const rows = [];
  if (b.f1Hist && (b.f1Hist.lastWin || b.f1Hist.lastFight)) {
    const w = b.f1Hist.lastWin || b.f1Hist.lastFight;
    rows.push(`<div class="ufc-win-row"><span>${esc(b.f1)} 직전승</span><span>vs ${esc(w.opponent)} · ${esc(w.method)}${w.roundTime ? ' (' + esc(w.roundTime) + ')' : ''}</span></div>`);
  }
  if (b.f2Hist && (b.f2Hist.lastWin || b.f2Hist.lastFight)) {
    const w = b.f2Hist.lastWin || b.f2Hist.lastFight;
    rows.push(`<div class="ufc-win-row"><span>${esc(b.f2)} 직전승</span><span>vs ${esc(w.opponent)} · ${esc(w.method)}${w.roundTime ? ' (' + esc(w.roundTime) + ')' : ''}</span></div>`);
  }
  return rows.length ? `<div class="ufc-win-preview">${rows.join('')}</div>` : '';
}
function renderGames() {
  const q = searchTerm.trim().toLowerCase();
  const list = (DATA.matches || []).filter(m => {
    if (m.status === 'FINAL') return false;
    if (activeSport !== 'all' && m.kind !== activeSport) return false;
    if (activeLeague !== 'all' && m.league !== activeLeague) return false;
    if (q) {
      const luPlayers = [
        ...((m.lineups && m.lineups.home && m.lineups.home.players) || []),
        ...((m.lineups && m.lineups.away && m.lineups.away.players) || [])
      ];
      const hay = [m.name, m.league, m.home.name, m.home.fullName, m.away.name, m.away.fullName, ...luPlayers, ...(m.bouts || []).flatMap(b => [b.f1, b.f2])].join(' ').toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  document.getElementById('countText').textContent = `표시 중 ${list.length}개`;
  const box = document.getElementById('games');
  if (!list.length) { box.innerHTML = '<div class="empty">조건에 맞는 경기가 없습니다.</div>'; return; }
  box.innerHTML = list.map(m => {
    const isScore = (m.status === 'LIVE' || m.status === 'FINAL') && m.home.score != null && m.away.score != null;
    const center = isScore ? `<div class="score-box">${esc(m.home.score)} : ${esc(m.away.score)}</div>` : `<div class="score-box vs">VS</div>`;
    const badgeTxt = m.status === 'LIVE' ? '진행중 (LIVE)' : m.status === 'FINAL' ? '종료 (FINAL)' : (m.eventType || '예정');
    return `
      <article class="card" data-id="${esc(m.id)}">
        <div class="card-top">
          <span class="league-lbl">${esc(LEAGUE_KO[m.league] || m.league)} · ${esc(m.dateKst)}</span>
          <span class="badge ${esc(m.status)}">${esc(badgeTxt)}</span>
        </div>
        <div class="matchup">
          <div class="team-box"><div class="abbr">${esc(m.home.abbr)}</div><div class="tname">${esc(m.home.name)}</div><div class="trec">${esc(m.home.record || '')}</div></div>
          ${center}
          <div class="team-box"><div class="abbr">${esc(m.away.abbr)}</div><div class="tname">${esc(m.away.name)}</div><div class="trec">${esc(m.away.record || '')}</div></div>
        </div>
        ${oddsStripHtml(m)}
        ${ufcCardPreview(m)}
        <div class="insight-line"><span>${esc(m.insight)}</span><span class="more-tag">분석 · 베팅 ›</span></div>
      </article>`;
  }).join('');
  box.querySelectorAll('.card').forEach(c => c.addEventListener('click', () => openDetail(c.dataset.id)));
}

function lineupBoxHtml(teamName, lu) {
  if (!lu || !lu.players || !lu.players.length) return `<div class="mini-box"><strong>${esc(teamName)}</strong><span style="font-size:11px;color:var(--dim)">수집 대기 중</span></div>`;
  const badge = `<span class="badge ${lu.status === 'CONFIRMED' ? 'confirmed' : ''}">${esc(lu.label)}</span>`;
  return `<div class="mini-box"><strong><span>${esc(teamName)}</span>${badge}</strong><div class="lu-ref">${esc(lu.ref || '')}</div>${lu.players.map(p => `<div class="lu-item">${esc(p)}</div>`).join('')}</div>`;
}

function openDetail(id) {
  const m = (DATA.matches || []).find(x => x.id === id);
  if (!m) return;
  const sheet = document.getElementById('sheet');
  let h = `
    <div class="sheet-head">
      <div>
        <div class="league-lbl">${esc(LEAGUE_KO[m.league] || m.league)} · ${esc(m.dateKst)}</div>
        <h2 style="margin:4px 0 2px;font-size:20px;word-break:keep-all;">${esc(m.name || (m.home.fullName + ' vs ' + m.away.fullName))}</h2>
        <div style="font-size:12px;color:var(--muted);">${esc(m.venue || m.statusDetail || '')}</div>
      </div>
      <button class="close-btn" id="closeSheet">×</button>
    </div>
    <div style="font-size:13px;color:#e5e5e5;background:var(--surface);border:1px solid var(--line-soft);border-radius:4px;padding:10px 12px;">${esc(m.insight)}</div>
  `;
  if (m.odds) {
    const o = m.odds;
    h += `<div class="sec"><h3>해외 배당률 <small>${esc(o.provider)}</small></h3><div class="odds-strip">`;
    if (o.home) h += `<div class="odd-cell"><small>${esc(m.home.abbr)} (${esc(o.home.am)})</small><b>${o.home.dec.toFixed(2)}</b><small>${o.home.pct}%</small></div>`;
    if (o.draw) h += `<div class="odd-cell"><small>무 (${esc(o.draw.am)})</small><b>${o.draw.dec.toFixed(2)}</b><small>${o.draw.pct}%</small></div>`;
    if (o.away) h += `<div class="odd-cell"><small>${esc(m.away.abbr)} (${esc(o.away.am)})</small><b>${o.away.dec.toFixed(2)}</b><small>${o.away.pct}%</small></div>`;
    if (o.overUnder != null) h += `<div class="odd-cell"><small>기준점 (O/U)</small><b>${esc(o.overUnder)}</b></div>`;
    h += `</div></div>`;

    if (m.status === 'UPCOMING' && (o.home || o.away)) {
      const opts = [];
      if (o.home) opts.push({ side: 'home', label: m.home.name + ' 승', odds: o.home.dec });
      if (o.draw) opts.push({ side: 'draw', label: '무승부', odds: o.draw.dec });
      if (o.away) opts.push({ side: 'away', label: m.away.name + ' 승', odds: o.away.dec });
      h += `
        <div class="sec"><h3>C.V 예측 베팅 <small>보유 ${fmtCv(currentUser ? currentUser.points : 0)}</small></h3>
          <div class="bet-box" id="betBox">
            <div class="bet-picks">${opts.map((op, i) => `<button type="button" class="bet-pick ${i===0?'active':''}" data-side="${op.side}" data-label="${esc(op.label)}" data-odds="${op.odds}"><span>${esc(op.label)}</span><strong>${op.odds.toFixed(2)}</strong></button>`).join('')}</div>
            <input type="number" class="inq-input" id="betStake" min="10" step="10" value="500" placeholder="베팅할 C.V">
            <div class="bet-quick"><button type="button" data-add="100">+100</button><button type="button" data-add="500">+500</button><button type="button" data-add="1000">+1,000</button><button type="button" data-all="1">전액</button></div>
            <div class="bet-summary"><span>예상 당첨</span><b id="betPayout">-</b></div>
            <button type="button" class="btn-primary" id="betSubmitBtn">베팅 확정</button>
            <div class="inq-status" id="betStatus"></div>
          </div>
        </div>`;
    }
  }
  if (m.predictor) {
    h += `<div class="sec"><h3>승률 예측 모델 <small>ESPN</small></h3><div class="pred-labels"><span>${esc(m.home.name)} ${m.predictor.home}%</span><span>${esc(m.away.name)} ${m.predictor.away}%</span></div><div class="pred-bar"><div class="pred-h" style="width:${m.predictor.home}%"></div><div class="pred-a" style="width:${m.predictor.away}%"></div></div></div>`;
  }
  const lu = m.lineups || {};
  if (lu.home || lu.away) {
    h += `<div class="sec"><h3>라인업 <small>발표 시 자동 교체</small></h3><div class="two-col stack-sm">${lineupBoxHtml(m.home.name, lu.home)}${lineupBoxHtml(m.away.name, lu.away)}</div></div>`;
  }
  const lfH = (m.lastFive && m.lastFive.home) || [], lfA = (m.lastFive && m.lastFive.away) || [];
  if (lfH.length || lfA.length) {
    const dots = arr => arr.map(g => `<span class="fdot ${['W','L','D','T'].includes(g.r)?g.r:'other'}">${esc(g.r)}</span>`).join('');
    h += `<div class="sec"><h3>최근 5경기 폼</h3><div class="two-col"><div class="mini-box"><strong>${esc(m.home.name)}</strong><div class="form-row">${dots(lfH)}</div></div><div class="mini-box"><strong>${esc(m.away.name)}</strong><div class="form-row">${dots(lfA)}</div></div></div></div>`;
  }
  const ldH = (m.leaders && m.leaders.home) || [], ldA = (m.leaders && m.leaders.away) || [];
  if (ldH.length || ldA.length) {
    const rows = arr => arr.map(x => `<div class="list-row"><span>${esc(x.name)} <small style="color:var(--muted)">${esc(x.stat)}</small></span><b>${esc(x.value)}</b></div>`).join('');
    h += `<div class="sec"><h3>주요 선수 지표</h3><div class="two-col stack-sm"><div class="mini-box"><strong>${esc(m.home.name)}</strong>${rows(ldH)}</div><div class="mini-box"><strong>${esc(m.away.name)}</strong>${rows(ldA)}</div></div></div>`;
  }
  if (m.bouts && m.bouts.length) {
    h += `<div class="sec"><h3>주요 매치업 <small>${esc(m.eventType || 'UFC')}</small></h3>` + m.bouts.map((b, i) => {
      const hl = [];
      if (b.f1Hist && (b.f1Hist.lastWin || b.f1Hist.lastFight)) {
        const w = b.f1Hist.lastWin || b.f1Hist.lastFight;
        hl.push(`<div><b>${esc(b.f1)}</b> ${b.f1Hist.lastWin?'최근 승리':'최근 경기'}: vs ${esc(w.opponent)} · ${esc(w.method)}${w.roundTime?' ('+esc(w.roundTime)+')':''}</div>`);
      }
      if (b.f2Hist && (b.f2Hist.lastWin || b.f2Hist.lastFight)) {
        const w = b.f2Hist.lastWin || b.f2Hist.lastFight;
        hl.push(`<div><b>${esc(b.f2)}</b> ${b.f2Hist.lastWin?'최근 승리':'최근 경기'}: vs ${esc(w.opponent)} · ${esc(w.method)}${w.roundTime?' ('+esc(w.roundTime)+')':''}</div>`);
      }
      return `<div class="bout-item"><div class="bout-wt">${i===0?'메인 이벤트 (MAIN) · ':''}${esc(b.weight || '종합격투기')}</div><div class="bout-vs"><span>${esc(b.f1)} <small style="color:var(--muted)">${esc(b.r1||'')}</small></span><span style="color:var(--dim)">vs</span><span style="text-align:right">${esc(b.f2)} <small style="color:var(--muted)">${esc(b.r2||'')}</small></span></div>${hl.length?`<div class="bout-hist">${hl.join('')}</div>`:''}</div>`;
    }).join('') + `</div>`;
  }
  h += `<a class="ext-link" href="${safeUrl(m.link)}" target="_blank" rel="noopener">ESPN 공식 경기 상세 보기 ↗</a>`;
  sheet.innerHTML = h;
  document.getElementById('closeSheet').addEventListener('click', closeDetail);

  const betBox = document.getElementById('betBox');
  if (betBox) {
    let pSide='', pLabel='', pOdds=0;
    const picks = betBox.querySelectorAll('.bet-pick');
    const stIn = document.getElementById('betStake');
    const payEl = document.getElementById('betPayout');
    const bBtn = document.getElementById('betSubmitBtn');
    const bSt = document.getElementById('betStatus');
    const calc = () => { payEl.textContent = fmtCv(Math.floor((parseInt(stIn.value,10)||0)*pOdds)); };
    const sync = btn => { picks.forEach(p=>p.classList.toggle('active', p===btn)); pSide=btn.dataset.side; pLabel=btn.dataset.label; pOdds=parseFloat(btn.dataset.odds)||0; calc(); };
    picks.forEach(b=>b.addEventListener('click', ()=>sync(b)));
    if (picks.length) sync(picks[0]);
    stIn.addEventListener('input', calc);
    betBox.querySelectorAll('.bet-quick button').forEach(qb => qb.addEventListener('click', () => {
      stIn.value = qb.dataset.all ? (currentUser ? currentUser.points : 0) : ((parseInt(stIn.value,10)||0) + parseInt(qb.dataset.add,10));
      calc();
    }));
    bBtn.addEventListener('click', async () => {
      bBtn.disabled = true; bSt.className='inq-status'; bSt.textContent='처리 중…';
      try {
        const r = await fetch('api/bets', {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ match_id: m.id, league: m.league, match_name: m.name || (m.home.name+' vs '+m.away.name), pick_side: pSide, pick_label: pLabel, odds: pOdds, stake: parseInt(stIn.value,10)||0 })
        });
        const d = await r.json().catch(()=>({}));
        if (!r.ok || !d.ok) throw new Error(d.error || '베팅 실패');
        if (currentUser) { currentUser.points = d.points; updateCvUi(); }
        bSt.textContent = `베팅 완료! (#${d.bet_id}) · 남은 보유 ${fmtCv(d.points)}`;
      } catch (e) { bSt.className='inq-status err'; bSt.textContent=e.message; }
      finally { bBtn.disabled = false; }
    });
  }
  document.getElementById('backdrop').classList.add('open');
}
function closeDetail() { document.getElementById('backdrop').classList.remove('open'); }
document.getElementById('backdrop').addEventListener('click', e => { if (e.target.id === 'backdrop') closeDetail(); });

/* ----- My Points View ----- */
async function loadPointsView() {
  const bBox = document.getElementById('myBetsBox');
  const lBox = document.getElementById('myLogsBox');
  bBox.innerHTML = '<h2>내 베팅 내역</h2><div style="font-size:12px;color:var(--muted);">불러오는 중…</div>';
  lBox.innerHTML = '<h2>포인트 변동 내역</h2><div style="font-size:12px;color:var(--muted);">불러오는 중…</div>';
  try {
    const r = await fetch('api/bets/mine', { headers: authHeaders() });
    const d = await r.json().catch(()=>({}));
    if (!r.ok || !d.ok) throw new Error(d.error || '조회 실패');
    if (currentUser) { currentUser.points = d.points; updateCvUi(); }
    const stKo = { PENDING:'진행대기', WON:'적중', LOST:'미적중', VOID:'취소환불' };
    bBox.innerHTML = '<h2>내 베팅 내역</h2>' + ((d.bets||[]).length ? d.bets.map(b => `
      <div class="mini-row">
        <div class="mini-row-top"><span>${esc(b.match_name)}</span><span class="st-tag ${esc(b.status)}">${esc(stKo[b.status]||b.status)}</span></div>
        <div style="color:var(--muted);">선택: <b style="color:var(--text);">${esc(b.pick_label)}</b> (${Number(b.odds).toFixed(2)}) · 베팅 ${fmtCv(b.stake)} · 예상 ${fmtCv(b.potential_payout)}</div>
        <div style="font-size:10.5px;color:var(--dim);margin-top:2px;">${esc(b.created_at)}</div>
      </div>`).join('') : '<div style="font-size:12.5px;color:var(--muted);">아직 베팅 내역이 없습니다.</div>');
    lBox.innerHTML = '<h2>포인트 변동 내역</h2>' + ((d.logs||[]).length ? d.logs.map(l => `
      <div class="list-row">
        <span>${esc(l.reason)}<br><small style="color:var(--dim);">${esc(l.created_at)} · 잔액 ${fmtCv(l.balance_after)}</small></span>
        <b style="color:${l.delta>=0?'#86efac':'#fca5a5'};white-space:nowrap;">${l.delta>=0?'+':''}${fmtCv(l.delta)}</b>
      </div>`).join('') : '<div style="font-size:12.5px;color:var(--muted);">변동 내역이 없습니다.</div>');
  } catch (e) {
    bBox.innerHTML = `<h2>내 베팅 내역</h2><div style="font-size:12px;color:#f8b4b4;">${esc(e.message)}</div>`;
  }
}

/* ----- Text-Only Inquiry ----- */
document.getElementById('inquiryForm').addEventListener('submit', async e => {
  e.preventDefault();
  const msgEl = document.getElementById('inqMsg');
  const st = document.getElementById('inqStatus');
  const btn = document.getElementById('inqSubmitBtn');
  const message = msgEl.value.trim();
  if (!message) return;
  btn.disabled = true; st.className='inq-status'; st.textContent='문의함에 넣는 중…';
  try {
    const r = await fetch('api/inquiry', {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ message })
    });
    const d = await r.json().catch(()=>({}));
    if (!r.ok || !d.ok) throw new Error(d.error || '접수 실패');
    msgEl.value = '';
    st.textContent = `문의함에 정상 등록됐어요! (#${d.id})`;
  } catch (err) { st.className='inq-status err'; st.textContent=err.message; }
  finally { btn.disabled = false; }
});

/* ----- Dedicated Admin Screen ----- */
document.querySelectorAll('.admin-subtab').forEach(btn => {
  btn.addEventListener('click', () => {
    activeAdminSub = btn.dataset.sub;
    document.querySelectorAll('.admin-subtab').forEach(b => b.classList.toggle('active', b === btn));
    renderAdminBody();
  });
});
document.getElementById('adminRefreshBtn').addEventListener('click', loadAdminData);

async function loadAdminData() {
  const body = document.getElementById('adminBody');
  body.innerHTML = '<div style="font-size:12px;color:var(--muted);">데이터 불러오는 중…</div>';
  try {
    const r = await fetch('api/admin/overview', { headers: authHeaders() });
    const d = await r.json().catch(()=>({}));
    if (!r.ok || !d.ok) throw new Error(d.error || '권한이 없습니다.');
    cachedAdminData = d;
    renderAdminBody();
  } catch (e) {
    body.innerHTML = `<div style="font-size:12.5px;color:#f8b4b4;">${esc(e.message)}</div>`;
  }
}

function renderAdminBody() {
  const body = document.getElementById('adminBody');
  const d = cachedAdminData;
  if (!d) return;

  if (activeAdminSub === 'members') {
    body.innerHTML = (d.users||[]).map(u => `
      <div class="mini-row" data-uid="${u.id}">
        <div class="mini-row-top">
          <span>${esc(u.nickname)} <small style="color:var(--muted);">(@${esc(u.username)})</small></span>
          <span><span class="st-tag ${esc(u.role)}">${esc(u.role)}</span> ${fmtCv(u.points)}</span>
        </div>
        <div class="pw-note">비밀번호: ${esc(u.pw_status)} · 가입일: ${esc(u.created_at)}</div>
        <div class="admin-inline">
          <input type="number" class="adm-delta" value="1000" placeholder="금액">
          <input type="text" class="adm-reason" placeholder="사유">
          <button type="button" class="adm-add">+ 충전</button>
          <button type="button" class="adm-sub danger-btn">- 뺏기</button>
        </div>
        <div class="admin-inline">
          <select class="adm-role">
            <option value="USER" ${u.role==='USER'?'selected':''}>일반회원 (USER)</option>
            <option value="VIP" ${u.role==='VIP'?'selected':''}>VIP</option>
            <option value="ADMIN" ${u.role==='ADMIN'?'selected':''}>관리자 (ADMIN)</option>
          </select>
          <button type="button" class="adm-role-btn sec-btn">역할 저장</button>
        </div>
        <div class="admin-inline">
          <input type="text" class="adm-newpw" placeholder="새 비밀번호 (6자 이상 초기화)">
          <button type="button" class="adm-pw-btn sec-btn">비밀번호 초기화</button>
        </div>
      </div>`).join('') || '<div class="empty">가입된 회원이 없습니다.</div>';

    body.querySelectorAll('.adm-add, .adm-sub').forEach(btn => btn.addEventListener('click', async () => {
      const box = btn.closest('.mini-row');
      const uid = parseInt(box.dataset.uid, 10);
      const raw = Math.abs(parseInt(box.querySelector('.adm-delta').value, 10) || 0);
      const delta = btn.classList.contains('adm-sub') ? -raw : raw;
      const reason = box.querySelector('.adm-reason').value.trim() || (delta > 0 ? '관리자 충전' : '관리자 회수');
      if (!delta) return;
      btn.disabled = true;
      const r = await fetch('api/admin/points', { method:'POST', headers: authHeaders({'Content-Type':'application/json'}), body: JSON.stringify({ user_id: uid, delta, reason }) });
      const res = await r.json().catch(()=>({}));
      if (r.ok && res.ok) {
        if (currentUser && currentUser.id === uid) { currentUser.points = res.points; updateCvUi(); }
        loadAdminData();
      } else { btn.disabled = false; }
    }));
    body.querySelectorAll('.adm-role-btn').forEach(btn => btn.addEventListener('click', async () => {
      const box = btn.closest('.mini-row');
      const uid = parseInt(box.dataset.uid, 10);
      const role = box.querySelector('.adm-role').value;
      btn.disabled = true;
      const r = await fetch('api/admin/role', { method:'POST', headers: authHeaders({'Content-Type':'application/json'}), body: JSON.stringify({ user_id: uid, role }) });
      if (r.ok) loadAdminData(); else btn.disabled = false;
    }));
    body.querySelectorAll('.adm-pw-btn').forEach(btn => btn.addEventListener('click', async () => {
      const box = btn.closest('.mini-row');
      const uid = parseInt(box.dataset.uid, 10);
      const new_password = box.querySelector('.adm-newpw').value;
      if (new_password.length < 6) { box.querySelector('.adm-newpw').placeholder = '6자 이상 입력하세요!'; return; }
      btn.disabled = true;
      const r = await fetch('api/admin/reset-password', { method:'POST', headers: authHeaders({'Content-Type':'application/json'}), body: JSON.stringify({ user_id: uid, new_password }) });
      if (r.ok) { box.querySelector('.adm-newpw').value=''; box.querySelector('.adm-newpw').placeholder='초기화 완료!'; }
      btn.disabled = false;
    }));
  } else if (activeAdminSub === 'logs') {
    body.innerHTML = (d.logs||[]).map(l => `
      <div class="list-row">
        <span><b>${esc(l.nickname)}</b> (${esc(l.username)}) · ${esc(l.reason)}<br><small style="color:var(--dim);">${esc(l.created_at)} · 잔액 ${fmtCv(l.balance_after)}</small></span>
        <b style="color:${l.delta>=0?'#86efac':'#fca5a5'};white-space:nowrap;">${l.delta>=0?'+':''}${fmtCv(l.delta)}</b>
      </div>`).join('') || '<div class="empty">포인트 내역이 없습니다.</div>';
  } else if (activeAdminSub === 'bets') {
    const pending = (d.bets||[]).filter(b => b.status === 'PENDING');
    body.innerHTML = pending.map(b => `
      <div class="mini-row">
        <div class="mini-row-top"><span>#${b.id} ${esc(b.nickname)} · ${esc(b.match_name)}</span><span>${fmtCv(b.stake)}</span></div>
        <div style="color:var(--muted);">${esc(b.pick_label)} (${Number(b.odds).toFixed(2)}) → 적중 시 ${fmtCv(b.potential_payout)}</div>
        <div class="admin-inline">
          <button type="button" class="adm-settle" data-id="${b.id}" data-out="WON">적중</button>
          <button type="button" class="adm-settle sec-btn" data-id="${b.id}" data-out="LOST">미적중</button>
          <button type="button" class="adm-settle danger-btn" data-id="${b.id}" data-out="VOID">취소환불</button>
        </div>
      </div>`).join('') || '<div class="empty">정산 대기 중인 베팅이 없습니다.</div>';
    body.querySelectorAll('.adm-settle').forEach(btn => btn.addEventListener('click', async () => {
      btn.disabled = true;
      const r = await fetch('api/admin/bets/settle', { method:'POST', headers: authHeaders({'Content-Type':'application/json'}), body: JSON.stringify({ bet_id: parseInt(btn.dataset.id,10), outcome: btn.dataset.out }) });
      if (r.ok) { loadAdminData(); } else { btn.disabled = false; }
    }));
  } else if (activeAdminSub === 'inquiries') {
    body.innerHTML = (d.inquiries||[]).map(it => `
      <div class="mini-row">
        <div class="mini-row-top"><span>${esc(it.name)}</span><span>#${it.id}</span></div>
        <div class="pw-note">${esc(it.created_at)}</div>
        <div style="margin-top:6px;white-space:pre-wrap;word-break:break-word;color:#e5e5e5;">${esc(it.message)}</div>
      </div>`).join('') || '<div class="empty">접수된 문의가 없습니다.</div>';
  }
}

document.querySelectorAll('.sport-card').forEach(btn => btn.addEventListener('click', () => {
  activeSport = btn.dataset.kind; activeLeague = 'all';
  document.querySelectorAll('.sport-card').forEach(b => b.classList.toggle('active', b === btn));
  renderLeagueChips(); renderGames();
}));
document.getElementById('searchInput').addEventListener('input', e => { searchTerm = e.target.value; renderGames(); });

renderLeagueChips();
renderGames();
(async function restoreSession() {
  const tok = sessionStorage.getItem(SESSION_KEY);
  if (!tok) { showAuth('login'); return; }
  try {
    const r = await fetch('api/auth/me', { headers: { 'Authorization': 'Bearer ' + tok } });
    const d = await r.json().catch(()=>({}));
    if (r.ok && d.ok && d.user) enterApp(d.user);
    else { sessionStorage.removeItem(SESSION_KEY); showAuth('login'); }
  } catch (_) { showAuth('login'); }
})();
</script>
</body>
</html>
"""
    return (
        tpl.replace("__DATA_JSON__", data_json)
           .replace("__UPDATED__", updated)
           .replace("__TOTAL__", total_games)
           .replace("__ODDS__", odds_games)
           .replace("__LIVE_ON__", live_on)
           .replace("__LIVE_LABEL__", live_label)
    )


def main():
    os.makedirs(BASE_DIR, exist_ok=True)
    all_matches = []
    errors = 0

    configs = [
        ("football", "EPL", "soccer/eng.1", 5, 8, 8),
        ("football", "UCL", "soccer/uefa.champions", 0, 8, 8),
        ("football", "LA LIGA", "soccer/esp.1", 5, 8, 8),
        ("basketball", "NBA", "basketball/nba", 2, 10, 8),
        ("baseball", "MLB", "baseball/mlb", 0, 0, 6),
    ]
    for kind, league, path, days_ahead, max_sum, max_lu in configs:
        ms, err = fetch_team_league(kind, league, path, days_ahead=days_ahead, max_summaries=max_sum, max_lineups=max_lu)
        all_matches.extend(ms)
        errors += err

    ufc_ms, ufc_err = fetch_ufc()
    all_matches.extend(ufc_ms)
    errors += ufc_err

    all_matches.sort(key=lambda m: (
        0 if m["status"] == "LIVE" else 1 if m["status"] == "UPCOMING" else 2,
        m.get("date") or "9999",
    ))

    now_kst = datetime.datetime.now(KST)
    payload = {
        "updatedAt": now_kst.isoformat(),
        "updatedAtKst": now_kst.strftime("%m/%d %H:%M KST"),
        "errors": errors,
        "counts": {
            "total": len(all_matches),
            "live": sum(1 for m in all_matches if m["status"] == "LIVE"),
            "withOdds": sum(1 for m in all_matches if m.get("odds")),
            "withLineups": sum(1 for m in all_matches if (m.get("lineups") or {}).get("home") or (m.get("lineups") or {}).get("away")),
            "ufcWithWinMethod": sum(
                1 for m in all_matches if m["league"] == "UFC" and any(
                    (b.get("f1Hist") and (b["f1Hist"].get("lastWin") or b["f1Hist"].get("lastFight"))) or
                    (b.get("f2Hist") and (b["f2Hist"].get("lastWin") or b["f2Hist"].get("lastFight")))
                    for b in (m.get("bouts") or [])
                )
            ),
            "byLeague": {
                lg: sum(1 for m in all_matches if m["league"] == lg)
                for lg in ["EPL", "UCL", "LA LIGA", "NBA", "MLB", "UFC"]
            },
        },
        "matches": all_matches,
    }

    with open(os.path.join(BASE_DIR, "data.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    html_out = build_html(payload)
    with open(os.path.join(BASE_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html_out)

    print(json.dumps(payload["counts"], ensure_ascii=False))
    print(f"errors={errors}, updated={payload['updatedAtKst']}")


if __name__ == "__main__":
    main()
