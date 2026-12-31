import copy, io, json, os, re, sys, tempfile, zipfile
from datetime import date, timedelta
from pathlib import Path
import pytest
ROOT = Path(__file__).parent.parent; sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = Path(tempfile.mkdtemp()); os.environ["SPRINT_SLIDES_DATA"] = str(TMP)
import app as A, demo_server, deck, devops, report
from make_template import make, OLD
from pptx import Presentation
H = {"X-Sprint-Slides": "1"}

@pytest.fixture(scope="module")
def loaded():
    url = demo_server.start(); c = A.app.test_client()
    post = lambda **k: c.post("/api/connect", json=dict(org=url, project="Demo", prProjects="Code", pat="demo") | k, headers=H)
    assert post(pat="bad").status_code == 400
    assert "PR project 'Nope'" in post(prProjects="Nope").json["error"]
    assert "Booking Team" in post().json["teams"]
    t = c.post("/api/team", json={"team": ""}, headers=H).json
    assert [s["name"] for s in t["sprints"]] == ["Sprint 43", "Sprint 42", "Sprint 41"] and t["sprints"][1]["pick"]
    t["people"] = c.post("/api/people", json={"path": t["sprints"][1]["path"]}, headers=H).json["people"]
    d = c.post("/api/load", json=dict(sprint=t["sprints"][1], members=t["people"]), headers=H)
    assert d.status_code == 200, d.json
    return c, t, d.json

def gen(c, d, tpl=None, images=None, **sections):
    make(TMP / "t.pptx")
    sec = {k: [r for r in v if not isinstance(r, dict) or r.get("on", True)] for k, v in copy.deepcopy(d["sections"]).items()} | sections
    o = dict(date="2026-12-28", by="Asha", sections=sec, images=[i for i, m in enumerate(d["images"]) if m["on"]] if images is None else images)
    r = c.post("/api/generate", data={"options": json.dumps(o), "template": (io.BytesIO(Path(tpl or TMP / "t.pptx").read_bytes()), "t.pptx")}, headers=H)
    assert r.status_code == 200, r.json
    raw = c.get("/api/download").data
    return r.json["log"], Presentation(io.BytesIO(raw)), raw

def dump(s):
    t = [x.text_frame.text for x in s.shapes if x.has_text_frame and x.text_frame.text]
    return t + [c.text for x in s.shapes if x.has_table for r in x.table.rows for c in r.cells]
find = lambda p, title: [s for s in p.slides if title in dump(s)[:1]]

def test_data(loaded):
    s = loaded[2]["sections"]
    assert [r["id"] for r in s["prs"]] == ["Pull Request 510", "Pull Request 511"]          # they live in another project
    assert s["prs"][0]["url"].endswith("/Code/_git/booking-web/pullrequest/510") and s["prs"][0]["target"] == "Target to main (booking-web)"
    smoke = [r for r in s["planned"] if "smoke" in r["title"]]
    assert len(smoke) == 1 and smoke[0]["title"] == "Run smoke testing in RCW, TRC, NBC UAT" and smoke[0]["status"] == "Completed"
    assert [r["on"] for r in s["planned"] if "KT" in r["title"]] == [False]
    want = sum(i["fields"].get(report.F + "Scheduling.CompletedWork", 0) for i in demo_server.ITEMS.values())
    assert sum(float(r["total"]) for r in s["metrics"]) == want
    for r in s["metrics"]: assert float(r["total"]) == sum(float(r[k]) for k in report.CATS if r[k] != "-")
    assert not any("Cancelled" in r["title"] for r in s["planned"])

def test_similar_rows_only_merge_when_only_the_client_differs():
    row = lambda t, s="Completed": dict(title=t, status=s, who="A", on=True)
    out = report.merge_similar([row("Create Tax Code API (POST)"), row("Create Tax Code API (PUT)"), row("Fix login in NBC"), row("Fix login in TRC", "Active"), row("Fix logout in TRC")])
    assert [r["title"] for r in out] == ["Create Tax Code API (POST)", "Create Tax Code API (PUT)", "Fix login in NBC, TRC", "Fix logout in TRC"]
    assert out[2]["status"] == "Active"

