"""Fake Azure DevOps with invented data, for trying the app and for the tests."""
import io
import threading
from datetime import date, timedelta

from flask import Flask, Response, jsonify, request
from PIL import Image, ImageDraw
from werkzeug.serving import make_server

fake = Flask("fake-devops")
ORG = {"url": ""}
CALLS = []
T = date.today()
PEOPLE = [("Asha Perera", "asha@demo.test"), ("Nimal Silva", "nimal@demo.test"), ("Kavi Raj", "kavi@demo.test"), ("Dilan Fernando", "dilan@demo.test"), ("Zara Ali", "zara@demo.test")]
who = lambda i: {"displayName": PEOPLE[i][0], "uniqueName": PEOPLE[i][1], "id": f"guid{i}"}
S = "Microsoft.VSTS.Scheduling."
ITEMS = {}


def add(i, typ, title, state, person, parent=None, hrs=None, **extra):
    f = {"System.WorkItemType": typ, "System.Title": title, "System.State": state}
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


def seed():
    ITEMS.clear()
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


@fake.before_request
def log():
    CALLS.append((request.method, request.path))
    if not request.authorization or request.authorization.password != "demo":
        return "sign in", 203


@fake.get("/org/_apis/projects/<p>/teams")
def teams(p): return jsonify(value=[{"name": "Booking Team"}, {"name": "Support Team"}])
@fake.get("/org/_apis/projects/<p>/teams/<t>/members")
def members(p, t): return jsonify(value=[{"identity": who(i)} for i in ((0, 1) if t.startswith("Booking") else (1, 2, 4))] + [{"identity": {"displayName": "Nested group", "uniqueName": "g", "isContainer": True}}])
@fake.get("/org/<p>/_apis/wit/classificationnodes/iterations")
def its(p):
    assert request.args["$depth"] == "10"
    d = lambda n: (T + timedelta(n)).isoformat() + "T00:00:00Z"
    kids = [{"name": f"Sprint {k}", "attributes": {"startDate": d(a), "finishDate": d(a + 6)}} for k, a in ((41, -11), (42, -4), (43, 3))]
    return jsonify(name="Demo", path="\\Demo\\Iteration", children=[{"name": "Team's", "children": kids}, {"name": "Someday"}])
@fake.post("/org/<p>/_apis/wit/wiql")
def wiql(p):
    q = request.json["query"]
    assert "Team''s" in q
    return jsonify(workItems=[{"id": i} for i in ITEMS] if "Sprint 42" in q else [])
@fake.post("/org/<p>/_apis/wit/workitemsbatch")
def batch(p): return jsonify(value=[ITEMS.get(i) for i in request.json["ids"]])
@fake.get("/org/<p>/_apis/wit/workitemtypes/<t>/states")
def states(p, t): return jsonify(value=[{"name": a, "category": b} for a, b in (("New", "Proposed"), ("Active", "InProgress"), ("Resolved", "Resolved"), ("Closed", "Completed"), ("Removed", "Removed"))])


def pull(n, title, person, status, age):
    return {"pullRequestId": n, "title": title, "status": status, "createdBy": who(person), "targetRefName": "refs/heads/main", 
            "creationDate": (T - timedelta(age)).isoformat() + "T08:00:00Z", "closedDate": T.isoformat() + "T08:00:00Z" if status == "completed" else None,
            "repository": {"id": "r1", "name": "booking-web", "project": {"id": "p1", "name": "Code"}},
            "description": f"Done\n![image.png]({ORG['url']}/p1/_apis/git/repositories/r1/pullRequests/{n}/attachments/pr.png)\n![x](https://evil.example/steal.png)" if n == 501 else ""}
PULLS = lambda: [pull(501, "Extras picker", 0, "completed", 3), pull(510, "Concession validation", 1, "active", 6), pull(511, "Audit log entries", 3, "active", 2)]
@fake.get("/org/<p>/_apis/git/pullrequests")
def pulls(p):
    a = request.args
    return jsonify(value=[x for x in PULLS() if p == "Code" and x["status"] == a["searchCriteria.status"] and x["createdBy"]["id"] == a["searchCriteria.creatorId"]])
@fake.get("/org/_apis/projects/<p>")
def project(p): return jsonify(name=p) if p in ("Demo", "Code") else ("", 404)
@fake.get("/org/<p>/_apis/git/repositories/<r>/pullRequests/<int:n>")
def one(p, r, n): return jsonify(next(x for x in PULLS() if x["pullRequestId"] == n))
@fake.get("/org/<p>/_apis/git/repositories/<r>/pullRequests/<int:n>/threads")
def threads(p, r, n): return jsonify(value=[{"comments": [{"content": f"Mobile view ![m]({ORG['url']}/_apis/wit/attachments/mobile.png)"}]}] if n == 501 else [])
@fake.get("/org/_apis/wit/attachments/<n>")
@fake.get("/org/p1/_apis/git/repositories/r1/pullRequests/501/attachments/<n>")
def picture(n):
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
