"""Fake Azure DevOps with invented data, for trying the app and for the tests."""
import io
import re
import threading
from datetime import date, timedelta

from flask import Flask, Response, jsonify, request
from PIL import Image, ImageDraw
from werkzeug.serving import make_server

fake = Flask("fake-devops")
ORG = {"url": ""}
CALLS = []
WIQL_QUERIES = []   # (project, query_text) for every WIQL POST — inspected by tests
T = date.today()
# Main project people (Demo / Optimo - C-Apps)
PEOPLE = [("Asha Perera", "asha@demo.test"), ("Nimal Silva", "nimal@demo.test"), ("Kavi Raj", "kavi@demo.test"),
          ("Dilan Fernando", "dilan@demo.test"), ("Zara Ali", "zara@demo.test")]
# Shared account used as AssignedTo on external (OPTIMO) items
SHARED = ("CApps User", "capps@demo.test")
# Shared PR-creator accounts — not team members, simulate shared CI/bot accounts
SHARED_PR1 = ("AppShared Account", "shared-pr1@demo.test")
SHARED_PR2 = ("BuildBot Account", "shared-pr2@demo.test")
who = lambda i: {"displayName": PEOPLE[i][0], "uniqueName": PEOPLE[i][1], "id": f"guid{i}"}
shared_who = {"displayName": SHARED[0], "uniqueName": SHARED[1], "id": "guid99"}
who_shared_pr = lambda i: {"displayName": [SHARED_PR1, SHARED_PR2][i][0],
                            "uniqueName": [SHARED_PR1, SHARED_PR2][i][1],
                            "id": f"guid-shared{i}"}
S = "Microsoft.VSTS.Scheduling."
SC = "Microsoft.VSTS.Common.StateChangeDate"
ITEMS = {}
EXT_ITEMS = {}     # OPTIMO project items


# ── Main project (Demo) item helpers ─────────────────────────────────────────

def add(i, typ, title, state, person, parent=None, hrs=None, **extra):
    f = {"System.WorkItemType": typ, "System.Title": title, "System.State": state,
         "System.TeamProject": "Demo"}
    if person is not None:
        f["System.AssignedTo"] = who(person)
    f["System.CreatedBy"] = who((person or 0) if i % 2 else 4)
    if hrs:
        f.update({S + k: v for k, v in zip(("OriginalEstimate", "CompletedWork", "RemainingWork"), hrs) if v is not None})
    rel = extra.pop("rel", [])
    f.update(extra)
    if parent:
        rel.append({"rel": "System.LinkTypes.Hierarchy-Reverse", "url": f"x/_apis/wit/workItems/{parent}", "attributes": {}})
    ITEMS[i] = {"id": i, "fields": f, "relations": rel}


# ── External project (OPTIMO) item helpers ────────────────────────────────────

def add_ext(i, typ, title, state, dev_owner=None, dev_owner_raw=None, iteration="OPTIMO\\OPTIMO Sprint Alpha",
            state_change_date=None, hrs=None, rel=None, **extra):
    """dev_owner: index into PEOPLE for identity-object format.
       dev_owner_raw: raw value (string email, display name, or dict) overrides dev_owner."""
    f = {"System.WorkItemType": typ, "System.Title": title, "System.State": state,
         "System.TeamProject": "OPTIMO", "System.AssignedTo": shared_who,
         "System.CreatedBy": shared_who, "System.IterationPath": iteration}
    if dev_owner is not None:
        f["Custom.DevOwner"] = who(dev_owner)   # identity object
    if dev_owner_raw is not None:
        f["Custom.DevOwner"] = dev_owner_raw    # string (email or display name)
    if state_change_date:
        f[SC] = state_change_date + "T12:00:00Z"
    if hrs:
        f.update({S + k: v for k, v in zip(("OriginalEstimate", "CompletedWork", "RemainingWork"), hrs) if v is not None})
    f.update(extra)
    EXT_ITEMS[i] = {"id": i, "fields": f, "relations": rel or []}


