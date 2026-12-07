#!/usr/bin/env python3
"""Discord voice presence publisher (no bot, no token).

Part of https://github.com/iServeData/discord_voice_live

Reads the server's public Discord widget (widget.json) and writes a small public
JSON file with HEAD COUNTS ONLY per channel group, plus when each group was last
occupied. No usernames, avatars or member IDs are ever written.

Runs once per invocation (systemd timer, every 60 s). Standard library only.

Settings (environment, see /etc/discord-voice-live/voice.env):
  VOICE_GUILD_ID      Discord server ID
  VOICE_GROUPS        "name=channelId[,channelId];name=channelId"
  VOICE_SCHEDULE_FILE optional shared schedule file (JSON). Every event in it with "channels"
                      becomes a group (named by "voice_group", else the event name). A group
                      named in both places is an error, so each channel list lives in one place.
                      If the file is briefly missing or broken, the groups from the last
                      voice.json are kept and the problem is logged.
  VOICE_OUT           output file (default /var/www/html/live/voice.json)
  VOICE_GRACE_SECONDS gap that still counts as one session (default 600 = 10 min)
  VOICE_DEFER         optional "name=https://.../voice.json;name=..." (1.3): groups another counter
                      owns, such as QuestersBoard's /<game>/quester/voice.json. While that document
                      says "counted_by": "questersboard" and is fresh, its counts for the group are
                      passed on here (with "counted_by") and this script doesn't count the group
                      itself, so there is only one counter per group. If it stops answering, the
                      group shows no count for VOICE_DEFER_HOLD_SECONDS (default 900), then this
                      script counts the group again from its VOICE_GROUPS or schedule channels.
"""
import calendar, json, os, re, sys, tempfile, time, urllib.request, urllib.error

