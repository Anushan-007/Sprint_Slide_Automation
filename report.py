"""Turns raw Azure DevOps data into rows for the sprint deck."""
import re
import traceback
from datetime import date, datetime, timedelta
from urllib.parse import quote, unquote

from concurrent.futures import ThreadPoolExecutor

from devops import IMG_EXT, _INPROGRESS_EXCLUDE, _norm_identity, _resolve_dev_owner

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


def _priority(raw):
    """Convert a Priority field value to High/Medium/Low.
    Azure DevOps returns int in JSON, but on-prem/edge cases may send a string digit."""
    try:
        return PRIORITY.get(int(raw), "Medium")
    except (TypeError, ValueError):
        return "Medium"

# Review-vote priority (most severe first)
_VOTE_STATUS = {-10: "Rejected", -5: "Waiting for author"}

# Work item ID patterns in PR text — excludes !N (PR mentions) automatically
_WI_ID_RE = re.compile(
    r'(?<![!])#(\d{3,})'               # #12345 but not !12345
    r'|(?:Task|Bug)[_\s\-]+(\d{3,})',  # Task 123, Bug-456, task_789
    re.I)

# Base states for Next Steps query (On Hold in all three spellings)
_NEXT_STEPS_BASE = frozenset({
    "Proposed", "New", "To Do",
    "Active", "In Progress",
    "On Hold", "OnHold", "On-Hold",
})


def _parse_wi_ids(text):
    """Extract work item IDs from PR title/description/branch text."""
    ids = set()
    for m in _WI_ID_RE.finditer(text or ""):
        val = m.group(1) or m.group(2)
        if val:
            ids.add(int(val))
    return ids


def _next_steps_states(cats):
    """Build the state set for the next-steps WIQL query.
    Includes base hardcoded states + project's Proposed/InProgress states - terminals."""
    proj = {s for (_, s), cat in cats.items()
            if cat in ("Proposed", "InProgress") and not _INPROGRESS_EXCLUDE.search(s)}
    return _NEXT_STEPS_BASE | proj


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


def _simplify(w, cats, dev_owner_field=None, project=None):
    f = w["fields"]
    external = bool(dev_owner_field)
    if external:
        dev = f.get(dev_owner_field)
        uid, name = _resolve_dev_owner(dev)
    else:
        uid, name = _person(f.get("System.AssignedTo"))
    typ, state = f["System.WorkItemType"], f["System.State"]
    low = state.lower()
    # the state name wins for these, because custom processes often file "Resolved" under In Progress
    cat = {"closed": "Completed", "done": "Completed", "completed": "Completed", "resolved": "Resolved",
           "removed": "Removed", "proposed": "Proposed", "new": "Proposed", "to do": "Proposed"}.get(low) or cats.get((typ, state)) or "InProgress"
    item_project = f.get("System.TeamProject", project or "")
    return {"id": w["id"], "type": typ, "title": " ".join(f.get("System.Title", "").split()), "state": state, "cat": cat,
            "uid": uid, "who": name, "by": _person(f.get("System.CreatedBy"))[0],
            "left_h": f.get(LEFT_H) or 0,
            "priority": _priority(f.get(F + "Common.Priority")),
            "tags": [t.strip().lower() for t in (f.get("System.Tags") or "").split(";") if t.strip()],
            "blocked": str(f.get(F + "CMMI.Blocked", "")).lower() == "yes",
            "resolution": f.get(F + "Common.Resolution") or "",
            "relations": w.get("relations") or [],
            "fields": f,
            "project": item_project,
            "external": external}


def _pr_review_status(pr):
    """Classify a PR by its review votes: Draft > Waiting for author > Rejected > Approved > Waiting for review."""
    if pr.get("isDraft"):
        return "Draft"
    reviewers = pr.get("reviewers") or []
    votes = [int(r.get("vote") or 0) for r in reviewers]  # vote may be str or None in real data
    for vote, status in _VOTE_STATUS.items():
        if vote in votes:
            return status
    if any(v >= 5 for v in votes):
        return "Approved"
    return "Waiting for review"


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


def _pr_age(pr, today):
    created = (pr.get("creationDate") or "")[:10]
    try:
        return (today - date.fromisoformat(created)).days
    except (ValueError, TypeError):
        return 0