def test_only_content_changes(loaded):
    c, t, d = loaded; log, p, raw = gen(c, d); old = Presentation(str(TMP / "t.pptx"))
    allt = json.dumps([dump(s) for s in p.slides])
    assert OLD not in allt
    z = zipfile.ZipFile(io.BytesIO(raw)); assert len(z.namelist()) == len(set(z.namelist()))
    assert not any(OLD.encode() in z.read(n) for n in z.namelist()), "old text or links still inside the file"
    red = {n for n in z.namelist() if n.startswith("ppt/media") and z.read(n)[:200] == zipfile.ZipFile(TMP / "t.pptx").read("ppt/media/image1.png")[:200]}
    assert not red, "an old screenshot is still inside the file"
    titles = lambda q: list(dict.fromkeys(dump(s)[0] for s in q.slides))
    assert titles(old)[1:] == titles(p)[1:]                                                   # same titles, same order, no (1/2)
    pos = lambda q, name: [(s.left, s.top, s.width, s.height) for s in find(q, name)[0].shapes][:2]
    for name in titles(old)[1:-1]: assert pos(old, name) == pos(p, name)
    head = lambda q: [x for s in find(q, "Planned vs Delivered Work") for x in s.shapes if x.has_table][0].table.cell(0, 0)._tc.xml
    assert head(old) == head(p)
    for s in p.slides:
        for x in s.shapes: assert x.top + x.height <= p.slide_height

def test_labels(loaded):
    _, p, _ = gen(loaded[0], loaded[2]); f = lambda x: date.fromisoformat(x).strftime("%d.%m.%Y"); sp = loaded[1]["sprints"][1]
    a = dump(p.slides[0])[0].split("\n")
    assert a == ["Sprint Number: 42", "Date: \xa028.12.2026", "Presented By : \xa0Asha"]
    g = "\n".join(dump(find(p, "SPRINT GOAL RECAP")[0])); assert f(sp["start"]) in g and f(sp["end"]) in g

def test_date_and_presenter_required(loaded):
    r = loaded[0].post("/api/generate", data={"options": json.dumps(dict(date="", by="", sections={}, images=[]))}, headers=H)
    assert r.status_code == 400 and "presenting" in r.json["error"]

def test_bugs_go_to_their_client(loaded):
    _, p, _ = gen(loaded[0], loaded[2]); b = {r["id"]: r for r in loaded[2]["sections"]["bugs"]}
    client = [r for r in b.values() if "ABCD" in r["title"]]; other = [r for r in b.values() if "ABCD" not in r["title"]]
    assert len(client) == len(other) == 2 and {r["own"] for r in client} == {True, False}
    for r in client:
        s = find(p, "ABCD UAT - Booking Form" if r["own"] else "ABCD UAT - Booking Form Bugs"); assert len(s) == 1 and r["title"] in dump(s[0])
    assert all(r["title"] in dump(find(p, "Bugs / Tasks - Assigned")[0]) for r in other)

def test_pages_and_nothing_lost(loaded):
    rows = [dict(title=f"Row {n} " + "word " * (n % 30), status="Active") for n in range(60)]
    met = [dict(name=f"P{n}", dev="1", total="1") for n in range(20)]
    prs = [dict(id=f"Pull Request {n}", title="t", target=f"Target to {n % 3}", url=f"https://x/{n}") for n in range(70)]
    log, p, _ = gen(loaded[0], loaded[2], planned=rows, metrics=met, prs=prs)
    flat = "\n".join(x for s in p.slides for x in dump(s))
    for n in range(60): assert len(re.findall(rf"\bRow {n}\b", flat)) == 1
    for n in range(20): assert len(re.findall(rf"^P{n}$", flat, re.M)) == 1
    for n in range(70): assert len(re.findall(rf"^\s*Pull Request {n}: t", flat, re.M)) == 1
    s = find(p, "PR- Pending"); assert len(s) > 1
    links = [r.hyperlink.address for x in s for q in x.shapes if q.has_text_frame for k in q.text_frame.paragraphs for r in k.runs if r.hyperlink.address]
    assert links and set(links) == {r["url"] for r in prs}
    for x in p.slides:
        for q in x.shapes: assert q.top + q.height <= p.slide_height

def test_empty_sections_are_hidden_not_deleted(loaded):
    log, p, _ = gen(loaded[0], loaded[2], images=[], issues=[], challenges=[], bugs=[], planned=[], prs=[], next=[], goal=[])
    hidden = {dump(s)[0] for s in p.slides if s._element.get("show") == "0"}
    assert {"KNOWN ISSUES / LIMITATIONS", "Challenges & Resolutions", "Feature Demonstration", "Bugs / Tasks - Assigned"} <= hidden
    assert OLD not in json.dumps([dump(s) for s in p.slides]) and "No pending pull requests" in dump(find(p, "PR- Pending")[0])[1]

def test_written_issues_show_the_slide(loaded):
    _, p, _ = gen(loaded[0], loaded[2], issues=["Limitation", "Cannot test in UAT"])
    s = find(p, "KNOWN ISSUES / LIMITATIONS")[0]; assert s._element.get("show") is None
    q = [x for x in s.shapes if x.has_text_frame][-1].text_frame.paragraphs; assert [(x.text, bool(x.runs[0].font.bold)) for x in q] == [("Limitation", True), ("Cannot test in UAT", False)]