def seed():
    ITEMS.clear()
    EXT_ITEMS.clear()
    sev, act, tag = "Microsoft.VSTS.Common.Severity", "Microsoft.VSTS.Common.Activity", "System.Tags"
    img = lambda n: {"rel": "AttachedFile", "url": f"{ORG['url']}/_apis/wit/attachments/{n}", "attributes": {"name": n}}
    pr = {"rel": "ArtifactLink", "url": "vstfs:///Git/PullRequestId/p1%2Fr1%2F501", "attributes": {"name": "Pull Request"}}
    add(100, "User Story", "Customers can book extra items with a venue", "Closed", 0, rel=[img("extras.png")])
    add(101, "User Story", "Staff can apply a price concession", "Active", 1)
    add(102, "User Story", "Booking confirmation email", "Closed", None)
    for n in range(24):
        st = ["Closed", "Closed", "Active", "Closed", "New"][n % 5]
        h = {"Closed": (6, 7 if n % 3 else 5, 0), "Active": (8, 3, 5), "New": (4, None, 4)}[st]
        add(110 + n, "Task", ["Build the extras picker", "Validate concession rules against the venue price list", "Write API tests for the booking endpoint", "Fix layout on small screens", "Add audit log entries"][n % 5] + f" - part {n // 5 + 1}",
            st, n % 4, 100 + n % 3, h, **{act: ["Development", "Testing", "Design"][n % 3]}, rel=[pr] if n == 0 else [])
    for n, c in enumerate(("RCW", "TRC", "NBC")):
        add(170 + n, "Task", f"Run smoke testing in {c} UAT", "Closed", 2, None, (1, 1, 0))
    add(173, "Task", "KT session about pipelines", "Resolved", 2, None, (1, 1, 0))
    ITEMS[113]["fields"].pop(S + "CompletedWork")
    for n, (t, s, v) in enumerate([("ABCD: Total is wrong when two extras are removed", "Closed", "2 - High"), ("ABCD: Date picker opens behind the dialog", "Resolved", "3 - Medium"), ("Email shows the wrong time zone", "Active", "2 - High"), ("Concession field accepts negative values", "Closed", "1 - Critical")]):
        add(150 + n, "Bug", t, s, n, 100, (2, 2, 0), **{sev: v})
    ITEMS[152]["fields"][tag] = "Known Issue"
    ITEMS[112]["fields"][tag] = "Blocked; backend"
    add(160, "Task", "Cancelled idea", "Removed", 0)
    # New 60-day tick rule: items with no iteration path tick only when SCD is recent.
    # Set a recent SCD on Active/New next-steps items so they start ticked.
    for _n in range(24):
        if ["Closed", "Closed", "Active", "Closed", "New"][_n % 5] in ("Active", "New"):
            ITEMS[110 + _n]["fields"][SC] = (T - timedelta(5)).isoformat() + "T12:00:00Z"

    # Add a relation on item 100 (Closed) that points to external item 205 (for dedup test).
    # Item 100 is Closed → not in Next Steps → E205 must still appear in Next Steps.
    ITEMS[100]["relations"].append({"rel": "System.LinkTypes.Related", "url": "x/_apis/wit/workItems/205", "attributes": {}})
    # Add a relation on item 112 (Active) that points to external item 211 (for dedup test).
    # Item 112 is Active → it IS in Next Steps → E211 must be excluded from Next Steps.
    ITEMS[112]["relations"].append({"rel": "System.LinkTypes.Related", "url": "x/_apis/wit/workItems/211", "attributes": {}})

    # ── OPTIMO external items ────────────────────────────────────────────────
    # Sprint 42 runs T-4 .. T+2.  OPTIMO Sprint Alpha overlaps it (T-5 .. T+1).
    sprint42_start = (T + timedelta(-4)).isoformat()
    sprint42_end   = (T + timedelta( 2)).isoformat()

    # E200: iteration overlaps → included (rule 1). DEV Owner = identity object for Asha (person 0)
    add_ext(200, "Bug",  "External booking fee calculation is off",  "Closed",
            dev_owner=0, iteration="OPTIMO\\OPTIMO Sprint Alpha", hrs=(2, 2, 0))

    # E201: iteration OLD (Sprint Beta, before sprint), state changed during sprint → included (rule 2).
    # DEV Owner = email string for Nimal (person 1)
    add_ext(201, "Task", "External API endpoint returns 500 on retry",  "Closed",
            dev_owner_raw=PEOPLE[1][1],   # "nimal@demo.test"
            iteration="OPTIMO\\OPTIMO Sprint Beta",
            state_change_date=sprint42_start)

    # E202: undated iteration, currently Active → included (rule 3).
    # DEV Owner = display name string for Kavi (person 2)
    add_ext(202, "Task", "External dashboard loading performance",  "Active",
            dev_owner_raw=PEOPLE[2][0],   # "Kavi Raj"
            iteration="OPTIMO\\OPTIMO Sprint Gamma",   # no dates
            hrs=(3, 1, 2))

    # E203: OLD iteration (Sprint Beta), Closed, NO state change in sprint → EXCLUDED
    add_ext(203, "Bug",  "Old unrelated external bug",  "Closed",
            dev_owner=0, iteration="OPTIMO\\OPTIMO Sprint Beta",
            state_change_date=(T + timedelta(-30)).isoformat())

    # E204: no DEV Owner → NOT selected regardless of member list
    add_ext(204, "Task", "External task with no dev owner", "Active",
            iteration="OPTIMO\\OPTIMO Sprint Alpha")

    # E205: linked TO by item 100 → deduplicated away (keep our item 100)
    add_ext(205, "Task", "External task also tracked in our board", "Active",
            dev_owner=0, iteration="OPTIMO\\OPTIMO Sprint Alpha")

    # E206: Removed → excluded always
    add_ext(206, "Task", "Removed external task", "Removed",
            dev_owner=0, iteration="OPTIMO\\OPTIMO Sprint Alpha")

    # E207: Active, Beta (T-50..T-44, before sprint), Dilan → qualifies rule 3b (in-progress,
    #       sprint is current/recently ended). Excluded by rule 1 (iteration before sprint)
    #       and rule 2 (no SCD in sprint), so must qualify via rule 3b.
    add_ext(207, "Bug",  "External feature stuck in old sprint",  "Active",
            dev_owner=3, iteration="OPTIMO\\OPTIMO Sprint Beta")

    # E208: custom InProgress state "Doing", undated Gamma iteration, Dilan → rule 3a when
    #       "Doing" is recognised as InProgress (via dynamic state_categories).
    add_ext(208, "Task", "External task with custom active state",  "Doing",
            dev_owner=3, iteration="OPTIMO\\OPTIMO Sprint Gamma")

    # E209: Closed, state changed at 18:00 on the last day of the sprint.
    #       Old WIQL (<= sprint_end) would miss this if the boundary was exclusive at time level;
    #       new WIQL (< sprint_end_next) captures it.  DEV Owner = Zara (person 4).
    add_ext(209, "Task", "External task closed late on last day",  "Closed",
            dev_owner=4, iteration="OPTIMO\\OPTIMO Sprint Beta")
    EXT_ITEMS[209]["fields"][SC] = sprint42_end + "T18:00:00Z"

    # E210: state "Resolved" which OPTIMO maps to InProgress category (custom process mis-
    #       categorisation).  _inprogress_states must exclude it because the name contains
    #       "resolved".  Old Beta iteration, no SCD in sprint, DEV Owner = Dilan (person 3).
    add_ext(210, "Task", "External done task mapped to InProgress",  "Resolved",
            dev_owner=3, iteration="OPTIMO\\OPTIMO Sprint Beta")

    # E211: Active, DEV Owner = Kavi (person 2).  Linked TO by item 112 (Active Task, Kavi).
    #       Item 112 IS in Next Steps → E211 must be excluded from Next Steps.
    add_ext(211, "Task", "External task linked from active main item", "Active",
            dev_owner=2, iteration="OPTIMO\\OPTIMO Sprint Alpha")


