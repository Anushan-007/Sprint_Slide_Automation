"""Turns raw Azure DevOps data into rows for the sprint deck."""
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote, unquote

from devops import IMG_EXT

F = "Microsoft.VSTS."
LEFT_H = F + "Scheduling.RemainingWork"
CATS = ["dev", "analysis", "test", "kt", "docs", "meet"]
# used on the task's own discipline/activity value first, and on its title only when that is empty
BY_WORD = [("kt", r"\bkt\b|knowledge transfer|handover"), ("meet", r"\bmeet(ing)?s?\b|\bstand ?up|\bdaily scrum|\bretro|\bdiscussion"),
           ("docs", r"\bdocs?\b|document(ation|ing)|user (education|guide|manual)"),
           ("test", r"\btest(s|ing|ed)?\b|\bqa\b|\bverif(y|ication)|\bvalidat(e|ion) and (confirm|test)|smoke"),
           ("analysis", r"\banaly(sis|se|ze)|\binvesti[cg]at|\brequirements?\b|\bresearch|\bdesign\b")]
NOT_CLIENTS = {"API", "GET", "PUT", "POST", "PATCH", "DELETE", "UAT", "QA", "KT", "SSO", "OTP", "GUID", "CSS", "HTML", "SQL", "URL",
               "BRD", "UI", "DB", "PR", "PROD", "XML", "JSON", "PDF", "CSV", "IIS", "SIT"}
PRIORITY = {1: "High", 2: "High", 3: "Medium", 4: "Low"}


def _person(a):
    a = a or {}
    return (a.get("uniqueName", "").lower(), a.get("displayName", "")) if isinstance(a, dict) else (a.lower(), a)


def short_name(n):
    first = re.split(r"[ .@_]", n.strip())[0]
    return first[:1].upper() + first[1:]


def label(field):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", field.rsplit(".", 1)[-1]).replace("_", " ")


def hour_fields(items):
    """Fields that hold hours in this sprint, best first: {field: {item id: hours}}. Teams log time in different
    fields (Completed Work, Original Estimate, a custom 'Actual Hours'), so it is read from the data."""
    kinds = [r"completed ?work|actual|spent|logged|worked|completed ?hours", r"hours?\b|effort|duration|time ?taken", r"estimate", r"remaining"]
    found = {}
    for i in items:
        for k, v in i["fields"].items():
            name = label(k)
            if k.startswith("System.") or isinstance(v, bool) or re.search(r"date|story ?points", name, re.I):
                continue
            rank = next((n for n, rx in enumerate(kinds) if re.search(rx, name, re.I)), None)
            try:
                v = float(v) if rank is not None else 0
            except (TypeError, ValueError):
                continue
            if 0 < v < 1000:
                found.setdefault((rank, k), {})[i["id"]] = v
    # a field only a few items use must not win over the one the team really fills in
    most = max(map(len, found.values()), default=0)
    order = sorted(found, key=lambda x: (x[0] == 3, len(found[x]) * 2 < most, x[0], -len(found[x])))
    return {k: found[r, k] for r, k in order}


def type_fields(items):
    """Text fields that say what kind of work it is, most used first."""
    n = {}
    for i in items:
        for k, v in i["fields"].items():
            if isinstance(v, str) and v.strip() and not k.startswith("System.") and re.search(r"discipline|activity|(task|work) ?(type|category)", label(k), re.I):
                n[k] = n.get(k, 0) + 1
    return sorted(n, key=lambda k: -n[k])


def category(f, field=None):
    """(column, guessed): from the given field, or from the title when that is empty or unknown."""
    v = f.get(field) or "" if field else ""
    hit = next((c for c, rx in BY_WORD if re.search(rx, v, re.I)), "dev" if re.search(r"\bdev|\bcod(e|ing)|implement|\bfix", v, re.I) else None)
    if hit:
        return hit, False
    return next((c for c, rx in BY_WORD if re.search(rx, f.get("System.Title", ""), re.I)), "dev"), True