MAX_BYTES = 1_000_000
UA = "discord-voice-live/1.3 (+https://github.com/iServeData/discord_voice_live)"
SNOWFLAKE = re.compile(r"^\d{17,20}$")
NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def iso(ts):
    return None if ts is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def parse_iso(s):
    try:
        return float(calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ")))
    except Exception:
        return None


def parse_groups(spec):
    groups = {}
    for part in (spec or "").split(";"):
        part = part.strip()
        if not part:
            continue
        name, _, ids = part.partition("=")
        name = name.strip()
        chans = [c.strip() for c in ids.split(",") if c.strip()]
        if not NAME.match(name) or not chans or not all(SNOWFLAKE.match(c) for c in chans):
            raise ValueError("bad VOICE_GROUPS entry: %r" % part)
        groups[name] = chans
    if not groups:
        raise ValueError("VOICE_GROUPS is empty")
    return groups


def schedule_groups(path):
    """{group: [channel ids]} from a shared schedule file."""
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    if not isinstance(doc, dict) or not isinstance(doc.get("events"), dict):
        raise ValueError("%s: needs an \"events\" object" % path)
    groups = {}
    for name, e in doc["events"].items():
        if not isinstance(e, dict) or not e.get("channels"):
            continue
        g = str(e.get("voice_group") or name)
        chans = [str(c) for c in e["channels"]]
        if not NAME.match(g) or not all(SNOWFLAKE.match(c) for c in chans):
            raise ValueError("%s: event %r has a bad voice_group or channel ID" % (path, name))
        groups.setdefault(g, [])
        groups[g] += [c for c in chans if c not in groups[g]]
    return groups


COUNTED_BY = "questersboard"
DEFER_FRESH = 300          # the other counter's reading must be this recent (seconds)


def parse_defer(spec):
    """{group: url} from VOICE_DEFER."""
    out = {}
    for part in (spec or "").split(";"):
        part = part.strip()
        if not part:
            continue
        name, _, url = part.partition("=")
        name, url = name.strip(), url.strip()
        local = url.startswith(("http://127.0.0.1", "http://localhost"))
        if not NAME.match(name) or not (url.startswith("https://") or local) or " " in url:
            raise ValueError("bad VOICE_DEFER entry: %r" % part)
        out[name] = url
    return out


def fetch_doc(url, timeout=5):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    return json.loads(raw.decode("utf-8"))


def deferred_group(remote, name, now):
    """The group from the other counter's document, or None unless it is version 1, counted by
    QuestersBoard, read fine and fresh."""
    if not isinstance(remote, dict) or remote.get("version") != 1 or remote.get("counted_by") != COUNTED_BY:
        return None
    if remote.get("source_ok") is not True:
        return None
    obs = parse_iso(remote.get("observed_at") or "")
    if obs is None or abs(now - obs) > DEFER_FRESH:
        return None
    g = (remote.get("groups") or {}).get(name)
    if not isinstance(g, dict) or g.get("counted_by") != COUNTED_BY or not isinstance(g.get("count"), int):
        return None
    chans = g.get("channels") if isinstance(g.get("channels"), dict) else {}
    chans = {str(c): int(v) for c, v in chans.items() if SNOWFLAKE.match(str(c)) and isinstance(v, int)}
    return {"listed": bool(g.get("listed")), "count": int(g["count"]), "channels": chans,
            "occupied_since": g.get("occupied_since"), "last_occupied_at": g.get("last_occupied_at"),
            "observed_at": iso(obs)}


def apply_defer(doc, defer, fetched, prev, now, hold):
    """Replace each deferred group with the other counter's reading. When it hasn't answered for
    longer than `hold`, a group this script also counts keeps its own count; one it doesn't count
    shows no count."""
    prev_groups = prev.get("groups") if isinstance(prev.get("groups"), dict) else {}
    for name in defer:
        pg = prev_groups.get(name) or {}
        g = deferred_group(fetched.get(name), name, now)
        if g is not None:
            doc["groups"][name] = dict(g, counted_by=COUNTED_BY, deferred_at=iso(now))
            continue
        ok_at = parse_iso(pg.get("deferred_at") or "")
        if ok_at is not None and now - ok_at <= hold:
            doc["groups"][name] = {"listed": bool(pg.get("listed")), "count": None, "channels": {},
                                   "occupied_since": pg.get("occupied_since"),
                                   "last_occupied_at": pg.get("last_occupied_at"),
                                   "counted_by": COUNTED_BY, "deferred_at": pg.get("deferred_at")}
        elif name not in doc["groups"]:
            doc["groups"][name] = {"listed": False, "count": None, "channels": {},
                                   "occupied_since": pg.get("occupied_since"),
                                   "last_occupied_at": pg.get("last_occupied_at")}
    return doc


def load_settings(env):
    """(guild, groups) from the environment and, if set, VOICE_SCHEDULE_FILE."""
    guild = env.get("VOICE_GUILD_ID", "").strip()
    spec = env.get("VOICE_GROUPS", "").strip()
    groups = parse_groups(spec) if spec else {}
    path = env.get("VOICE_SCHEDULE_FILE", "").strip()
    if path:
        s_groups = schedule_groups(path)
        both = sorted(set(groups) & set(s_groups))
        if both:
            raise ValueError("group(s) %s are in VOICE_GROUPS and in %s; keep each in one place"
                             % (", ".join(both), path))
        groups.update(s_groups)
    if not groups and not env.get("VOICE_DEFER", "").strip():
        raise ValueError("no voice groups: set VOICE_GROUPS, VOICE_SCHEDULE_FILE or VOICE_DEFER")
    return guild, groups


def fetch_widget(guild_id, timeout=10):
    url = "https://discord.com/api/guilds/%s/widget.json" % guild_id
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("widget response too large")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("members"), list):
        raise ValueError("unexpected widget format")
    return data


