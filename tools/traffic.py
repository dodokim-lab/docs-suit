#!/usr/bin/env python3
"""traffic.py: 저장소 방문 숫자를 날마다 쌓는 관리자 도구.

GitHub 은 저장소 방문과 클론, 들어온 곳을 14일 치만 보여 준다. 하루 한 번 받아 저장소 밖
~/.config/docs-suit-admin/traffic/ 에 쌓아 두면 그보다 긴 흐름을 볼 수 있다. GoatCounter API 토큰을
~/.config/docs-suit-admin/goatcounter-token 에 두면 웹 판의 방문과 단추 이벤트도 함께 받는다.
표준 라이브러리와 gh CLI 만 쓴다.

사용
  python3 tools/traffic.py snapshot [--repo 소유자/이름]   지금 숫자를 받아 쌓는다
  python3 tools/traffic.py report [--days N]              쌓인 숫자를 보여 준다
  python3 tools/traffic.py schedule [--hour H] [--remove]  macOS launchd 에 하루 한 번 snapshot 을 건다
"""
import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADMIN = Path(os.environ.get("DOCS_SUIT_ADMIN_HOME") or Path.home() / ".config" / "docs-suit-admin")
DIR = ADMIN / "traffic"
DAILY = DIR / "daily.json"          # 날짜마다 GitHub 방문과 클론. 같은 날을 다시 받으면 새 값으로 덮는다
SNAPS = DIR / "snapshots.jsonl"     # 받을 때마다 한 줄. 별, 포크, 들어온 곳, 많이 본 경로, GoatCounter
GOAT_TOKEN = ADMIN / "goatcounter-token"
GOAT_SITE = "https://docs-suit.goatcounter.com"
LABEL = "io.github.dodokim-lab.docs-suit-traffic"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def gh_bin():
    for cand in (shutil.which("gh"), "/opt/homebrew/bin/gh", "/usr/local/bin/gh"):
        if cand and Path(cand).exists():
            return cand
    sys.exit("gh CLI 를 찾지 못했다. gh 를 깔고 gh auth login 을 한 뒤 다시 부른다")