def _simplify(w, cats):
    f = w["fields"]
    uid, name = _person(f.get("System.AssignedTo"))
    typ, state = f["System.WorkItemType"], f["System.State"]
    low = state.lower()
    # the state name wins for these, because custom processes often file "Resolved" under In Progress
    cat = {"closed": "Completed", "done": "Completed", "completed": "Completed", "resolved": "Resolved",
           "removed": "Removed", "proposed": "Proposed", "new": "Proposed", "to do": "Proposed"}.get(low) or cats.get((typ, state)) or "InProgress"
    return {"id": w["id"], "type": typ, "title": " ".join(f.get("System.Title", "").split()), "state": state, "cat": cat,
            "uid": uid, "who": name, "by": _person(f.get("System.CreatedBy"))[0],
            "left_h": f.get(LEFT_H) or 0,
            "priority": PRIORITY.get(f.get(F + "Common.Priority"), "Medium"),
            "tags": [t.strip().lower() for t in (f.get("System.Tags") or "").split(";") if t.strip()],
            "blocked": str(f.get(F + "CMMI.Blocked", "")).lower() == "yes",
            "resolution": f.get(F + "Common.Resolution") or "", "relations": w.get("relations") or [], "fields": f}


def merge_similar(rows):
    """'Smoke Testing in COPP UAT' + '... in TRC UAT' -> 'Smoke Testing in COPP, TRC UAT'. Same work, one row."""
    code = re.compile(r"\b[A-Z]{3,5}\b")
    order = ["Proposed", "Active", "PR Pending", "Resolved", "Completed"]
    groups = {}
    for r in rows:
        codes = [c for c in code.findall(r["title"]) if c not in NOT_CLIENTS]
        key = r["title"]
        if len(set(codes)) == 1:
            key = re.sub(rf"\b{codes[0]}\b", "*", key)
        groups.setdefault(re.sub(r"\W+", " ", key.replace("*", " clientcode ")).lower().strip(), []).append((r, codes[0] if len(set(codes)) == 1 else None))
    out = []
    for g in groups.values():
        r = dict(g[0][0])
        codes = list(dict.fromkeys(c for _, c in g if c))
        if len(codes) > 1:
            r["title"] = re.sub(rf"\b{codes[0]}\b", ", ".join(codes), r["title"], count=1)
        r["who"] = ", ".join(dict.fromkeys(x["who"] for x, _ in g))
        r["status"] = min((x["status"] for x, _ in g), key=lambda s: order.index(s) if s in order else 1)
        r["on"] = any(x["on"] for x, _ in g)
        r["count"] = len(g)
        out.append(r)
    return out