def load_previous(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("version") == 1 else {}
    except Exception:
        return {}


def compute(groups, widget, prev, now, grace):
    """Return the new public document. widget=None means the fetch failed."""
    prev_groups = prev.get("groups") if isinstance(prev.get("groups"), dict) else {}
    out = {"version": 1, "checked_at": iso(now), "grace_seconds": int(grace), "groups": {}}
    if widget is None:
        out["source_ok"] = False
        out["observed_at"] = prev.get("observed_at")
        for name in groups:
            g = prev_groups.get(name) or {}
            out["groups"][name] = {"listed": bool(g.get("listed")), "count": None, "channels": {},
                                   "occupied_since": g.get("occupied_since"),
                                   "last_occupied_at": g.get("last_occupied_at")}
        return out
    out["source_ok"] = True
    out["observed_at"] = iso(now)
    listed_ids = {str(c.get("id")) for c in widget.get("channels") or [] if isinstance(c, dict)}
    per_chan = {}
    for m in widget["members"]:
        if isinstance(m, dict) and m.get("channel_id"):
            cid = str(m["channel_id"])
            per_chan[cid] = per_chan.get(cid, 0) + 1
    for name, chans in groups.items():
        g = prev_groups.get(name) or {}
        since = parse_iso(g.get("occupied_since") or "")
        last = parse_iso(g.get("last_occupied_at") or "")
        listed = all(c in listed_ids for c in chans)
        counts = {c: per_chan.get(c, 0) for c in chans}
        total = sum(counts.values())
        if total > 0:
            if since is None or last is None or now - last > grace:
                since = now                     # a new session starts
            last = now
        elif since is not None and (last is None or now - last > grace):
            since = None                        # session over (empty longer than grace)
        out["groups"][name] = {"listed": listed, "count": total, "channels": counts,
                               "occupied_since": iso(since), "last_occupied_at": iso(last)}
    return out


def write_atomic(path, doc):
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".voice-", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, separators=(",", ":"), sort_keys=True)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main():
    out_path = os.environ.get("VOICE_OUT", "/var/www/html/live/voice.json")
    prev = load_previous(out_path)
    try:
        guild, groups = load_settings(os.environ)
    except (OSError, ValueError) as e:
        # A shared schedule file that is briefly missing or broken shouldn't stop the counts:
        # keep the groups (and their channels) from the last voice.json, and say so in the log.
        last = {n: sorted((g.get("channels") or {}).keys()) for n, g in (prev.get("groups") or {}).items()
                if isinstance(g, dict)}
        last = {n: c for n, c in last.items() if c and NAME.match(n) and all(SNOWFLAKE.match(x) for x in c)}
        guild = os.environ.get("VOICE_GUILD_ID", "").strip()
        if not os.environ.get("VOICE_SCHEDULE_FILE") or not last:
            print("settings problem: %s" % e, file=sys.stderr)
            return 2
        print("settings problem: %s; using the groups from the last voice.json" % e, file=sys.stderr)
        groups = last
    if not SNOWFLAKE.match(guild):
        print("VOICE_GUILD_ID missing or invalid", file=sys.stderr)
        return 2
    grace = float(os.environ.get("VOICE_GRACE_SECONDS", "600"))
    try:
        defer = parse_defer(os.environ.get("VOICE_DEFER", ""))
    except ValueError as e:
        print("settings problem: %s" % e, file=sys.stderr)
        return 2
    hold = float(os.environ.get("VOICE_DEFER_HOLD_SECONDS", "900"))
    now = time.time()
    fetched = {}
    for name, url in defer.items():
        try:
            fetched[name] = fetch_doc(url)
        except (urllib.error.URLError, ValueError, OSError, json.JSONDecodeError) as e:
            print("%s: counter at %s didn't answer: %s" % (name, url, type(e).__name__), file=sys.stderr)
    # Groups another counter owns aren't counted here while it answers (one counter per group).
    prev_groups = prev.get("groups") if isinstance(prev.get("groups"), dict) else {}
    own = {}
    for n, c in groups.items():
        pg = prev_groups.get(n) or {}
        ok_at = parse_iso(pg.get("deferred_at") or "")
        if n in defer and (deferred_group(fetched.get(n), n, now) is not None
                           or (ok_at is not None and now - ok_at <= hold)):
            continue
        own[n] = c
    widget = None
    if own:
        try:
            widget = fetch_widget(guild)
        except (urllib.error.URLError, ValueError, OSError, json.JSONDecodeError) as e:
            print("widget fetch failed: %s" % type(e).__name__, file=sys.stderr)
    doc = compute(own, widget, prev, now, grace) if own else {
        "version": 1, "checked_at": iso(now), "grace_seconds": int(grace), "groups": {},
        "source_ok": True, "observed_at": iso(now)}
    apply_defer(doc, defer, fetched, prev, now, hold)
    write_atomic(out_path, doc)
    summary = ", ".join("%s=%s%s%s" % (n, g["count"], "" if g["listed"] else "(not listed)",
                                       " (counted by %s)" % g["counted_by"] if g.get("counted_by") else "")
                        for n, g in doc["groups"].items())
    print(("ok " if doc["source_ok"] else "SOURCE UNAVAILABLE ") + summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