def _match_prs_for_project(client, prs, project, member_map, first_name_map, dev_ref):
    """Apply 4-signal matching to a list of PRs from one project.

    Signal 1 – createdBy email or GUID.
    Signal 2 – work items from text + /workitems endpoint → DEV Owner then AssignedTo.
    Signal 3 – commit author email then name.
    Signal 4 – member's first name (4+ letters) as whole word in source branch or title.

    Returns {pr_id: (pr, member, matched_by_label)}.
    Side effects: appends to client.warnings on lookup failures.
    """
    # ── Pass 1: Signal 1 (createdBy) ─────────────────────────────────────────
    settled = {}   # pr_id → (pr, member, matched_by_label)
    unsettled = []
    for pr in prs:
        cb = pr.get("createdBy") or {}
        cb_email = (cb.get("uniqueName") or "").lower()
        cb_id = (cb.get("id") or "").lower()
        m = member_map.get(cb_email) or member_map.get(cb_id)
        if m:
            settled[pr["pullRequestId"]] = (pr, m, "createdBy")
        else:
            unsettled.append(pr)

    # ── Pass 2: Work-item signals for unsettled PRs ───────────────────────────
    pr_text_ids = {}
    for pr in unsettled:
        text = " ".join([pr.get("title", ""), pr.get("description", ""),
                         pr.get("sourceRefName", "")])
        pr_text_ids[pr["pullRequestId"]] = _parse_wi_ids(text)

    def _fetch_linked(pr):
        repo = pr["repository"]["name"]
        pid = pr["pullRequestId"]
        return pid, client._pr_linked_wi_ids(project, repo, pid)

    with ThreadPoolExecutor(8) as ex:
        linked_map = dict(ex.map(_fetch_linked, unsettled))

    all_wi_ids = set()
    pr_all_wi_ids = {}
    fail_wi = 0
    for pr in unsettled:
        pid = pr["pullRequestId"]
        text_ids = pr_text_ids.get(pid, set())
        linked = linked_map.get(pid)
        if linked is None:
            fail_wi += 1
            api_ids = set()
        else:
            api_ids = {int(x) for x in linked}
        combined = text_ids | api_ids
        pr_all_wi_ids[pid] = combined
        all_wi_ids |= combined

    if fail_wi:
        client.warnings.append(
            f"PRs: {fail_wi} work-item link lookup(s) failed for '{project}'.")

    wi_fields = {}
    if all_wi_ids:
        extra = [dev_ref] if dev_ref else []
        for w in client.items_by_id_global(sorted(all_wi_ids), extra):
            wi_fields[w["id"]] = w.get("fields", {})

    # Apply signal 2 (DEV Owner first, then AssignedTo)
    still_unsettled = []
    for pr in unsettled:
        pid = pr["pullRequestId"]
        matched_m, matched_by = None, None
        for wi_id in pr_all_wi_ids.get(pid, set()):
            f = wi_fields.get(wi_id, {})
            dev = f.get(dev_ref) if dev_ref else None
            if dev:
                uid, name = _resolve_dev_owner(dev)
                m = member_map.get(uid) or member_map.get(_norm_identity(name))
                if m:
                    matched_m, matched_by = m, "work item (DEV Owner)"
                    break
            if matched_m:
                continue
            at = f.get("System.AssignedTo")
            if at:
                at_email = (at.get("uniqueName", "") if isinstance(at, dict) else str(at)).lower()
                at_id = (at.get("id", "") if isinstance(at, dict) else "").lower()
                m = member_map.get(at_email) or member_map.get(at_id)
                if m:
                    matched_m, matched_by = m, "work item (AssignedTo)"
        if matched_m:
            settled[pid] = (pr, matched_m, matched_by)
        else:
            still_unsettled.append(pr)

    # ── Pass 3: Commits (Signal 3) + name-in-branch (Signal 4) ───────────────
    def _fetch_commits(pr):
        repo = pr["repository"]["name"]
        pid = pr["pullRequestId"]
        return pid, client._pr_commits_authors(project, repo, pid)

    with ThreadPoolExecutor(8) as ex:
        commits_map = dict(ex.map(_fetch_commits, still_unsettled))

    fail_commits = 0
    for pr in still_unsettled:
        pid = pr["pullRequestId"]
        authors = commits_map.get(pid)
        if authors is None:
            fail_commits += 1
            authors = []

        matched_m, matched_by = None, None

        for email, name in authors:
            m = member_map.get(email)
            if not m and name:
                m = next((mv for mv in member_map.values()
                           if mv["name"].lower() == name.lower()), None)
            if m:
                matched_m, matched_by = m, "commit author"
                break

        if not matched_m:
            source = pr.get("sourceRefName", "").lower()
            title_words = set(re.split(r'[-_/\s]+', source + " " + pr.get("title", "").lower()))
            for first, m in first_name_map.items():
                if first in title_words:
                    matched_m, matched_by = m, "name in branch"
                    break

        if matched_m:
            settled[pid] = (pr, matched_m, matched_by)

    if fail_commits:
        client.warnings.append(
            f"PRs: {fail_commits} commit lookup(s) failed for '{project}'.")

    return settled