def build(client, sprint, members, today=None):
    today = today or date.today()
    ids = {m["id"] for m in members}
    raw = client.sprint_items(sprint["path"])
    cats = client.state_categories(sorted({w["fields"]["System.WorkItemType"] for w in raw}))
    every = [i for i in (_simplify(w, cats) for w in raw) if i["cat"] != "Removed"]
    items = [i for i in every if i["uid"] in ids]
    warnings = client.warnings
    nobody = sum(1 for i in every if not i["uid"])
    if nobody:
        warnings.append(f"{nobody} sprint item(s) are assigned to nobody, so they are not in the deck.")
    if not items:
        warnings.append("No work items in this sprint are assigned to the selected members.")
    bugs = [i for i in items if i["type"].lower() == "bug"]
    tasks = [i for i in items if i["type"].lower() == "task"]
    stories = [i for i in items if i not in bugs and i not in tasks]
    types = type_fields(tasks + bugs)
    for i in items:
        i["col"], _ = category(i["fields"], types[0] if types else None)
    finished = lambda i: i["cat"] in ("Completed", "Resolved")

    # ----- pull requests: they live in their own project(s)
    guids = {m["guid"]: m for m in members if m.get("guid")}
    active = client.pull_requests("active", guids)
    merged = [p for p in client.pull_requests("completed", guids) if sprint["start"] <= (p.get("closedDate") or "")[:10] <= sprint["end"]]
    pr_id = lambda p: f"Pull Request {p['pullRequestId']}"
    prs = [{"id": pr_id(p), "title": p["title"], "who": p["createdBy"]["displayName"], "url": client.pr_url(p),
            "target": f"Target to {p['targetRefName'].removeprefix('refs/heads/')} ({p['repository']['name']})"}
           for p in sorted(active, key=lambda p: (p["repository"]["name"], p["targetRefName"], p["pullRequestId"]))]
    waiting = {str(p["pullRequestId"]) for p in active}
    linked = lambda i: {unquote(r["url"]).rsplit("/", 1)[-1] for r in i["relations"] if "/Git/PullRequestId/" in r.get("url", "")}

    # ----- planned work
    def status(i):
        if i["cat"] == "Completed":
            return "Completed"
        return "PR Pending" if linked(i) & waiting else i["state"]

    planned = merge_similar([{"title": i["title"], "status": status(i), "who": i["who"], "on": i["col"] not in ("meet", "kt") and not re.match(r"resolv\w*\s+(pr\s+)?(review\s+)?comments?", i["title"], re.I)}
                             for i in stories + tasks])

    parents = []
    for i in tasks + bugs:
        pid = next((int(r["url"].rsplit("/", 1)[1]) for r in i["relations"] if r["rel"] == "System.LinkTypes.Hierarchy-Reverse"), None)
        if pid and pid not in parents:
            parents.append(pid)
    parents += [s["id"] for s in stories if s["id"] not in parents]
    titles = {i["id"]: i["title"] for i in every}
    missing = [p for p in parents if p not in titles]
    if missing:
        titles.update({w["id"]: w["fields"]["System.Title"] for w in client.items_by_id(missing)})
    goal = [titles[p] for p in parents if p in titles][:6] or [r["title"] for r in planned if r["on"]][:6]

    # ----- hours per member
    h = lambda x: f"{round(x, 2):g}" if x else "-"
    names = [short_name(m["name"]) for m in members]
    work = tasks + bugs
    hours = hour_fields(work)

    def metric_rows(hrs, field):
        rows = []
        for m, n in zip(members, names):
            sums = dict.fromkeys(CATS, 0)
            for i in work:
                if i["uid"] == m["id"]:
                    sums[category(i["fields"], field)[0]] += hrs.get(i["id"], 0)
            rows.append({"name": n if names.count(n) == 1 else m["name"], **{c: h(x) for c, x in sums.items()}, "total": h(sum(sums.values()))})
        return rows

    # every combination is ready, so the user can switch the source without reloading
    options = {"hours": [{"id": k, "name": f"{label(k)} ({h(sum(v.values()))}h in {len(v)} items)"} for k, v in hours.items()],
               "types": [{"id": k, "name": label(k)} for k in types] + [{"id": "", "name": "Guess from the title"}]}
    options["rows"] = {hk: {t["id"]: metric_rows(hv, t["id"] or None) for t in options["types"]} for hk, hv in hours.items()}
    main = next(iter(hours), None)
    logged = hours.get(main, {})
    metrics = options["rows"][main][options["types"][0]["id"]] if main else metric_rows({}, None)
    if not main:
        warnings.append("Metrics: no hours were found on the selected members' tasks and bugs. Type them into the table.")
    else:
        if not re.search(r"completed|actual|spent|logged|worked", label(main), re.I):
            warnings.append(f"Metrics: completed hours are not filled in DevOps, so '{label(main)}' is used. These are not hours actually worked "
                            "unless your team records them there. Change 'Hours from' if that is wrong.")
        guessed = [i for i in work if i["id"] in logged and category(i["fields"], types[0] if types else None)[1]]
        if guessed:
            warnings.append(f"Metrics: {len(guessed)} item(s) have hours but no usable discipline/activity in DevOps, so their column "
                            "(Dev, Test, Meet...) was guessed from the title. Check the Metrics slide.")
    fix = [f"#{i['id']} {i['title']} ({i['who']}): " + (f"finished with no {label(main).lower()}" if i["id"] not in logged else "finished but hours still remaining")
           for i in tasks if main and finished(i) and (i["id"] not in logged or i["left_h"])]

    bug_rows = [{"id": f"Bug {i['id']}", "title": f"Bug {i['id']}: {i['title']}", "status": i["state"], "who": i["who"],
                 "own": i["by"] in ids, "url": client.item_url(i["id"])} for i in bugs]
    tag = lambda i, *w: any(x in t for t in i["tags"] for x in w)
    known = [i["title"] for i in items if tag(i, "known issue", "known-issue", "knownissue") or i["type"].lower() == "issue"]
    limits = [i["title"] for i in items if tag(i, "limitation")]
    issues = (["Known Issue", *known, ""] if known else []) + (["Limitation", *limits] if limits else [])
    chall = []
    for i in items:
        if i["blocked"] or tag(i, "challenge", "blocked", "blocker", "impediment"):
            chall += ["Challenge", i["title"], "", "Resolution", re.sub(r"<[^>]+>", "", i["resolution"]) or "(write the resolution)", ""]
    end = date.fromisoformat(sprint["end"])
    # Next steps: everything still Proposed is carried forward; started work is offered but not ticked
    def carry(rows, on):
        return merge_similar([{"title": i["title"], "status": i["state"], "desc": "", "who": short_name(i["who"]), "priority": i["priority"],
                               "date": f"{end + timedelta(7):%d/%m/%Y}", "on": on}
                              for i in sorted(rows, key=lambda i: ["High", "Medium", "Low"].index(i["priority"]))])
    left = [i for i in stories + bugs + tasks if not finished(i)]
    nxt = carry([i for i in left if i["cat"] == "Proposed"], True) + carry([i for i in left if i["cat"] != "Proposed"], False)

    done = [i for i in items if finished(i)]
    return {"sprint": sprint, "warnings": warnings, "fix": fix, "images": _images(client, items, active + merged),
            "stats": [[f"{len(done)} of {len(items)}", "items finished"], [f"{sum(map(finished, bugs))} of {len(bugs)}", "bugs fixed"],
                      [str(len(merged)), "PRs merged"], [str(len(prs)), "PRs pending"],
                      [h(sum(logged.values())), f"hours, {label(main).lower()}" if main else "hours found"]],
            "meta": {"date": str(end + timedelta(3)), "names": [m["name"] for m in members], "metrics": options},
            "sections": {"goal": goal, "planned": planned, "issues": issues, "challenges": chall, "metrics": metrics,
                         "bugs": bug_rows, "prs": prs, "next": nxt}}