# ── Route helpers ─────────────────────────────────────────────────────────────

@fake.before_request
def log():
    CALLS.append((request.method, request.path))
    if not request.authorization or request.authorization.password != "demo":
        return "sign in", 203


# ── Main project (Demo) routes ────────────────────────────────────────────────

@fake.get("/org/_apis/projects/<p>/teams")
def teams(p): return jsonify(value=[{"name": "Booking Team"}, {"name": "Support Team"}])

@fake.get("/org/_apis/projects/<p>/teams/<t>/members")
def members(p, t): return jsonify(value=[{"identity": who(i)} for i in ((0, 1) if t.startswith("Booking") else (1, 2, 4))] + [{"identity": {"displayName": "Nested group", "uniqueName": "g", "isContainer": True}}])

@fake.get("/org/<p>/_apis/wit/classificationnodes/iterations")
def its(p):
    assert request.args["$depth"] == "10"
    d = lambda n: (T + timedelta(n)).isoformat() + "T00:00:00Z"
    if p == "OPTIMO":
        # OPTIMO has its own iteration tree with different sprints (flat, no container)
        alpha = {"name": "OPTIMO Sprint Alpha",
                 "attributes": {"startDate": d(-5), "finishDate": d(1)}}
        beta  = {"name": "OPTIMO Sprint Beta",
                 "attributes": {"startDate": d(-50), "finishDate": d(-44)}}
        gamma = {"name": "OPTIMO Sprint Gamma",
                 "attributes": {}}      # no dates → undated
        return jsonify(name="OPTIMO", path="\\OPTIMO\\Iteration",
                       children=[alpha, beta, gamma])
    # Demo project iterations
    kids = [{"name": f"Sprint {k}", "attributes": {"startDate": d(a), "finishDate": d(a + 6)}} for k, a in ((41, -11), (42, -4), (43, 3))]
    return jsonify(name="Demo", path="\\Demo\\Iteration", children=[{"name": "Team's", "children": kids}, {"name": "Someday"}])