def _active_pr_matching(client, members, today=None):
    """Match active PRs from all PR projects to selected members using 4-signal matching.
    Returns (matched_rows, other_rows, check_msgs, all_active_raw, matched_active_raw).
    matched_rows have 'matched_by'; PRs matched only by name start with on=False.
    matched_active_raw contains the raw PR objects for matched active PRs (for screenshots).
    """
    today = today or date.today()

    member_map = {}
    for m in members:
        if m.get("id"):
            member_map[m["id"].lower()] = m
        if m.get("guid"):
            member_map[m["guid"].lower()] = m

    first_name_map = {}
    for m in members:
        first = re.split(r'[ .@_]', m["name"].strip())[0].lower()
        if len(first) >= 4:
            first_name_map.setdefault(first, m)

    dev_ref = None
    if getattr(client, "ext_project", ""):
        dev_ref = client.dev_owner_field(client.ext_project) if hasattr(client, "dev_owner_field") else None

    all_matched = []
    all_other = []
    check_msgs = []
    _all_active_raw = []
    _matched_active_raw = []

    for project in (getattr(client, "pr_projects", None) or []):
        try:
            active = client.all_active_prs(project)
        except Exception as e:
            client.warnings.append(f"PRs: could not read active PRs from '{project}': {e}")
            continue

        _all_active_raw.extend(active)
        n_total = len(active)

        settled = _match_prs_for_project(client, active, project, member_map, first_name_map, dev_ref)
        _matched_active_raw.extend(pr for pr, _, _ in settled.values())

        n_matched = len(settled)
        if n_matched == 0 and n_total > 0:
            names = list(dict.fromkeys(
                (pr.get("createdBy") or {}).get("displayName", "?") for pr in active))[:5]
            check_msgs.append(
                f"{project}: {n_total} active PRs, 0 belong to selected members "
                f"(created by: {', '.join(names)})")
        else:
            check_msgs.append(
                f"{project}: {n_total} active PRs, {n_matched} belong to selected members")

        for pr in active:
            pid = pr["pullRequestId"]
            age = _pr_age(pr, today)
            branch = (pr.get("targetRefName") or "").removeprefix("refs/heads/")
            repo_name = pr["repository"]["name"]
            creator_name = (pr.get("createdBy") or {}).get("displayName", "")
            review_status = _pr_review_status(pr)
            targets = {
                "branch": f"Target to {branch} ({repo_name})",
                "repo": repo_name,
                "status": review_status,
                "developer": creator_name,
            }
            row = {
                "id": f"Pull Request {pid}",
                "title": pr["title"],
                "url": client.pr_url(pr),
                "age": age,
                "targets": targets,
                "target": targets["branch"],
            }
            if pid in settled:
                _, m, matched_by = settled[pid]
                row["who"] = m["name"]
                row["matched_by"] = matched_by
                row["on"] = (matched_by != "name in branch")
                all_matched.append(row)
            else:
                row["who"] = creator_name
                row["matched_by"] = ""
                all_other.append(row)

    return all_matched, all_other, check_msgs, _all_active_raw, _matched_active_raw