def _images(client, items, prs):
    """Screenshots from work item attachments, work item text, PR descriptions and PR comments."""
    out, seen, keys = [], set(), {}

    def add(url, caption, source, on):
        if url not in seen:
            seen.add(url)
            out.append({"url": url, "caption": caption, "source": source, "on": on})

    for i in items:
        cap, on = i["title"], i["cat"] in ("Completed", "Resolved")
        for r in i["relations"]:
            name = (r.get("attributes") or {}).get("name", "")
            if r["rel"] == "AttachedFile" and name.lower().endswith(IMG_EXT) and client.allowed_image(r["url"]):
                add(r["url"], cap, f"#{i['id']}", on)
            if "/Git/PullRequestId/" in r.get("url", ""):
                parts = unquote(r["url"].split("/Git/PullRequestId/")[1]).split("/")
                if len(parts) == 3:
                    keys.setdefault(tuple(parts), (cap, on))
        for v in i["fields"].values():
            if isinstance(v, str):
                for u in client.image_urls(v):
                    add(u, cap, f"#{i['id']}", on and i["type"].lower() != "bug")
    for p in prs:
        repo = p["repository"]
        keys.setdefault((repo["project"]["id"], repo["id"], str(p["pullRequestId"])), (p["title"], p["status"] == "completed"))
    if len(keys) > 150:
        client.warnings.append(f"{len(keys)} pull requests found; screenshots were read from the first 150.")
    for k, (pr, found) in client.pr_details(list(keys)[:150]).items():
        cap, on = keys[k]
        if pr is None:
            client.warnings.append(f"PR {k[2]} could not be read, so its screenshots are missing.")
        for t in found:
            for u in client.image_urls(t):
                add(u, cap, f"PR {k[2]}", on)
    order = {c: n for n, c in enumerate(dict.fromkeys(x["caption"] for x in out))}
    return sorted(out, key=lambda x: order[x["caption"]])