@fake.post("/org/<p>/_apis/wit/wiql")
def wiql(p):
    q = request.json["query"]
    WIQL_QUERIES.append((p, q))
    if p == "Demo":
        if "IterationPath" in q:
            # Sprint-scoped query: must reference a specific iteration path
            assert "Team''s" in q
            return jsonify(workItems=[{"id": i} for i in ITEMS] if "Sprint 42" in q else [])
        # Next Steps or other query: filter by state/assignee from the query
        state_in_m = re.search(r"\[System\.State\]\s+IN\s*\(([^)]+)\)", q, re.I)
        in_q_states = {v.strip() for v in re.findall(r"'([^']+)'", state_in_m.group(1))} if state_in_m else set()
        at_cond = {v.lower() for v in re.findall(r"\[System\.AssignedTo\]\s*=\s*'([^']+)'", q, re.I)}
        result = []
        for i, item in ITEMS.items():
            f = item["fields"]
            if f.get("System.State") == "Removed":
                continue
            if in_q_states and f.get("System.State") not in in_q_states:
                continue
            if at_cond:
                at = f.get("System.AssignedTo")
                uid = (at.get("uniqueName", "") if isinstance(at, dict) else str(at or "")).lower()
                name = (at.get("displayName", "") if isinstance(at, dict) else "").lower()
                if uid not in at_cond and name not in at_cond:
                    continue
            result.append({"id": i})
        return jsonify(workItems=result)
    # OPTIMO: apply only the conditions that are actually in the query.
    # Every query must contain a DEV Owner condition; return 400 if it is missing.
    dev_eq  = re.findall(r'\[Custom\.DevOwner\]\s*=\s*\'([^\']+)\'', q, re.I)
    dev_any = bool(re.search(r'\[Custom\.DevOwner\]\s*<>\s*\'\'', q, re.I))
    if not dev_eq and not dev_any:
        return jsonify(error="WIQL must include a [Custom.DevOwner] condition"), 400

    # StateChangeDate range — supports both < and <= upper bound
    scd_m = re.search(
        r'\[Microsoft\.VSTS\.Common\.StateChangeDate\]\s*>=\s*\'(\d{4}-\d{2}-\d{2})\''
        r'.*?\[Microsoft\.VSTS\.Common\.StateChangeDate\]\s*([<>]=?)\s*\'(\d{4}-\d{2}-\d{2})\'',
        q, re.I | re.S)
    scd_start = scd_m.group(1) if scd_m else None
    scd_op    = scd_m.group(2) if scd_m else None   # "<" or "<="
    scd_end   = scd_m.group(3) if scd_m else None

    # Iteration UNDER paths
    iter_q = set(re.findall(r'\[System\.IterationPath\]\s+UNDER\s+\'([^\']+)\'', q, re.I))

    # In-progress state filter: extract all names from IN clause
    state_in_m = re.search(r"\[System\.State\]\s+IN\s*\(([^)]+)\)", q, re.I)
    in_q_states = set()
    if state_in_m:
        in_q_states = {v.strip() for v in re.findall(r"'([^']+)'", state_in_m.group(1))}

    names_emails = {v.lower() for v in dev_eq}
    SC_FIELD = "Microsoft.VSTS.Common.StateChangeDate"

    result = []
    for i, item in EXT_ITEMS.items():
        f = item["fields"]
        if f.get("System.State") == "Removed":
            continue
        dev = f.get("Custom.DevOwner")
        if dev is None:
            continue
        # DEV Owner filter
        if names_emails:
            if isinstance(dev, dict):
                match = (dev.get("uniqueName", "").lower() in names_emails or
                         dev.get("displayName", "").lower() in names_emails)
            else:
                match = str(dev).lower() in names_emails
            if not match:
                continue
        # else dev_any: all items with a DEV Owner value pass

        # Sprint limit: at least one condition from the query must match
        iter_path = f.get("System.IterationPath", "")
        scd_val   = (f.get(SC_FIELD) or "")[:10]
        state     = f.get("System.State", "")
        sprint_ok = any(iter_path == ip or iter_path.startswith(ip + "\\") for ip in iter_q)
        if not sprint_ok and scd_start and scd_end and scd_val:
            sprint_ok = (scd_start <= scd_val < scd_end) if scd_op == "<" else (scd_start <= scd_val <= scd_end)
        if not sprint_ok and in_q_states:
            sprint_ok = state in in_q_states
        if sprint_ok:
            result.append({"id": i})
    return jsonify(workItems=result)