def _completed_pr_matching(client, sprint_start, sprint_end, members):
    """Fetch completed PRs with closedDate in the sprint and match to team members.
    Uses the same 4-signal matching as _active_pr_matching — not createdBy alone —
    so PRs created by shared CI/bot accounts are matched via linked work items or
    commit authors.

    Signal-4-only matches (name in branch) do NOT count as merged PRs and their
    screenshots are not shown.

    Returns matched_prs: PR objects belonging to a team member via signals 1-3.
    """
    member_map = {}
    for m in members:
        if m.get("id"):
            member_map[m["id"].lower()] = m
        if m.get("guid"):
            member_map[m["guid"].lower()] = m

    first_name_map = {}
    for m in members:
        first = re.split(r'[ .@_]', m["name"].strip())[0].lower()
        if len(first) >= 4:
            first_name_map.setdefault(first, m)

    dev_ref = None
    if getattr(client, "ext_project", ""):
        dev_ref = client.dev_owner_field(client.ext_project) if hasattr(client, "dev_owner_field") else None

    matched = []

    for project in (getattr(client, "pr_projects", None) or []):
        try:
            completed = client.completed_prs_in_range(project, sprint_start, sprint_end)
        except Exception as e:
            client.warnings.append(f"PRs: could not read completed PRs from '{project}': {e}")
            continue
        settled = _match_prs_for_project(client, completed, project, member_map, first_name_map, dev_ref)
        # Correction 3: signal-4-only (name in branch) matches excluded from merged count and screenshots
        matched += [pr for pr, _, matched_by in settled.values() if matched_by != "name in branch"]

    return matched