def test_output_works_as_next_template(loaded):
    c, t, d = loaded; _, p, raw = gen(c, d); (TMP / "o.pptx").write_bytes(raw)
    _, q, _ = gen(c, d, tpl=TMP / "o.pptx"); assert [dump(s) for s in p.slides] == [dump(s) for s in q.slides]

def test_safe_and_read_only(loaded):
    c = loaded[0]
    assert {p.rsplit("/", 1)[1] for m, p in demo_server.CALLS if m != "GET"} == {"wiql", "workitemsbatch"}
    assert c.post("/api/load", json={}).status_code == 403 and c.get("/", headers={"Host": "evil.com"}).status_code == 403
    assert "demo\"" not in (TMP / "settings.json").read_text() and "evil" not in json.dumps(A.STATE["report"]["images"])
    k = devops.DevOps("https://dev.azure.com/acme", "p", "x")
    assert not any(map(k.allowed_image, ["https://dev.azure.com/acme-evil/x.png", "https://dev.azure.com.evil.io/acme/x.png", "https://dev.azure.com/acme/../o/x.png"]))

def test_weekend_picks_sprint_that_just_ended(loaded):
    s = A.client().sprints(date.today() + timedelta(30)); assert not any(x["current"] for x in s) and s[0]["pick"]

def test_empty_sprint(loaded):
    c, t, d = loaded; e = c.post("/api/load", json=dict(sprint=t["sprints"][2], members=t["people"]), headers=H).json; gen(c, e)

def items(*fields): return [dict(id=n, fields=f) for n, f in enumerate(fields)]
C, E = report.F + "Scheduling.CompletedWork", report.F + "Scheduling.OriginalEstimate"

def test_hours_field_is_found():
    first = lambda *f: next(iter(report.hour_fields(items(*f))), None)
    assert first({E: 3}, {E: 2.5}) == E                                              # completed work never filled
    assert first({E: 3, C: 1}, {E: 2, C: 4}) == C
    assert first({E: 3, C: 1}, {E: 2}, {E: 1}, {E: 1}) == E                          # one stray value does not win
    assert first({E: 3, "Custom.ActualHours": "2.5"}) == "Custom.ActualHours"
    assert first({report.F + "Common.Priority": 2, report.F + "Scheduling.StoryPoints": 5}) is None

def test_columns_from_field_or_title():
    k = "Custom.TaskDiscipline"
    assert report.type_fields(items({k: "Test"})) == [k]
    assert report.category({k: "Development", "System.Title": "Test it"}, k) == ("dev", False)
    assert report.category({k: "Other", "System.Title": "KT session"}, k) == ("kt", True)

def test_sprint_with_estimates_only(loaded):
    c, t, _ = loaded; keep = copy.deepcopy(demo_server.ITEMS)
    try:
        for i in demo_server.ITEMS.values(): i["fields"].pop(C, None)
        d = c.post("/api/load", json=dict(sprint=t["sprints"][1], members=t["people"]), headers=H).json
        want = sum(i["fields"].get(E, 0) for i in demo_server.ITEMS.values())
        assert sum(float(r["total"]) for r in d["sections"]["metrics"]) == want > 0
        assert any("Original Estimate" in w for w in d["warnings"])
        for i in demo_server.ITEMS.values(): i["fields"].pop(E, None); i["fields"].pop(report.LEFT_H, None)
        d = c.post("/api/load", json=dict(sprint=t["sprints"][1], members=t["people"]), headers=H).json
        assert any("no hours were found" in w for w in d["warnings"]) and not d["fix"]
    finally:
        demo_server.ITEMS.clear(); demo_server.ITEMS.update(keep)

def test_proposed_work_goes_to_next_steps(loaded):
    c, t, d = loaded; n = d["sections"]["next"]
    state = lambda s: {i["fields"]["System.Title"] for i in demo_server.ITEMS.values() if i["fields"]["System.State"] == s}
    assert {r["title"] for r in n if r["on"]} == state("New") and all(r["on"] for r in n[:len(state("New"))])
    assert state("Active") - {"Booking confirmation email"} == {r["title"] for r in n if not r["on"]}
    _, p, _ = gen(c, d); flat = "\n".join(x for s in find(p, "Next Steps") for x in dump(s))
    assert all(x in flat for x in state("New")) and not any(x in flat for x in state("Active"))
    assert report._simplify(dict(id=1, fields={"System.WorkItemType": "Task", "System.State": "Proposed"}), {})["cat"] == "Proposed"