@fake.post("/org/<p>/_apis/wit/workitemsbatch")
def batch(p):
    body = request.json
    if "$expand" in body and "fields" in body:
        return jsonify(error="workitemsbatch: cannot mix $expand and fields in the same call"), 400
    all_items = {**ITEMS, **EXT_ITEMS}
    return jsonify(value=[all_items.get(i) for i in body["ids"]])

@fake.get("/org/<p>/_apis/wit/workitemtypes/<t>/states")
def states(p, t):
    base = [("New", "Proposed"), ("Active", "InProgress"), ("Resolved", "Resolved"),
            ("Closed", "Completed"), ("Removed", "Removed")]
    if p == "OPTIMO":
        # Simulate a custom process where "Resolved" is miscategorised as InProgress
        # and "Doing" is a legitimate in-progress state.
        base = [(n, "InProgress" if n == "Resolved" else c) for n, c in base]
        base.append(("Doing", "InProgress"))
    return jsonify(value=[{"name": a, "category": b} for a, b in base])

@fake.get("/org/<p>/_apis/wit/fields")
def fields(p):
    """Return field definitions; OPTIMO has a DEV Owner identity field."""
    base = [
        {"referenceName": "System.Title", "name": "Title", "type": "string", "isIdentity": False},
        {"referenceName": "System.State", "name": "State", "type": "string", "isIdentity": False},
        {"referenceName": "System.AssignedTo", "name": "Assigned To", "type": "identity", "isIdentity": True},
    ]
    if p == "OPTIMO":
        base.append({"referenceName": "Custom.DevOwner", "name": "DEV Owner", "type": "identity", "isIdentity": True})
    return jsonify(value=base)


# ── Pull requests ─────────────────────────────────────────────────────────────

def pull(n, title, person, status, age, target="main", repo="booking-web", repo_proj="Code",
         reviewers=None, is_draft=False, creator=None, source_branch=None):
    return {
        "pullRequestId": n,
        "title": title,
        "status": status,
        "isDraft": is_draft,
        "createdBy": creator if creator is not None else who(person),
        "targetRefName": f"refs/heads/{target}",
        "sourceRefName": f"refs/heads/{source_branch or f'feature/pr-{n}'}",
        "creationDate": (T - timedelta(age)).isoformat() + "T08:00:00Z",
        "closedDate": T.isoformat() + "T08:00:00Z" if status == "completed" else None,
        "reviewers": reviewers or [],
        "repository": {"id": "r1", "name": repo, "project": {"id": "p1", "name": repo_proj}},
        "description": (
            f"Done\n![image.png]({ORG['url']}/p1/_apis/git/repositories/r1/pullRequests/{n}/attachments/pr.png)\n"
            f"![x](https://evil.example/steal.png)"
            if n in (501, 530, 532) else ""
        ),
    }