def build(client, sprint, members, today=None, count_ext_hours=False):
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

    # ── External items (Change 1) ────────────────────────────────────────────
    ext_simples = []
    try:
        ext_raw, dev_ref = client.external_items(sprint, members)
        if dev_ref and ext_raw:
            ext_proj = client.ext_project
            ext_types = sorted({w["fields"]["System.WorkItemType"] for w, _, _ in ext_raw})
            ext_cats = client.state_categories(ext_types, ext_proj)
            for w, _, _ in ext_raw:
                s = _simplify(w, ext_cats, dev_owner_field=dev_ref, project=ext_proj)
                if s["cat"] == "Removed":
                    continue
                ext_simples.append(s)
    except Exception as _e:
        traceback.print_exc()
        client.warnings.append(f"External work: {_e}")

    # Deduplicate: if a *selected* main item links to an external item, keep the main item and drop the external.
    # Using `items` (not `every`) ensures an unselected member's link does not hide an external item.
    # main_related_map: {ext_id → main_item_id} — used by _build_next_steps to conditionally dedup.
    main_related_map = {}
    for i in items:
        for rel in i["relations"]:
            url = rel.get("url", "")
            m = re.search(r"/workItems/(\d+)$", url, re.I)
            if m:
                main_related_map.setdefault(int(m.group(1)), i["id"])
    main_related_ids = set(main_related_map.keys())
    ext_simples = [e for e in ext_simples if e["id"] not in main_related_ids]

    # Remove any external item whose ID also appears in main project items (shouldn't happen, but guard)
    main_ids = {i["id"] for i in every}
    ext_simples = [e for e in ext_simples if e["id"] not in main_ids]

    # Deduplicate: remove ext items with same ID appearing twice
    seen_ext = set()
    deduped_ext = []
    for e in ext_simples:
        if e["id"] not in seen_ext:
            seen_ext.add(e["id"])
            deduped_ext.append(e)
    ext_simples = deduped_ext

    if not items and not ext_simples:
        warnings.append("No work items in this sprint are assigned to the selected members.")

    # Combine main + external for processing
    all_items = items + ext_simples

    bugs = [i for i in all_items if i["type"].lower() == "bug"]
    tasks = [i for i in all_items if i["type"].lower() == "task"]
    stories = [i for i in all_items if i not in bugs and i not in tasks]
    types = type_fields(tasks + bugs)
    for i in all_items:
        i["col"], _ = category(i["fields"], types[0] if types else None)
    finished = lambda i: i["cat"] in ("Completed", "Resolved")

    # ── Pull requests (4-signal matching) ────────────────────────────────────
    prs_matched, other_prs, pr_check_msgs, all_active_raw, matched_active_raw = [], [], [], [], []
    merged = []
    try:
        prs_matched, other_prs, pr_check_msgs, all_active_raw, matched_active_raw = _active_pr_matching(client, members, today)
        merged = _completed_pr_matching(client, sprint["start"], sprint["end"], members)
    except Exception as _e:
        traceback.print_exc()
        client.warnings.append(f"Pending PRs: {_e}")

    # Sort matched PRs: by default branch then oldest-first
    prs = sorted(prs_matched, key=lambda r: (r["targets"]["branch"], -(r["age"] or 0)))

    # Build sets for PR Pending detection (spec E):
    # 1) ArtifactLink relation on work item → active PR
    # 2) Any active PR mentions the item's ID in its text
    pr_ids_active = {str(p["pullRequestId"]) for p in all_active_raw}
    named_wi_ids = set()
    for p in all_active_raw:
        named_wi_ids |= _parse_wi_ids(
            " ".join([p.get("title", ""), p.get("description", ""), p.get("sourceRefName", "")]))

    linked_fn = lambda i: {unquote(r["url"]).rsplit("/", 1)[-1]
                           for r in i["relations"] if "/Git/PullRequestId/" in r.get("url", "")}

    # ── Planned work ────────────────────────────────────────────────────────
    def status(i):
        if i["cat"] == "Completed":
            return "Completed"
        if linked_fn(i) & pr_ids_active or i["id"] in named_wi_ids:
            return "PR Pending"
        return i["state"]

    planned = merge_similar([
        {"title": i["title"], "status": status(i), "who": i["who"],
         "source": "External" if i.get("external") else "Our board",
         "on": i["col"] not in ("meet", "kt") and not re.match(r"resolv\w*\s+(pr\s+)?(review\s+)?comments?", i["title"], re.I)}
        for i in stories + tasks
    ])

    # ── Goals: parent titles ─────────────────────────────────────────────────
    # Build parent list from both projects
    parents = []
    for i in tasks + bugs:
        pid = next((int(r["url"].rsplit("/", 1)[1]) for r in i["relations"] if r["rel"] == "System.LinkTypes.Hierarchy-Reverse"), None)
        if pid and pid not in parents:
            parents.append(pid)
    parents += [s["id"] for s in stories if s["id"] not in parents]
    titles = {i["id"]: i["title"] for i in every}
    # Also include external items' own titles for lookup
    titles.update({e["id"]: e["title"] for e in ext_simples})
    missing = [p for p in parents if p not in titles]
    if missing:
        # Try main project first, then external project for still-missing
        found_main = client.items_by_id(missing)
        found_ids = {w["id"] for w in found_main}
        titles.update({w["id"]: w["fields"]["System.Title"] for w in found_main})
        still_missing = [p for p in missing if p not in found_ids]
        if still_missing and client.ext_project:
            try:
                found_ext = client.items_by_id(still_missing, client.ext_project)
                titles.update({w["id"]: w["fields"]["System.Title"] for w in found_ext})
            except Exception:
                pass
    goal = [titles[p] for p in parents if p in titles][:6] or [r["title"] for r in planned if r["on"]][:6]

    # ── Hours per member ─────────────────────────────────────────────────────
    h = lambda x: f"{round(x, 2):g}" if x else "-"
    names = [short_name(m["name"]) for m in members]
    work = tasks + bugs
    # Separate internal / external work items for hours
    internal_work = [i for i in work if not i.get("external")]
    work_for_hours = work if count_ext_hours else internal_work
    hours = hour_fields(work_for_hours)

    def metric_rows(hrs, field, work_items=None):
        rows = []
        wi = work_items if work_items is not None else work_for_hours
        for m, n in zip(members, names):
            sums = dict.fromkeys(CATS, 0)
            for i in wi:
                if i["uid"] == m["id"]:
                    sums[category(i["fields"], field)[0]] += hrs.get(i["id"], 0)
            rows.append({"name": n if names.count(n) == 1 else m["name"], **{c: h(x) for c, x in sums.items()}, "total": h(sum(sums.values()))})
        return rows

    # Pre-compute metric rows with and without external hours
    hours_all = hour_fields(work)
    hours_no_ext = hour_fields(internal_work)

    def make_options(hrs_dict, wi):
        options_rows = {hk: {t["id"]: metric_rows(hv, t["id"] or None, wi) for t in _types_opts(types)} for hk, hv in hrs_dict.items()}
        return options_rows

    def _types_opts(type_list):
        return [{"id": k, "name": label(k)} for k in type_list] + [{"id": "", "name": "Guess from the title"}]

    rows_no_ext = make_options(hours_no_ext, internal_work)
    rows_with_ext = make_options(hours_all, work)

    # every combination is ready, so the user can switch without reloading
    types_opts = _types_opts(types)
    options = {
        "hours": [{"id": k, "name": f"{label(k)} ({h(sum(v.values()))}h in {len(v)} items)"} for k, v in hours_no_ext.items()],
        "types": types_opts,
        "rows": rows_no_ext,
        "hours_ext": [{"id": k, "name": f"{label(k)} ({h(sum(v.values()))}h in {len(v)} items)"} for k, v in hours_all.items()],
        "rows_ext": rows_with_ext,
        "has_external": bool(ext_simples),
    }
    main = next(iter(hours_no_ext), None)
    logged = hours_no_ext.get(main, {})
    metrics = options["rows"][main][types_opts[0]["id"]] if main else metric_rows({}, None, internal_work)
    if not main:
        # Fallback: check if there are hours at all (might be on external items only)
        main_all = next(iter(hours_all), None)
        if not main_all:
            warnings.append("Metrics: no hours were found on the selected members' tasks and bugs. Type them into the table.")
        else:
            warnings.append("Metrics: no hours on internal items. Hours from external items are available via 'Count hours on external items'.")
    else:
        if not re.search(r"completed|actual|spent|logged|worked", label(main), re.I):
            warnings.append(f"Metrics: completed hours are not filled in DevOps, so '{label(main)}' is used. These are not hours actually worked "
                            "unless your team records them there. Change 'Hours from' if that is wrong.")
        guessed = [i for i in work_for_hours if i["id"] in logged and category(i["fields"], types[0] if types else None)[1]]
        if guessed:
            warnings.append(f"Metrics: {len(guessed)} item(s) have hours but no usable discipline/activity in DevOps, so their column "
                            "(Dev, Test, Meet...) was guessed from the title. Check the Metrics slide.")
    fix = [f"#{i['id']} {i['title']} ({i['who']}): " + (f"finished with no {label(main).lower()}" if i["id"] not in logged else "finished but hours still remaining")
           for i in internal_work if i["type"].lower() == "task" and main and finished(i) and (i["id"] not in logged or i["left_h"])]

    bug_rows = [{"id": f"Bug {i['id']}", "title": f"Bug {i['id']}: {i['title']}", "status": i["state"], "who": i["who"],
                 "own": i["by"] in ids,
                 "source": "External" if i.get("external") else "Our board",
                 "url": client.item_url(i["id"], i.get("project"))} for i in bugs]
    tag = lambda i, *w: any(x in t for t in i["tags"] for x in w)
    known = [i["title"] for i in all_items if tag(i, "known issue", "known-issue", "knownissue") or i["type"].lower() == "issue"]
    limits = [i["title"] for i in all_items if tag(i, "limitation")]
    issues = (["Known Issue", *known, ""] if known else []) + (["Limitation", *limits] if limits else [])
    chall = []
    for i in all_items:
        if i["blocked"] or tag(i, "challenge", "blocked", "blocker", "impediment"):
            chall += ["Challenge", i["title"], "", "Resolution", re.sub(r"<[^>]+>", "", i["resolution"]) or "(write the resolution)", ""]
    end = date.fromisoformat(sprint["end"])

    # ── Next Steps: separate WIQL query (any iteration) ──────────────────────
    try:
        nxt = _build_next_steps(client, sprint, members, cats, today, end, main_related_map)
    except Exception as _e:
        traceback.print_exc()
        client.warnings.append(f"Next Steps: {_e}")
        nxt = []

    # ── Screenshots ───────────────────────────────────────────────────────────
    try:
        images = _images(client, all_items, matched_active_raw + merged)
    except Exception as _e:
        traceback.print_exc()
        client.warnings.append(f"Screenshots: {_e}")
        images = []

    done = [i for i in all_items if finished(i)]
    # Append PR check messages to warnings so they appear on Check First
    for msg in pr_check_msgs:
        warnings.append(msg)
    return {"sprint": sprint, "warnings": warnings, "fix": fix,
            "images": images,
            "stats": [[f"{len(done)} of {len(all_items)}", "items finished"],
                      [f"{sum(map(finished, bugs))} of {len(bugs)}", "bugs fixed"],
                      [str(len(merged)), "PRs merged"], [str(len(prs)), "PRs pending"],
                      [h(sum(logged.values())), f"hours, {label(main).lower()}" if main else "hours found"]],
            "meta": {"date": str(end + timedelta(3)), "names": [m["name"] for m in members], "metrics": options},
            "sections": {"goal": goal, "planned": planned, "issues": issues, "challenges": chall, "metrics": metrics,
                         "bugs": bug_rows, "prs": prs, "other_prs": other_prs, "next": nxt}}