def gh(path):
    out = subprocess.run([gh_bin(), "api", path], capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise RuntimeError(f"gh api {path} 실패: {out.stderr.strip()}")
    return json.loads(out.stdout)


def repo_name(arg):
    if arg:
        return arg
    out = subprocess.run([gh_bin(), "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
                         capture_output=True, text=True, cwd=HERE.parent, timeout=60)
    if out.returncode or not out.stdout.strip():
        sys.exit("저장소를 알아내지 못했다. --repo 소유자/이름 으로 넘긴다")
    return out.stdout.strip()


def goat(path, params):
    """GoatCounter API 를 부른다. 토큰이 없으면 None."""
    if not GOAT_TOKEN.exists():
        return None
    token = GOAT_TOKEN.read_text(encoding="utf-8").strip()
    url = f"{GOAT_SITE}/api/v0/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def cmd_snapshot(a):
    repo = repo_name(a.repo)
    views = gh(f"repos/{repo}/traffic/views")
    clones = gh(f"repos/{repo}/traffic/clones")
    info = gh(f"repos/{repo}")
    daily = json.loads(DAILY.read_text(encoding="utf-8")) if DAILY.exists() else {}
    for key, body in (("views", views), ("clones", clones)):
        for row in body.get(key, []):
            day = row["timestamp"][:10]
            daily.setdefault(day, {})[key] = row["count"]
            daily[day][key + "_u"] = row["uniques"]
    write_private(DAILY, json.dumps(dict(sorted(daily.items())), ensure_ascii=False, indent=1) + "\n")

    snap = {"at": datetime.now().isoformat(timespec="minutes"), "repo": repo,
            "stars": info.get("stargazers_count"), "forks": info.get("forks_count"),
            "watchers": info.get("subscribers_count"), "issues": info.get("open_issues_count"),
            "views14": [views.get("count"), views.get("uniques")], "clones14": [clones.get("count"), clones.get("uniques")],
            "referrers": gh(f"repos/{repo}/traffic/popular/referrers"),
            "paths": [{k: p[k] for k in ("path", "count", "uniques")} for p in gh(f"repos/{repo}/traffic/popular/paths")]}
    try:
        end = date.today() + timedelta(days=1)
        start = end - timedelta(days=15)
        span = {"start": start.isoformat(), "end": end.isoformat()}
        total = goat("stats/total", span)
        if total is not None:
            hits = goat("stats/hits", dict(span, limit=100))
            snap["goatcounter"] = {
                "days": {s["day"]: s["daily"] for s in total.get("stats", [])},
                "total": total.get("total"), "events": total.get("total_events"),
                "hits": [{"path": h.get("path"), "event": h.get("event"), "count": h.get("count")}
                         for h in (hits or {}).get("hits", [])]}
    except (OSError, ValueError) as e:
        snap["goatcounter_error"] = str(e)[:200]
    DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with SNAPS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(snap, ensure_ascii=False) + "\n")
    os.chmod(SNAPS, 0o600)
    goat_note = "GoatCounter 함께 받음" if "goatcounter" in snap else (
        "GoatCounter 실패: " + snap["goatcounter_error"] if "goatcounter_error" in snap else "GoatCounter 토큰 없음")
    print(f"{snap['at']} {repo}: 별 {snap['stars']}, 14일 방문 {snap['views14'][0]}회 {snap['views14'][1]}명, "
          f"날짜 {len(daily)}일 쌓임. {goat_note}")
    return 0


def cmd_report(a):
    if not DAILY.exists():
        sys.exit("쌓인 숫자가 없다. 먼저 snapshot 을 부른다")
    daily = json.loads(DAILY.read_text(encoding="utf-8"))
    days = sorted(daily)[-a.days:]
    print("| 날짜 | 방문 | 방문한 사람 | 클론 | 클론한 곳 |\n|---|---|---|---|---|")
    for d in days:
        r = daily[d]
        print(f"| {d} | {r.get('views', 0)} | {r.get('views_u', 0)} | {r.get('clones', 0)} | {r.get('clones_u', 0)} |")
    snaps = [json.loads(ln) for ln in SNAPS.read_text(encoding="utf-8").splitlines() if ln.strip()] if SNAPS.exists() else []
    if not snaps:
        return 0
    last = snaps[-1]
    print(f"\n마지막으로 받은 때 {last['at']}: 별 {last['stars']}, 포크 {last['forks']}, 열린 이슈 {last['issues']}")
    if len(snaps) > 1:
        print(f"처음 받은 때 {snaps[0]['at']}: 별 {snaps[0]['stars']}, 포크 {snaps[0]['forks']}")
    seen = {}
    for s in snaps:
        for r in s.get("referrers", []):
            seen[r["referrer"]] = max(seen.get(r["referrer"], 0), r["uniques"])
    if seen:
        print("\n들어온 곳 (14일 창 가운데 가장 많았던 사람 수)")
        for name, n in sorted(seen.items(), key=lambda x: -x[1]):
            print(f"- {name}: {n}명")
    g = last.get("goatcounter")
    if g:
        print(f"\n웹 판 (최근 15일): 방문 {g.get('total')}, 이벤트 {g.get('events')}")
        for h in sorted(g.get("hits", []), key=lambda h: -(h.get("count") or 0))[:15]:
            print(f"- {'이벤트 ' if h.get('event') else ''}{h.get('path')}: {h.get('count')}")
    elif not GOAT_TOKEN.exists():
        print(f"\n웹 판 숫자는 GoatCounter API 토큰을 {GOAT_TOKEN} 에 두면 함께 받는다")
    return 0


def cmd_schedule(a):
    if sys.platform != "darwin":
        sys.exit("schedule 은 macOS launchd 에만 건다. 다른 곳에서는 cron 에 snapshot 을 건다")
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(PLIST)], capture_output=True)
    if a.remove:
        PLIST.unlink(missing_ok=True)
        print(f"거뒀다: {PLIST}")
        return 0
    DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    gh_dir = str(Path(gh_bin()).parent)
    plist = {"Label": LABEL,
             "ProgramArguments": [sys.executable, str(HERE / "traffic.py"), "snapshot"],
             "StartCalendarInterval": {"Hour": a.hour, "Minute": 0},
             "EnvironmentVariables": {"PATH": f"{gh_dir}:/usr/bin:/bin"},
             "StandardOutPath": str(DIR / "launchd.log"), "StandardErrorPath": str(DIR / "launchd.log")}
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps(plist))
    out = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], capture_output=True, text=True)
    if out.returncode:
        sys.exit(f"launchctl bootstrap 실패: {out.stderr.strip()}")
    print(f"걸었다: 날마다 {a.hour}시에 snapshot. 설정 {PLIST}, 기록 {DIR / 'launchd.log'}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="저장소 방문 숫자를 날마다 쌓는다")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot", help="지금 숫자를 받아 쌓는다")
    s.add_argument("--repo")
    s.set_defaults(fn=cmd_snapshot)
    r = sub.add_parser("report", help="쌓인 숫자를 보여 준다")
    r.add_argument("--days", type=int, default=60)
    r.set_defaults(fn=cmd_report)
    c = sub.add_parser("schedule", help="launchd 에 하루 한 번 snapshot 을 건다")
    c.add_argument("--hour", type=int, default=9)
    c.add_argument("--remove", action="store_true")
    c.set_defaults(fn=cmd_schedule)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