# PR-level work item links and commit authors (used by /workitems and /commits routes)
# PR 521: linked to WI 200 (E200 in OPTIMO, DEV Owner = Asha) → signal 2 DEV Owner
# PR 530: completed, shared-creator, linked WI 110 (AssignedTo = Nimal) → signal 2 AssignedTo
# PR 531: completed, shared-creator, commit author = Kavi → signal 3
PR_WORKITEMS = {521: [200], 530: [110]}
PR_COMMITS = {
    522: [{"commitId": "c001", "comment": "Fix API issue",
           "author": {"email": "kavi@demo.test", "name": "Kavi Raj"}}],
    531: [{"commitId": "c002", "comment": "Merged change",
           "author": {"email": "kavi@demo.test", "name": "Kavi Raj"}}],
}


def PULLS(include_pagination=False):
    # Existing PRs
    base = [
        pull(501, "Extras picker",           0, "completed", 3),
        pull(510, "Concession validation",   1, "active",    6),
        pull(511, "Audit log entries",       3, "active",    2),
    ]
    # Additional PRs for group-by and age tests:
    # PR created 45 days ago (pre-sprint, should still appear)
    base.append(pull(512, "Old feature branch PR",  0, "active",   45,
                     target="develop", repo="booking-api"))
    # Draft PR
    base.append(pull(513, "WIP: payment gateway",   1, "active",    1,
                     is_draft=True))
    # Approved PR (reviewer voted 10)
    base.append(pull(514, "Config cleanup",          3, "active",    3,
                     reviewers=[{"id": "r1", "vote": 10}]))
    # Rejected PR
    base.append(pull(515, "Broken test hotfix",      0, "active",    4,
                     reviewers=[{"id": "r1", "vote": -10}]))
    # Waiting for author
    base.append(pull(516, "Address review comments", 1, "active",    8,
                     reviewers=[{"id": "r1", "vote": -5}]))
    # Mixed votes: one approved, one waiting-for-author → waiting-for-author wins
    base.append(pull(517, "Mixed review votes",      3, "active",    5,
                     reviewers=[{"id": "r1", "vote": 10}, {"id": "r2", "vote": -5}]))

    # ── Shared-account PRs (signal tests) ────────────────────────────────────
    # PR 520: title contains "Task 110" → signal 2 AssignedTo (Nimal, person 1 owns item 110)
    base.append(pull(520, "Fix booking Task 110 issue", 0, "active", 2,
                     creator=who_shared_pr(0)))
    # PR 521: linked WI 200 via /workitems; WI 200 has DEV Owner = Asha → signal 2 DEV Owner
    base.append(pull(521, "OPTIMO integration fix", 0, "active", 3,
                     creator=who_shared_pr(1)))
    # PR 522: commit author kavi@demo.test → signal 3
    base.append(pull(522, "API cleanup", 0, "active", 1,
                     creator=who_shared_pr(0)))
    # PR 523: source branch contains "nimal" (4+ letters, whole word) → signal 4; starts unticked
    base.append(pull(523, "Dashboard improvements", 0, "active", 2,
                     creator=who_shared_pr(0), source_branch="feature/nimal-dashboard"))
    # PR 524: by shared account, no matching signal → other_prs
    base.append(pull(524, "Infrastructure work", 0, "active", 10,
                     creator=who_shared_pr(1)))
    # PR 200 days old: must still appear (no date filter)
    base.append(pull(525, "Long-running security fix", 0, "active", 200,
                     creator=who(0)))
    # PR 526: title names "Task 173" (Resolved item, Kavi) → item 173 shows PR Pending in Planned
    base.append(pull(526, "Task 173 follow-up review", 0, "active", 1,
                     creator=who_shared_pr(0)))

    # ── Completed PRs with shared-account creators (signal 2 / 3 tests) ─────
    # PR 530: created by shared account, WI 110 linked → Nimal via signal 2 AssignedTo; has screenshot
    base.append(pull(530, "Booking flow refactor", 0, "completed", 5,
                     creator=who_shared_pr(0)))
    # PR 531: created by shared account, commit author Kavi → signal 3
    base.append(pull(531, "Auth service update", 0, "completed", 3,
                     creator=who_shared_pr(1)))
    # PR 532: completed, shared-creator, no matching signal → unmatched; has screenshot
    base.append(pull(532, "Infrastructure cleanup", 0, "completed", 2,
                     creator=who_shared_pr(1)))

    # ── Pagination test: 101 dummy active PRs (IDs 600-700) ──────────────────
    if include_pagination:
        for n in range(600, 701):
            base.append(pull(n, f"Pagination test PR {n}", 0, "active", 1,
                             creator=who_shared_pr(1)))
    return base