_ON_HOLD_RE = re.compile(r'^on[\s\-]?hold$', re.I)
_PRIORITY_ORDER = ["High", "Medium", "Low"]


def _build_next_steps(client, sprint, members, main_cats, today, end_date, exclude_map=None):
    """Separate WIQL query for unfinished Tasks/Bugs in any iteration.
    Returns merged/deduped rows suitable for the Next Steps table."""
    # Build state sets
    main_states = _next_steps_states(main_cats)
    # Filter to states that actually exist in the main project
    known_main = {s for (_, s) in main_cats}
    if known_main:
        main_states = {s for s in main_states if s in known_main} or main_states

    # Fetch iteration map to determine tick logic
    try:
        it_map = client.ext_iteration_map(client.project)
    except Exception:
        it_map = {}

    sp_start = sprint["start"]
    sp_start_date = date.fromisoformat(sp_start)
    it_cutoff  = (sp_start_date - timedelta(60)).isoformat()  # iteration end: within 60 days before sprint start
    scd_cutoff = (today - timedelta(60)).isoformat()           # SCD: within 60 days of today

    def _tick(f):
        """True when the item should start ticked.
        Tick if: iteration ended within 60 days before sprint start (or is current/future);
        OR no dated iteration and state changed in the last 60 days."""
        iter_path = f.get("System.IterationPath", "")
        dates = it_map.get(iter_path) if iter_path else None
        if dates:
            return dates[1] >= it_cutoff
        # No path or undated iteration: tick only if state changed recently
        sc = (f.get("Microsoft.VSTS.Common.StateChangeDate") or "")[:10]
        return sc >= scd_cutoff

    def _sprint_label(f):
        path = f.get("System.IterationPath", "")
        return path.rsplit("\\", 1)[-1] if path else ""

    def _sort_key(cat, pri):
        # On Hold first, then Active (InProgress non-on-hold), then Proposed
        group = 0 if _ON_HOLD_RE.match(cat or "") else (1 if cat == "InProgress" else 2)
        rank = _PRIORITY_ORDER.index(pri) if pri in _PRIORITY_ORDER else 1
        return (group, rank)

    # Main project query
    main_ids = []
    try:
        main_ids = client.next_steps_ids(members, main_states)
    except Exception as e:
        client.warnings.append(f"Next Steps: query failed for '{client.project}': {e}")

    main_items = []
    if main_ids:
        try:
            main_items = client.items_by_id(main_ids)
        except Exception:
            pass

    # External project query
    ext_items_raw = []
    if getattr(client, "ext_project", ""):
        dev_ref = client.dev_owner_field(client.ext_project) if hasattr(client, "dev_owner_field") else None
        if dev_ref:
            try:
                ext_cats = client.state_categories(["Task", "Bug"], client.ext_project)
            except Exception:
                ext_cats = {}
            ext_states = _next_steps_states(ext_cats)
            known_ext = {s for (_, s) in ext_cats}
            if known_ext:
                ext_states = {s for s in ext_states if s in known_ext} or ext_states
            ext_ids = []
            try:
                ext_ids = client.next_steps_ids(members, ext_states,
                                                project=client.ext_project, dev_ref=dev_ref)
            except Exception as e:
                client.warnings.append(f"Next Steps: query failed for '{client.ext_project}': {e}")
            if ext_ids:
                try:
                    ext_items_raw = client.items_by_id(ext_ids, client.ext_project)
                except Exception:
                    pass

    # Simplify all items
    rows_map = {}  # id → row dict (for dedup)
    for w in main_items:
        if not w:
            continue
        f = w["fields"]
        uid, who_name = _person(f.get("System.AssignedTo"))
        if uid not in {m["id"] for m in members}:
            continue
        st = f.get("System.State", "")
        cat = {t.lower(): v for k, v in main_cats.items() for t in [k[1]] if k[1] == st}.get(st.lower()) or \
              {"proposed": "Proposed", "new": "Proposed", "to do": "Proposed"}.get(st.lower(), "InProgress")
        # Use _simplify's cat logic
        from devops import _INPROGRESS_EXCLUDE as _IE
        low = st.lower()
        cat = ({"closed": "Completed", "done": "Completed", "completed": "Completed",
                "resolved": "Resolved", "removed": "Removed",
                "proposed": "Proposed", "new": "Proposed", "to do": "Proposed"}.get(low)
               or main_cats.get(("Task", st)) or main_cats.get(("Bug", st)) or "InProgress")
        if cat in ("Completed", "Resolved", "Removed"):
            continue
        rows_map[w["id"]] = {
            "id": w["id"], "title": f.get("System.Title", ""),
            "status": st, "cat": cat,
            "who": short_name(who_name), "who_full": who_name,
            "priority": _priority(f.get("Microsoft.VSTS.Common.Priority")),
            "sprint": _sprint_label(f),
            "source": "Our board",
            "desc": "", "date": f"{end_date + timedelta(7):%d/%m/%Y}",
            "on": _tick(f),
            "relations": w.get("relations") or [],
        }

    # External items linked by an unfinished next-steps main item are excluded; if the main item
    # that links to this external item is itself Closed/Resolved (not in rows_map), show it.
    next_steps_linked = {ext_id for ext_id, main_id in (exclude_map or {}).items()
                         if main_id in rows_map}

    for w in ext_items_raw:
        if not w or w["id"] in rows_map:
            continue
        if w["id"] in next_steps_linked:
            continue  # deduplicated — an unfinished next-steps item links to this external item
        f = w["fields"]
        dev = f.get(dev_ref) if dev_ref else None
        uid, who_name = _resolve_dev_owner(dev) if dev else ("", "")
        if not uid:
            continue
        member_keys = {_norm_identity(m["id"]) for m in members} | {_norm_identity(m["name"]) for m in members}
        if _norm_identity(uid) not in member_keys and _norm_identity(who_name) not in member_keys:
            continue
        st = f.get("System.State", "")
        low = st.lower()
        cat = ({"closed": "Completed", "done": "Completed", "completed": "Completed",
                "resolved": "Resolved", "removed": "Removed",
                "proposed": "Proposed", "new": "Proposed", "to do": "Proposed"}.get(low) or "InProgress")
        if cat in ("Completed", "Resolved", "Removed"):
            continue
        rows_map[w["id"]] = {
            "id": w["id"], "title": f.get("System.Title", ""),
            "status": st, "cat": cat,
            "who": short_name(who_name), "who_full": who_name,
            "priority": _priority(f.get("Microsoft.VSTS.Common.Priority")),
            "sprint": _sprint_label(f),
            "source": "External",
            "desc": "", "date": f"{end_date + timedelta(7):%d/%m/%Y}",
            "on": _tick(f),
            "relations": w.get("relations") or [],
        }

    # Dedup by ArtifactLink/work-item relation
    all_rows = list(rows_map.values())
    related_ids = set()
    for r in all_rows:
        for rel in r.get("relations", []):
            m = re.search(r"/workItems/(\d+)$", rel.get("url", ""), re.I)
            if m:
                related_ids.add(int(m.group(1)))
    all_rows = [r for r in all_rows if r["id"] not in related_ids]

    # Sort: On Hold first, then InProgress, then Proposed; within group by priority
    all_rows.sort(key=lambda r: _sort_key(r["cat"], r["priority"]))

    # Count unticked older rows
    n_unticked = sum(1 for r in all_rows if not r["on"])
    if n_unticked:
        client.warnings.append(
            f"Next Steps: {n_unticked} older item(s) are not ticked. Scroll down to review them.")

    # Build final merged rows (strip internal fields)
    out = []
    for r in all_rows:
        out.append({
            "title": r["title"], "status": r["status"], "desc": r["desc"],
            "who": r["who"], "priority": r["priority"], "date": r["date"],
            "source": r["source"], "sprint": r["sprint"], "on": r["on"],
        })
    return merge_similar(out)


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