@fake.get("/org/<p>/_apis/git/pullrequests")
def pulls(p):
    a = request.args
    status = a.get("searchCriteria.status", "active")
    creator_id = a.get("searchCriteria.creatorId")
    top = int(a.get("$top", 100))
    skip = int(a.get("$skip", 0))
    all_prs = PULLS()
    # Filter by project and status
    filtered = [x for x in all_prs if p == "Code" and x["status"] == status]
    # For completed PRs (or when a creatorId is given): filter by creator
    if creator_id:
        filtered = [x for x in filtered if x["createdBy"]["id"] == creator_id]
    # Apply closed-date range filter (api-version 7.1 queryTimeRangeType=closed)
    range_type = a.get("searchCriteria.queryTimeRangeType")
    if range_type == "closed":
        min_time = (a.get("searchCriteria.minTime") or "")[:10]
        max_time = (a.get("searchCriteria.maxTime") or "")[:10]
        if min_time:
            filtered = [x for x in filtered if (x.get("closedDate") or "")[:10] >= min_time]
        if max_time:
            filtered = [x for x in filtered if (x.get("closedDate") or "")[:10] < max_time]
    # Apply pagination
    page = filtered[skip: skip + top]
    return jsonify(value=page)

@fake.get("/org/_apis/projects/<p>")
def project(p): return jsonify(name=p) if p in ("Demo", "Code", "OPTIMO") else ("", 404)

@fake.get("/org/<p>/_apis/git/repositories/<r>/pullRequests/<int:n>")
def one(p, r, n): return jsonify(next(x for x in PULLS() if x["pullRequestId"] == n))

@fake.get("/org/<p>/_apis/git/repositories/<r>/pullRequests/<int:n>/workitems")
def pr_workitems(p, r, n):
    """Work items linked to a PR."""
    wi_ids = PR_WORKITEMS.get(n, [])
    return jsonify(value=[{"id": str(i)} for i in wi_ids])

@fake.get("/org/<p>/_apis/git/repositories/<r>/pullRequests/<int:n>/commits")
def pr_commits(p, r, n):
    """Commits for a PR."""
    commits = PR_COMMITS.get(n, [])
    return jsonify(value=commits)

@fake.post("/org/_apis/wit/workitemsbatch")
def batch_global():
    """Org-level workitemsbatch (no project prefix). Used by items_by_id_global."""
    body = request.json
    if "$expand" in body and "fields" in body:
        return jsonify(error="workitemsbatch: cannot mix $expand and fields"), 400
    fields = body.get("fields")
    all_items = {**ITEMS, **EXT_ITEMS}
    result = []
    for i in body["ids"]:
        item = all_items.get(i)
        if item is None:
            result.append(None)
            continue
        if fields:
            result.append({"id": item["id"], "fields": {k: item["fields"].get(k) for k in fields}})
        else:
            result.append(item)
    return jsonify(value=result)

@fake.get("/org/<p>/_apis/git/repositories/<r>/pullRequests/<int:n>/threads")
def threads(p, r, n): return jsonify(value=[{"comments": [{"content": f"Mobile view ![m]({ORG['url']}/_apis/wit/attachments/mobile.png)"}]}] if n == 501 else [])

@fake.get("/org/_apis/wit/attachments/<n>")
@fake.get("/org/p1/_apis/git/repositories/r1/pullRequests/<int:pr_id>/attachments/<n>")
def picture(n, pr_id=None):
    im = Image.new("RGB", (420, 800) if "mobile" in n else (1280, 720), "#e9f1ee")
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, im.width, 60), fill="#0b6b58")
    for y in range(110, im.height - 60, 110):
        d.rectangle((40, y, im.width - 40, y + 80), fill="white", outline="#9ab")
    d.text((20, 20), f"Demo screenshot: {n}", fill="white")
    b = io.BytesIO()
    im.save(b, "PNG")
    return Response(b.getvalue(), mimetype="image/png")


def start():
    srv = make_server("127.0.0.1", 0, fake, threaded=True)
    ORG["url"] = f"http://127.0.0.1:{srv.server_port}/org"
    seed()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return ORG["url"]
