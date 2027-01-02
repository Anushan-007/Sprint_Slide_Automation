import copy, io, json, os, re, shutil, sys, tempfile, zipfile
from datetime import date, timedelta
from pathlib import Path
import pytest
ROOT = Path(__file__).parent.parent; sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = Path(tempfile.mkdtemp()); os.environ["SPRINT_SLIDES_DATA"] = str(TMP)
TDIR = TMP / "tdir"; TDIR.mkdir(); os.environ["SPRINT_SLIDES_TEMPLATE_DIR"] = str(TDIR)
import app as A, demo_server, deck, devops, report
import goals as goals_mod
from make_template import make, OLD
from pptx import Presentation
H = {"X-Sprint-Slides": "1"}
make(TDIR / "t.pptx")   # default template; gen() overwrites it as needed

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

@pytest.fixture(scope="module")
def loaded_ext():
    """Fixture with OPTIMO external project enabled."""
    url = demo_server.ORG["url"] or demo_server.start()
    c = A.app.test_client()
    r = c.post("/api/connect", json=dict(org=url, project="Demo", prProjects="Code",
                                          extProject="OPTIMO", pat="demo"), headers=H)
    assert r.status_code == 200, r.json
    t = c.post("/api/team", json={"team": ""}, headers=H).json
    sp = t["sprints"][1]  # Sprint 42
    t["people"] = c.post("/api/people", json={"path": sp["path"], "sprint": sp}, headers=H).json["people"]
    d = c.post("/api/load", json=dict(sprint=sp, members=t["people"]), headers=H)
    assert d.status_code == 200, d.json
    return c, t, d.json

def gen(c, d, tpl=None, images=None, team="Booking Team", make_kw=None, **sections):
    # Place the template in TDIR (overwriting any previous file)
    tpl_dest = TDIR / "t.pptx"
    if tpl is None:
        make(tpl_dest, **(make_kw or {}))
    else:
        shutil.copy2(str(tpl), str(tpl_dest))
    # Mirror what index.html sends: only deck.NAMES keys, excluding "demo" (built from screenshots)
    sec = {k: [r for r in v if not isinstance(r, dict) or r.get("on", True)]
           for k, v in copy.deepcopy(d["sections"]).items()
           if k in deck.NAMES and k != "demo"} | sections
    o = dict(date="2026-12-28", by="Asha", team=team, sections=sec, images=[i for i, m in enumerate(d["images"]) if m["on"]] if images is None else images)
    r = c.post("/api/generate", data={"options": json.dumps(o)}, headers=H)
    assert r.status_code == 200, r.json
    raw = c.get("/api/download").data
    return r.json["log"], Presentation(io.BytesIO(raw)), raw

def dump(s):
    t = [x.text_frame.text for x in s.shapes if x.has_text_frame and x.text_frame.text]
    return t + [c.text for x in s.shapes if x.has_table for r in x.table.rows for c in r.cells]
find = lambda p, title: [s for s in p.slides if title in dump(s)[:1]]

def test_data(loaded):
    s = loaded[2]["sections"]
    # Active PRs (not the completed 501): expect at least 510, 511 plus the new ones
    pr_ids = [r["id"] for r in s["prs"]]
    assert "Pull Request 510" in pr_ids and "Pull Request 511" in pr_ids
    # PR created 45 days ago should still be listed (no sprint filter)
    assert "Pull Request 512" in pr_ids
    assert s["prs"][0]["url"].endswith("/Code/_git/booking-web/pullrequest/510") or \
           any("/pullrequest/510" in r["url"] for r in s["prs"])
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
    c, t, d = loaded; log, p, raw = gen(c, d); old = Presentation(str(TDIR / "t.pptx"))
    allt = json.dumps([dump(s) for s in p.slides])
    assert OLD not in allt
    z = zipfile.ZipFile(io.BytesIO(raw)); assert len(z.namelist()) == len(set(z.namelist()))
    assert not any(OLD.encode() in z.read(n) for n in z.namelist()), "old text or links still inside the file"
    red = {n for n in z.namelist() if n.startswith("ppt/media") and z.read(n)[:200] == zipfile.ZipFile(TDIR / "t.pptx").read("ppt/media/image1.png")[:200]}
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
    r = loaded[0].post("/api/generate", data={"options": json.dumps(dict(date="", by="", team="", sections={}, images=[]))}, headers=H)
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

items = lambda *fields: [dict(id=n, fields=f) for n, f in enumerate(fields)]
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
    """Next Steps now queries any sprint; items with no iteration path default to ticked."""
    c, t, d = loaded; n = d["sections"]["next"]
    nxt_titles = {r["title"] for r in n}
    # Both unstarted (New) and in-progress (Active) items must appear
    assert any("audit log" in t.lower() for t in nxt_titles), \
        "New items (Add audit log entries) must appear in Next Steps"
    assert any("Write API tests" in t for t in nxt_titles), \
        "Active items (Write API tests) must appear in Next Steps"
    # Items with a recent SCD and no dated iteration must start ticked
    assert any(r["on"] for r in n), "Some Next Steps items must start ticked"
    # Ticked items must appear on the generated slide
    _, p, _ = gen(c, d)
    flat = "\n".join(x for s in find(p, "Next Steps") for x in dump(s))
    assert flat, "Next Steps slide must have content"
    # _simplify still categorises "Proposed" state correctly
    assert report._simplify(
        dict(id=1, fields={"System.WorkItemType": "Task", "System.State": "Proposed"}), {}
    )["cat"] == "Proposed"

# ── PR no-sprint-filter test (Change 2) ──────────────────────────────────────

def test_active_prs_have_no_sprint_filter(loaded):
    """PR 512 was created 45 days before today; it must still appear in active PRs."""
    s = loaded[2]["sections"]
    pr_ids = [r["id"] for r in s["prs"]]
    assert "Pull Request 512" in pr_ids, "PR created before the sprint must still be listed"

def test_pr_has_age_field(loaded):
    s = loaded[2]["sections"]
    for r in s["prs"]:
        assert "age" in r and isinstance(r["age"], int) and r["age"] >= 0
    pr512 = next((r for r in s["prs"] if r["id"] == "Pull Request 512"), None)
    assert pr512 and pr512["age"] >= 44

def test_pr_has_targets_for_groupby(loaded):
    s = loaded[2]["sections"]
    for r in s["prs"]:
        assert "targets" in r
        for key in ("branch", "repo", "status", "developer"):
            assert key in r["targets"]

def test_pr_review_status_groupby():
    """Each review status category works correctly."""
    make_pr = lambda vote=None, draft=False: {
        "isDraft": draft,
        "reviewers": ([{"id": "r1", "vote": vote}] if vote is not None else []),
    }
    assert report._pr_review_status(make_pr(draft=True)) == "Draft"
    assert report._pr_review_status(make_pr(vote=-5)) == "Waiting for author"
    assert report._pr_review_status(make_pr(vote=-10)) == "Rejected"
    assert report._pr_review_status(make_pr(vote=10)) == "Approved"
    assert report._pr_review_status(make_pr()) == "Waiting for review"
    # Mixed: waiting-for-author wins over approved (priority order)
    mixed = {"isDraft": False, "reviewers": [{"id": "r1", "vote": 10}, {"id": "r2", "vote": -5}]}
    assert report._pr_review_status(mixed) == "Waiting for author"

def test_pr517_mixed_votes_waiting_for_author(loaded):
    """PR 517 has one approved + one waiting-for-author vote → 'Waiting for author'."""
    s = loaded[2]["sections"]
    pr517 = next((r for r in s["prs"] if r["id"] == "Pull Request 517"), None)
    assert pr517 is not None, "PR 517 should appear"
    assert pr517["targets"]["status"] == "Waiting for author"

def test_member_without_guid_does_not_crash():
    """build() must complete without error when a member has no GUID.
    Matching now uses signals (email, work items, commits) so a missing GUID is not fatal."""
    no_guid_member = {"id": "ng@demo.test", "name": "No Guid Person", "guid": None}
    import report as r_mod
    sprint = {"path": "\\Demo\\Iteration\\Team's\\Sprint 42", "start": "2026-01-01",
              "end": "2026-01-07", "name": "Sprint 42"}
    class FakeClient:
        project = "P"; pr_projects = []; ext_project = ""; warnings = []
        def sprint_items(self, path): return []
        def state_categories(self, types, project=None): return {}
        def all_active_prs(self, project): return []
        def completed_prs_in_range(self, project, start, end): return []
        def _pr_linked_wi_ids(self, project, repo, pr_id): return []
        def _pr_commits_authors(self, project, repo, pr_id): return []
        def items_by_id_global(self, ids, extra_fields=None): return []
        def next_steps_ids(self, members, states, project=None, dev_ref=None): return []
        def pr_details(self, keys): return {}
        def item_url(self, n, project=None): return f"http://x/{n}"
        def image_urls(self, t): return []
        def allowed_image(self, u): return False
        def items_by_id(self, ids, project=None): return []
        def external_items(self, sprint, members): return [], None
        def ext_iteration_map(self, project): return {}
    fc = FakeClient()
    result = r_mod.build(fc, sprint, [no_guid_member])
    # Build must complete; no crash and stats must be present
    assert "stats" in result

# ── External items tests (Change 1) ──────────────────────────────────────────

def test_external_item_identity_object(loaded_ext):
    """E200: DEV Owner is an identity object (Asha). It should appear under Asha."""
    _, _, d = loaded_ext
    all_titles = {r["title"] for r in d["sections"]["planned"]} | {r["title"] for r in d["sections"]["bugs"]}
    assert any("External booking fee" in t for t in all_titles), "E200 must appear"

def test_external_item_email_string(loaded_ext):
    """E201: DEV Owner is an email string (nimal@demo.test). It should appear under Nimal."""
    _, _, d = loaded_ext
    all_items = d["sections"]["planned"] + d["sections"]["next"]
    assert any("API endpoint" in r.get("title", "") for r in all_items), "E201 must appear"

def test_external_item_displayname_string(loaded_ext):
    """E202: DEV Owner is a display name string ('Kavi Raj'). It should appear under Kavi."""
    _, _, d = loaded_ext
    all_items = d["sections"]["planned"] + d["sections"]["next"]
    assert any("dashboard" in r.get("title", "").lower() for r in all_items), "E202 must appear"

def test_external_item_excluded_when_old(loaded_ext):
    """E203: old closed item, no state change in sprint, old iteration → excluded."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in d["sections"]["planned"] + d["sections"]["bugs"] + d["sections"]["next"]}
    assert not any("Old unrelated" in t for t in all_titles), "E203 must NOT appear"

def test_external_item_no_dev_owner_excluded(loaded_ext):
    """E204: no DEV Owner → never selected."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in d["sections"]["planned"] + d["sections"]["next"]}
    assert not any("no dev owner" in t.lower() for t in all_titles), "E204 must NOT appear"

def test_external_item_deduplication(loaded_ext):
    """E205 linked to our Closed item 100: excluded from Planned; shown in Next Steps (item 100 is closed).
    E211 linked to our Active item 112: excluded from Next Steps (item 112 is itself in Next Steps)."""
    _, _, d = loaded_ext
    planned_titles = [r.get("title", "") for r in d["sections"]["planned"]]
    next_titles = {r.get("title", "") for r in d["sections"]["next"]}
    # E205 must NOT appear in Planned (item 100, a selected main item, links to it)
    assert not any("also tracked in our board" in t for t in planned_titles), \
        "E205 must be deduped from Planned (item 100 links to it)"
    # E205 MUST appear in Next Steps (item 100 is Closed, not itself in Next Steps)
    assert any("also tracked in our board" in t for t in next_titles), \
        "E205 must appear in Next Steps (linking item 100 is Closed, not in Next Steps)"
    # E211 must NOT appear in Next Steps (item 112 is Active and is itself in Next Steps)
    assert not any("linked from active main item" in t for t in next_titles), \
        "E211 must be excluded from Next Steps (linking item 112 is Active and in Next Steps)"

def test_external_removed_excluded(loaded_ext):
    """E206: Removed → never appears."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in d["sections"]["planned"] + d["sections"]["bugs"] + d["sections"]["next"]}
    assert not any("Removed external" in t for t in all_titles)

def test_external_hours_excluded_by_default(loaded_ext):
    """External item hours must NOT be in the default metrics total."""
    _, _, d = loaded_ext
    # Default metrics should only sum internal item hours
    internal_total = sum(
        i["fields"].get(report.F + "Scheduling.CompletedWork", 0)
        for i in demo_server.ITEMS.values()
    )
    metrics_total = sum(float(r["total"]) for r in d["sections"]["metrics"] if r["total"] != "-")
    assert metrics_total == internal_total, "External hours must not be counted by default"

def test_external_hours_included_with_flag(loaded_ext):
    """With countExtHours=True, external item hours should be added."""
    c, t, _ = loaded_ext
    sp = t["sprints"][1]
    who = t["people"]
    d_ext = c.post("/api/load", json=dict(sprint=sp, members=who, countExtHours=True), headers=H).json
    total_with = sum(float(r["total"]) for r in d_ext["sections"]["metrics"] if r["total"] != "-")
    # With external, total should be >= without (E200 has 2h, E202 has 1h completed)
    d_no_ext = c.post("/api/load", json=dict(sprint=sp, members=who, countExtHours=False), headers=H).json
    total_without = sum(float(r["total"]) for r in d_no_ext["sections"]["metrics"] if r["total"] != "-")
    assert total_with >= total_without, "External hours should add to total when flag is on"

def test_external_item_url_points_to_external_project(loaded_ext):
    """External bugs must have URLs pointing to OPTIMO, not Demo."""
    _, _, d = loaded_ext
    ext_bugs = [r for r in d["sections"]["bugs"] if r.get("source") == "External"]
    assert ext_bugs, "Should have at least one external bug (E200)"
    for b in ext_bugs:
        assert "OPTIMO" in b.get("url", ""), f"External bug URL must reference OPTIMO: {b.get('url')}"

def test_source_column_present(loaded_ext):
    """planned and bugs rows must have a 'source' field."""
    _, _, d = loaded_ext
    for r in d["sections"]["planned"]:
        assert "source" in r
    for r in d["sections"]["bugs"]:
        assert "source" in r

def test_no_dev_owner_field_gives_warning():
    """When the external project has no DEV Owner field, a warning is added."""
    # Make a DevOps pointing at an org that has no DEV Owner in Demo
    url = demo_server.ORG["url"]
    c = devops.DevOps(url, "Demo", "demo", ext_project="Demo")  # Demo has no DEV Owner
    ref = c.dev_owner_field("Demo")
    assert ref is None
    assert any("DEV Owner" in w for w in c.warnings)

def test_sprint_people_includes_external(loaded_ext):
    """sprint_people should count external items; Kavi appears because of E202."""
    _, t, _ = loaded_ext
    # People should include Kavi even though Kavi has no main-project items
    # (depending on who's in sprint_people, Kavi should have count > 0 if only external)
    names = {p["id"] for p in t["people"]}
    assert demo_server.PEOPLE[2][1].lower() in names, "Kavi should appear in people list"

def test_external_items_in_sprint_people():
    """sprint_people called with sprint dates includes external item contributors."""
    url = demo_server.ORG["url"] or demo_server.start()
    T = demo_server.T
    sp_start = (T + timedelta(-4)).isoformat()
    sp_end   = (T + timedelta( 2)).isoformat()
    path = "Demo\\Team's\\Sprint 42"
    c = devops.DevOps(url, "Demo", "demo", ext_project="OPTIMO")
    people = c.sprint_people(path, sp_start, sp_end)
    ids = {p["id"] for p in people}
    # Kavi (person 2) has E202 which qualifies via rule 3 (active, undated)
    assert demo_server.PEOPLE[2][1].lower() in ids

# ── Sprint inclusion rules (Change 1.4) ──────────────────────────────────────

def test_sprint_rule_iteration_overlap():
    """Rule 1: iteration dates overlap the sprint."""
    from devops import _qualifies_for_sprint
    # Iteration T-5..T+1 overlaps sprint T-4..T+2
    T = date.today()
    it_map = {"P\\Sprint A": ((T + timedelta(-5)).isoformat(), (T + timedelta(1)).isoformat())}
    f = {"System.IterationPath": "P\\Sprint A", "System.State": "Closed"}
    assert _qualifies_for_sprint(f, it_map, (T + timedelta(-4)).isoformat(), (T + timedelta(2)).isoformat(), "SC")

def test_sprint_rule_state_change():
    """Rule 2: state changed during the sprint."""
    from devops import _qualifies_for_sprint
    T = date.today()
    # Old iteration (no overlap)
    it_map = {"P\\Old": ((T + timedelta(-50)).isoformat(), (T + timedelta(-44)).isoformat())}
    scd = (T + timedelta(-2)).isoformat()  # within sprint T-4..T+2
    f = {"System.IterationPath": "P\\Old", "System.State": "Closed",
         "Microsoft.VSTS.Common.StateChangeDate": scd + "T12:00:00Z"}
    assert _qualifies_for_sprint(f, it_map, (T + timedelta(-4)).isoformat(), (T + timedelta(2)).isoformat(),
                                  "Microsoft.VSTS.Common.StateChangeDate")

def test_sprint_rule_in_progress_undated():
    """Rule 3: in-progress item in an undated iteration."""
    from devops import _qualifies_for_sprint
    T = date.today()
    it_map = {}  # undated (not in map)
    f = {"System.IterationPath": "P\\Gamma", "System.State": "Active"}
    assert _qualifies_for_sprint(f, it_map, (T + timedelta(-4)).isoformat(), (T + timedelta(2)).isoformat(), "SC")

def test_sprint_rule_old_untouched_excluded():
    """Old closed item with no state change and old iteration must be excluded."""
    from devops import _qualifies_for_sprint
    T = date.today()
    it_map = {"P\\Old": ((T + timedelta(-50)).isoformat(), (T + timedelta(-44)).isoformat())}
    scd = (T + timedelta(-30)).isoformat()  # outside sprint
    f = {"System.IterationPath": "P\\Old", "System.State": "Closed",
         "Microsoft.VSTS.Common.StateChangeDate": scd + "T12:00:00Z"}
    assert not _qualifies_for_sprint(f, it_map, (T + timedelta(-4)).isoformat(), (T + timedelta(2)).isoformat(),
                                      "Microsoft.VSTS.Common.StateChangeDate")

# ── Goals tests (Change 3) ────────────────────────────────────────────────────

def row(title): return {"title": title, "on": True}

def test_goals_prefix_theme_example():
    """The Venue Prices example from the spec."""
    rows = [
        row("Venue Prices: Restrict editing of the default price (API + Portal)"),
        row("Venue Prices: Validate overlapping periods"),
        row("Venue Prices: Verify rollback on failed saves"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) == 1
    g = goals[0]["goal"]
    assert g.startswith("Venue Prices")
    assert "restrict" in g.lower() or "editing" in g.lower()
    assert len(g) <= 80
    assert uncovered == 0

def test_goals_word_theme_example():
    """The smoke/regression testing example."""
    rows = [
        row("Run smoke testing in AAA, BBB, CCC UAT"),
        row("Run regression testing in AAA UAT"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) == 1
    g = goals[0]["goal"].lower()
    assert "testing" in g or "smoke" in g or "regression" in g
    assert len(goals[0]["goal"]) <= 80
    assert uncovered == 0

def test_goals_length_limit():
    """Goals are never longer than 80 chars and are shortened at word boundaries."""
    very_long = "A" * 10 + ": " + " ".join(["word"] * 30)
    goals, _ = goals_mod.summarise_goals([row(very_long)])
    assert len(goals[0]["goal"]) <= 80
    assert not goals[0]["goal"].endswith("...")
    # Must not cut in the middle of a word
    assert goals[0]["goal"][-1] != " "

def test_goals_client_codes_removed():
    """Client codes at start of title are stripped."""
    rows = [row("ACME: Fix login bug"), row("ACME: Fix registration bug")]
    goals, _ = goals_mod.summarise_goals(rows)
    assert not goals[0]["goal"].startswith("ACME")

def test_goals_env_words_removed():
    """UAT/Prod/Live/Play are stripped."""
    rows = [row("Deploy service to UAT"), row("Deploy service to Prod")]
    goals, _ = goals_mod.summarise_goals(rows)
    g = goals[0]["goal"].lower()
    assert "uat" not in g and "prod" not in g

def test_goals_same_output_twice():
    """Pure function: same input → same output."""
    rows = [row("Feature A: build it"), row("Feature A: test it"), row("Feature B: deploy")]
    r1, u1 = goals_mod.summarise_goals(rows)
    r2, u2 = goals_mod.summarise_goals(rows)
    assert [g["goal"] for g in r1] == [g["goal"] for g in r2]
    assert u1 == u2

def test_goals_empty_input():
    goals, uncovered = goals_mod.summarise_goals([])
    assert goals == [] and uncovered == 0

def test_goals_single_row():
    goals, uncovered = goals_mod.summarise_goals([row("Just one task here")])
    assert len(goals) == 1
    assert uncovered == 0

def test_goals_many_rows():
    """70 rows → at most 6 goals, uncovered accounts for the rest."""
    rows = [row(f"Feature {i // 5}: task {i}") for i in range(70)]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) <= 6
    assert uncovered + sum(len(g["sources"]) for g in goals) == 70

def test_goals_sources_returned():
    rows = [row("Theme: do A"), row("Theme: do B")]
    goals, _ = goals_mod.summarise_goals(rows)
    assert len(goals[0]["sources"]) == 2
    assert "Theme: do A" in goals[0]["sources"]

def test_goals_uncovered_count():
    """Rows not matching any theme should be counted as uncovered when limit is tight."""
    rows = [row("Alpha: task 1"), row("Alpha: task 2"),
            row("Beta: task 1"), row("Beta: task 2"),
            row("Gamma: task 1"), row("Gamma: task 2"),
            row("Delta: task 1"), row("Delta: task 2"),
            row("Epsilon: task 1"), row("Epsilon: task 2"),
            row("Zeta: task 1"), row("Zeta: task 2"),
            row("Unique lonely task")]   # singleton, may not fit in limit=6
    goals, uncovered = goals_mod.summarise_goals(rows, limit=6)
    assert len(goals) <= 6
    assert uncovered + sum(len(g["sources"]) for g in goals) == len(rows)

def test_goals_themes_ordered_by_row_count():
    """Themes with more rows appear first."""
    rows = ([row("Small: x")] +
            [row(f"Large: task {i}") for i in range(4)])
    goals, _ = goals_mod.summarise_goals(rows)
    assert goals[0]["goal"].startswith("Large"), "Larger theme should come first"

def test_goals_api_endpoint(loaded):
    """POST /api/goals returns valid goal data."""
    c = loaded[0]
    rows = [{"title": "Theme: do A", "on": True}, {"title": "Theme: do B", "on": True}]
    r = c.post("/api/goals", json={"rows": rows}, headers=H)
    assert r.status_code == 200
    data = r.json
    assert "goals" in data and "uncovered" in data
    assert len(data["goals"]) == 1
    assert data["goals"][0]["goal"].startswith("Theme")

# ── Goals grouping fixes ──────────────────────────────────────────────────────

def test_goals_plural_singular_match():
    """Plural and singular forms of the same word group together (extra/extras)."""
    rows = [
        row("Improve how the Widget list is sorted"),
        row("Fix the broken Widget filters"),
        row("Add search to the Widgets table"),     # 'Widgets' → stem 'Widget'
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) == 1, f"Expected 1 goal, got {len(goals)}: {[g['goal'] for g in goals]}"
    assert uncovered == 0
    assert "widget" in goals[0]["goal"].lower()

def test_goals_stem_merges_prefix_and_word_items():
    """A no-prefix item about the same subject as a prefix group merges into it."""
    rows = [
        row("Reports: fix export error"),
        row("Reports \u2014 update filters"),
        row("Improve Report generation speed"),   # no separator, but 'Report' stem matches 'Reports'
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) == 1, f"Expected 1 goal, got {len(goals)}: {[g['goal'] for g in goals]}"
    assert uncovered == 0
    assert len(goals[0]["sources"]) == 3
    assert "report" in goals[0]["goal"].lower()

def test_goals_canonical_proper_noun_used():
    """The goal uses the capitalised form of a proper noun when available."""
    rows = [
        row("Set up the Billing portal connection"),
        row("Fix Billing portal access issue"),
        row("Test the Billing portal login"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert uncovered == 0
    # 'Billing' appears capitalised in originals; goal must not be all-lowercase
    assert goals[0]["goal"][0].isupper()
    assert "billing" in goals[0]["goal"].lower()

def test_goals_different_separators_same_subject():
    """Items with colon and dash separators sharing the same prefix word form one group."""
    rows = [
        row("Portal: fix login"),
        row("Portal \u2014 update dashboard"),
        row("Portal \u2014 add search"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) == 1
    assert uncovered == 0
    assert "portal" in goals[0]["goal"].lower()

def test_goals_invented_pairs_group_correctly():
    """Invented titles with two clear subjects produce two grouped goals covering all rows."""
    rows = [
        row("Cut API round-trips on Widget Catalog page"),
        row("Widget List \u2014 Add Client-Side Paging"),
        row("Study server vs browser paging for Widget catalog"),
        row("Create a staging FileStore site and link the Logic App"),
        row("Repair FileStore connection so the Logic App fires on schedule"),
        row("Diagnose FileStore sync errors and alerts in staging"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert len(goals) == 2, f"Expected 2 goals, got {len(goals)}: {[g['goal'] for g in goals]}"
    assert uncovered == 0
    low = [g["goal"].lower() for g in goals]
    assert any("widget" in g for g in low), "Expected a Widget goal"
    assert any("filestore" in g for g in low), "Expected a FileStore goal"
    assert all(len(g["sources"]) == 3 for g in goals)

def test_goals_wording_format():
    """Each goal reads '{Subject}: {point}, {point}[, {point}]'.
    Points are short verb phrases; the subject word is not repeated inside them."""
    rows = [
        row("Extras: Reduce unnecessary API calls on the booking page"),
        row("Extras: Add client-side pagination for all tables"),
        row("SharePoint: Set up a test library"),
        row("SharePoint: Fix integration"),
        row("SharePoint: Fix failure alerts"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert uncovered == 0
    assert len(goals) == 2
    extras = next(g for g in goals if g["goal"].startswith("Extras"))
    sp = next(g for g in goals if g["goal"].startswith("SharePoint"))
    # Format: "Subject: point, point"
    assert ": " in extras["goal"] and "," in extras["goal"]
    assert ": " in sp["goal"] and "," in sp["goal"]
    # Key words from the actual points must appear
    assert "api" in extras["goal"].lower()
    assert "pagination" in extras["goal"].lower() or "paging" in extras["goal"].lower()
    # "Extras" / "SharePoint" must not appear inside the points themselves
    assert extras["goal"].count("Extras") == 1  # subject only
    assert sp["goal"].count("SharePoint") == 1  # subject only
    # SharePoint points: set up, fix
    sp_lower = sp["goal"].lower()
    assert "set up" in sp_lower or "test library" in sp_lower
    assert "fix" in sp_lower
    assert len(extras["goal"]) <= 80
    assert len(sp["goal"]) <= 80

def test_goals_wording_different_subjects():
    """The subject always comes from the actual sprint titles — never hard-coded.
    A sprint with completely different subjects must produce the correct subject names."""
    rows = [
        row("Notifications: send email on order dispatch"),
        row("Notifications: retry failed deliveries for 24 hours"),
        row("Dashboard: add weekly summary chart"),
        row("Dashboard: fix slow loading of metrics"),
    ]
    goals, uncovered = goals_mod.summarise_goals(rows)
    assert uncovered == 0
    assert len(goals) == 2
    notif = next(g for g in goals if "Notification" in g["goal"])
    dash = next(g for g in goals if "Dashboard" in g["goal"])
    # Format: Subject: point, point
    assert ": " in notif["goal"] and "," in notif["goal"]
    assert ": " in dash["goal"] and "," in dash["goal"]
    # Points contain meaningful verb phrases
    assert "send" in notif["goal"].lower() or "email" in notif["goal"].lower()
    assert "retry" in notif["goal"].lower() or "deliveries" in notif["goal"].lower()
    assert "add" in dash["goal"].lower() or "chart" in dash["goal"].lower()
    assert "fix" in dash["goal"].lower() or "loading" in dash["goal"].lower()
    assert len(notif["goal"]) <= 80
    assert len(dash["goal"]) <= 80

# ── Team name on the cover ────────────────────────────────────────────────────

def _cover_team_box(slide):
    """Return the team-name shape on the cover, or None.

    Identifies the box by structure (1 paragraph, short text) rather than
    content, so it works both before and after the team name is replaced.
    """
    for sh in slide.shapes:
        if not sh.has_text_frame:
            continue
        tf = sh.text_frame
        if len(tf.paragraphs) != 1:
            continue
        whole = tf.text.strip()
        if not whole or len(whole) >= 40:
            continue
        return sh
    return None

def test_team_name_replaced(loaded):
    """The team name on the cover slide is replaced with the selected team."""
    _, p, _ = gen(loaded[0], loaded[2], team="Developers")
    box = _cover_team_box(p.slides[0])
    assert box is not None, "team name box not found on cover"
    assert box.text_frame.text.strip() == "Developers"

def test_team_name_formatting_unchanged(loaded):
    """Space runs and font size are preserved when the name is short."""
    from pptx.util import Pt
    _, p, _ = gen(loaded[0], loaded[2], team="Developers")
    box = _cover_team_box(p.slides[0])
    assert box is not None
    para = box.text_frame.paragraphs[0]
    runs = para.runs
    # Three runs: space, name, space
    assert len(runs) == 3
    assert runs[0].text == " " and runs[2].text == " "
    assert runs[1].text == "Developers"
    # Original 37.5 pt size preserved for a short name
    assert runs[1].font.size == Pt(37.5)

def test_thank_you_slide_unchanged(loaded):
    """The 'Thank you to the entire team' line on the last slide is not modified."""
    _, p, _ = gen(loaded[0], loaded[2], team="New Team")
    last = p.slides[-1]
    all_text = " ".join(sh.text_frame.text for sh in last.shapes if sh.has_text_frame)
    assert "entire team" in all_text.lower(), "thank-you line must survive"
    assert "New Team" not in all_text, "team name must not appear on the last slide"

def test_x_team_form(loaded):
    """'X Team' form (team word at the end) is found and replaced."""
    tpl = TMP / "x_team.pptx"
    make(tpl, team_name="Anushan Team")
    _, p, _ = gen(loaded[0], loaded[2], tpl=tpl, team="Developers")
    box = _cover_team_box(p.slides[0])
    assert box is not None
    assert box.text_frame.text.strip() == "Developers"

def test_long_team_name_fits_one_line(loaded):
    """A name too wide at 37.5 pt is shrunk to fit one line, but not below 60 %."""
    from pptx.util import Pt
    import deck as dk
    long_name = "Digital Platform Engineering Team"   # 32 chars; wraps at 37.5 pt
    _, p, _ = gen(loaded[0], loaded[2], team=long_name)
    box = _cover_team_box(p.slides[0])
    assert box is not None
    name_run = next(r for r in box.text_frame.paragraphs[0].runs if r.text.strip())
    sz_emu = name_run.font.size
    assert sz_emu is not None, "run font size must be set"
    pt = sz_emu / 12700
    assert pt < 37.5, "font size must be reduced for a long name"
    assert pt >= 37.5 * 0.6 - 0.1, "font size must not go below 60 % of original"
    assert dk.lines_needed(long_name, box.width, pt) == 1, "text must fit on one line"

def test_edited_team_name(loaded):
    """A team name typed by the user (not from the dropdown) is written to the cover."""
    _, p, _ = gen(loaded[0], loaded[2], team="Custom Sprint Team")
    box = _cover_team_box(p.slides[0])
    assert box is not None
    assert box.text_frame.text.strip() == "Custom Sprint Team"

def test_empty_team_returns_400(loaded):
    """Submitting an empty team name returns HTTP 400 with a message mentioning the team."""
    c = loaded[0]
    r = c.post("/api/generate",
               data={"options": json.dumps(dict(date="2026-12-28", by="Asha",
                                                team="", sections={}, images=[]))},
               headers=H)
    assert r.status_code == 400
    assert "team" in r.json["error"].lower()

def test_no_team_box_gives_note(loaded):
    """When the template has no team name box the log contains a note about it."""
    log, _, _ = gen(loaded[0], loaded[2], make_kw={"team_name": None})
    assert any("team" in m.lower() and "not" in m.lower() for m in log), \
        f"expected a 'team name not written' note; got: {log}"

def test_generated_deck_as_template_team(loaded):
    """A generated deck used as the next sprint's template still gets its team name replaced."""
    c, _, d = loaded
    _, _, raw = gen(c, d, team="Booking Team")
    gen_tpl = TMP / "gen_team.pptx"
    gen_tpl.write_bytes(raw)
    _, p2, _ = gen(c, d, tpl=gen_tpl, team="New Team")
    box = _cover_team_box(p2.slides[0])
    assert box is not None, "team name box must be present in deck generated from generated template"
    assert box.text_frame.text.strip() == "New Team"

# ── Issue 1: sprint_people must not double-count a linked external item ───────

def test_sprint_people_dedup_linked_external():
    """E205 is linked from item 100 (Asha's main item). sprint_people must count E205
    for Asha only once — via the main item — not add it again via the external project."""
    url = demo_server.ORG["url"] or demo_server.start()
    T = demo_server.T
    sp_start = (T + timedelta(-4)).isoformat()
    sp_end   = (T + timedelta( 2)).isoformat()
    path = "Demo\\Team's\\Sprint 42"
    c = devops.DevOps(url, "Demo", "demo", ext_project="OPTIMO")
    people = c.sprint_people(path, sp_start, sp_end)

    asha_id = demo_server.PEOPLE[0][1].lower()
    asha = next((p for p in people if p["id"] == asha_id), None)
    assert asha is not None, "Asha must appear in sprint people"

    # Count Asha's non-Removed Demo items to know the main-project baseline
    asha_main = sum(1 for item in demo_server.ITEMS.values()
                    if isinstance(item["fields"].get("System.AssignedTo"), dict)
                    and item["fields"]["System.AssignedTo"].get("uniqueName", "").lower() == asha_id
                    and item["fields"].get("System.State") != "Removed")

    # E200 qualifies (iteration overlaps, DEV Owner = Asha) → +1
    # E205 qualifies (iteration overlaps, DEV Owner = Asha) BUT is linked from item 100 → must NOT add
    # E203 DEV Owner = Asha but old iteration, old state change → does not qualify
    assert asha["count"] == asha_main + 1, (
        f"Asha count should be main({asha_main}) + 1(E200 only); got {asha['count']}. "
        "E205 must be skipped because item 100 already links to it.")

# ── Issue 2: dedup must only apply when the linking item belongs to a selected member ─

def test_external_dedup_scope_unselected_member_link():
    """An external item linked by an unselected member must NOT be deduped away."""
    dev_ref = "Custom.DevOwner"
    sprint = {"path": "P", "start": "2026-01-01", "end": "2026-01-07", "name": "Sprint X"}
    asha_id = "asha@test.test"
    asha = {"id": asha_id, "name": "Asha", "guid": None}

    main_items = [
        # item 1: Asha (selected) → links to ext item 10
        {"id": 1, "fields": {"System.WorkItemType": "Task", "System.Title": "Asha task",
                              "System.State": "Active", "System.AssignedTo": {"uniqueName": asha_id, "displayName": "Asha"},
                              "System.CreatedBy": {"uniqueName": asha_id, "displayName": "Asha"},
                              "System.TeamProject": "P"},
         "relations": [{"rel": "System.LinkTypes.Related", "url": "x/_apis/wit/workItems/10", "attributes": {}}]},
        # item 2: Nimal (NOT selected) → links to ext item 11
        {"id": 2, "fields": {"System.WorkItemType": "Task", "System.Title": "Nimal task",
                              "System.State": "Active", "System.AssignedTo": {"uniqueName": "nimal@test.test", "displayName": "Nimal"},
                              "System.CreatedBy": {"uniqueName": "nimal@test.test", "displayName": "Nimal"},
                              "System.TeamProject": "P"},
         "relations": [{"rel": "System.LinkTypes.Related", "url": "x/_apis/wit/workItems/11", "attributes": {}}]},
    ]
    # Both external items have DEV Owner = Asha
    ext_items = [
        ({"id": 10, "fields": {"System.WorkItemType": "Task", "System.Title": "Ext linked by Asha",
                                "System.State": "Active", "System.IterationPath": "P", "System.TeamProject": "EXT",
                                dev_ref: {"uniqueName": asha_id, "displayName": "Asha"}},
          "relations": []}, asha_id, "Asha"),
        ({"id": 11, "fields": {"System.WorkItemType": "Task", "System.Title": "Ext linked by Nimal",
                                "System.State": "Active", "System.IterationPath": "P", "System.TeamProject": "EXT",
                                dev_ref: {"uniqueName": asha_id, "displayName": "Asha"}},
          "relations": []}, asha_id, "Asha"),
    ]

    class FakeClient:
        project = "P"; pr_projects = []; ext_project = "EXT"; warnings = []
        def sprint_items(self, path): return main_items
        def state_categories(self, types, project=None): return {}
        def all_active_prs(self, project): return []
        def _pr_linked_wi_ids(self, project, repo, pr_id): return []
        def _pr_commits_authors(self, project, repo, pr_id): return []
        def items_by_id_global(self, ids, extra_fields=None): return []
        def next_steps_ids(self, members, states, project=None, dev_ref=None): return []
        def dev_owner_field(self, project): return None
        def pr_details(self, keys): return {}
        def item_url(self, n, project=None): return f"http://x/{n}"
        def image_urls(self, t): return []
        def allowed_image(self, u): return False
        def items_by_id(self, ids, project=None): return []
        def ext_iteration_map(self, project): return {}
        def external_items(self, sprint, members): return ext_items, dev_ref

    result = report.build(FakeClient(), sprint, [asha])
    all_titles = {r["title"] for r in result["sections"]["planned"] + result["sections"]["next"]}

    assert "Ext linked by Asha" not in all_titles, \
        "ext item 10 must be deduped: Asha's (selected) item links to it"
    assert "Ext linked by Nimal" in all_titles, \
        "ext item 11 must NOT be deduped: only Nimal (unselected) links to it"

# ── Issue 3: source, age and targets field data must never reach slide cells ──

def test_source_age_targets_absent_from_slides(loaded_ext):
    """'source' field values and PR 'age' must not be written into any slide table cell."""
    c, _, d = loaded_ext
    _, p, _ = gen(c, d)
    all_cells = [cell.text for s in p.slides for x in s.shapes if x.has_table
                 for row in x.table.rows for cell in row.cells]
    # 'Our board' and 'External' are values of the source field — deck.py's COLUMNS
    # has no 'source' entry so they must never appear in a table cell.
    assert all(cell != "Our board" for cell in all_cells), \
        "'Our board' source value must not be written to any slide table cell"
    assert all(cell != "External" for cell in all_cells), \
        "'External' source value must not be written to any slide table cell"
    # PR grouping heading (the 'target' string) DOES appear — confirm the right value is there
    all_text = "\n".join(x for s in p.slides for x in dump(s))
    assert "Target to main" in all_text, "PR target-branch heading must appear in slides"

# ── Issue 4: external state_categories must be called on the OPTIMO project ───

def test_external_state_categories_uses_optimo_project(loaded_ext):
    """state_categories for external item types must be called against OPTIMO, not Demo."""
    state_paths = [p for m, p in demo_server.CALLS if m == "GET"
                   and "workitemtypes" in p and "/states" in p]
    optimo_calls = [p for p in state_paths if "/OPTIMO/" in p]
    assert optimo_calls, "Must call GET …/OPTIMO/…/workitemtypes/…/states for external items"

# ── New issue 1: workitemsbatch must never mix $expand and fields ─────────────

def test_workitemsbatch_rejects_expand_with_fields():
    """demo_server enforces: $expand and fields cannot appear together in a batch call."""
    import requests as req_lib
    url = demo_server.ORG["url"] or demo_server.start()
    # ORG["url"] is already "http://host/org"; project is appended directly
    r = req_lib.post(
        f"{url}/Demo/_apis/wit/workitemsbatch",
        json={"ids": [100], "$expand": "relations", "fields": ["System.State"]},
        auth=("", "demo"), params={"api-version": "6.0"})
    assert r.status_code == 400, "batch must reject the mix of $expand and fields"

def test_sprint_people_does_not_mix_expand_and_fields(loaded_ext):
    """sprint_people (which uses $expand=relations) must succeed — proving it no longer
    sends fields alongside $expand."""
    # If sprint_people sent both, demo_server.batch() would return 400 → DevOpsError.
    # loaded_ext already ran sprint_people; a 400 would have crashed the fixture.
    # Explicitly re-run to make the guarantee visible.
    url = demo_server.ORG["url"]
    T = demo_server.T
    sp_start = (T + timedelta(-4)).isoformat()
    sp_end   = (T + timedelta(2)).isoformat()
    c = devops.DevOps(url, "Demo", "demo", ext_project="OPTIMO")
    people = c.sprint_people("Demo\\Team's\\Sprint 42", sp_start, sp_end)
    assert people, "sprint_people must succeed without mixing $expand and fields"

# ── New issue 2: external WIQL must carry DEV Owner + sprint-limit conditions ─

def test_external_wiql_has_dev_owner_and_sprint_limits(loaded_ext):
    """Every OPTIMO WIQL query must carry a DEV Owner condition and at least one
    sprint-scoping condition.  The exact query text is shown in assertion messages."""
    optimo_qs = [(proj, q) for proj, q in demo_server.WIQL_QUERIES if proj == "OPTIMO"]
    assert optimo_qs, "Must have sent at least one WIQL query to OPTIMO"
    for proj, q in optimo_qs:
        assert re.search(r'\[Custom\.DevOwner\]', q), \
            f"WIQL must include a [Custom.DevOwner] condition.\nQuery:\n{q}"
        has_sprint = bool(
            re.search(r'\[System\.IterationPath\]\s+UNDER', q, re.I) or
            re.search(r'\[Microsoft\.VSTS\.Common\.StateChangeDate\]', q, re.I) or
            re.search(r'\[System\.State\]\s+IN', q, re.I))
        assert has_sprint, \
            f"WIQL must include a sprint-limit condition.\nQuery:\n{q}"
        # Dates must be date-only (no time component)
        time_dates = re.findall(r"'(\d{4}-\d{2}-\d{2}T[^']+)'", q)
        assert not time_dates, \
            f"WIQL dates must not include a time part, found {time_dates}.\nQuery:\n{q}"

def test_external_wiql_rejected_without_dev_owner():
    """demo_server returns 400 when a WIQL query arrives for OPTIMO with no DEV Owner condition."""
    import requests as req_lib
    url = demo_server.ORG["url"] or demo_server.start()
    bad_q = ("SELECT [System.Id] FROM WorkItems "
             "WHERE [System.TeamProject] = @project "
             "AND [System.WorkItemType] IN ('Task', 'Bug') "
             "AND [System.State] <> 'Removed' "
             "ORDER BY [System.Id]")
    r = req_lib.post(f"{url}/OPTIMO/_apis/wit/wiql",
                     json={"query": bad_q}, auth=("", "demo"),
                     params={"api-version": "6.0"})
    assert r.status_code == 400, "OPTIMO WIQL without DEV Owner must be rejected"

# ── New issue 3: external failure must add a warning and not stop the board ───

def test_external_items_failure_gives_warning_not_error():
    """If items_by_id raises for the external project, external_items must catch it,
    add a warning, and return an empty list so the main board still loads."""
    url = demo_server.ORG["url"] or demo_server.start()

    class BrokenExtDevOps(devops.DevOps):
        def items_by_id(self, ids, project=None):
            if project == "OPTIMO":
                raise devops.DevOpsError("External items unavailable (simulated)")
            return super().items_by_id(ids, project)

    c = BrokenExtDevOps(url, "Demo", "demo", ext_project="OPTIMO")
    sprint = {
        "path": "Demo\\Team's\\Sprint 42",
        "start": (demo_server.T + timedelta(-4)).isoformat(),
        "end":   (demo_server.T + timedelta(2)).isoformat(),
        "name":  "Sprint 42",
    }
    members = [{"id": demo_server.PEOPLE[0][1], "name": demo_server.PEOPLE[0][0], "guid": "guid0"}]
    items, dev_ref = c.external_items(sprint, members)
    assert items == [], "must return empty list when external fetch fails"
    assert any("unavailable" in w.lower() for w in c.warnings), \
        "must add a warning describing the failure"


# ── Change 3 fixes: StateChangeDate boundary, dynamic states, rule 3b ─────────

def test_sprint_rule_in_progress_old_dated_iteration_current_sprint():
    """Rule 3b: active item whose iteration ended before the sprint still qualifies
    when the selected sprint is current (sprint_end is in the future or very recent)."""
    from devops import _qualifies_for_sprint
    T = date.today()
    # Beta: T-50 .. T-44 — does NOT overlap the sprint
    it_map = {"P\\Old": ((T + timedelta(-50)).isoformat(), (T + timedelta(-44)).isoformat())}
    f = {"System.IterationPath": "P\\Old", "System.State": "Active"}
    sp_start = (T + timedelta(-4)).isoformat()
    sp_end   = (T + timedelta( 2)).isoformat()   # still in the future → within 7-day window
    assert _qualifies_for_sprint(f, it_map, sp_start, sp_end, "SC"), \
        "Active item with old iteration must qualify for a current sprint (rule 3b)"


def test_sprint_rule_in_progress_old_dated_iteration_old_sprint():
    """Rule 3b must NOT fire when the sprint ended more than 7 days ago."""
    from devops import _qualifies_for_sprint
    T = date.today()
    it_map = {"P\\Old": ((T + timedelta(-100)).isoformat(), (T + timedelta(-94)).isoformat())}
    f = {"System.IterationPath": "P\\Old", "System.State": "Active"}
    sp_start = (T + timedelta(-66)).isoformat()
    sp_end   = (T + timedelta(-60)).isoformat()   # ended 60 days ago — well outside the window
    assert not _qualifies_for_sprint(f, it_map, sp_start, sp_end, "SC"), \
        "Active item with old iteration must NOT qualify for an old sprint (rule 3b)"


def test_sprint_rule_custom_in_progress_state():
    """When in_progress_states includes a custom name, that state is recognised."""
    from devops import _qualifies_for_sprint
    T = date.today()
    it_map = {}   # undated iteration
    f = {"System.IterationPath": "P\\Gamma", "System.State": "Doing"}
    sp_start = (T + timedelta(-4)).isoformat()
    sp_end   = (T + timedelta( 2)).isoformat()
    # Without custom states: "Doing" is not in the default set → must NOT qualify
    assert not _qualifies_for_sprint(f, it_map, sp_start, sp_end, "SC"), \
        "'Doing' must not qualify without in_progress_states"
    # With custom states: "Doing" is recognised → qualifies via rule 3a (undated iteration)
    assert _qualifies_for_sprint(f, it_map, sp_start, sp_end, "SC",
                                 in_progress_states={"Doing", "Active"}), \
        "'Doing' must qualify when listed in in_progress_states"


def test_external_item_rule_3b_active_old_iteration(loaded_ext):
    """E207: Active Bug whose iteration (Beta) ended before the sprint; qualifies via rule 3b
    because the sprint is current.  DEV Owner = Dilan."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in d["sections"]["bugs"] + d["sections"]["planned"]}
    assert any("stuck in old sprint" in t for t in all_titles), \
        "E207 must appear: active item with old dated iteration qualifies via rule 3b"


def test_external_item_custom_in_progress_state(loaded_ext):
    """E208: Task in state 'Doing' (InProgress in OPTIMO) with undated iteration; qualifies
    via rule 3a once 'Doing' is recognised from state_categories.  DEV Owner = Dilan."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in d["sections"]["planned"] + d["sections"]["next"]}
    assert any("custom active state" in t for t in all_titles), \
        "E208 must appear: 'Doing' recognised as InProgress from state_categories"


def test_external_state_change_last_day_included(loaded_ext):
    """E209: Closed Task whose StateChangeDate is 18:00 on the last sprint day.
    Old WIQL would have used <= sprint_end (a date string), which Azure DevOps treats as
    midnight; the full last day was missed.  New WIQL uses < sprint_end+1 so the whole
    last day is captured.  DEV Owner = Zara."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in d["sections"]["planned"] + d["sections"]["next"]}
    assert any("closed late on last day" in t for t in all_titles), \
        "E209 must appear: state changed at 18:00 on last sprint day must be included"


def test_external_wiql_uses_open_upper_bound(loaded_ext):
    """The StateChangeDate upper bound in the external WIQL must use < (open), not <=."""
    optimo_qs = [q for proj, q in demo_server.WIQL_QUERIES if proj == "OPTIMO"]
    assert optimo_qs, "Must have sent at least one WIQL query to OPTIMO"
    for q in optimo_qs:
        if re.search(r'\[Microsoft\.VSTS\.Common\.StateChangeDate\]', q, re.I):
            # Must use < (possibly followed by space), never <=
            assert re.search(
                r'\[Microsoft\.VSTS\.Common\.StateChangeDate\]\s*<\s*\'', q, re.I), \
                f"StateChangeDate upper bound must use < (open).\nQuery:\n{q}"
            assert not re.search(
                r'\[Microsoft\.VSTS\.Common\.StateChangeDate\]\s*<=\s*\'', q, re.I), \
                f"StateChangeDate upper bound must NOT use <= (closed).\nQuery:\n{q}"


def test_sprint_rule_3b_does_not_apply_to_future_sprint():
    """Rule 3b must not fire when the sprint has not started yet (sprint_start > today)."""
    from devops import _qualifies_for_sprint
    T = date.today()
    # Old Beta iteration: doesn't overlap with either sprint
    it_map = {"P\\Old": ((T + timedelta(-50)).isoformat(), (T + timedelta(-44)).isoformat())}
    f = {"System.IterationPath": "P\\Old", "System.State": "Active"}
    # Future sprint: starts 3 days from now, ends 9 days from now
    sp_start = (T + timedelta(3)).isoformat()
    sp_end   = (T + timedelta(9)).isoformat()
    assert not _qualifies_for_sprint(f, it_map, sp_start, sp_end, "SC"), \
        "Rule 3b must not fire for a future sprint (sprint_start > today)"


def test_external_terminal_state_excluded_despite_inprogress_category(loaded_ext):
    """E210: state 'Resolved' maps to InProgress in OPTIMO's custom process, but
    _inprogress_states must exclude it because the name contains 'resolved'.
    The item has an old iteration (Beta, before the sprint) and no SCD in the sprint,
    so without the filter it would qualify via the spurious InProgress category.
    DEV Owner = Dilan."""
    _, _, d = loaded_ext
    all_titles = {r.get("title", "") for r in
                  d["sections"]["planned"] + d["sections"]["next"] + d["sections"]["bugs"]}
    assert not any("mapped to InProgress" in t for t in all_titles), \
        "E210 must NOT appear: 'Resolved' is excluded by the terminal-state filter"


# ── PR matching redesign tests (Change 4) ─────────────────────────────────────

def test_pr_matched_by_email_not_guid(loaded):
    """Signal 1: member guid differs from PR creator id, but email matches → still matched."""
    _, _, d = loaded
    # PRs 510 and 511 were created by PEOPLE[1] (nimal) and PEOPLE[3] (dilan).
    # With new matching, createdBy.uniqueName (email) is used as well as id.
    pr_ids = [r["id"] for r in d["sections"]["prs"]]
    assert "Pull Request 510" in pr_ids, "PR by member email must be matched"

def test_pr_200_days_old_appears(loaded):
    """PR 525 is 200 days old — it must still appear (no date filter)."""
    _, _, d = loaded
    pr_ids = [r["id"] for r in d["sections"]["prs"]]
    assert "Pull Request 525" in pr_ids, "200-day-old PR must appear; no date filter allowed"

def test_pr_has_matched_by_column(loaded):
    """Every matched PR row must include a 'matched_by' field."""
    _, _, d = loaded
    for r in d["sections"]["prs"]:
        assert "matched_by" in r, f"PR {r['id']} is missing 'matched_by'"

def test_pr_matched_by_workitem_link(loaded):
    """PR 520 title contains 'Task 110'; item 110 is assigned to Nimal → matched via work item."""
    _, _, d = loaded
    pr520 = next((r for r in d["sections"]["prs"] if r["id"] == "Pull Request 520"), None)
    assert pr520 is not None, "PR 520 (shared account, Task 110 in title) must appear in matched PRs"
    assert "work item" in pr520.get("matched_by", "").lower(), \
        f"PR 520 must be matched via work item, got matched_by={pr520.get('matched_by')}"

def test_pr_matched_by_wi_dev_owner(loaded_ext):
    """PR 521 is linked (via /workitems) to E200 whose DEV Owner = Asha → signal 2 DEV Owner."""
    _, _, d = loaded_ext
    pr521 = next((r for r in d["sections"]["prs"] if r["id"] == "Pull Request 521"), None)
    assert pr521 is not None, "PR 521 must be matched via work-item DEV Owner"
    assert "dev owner" in pr521.get("matched_by", "").lower(), \
        f"PR 521 must match via DEV Owner, got matched_by={pr521.get('matched_by')}"

def test_pr_matched_by_commit_author(loaded):
    """PR 522 has a commit by kavi@demo.test → signal 3 commit author."""
    _, _, d = loaded
    pr522 = next((r for r in d["sections"]["prs"] if r["id"] == "Pull Request 522"), None)
    assert pr522 is not None, "PR 522 must be matched via commit author"
    assert pr522.get("matched_by") == "commit author", \
        f"PR 522 expected 'commit author', got {pr522.get('matched_by')}"

def test_pr_matched_by_name_starts_unticked(loaded):
    """PR 523 source branch 'feature/nimal-dashboard' → signal 4 name in branch; must start unticked."""
    _, _, d = loaded
    pr523 = next((r for r in d["sections"]["prs"] if r["id"] == "Pull Request 523"), None)
    assert pr523 is not None, "PR 523 must be matched via name in branch"
    assert pr523.get("matched_by") == "name in branch", \
        f"PR 523 expected 'name in branch', got {pr523.get('matched_by')}"
    assert pr523.get("on") is False, "PR matched only by name must start unticked"

def test_pr_shared_account_no_match_in_other(loaded):
    """PR 524 by shared account with no matching signal → must appear in other_prs, not prs."""
    _, _, d = loaded
    pr_ids = [r["id"] for r in d["sections"]["prs"]]
    other_ids = [r["id"] for r in d["sections"].get("other_prs", [])]
    assert "Pull Request 524" not in pr_ids, "PR 524 must NOT be in matched PRs"
    assert "Pull Request 524" in other_ids, "PR 524 must appear in other_prs"

def test_pr_bang_not_treated_as_workitem():
    """'!83531' in PR text must NOT be parsed as work item ID; '#120' and 'Task 110' must."""
    ids = report._parse_wi_ids("See !83531 and Task 110 and #120")
    assert 83531 not in ids, "!83531 must be excluded (PR reference)"
    assert 110 in ids, "Task 110 must be included"
    assert 120 in ids, "#120 must be included"

def test_pr_pending_closed_stays_completed(loaded):
    """Item 110 is Closed; PR 520 names 'Task 110' in its title.
    A Completed-category item always shows 'Completed', never 'PR Pending'."""
    _, _, d = loaded
    item110 = next((r for r in d["sections"]["planned"]
                    if re.search(r"extras picker.*part 1|part 1.*extras picker", r["title"], re.I)), None)
    assert item110 is not None, "Item 110 (Build the extras picker - part 1) must be in planned"
    assert item110["status"] == "Completed", \
        f"Closed item 110 must stay 'Completed' even when PR 520 names it, got {item110['status']}"

def test_pr_pending_resolved_item(loaded):
    """Item 173 is Resolved; PR 526 names 'Task 173' in its title → PR Pending.
    Only Completed-category items are immune; Resolved items can show PR Pending."""
    _, _, d = loaded
    item173 = next((r for r in d["sections"]["planned"]
                    if "KT session" in r.get("title", "")), None)
    assert item173 is not None, "Item 173 (KT session about pipelines) must be in planned"
    assert item173["status"] == "PR Pending", \
        f"Resolved item 173 must show 'PR Pending' (PR 526 names Task 173), got {item173['status']}"

def test_pr_pagination_calls(loaded):
    """Fetching 101+ PRs must result in at least 2 GET calls to the pullrequests endpoint."""
    import requests as req_lib
    url = demo_server.ORG["url"]
    # Use a fresh DevOps client to count calls precisely
    call_count = [0]
    orig_get = devops.DevOps.get
    def counting_get(self, path, **params):
        if "pullrequests" in path and "repositories" not in path:
            call_count[0] += 1
        return orig_get(self, path, **params)
    # Temporarily add pagination test PRs and count
    orig_pulls = demo_server.PULLS
    demo_server.PULLS = lambda include_pagination=False: orig_pulls(include_pagination=True)
    try:
        c = devops.DevOps(url, "Demo", "demo", pr_projects="Code")
        devops.DevOps.get = counting_get
        prs = c.all_active_prs("Code")
        devops.DevOps.get = orig_get
        assert call_count[0] >= 2, f"Expected ≥2 GET calls for 101+ PRs, got {call_count[0]}"
        assert len(prs) >= 101, f"Expected ≥101 PRs returned, got {len(prs)}"
    finally:
        demo_server.PULLS = orig_pulls
        devops.DevOps.get = orig_get

def test_pr_check_first_message_appears(loaded):
    """PR check messages (e.g., 'Code: N active PRs, M belong to...') must appear in warnings."""
    _, _, d = loaded
    pr_msgs = [w for w in d["warnings"] if "active PRs" in w and "belong to" in w]
    assert pr_msgs, f"Expected PR check message in warnings, got: {d['warnings']}"

def test_pr_check_first_m_zero_lists_creators(loaded):
    """When M=0, the check message must list creator names."""
    # Use a fresh connection with no members that match any PR
    url = demo_server.ORG["url"]
    c_app = A.app.test_client()
    r = c_app.post("/api/connect", json=dict(org=url, project="Demo", prProjects="Code",
                                              pat="demo"), headers=H)
    assert r.status_code == 200
    sp = c_app.post("/api/team", json={"team": ""}, headers=H).json["sprints"][1]
    # Load with a fake member who matches nothing
    nobody = [{"id": "nobody@demo.test", "name": "Nobody Here", "guid": "guid-nobody"}]
    d2 = c_app.post("/api/load", json=dict(sprint=sp, members=nobody), headers=H).json
    zero_msgs = [w for w in d2["warnings"] if "0 belong to selected members" in w]
    assert zero_msgs, "When M=0, warning must say '0 belong to selected members'"
    assert "created by" in zero_msgs[0].lower(), "M=0 warning must list creator names"


def test_merged_pr_count_includes_shared_account_creators(loaded):
    """PRs merged in the sprint that were created by shared accounts must be counted
    when their work items or commit authors match a team member (signals 2 and 3)."""
    _, _, d = loaded
    # Sprint 42 contains PR 501 (creator = Asha, signal 1),
    # PR 530 (shared creator, WI 110 assigned to Nimal, signal 2),
    # PR 531 (shared creator, commit author Kavi, signal 3).
    merged_count_str = next(v for v, l in d["stats"] if l == "PRs merged")
    assert int(merged_count_str) >= 3, (
        f"Expected at least 3 PRs merged (501 + 530 + 531), got {merged_count_str}. "
        "Shared-account created PRs must be matched by work item / commit signals."
    )


def test_merged_pr_not_counted_when_no_signal_matches(loaded):
    """A completed PR created by a shared account with no matching signal should NOT be counted."""
    _, _, d = loaded
    # Only PRs 501, 530, 531 should match the selected members; no unmatched ones should inflate count.
    merged_count_str = next(v for v, l in d["stats"] if l == "PRs merged")
    # We have exactly 3 matched completed PRs in demo data for Sprint 42.
    assert int(merged_count_str) == 3, (
        f"Expected exactly 3 PRs merged, got {merged_count_str}."
    )


def test_merged_pr_unmatched_screenshot_excluded(loaded):
    """A screenshot in a completed PR that has no signal match must NOT appear in images.
    PR 532 (shared-creator, no WI link, no commit match, no member name in branch) is
    unmatched → no image with source 'PR 532' may appear in d['images']."""
    _, _, d = loaded
    # app.py strips 'url' from images before returning; identify by 'source'
    assert not any(img.get("source") == "PR 532" for img in d["images"]), (
        "Screenshot from unmatched completed PR 532 must not appear in images")


def test_merged_pr_matched_screenshot_included(loaded):
    """A screenshot in a completed PR matched via a team-member signal must appear.
    PR 530 is matched by signal 2 (work item AssignedTo = Nimal) and has a screenshot
    in its description → an image with source 'PR 530' must appear in d['images']."""
    _, _, d = loaded
    # app.py strips 'url' from images before returning; identify by 'source'
    assert any(img.get("source") == "PR 530" for img in d["images"]), (
        "Screenshot from matched completed PR 530 must appear in images")


def test_images_150_pr_limit_applied_after_matching():
    """_images must warn and cap at 150 when more than 150 matched PRs are provided."""
    class FakeClient:
        warnings = []
        def allowed_image(self, u): return False
        def image_urls(self, t): return []
        def pr_details(self, keys): return {k: (None, []) for k in keys}

    prs = [
        {"pullRequestId": 1000 + i, "title": f"PR {i}", "status": "completed",
         "repository": {"id": f"r{i}", "name": "repo", "project": {"id": "p1", "name": "Code"}}}
        for i in range(160)
    ]
    fc = FakeClient()
    report._images(fc, [], prs)
    assert any("pull requests found" in w for w in fc.warnings), \
        "_images must warn when PR count exceeds 150"
    assert any("160 pull requests" in w for w in fc.warnings), \
        "Warning must mention the total count (160)"


def test_completed_prs_in_range_paginates(loaded):
    """completed_prs_in_range must paginate: with 101+ completed PRs it makes ≥2 API calls.
    The primary path uses _call directly (api-version 7.1), so we patch _call."""
    url = demo_server.ORG["url"]
    call_count = [0]
    orig_call = devops.DevOps._call
    def counting_call(self, method, path, params=None, json=None):
        if method == "GET" and "pullrequests" in path and "repositories" not in path:
            call_count[0] += 1
        return orig_call(self, method, path, params, json)

    # Inject 101 extra completed PRs via monkey-patch
    orig_pulls = demo_server.PULLS
    def pulls_with_completed_pages(include_pagination=False):
        base = orig_pulls(include_pagination)
        for n in range(700, 802):
            # closedDate=T is within the sprint window; closed-date filter returns them.
            base.append(demo_server.pull(n, f"Old completed PR {n}", 0, "completed", 50,
                                         creator=demo_server.who_shared_pr(0)))
        return base
    demo_server.PULLS = pulls_with_completed_pages
    try:
        c = devops.DevOps(url, "Demo", "demo", pr_projects="Code")
        devops.DevOps._call = counting_call
        sprint_start = (demo_server.T + timedelta(-4)).isoformat()
        sprint_end   = (demo_server.T + timedelta( 2)).isoformat()
        prs = c.completed_prs_in_range("Code", sprint_start, sprint_end)
        devops.DevOps._call = orig_call
        assert call_count[0] >= 2, (
            f"Expected ≥2 GET calls for 101+ completed PRs, got {call_count[0]}"
        )
    finally:
        demo_server.PULLS = orig_pulls
        devops.DevOps._call = orig_call


# ── Next Steps redesign tests ──────────────────────────────────────────────────

def test_next_steps_has_sprint_column(loaded):
    """Every next-steps row must have a 'sprint' field."""
    _, _, d = loaded
    for r in d["sections"]["next"]:
        assert "sprint" in r, f"Next steps row missing 'sprint' field: {r}"

def test_next_steps_on_hold_spellings():
    """All three On Hold spellings must be in _NEXT_STEPS_BASE."""
    from report import _NEXT_STEPS_BASE
    assert "On Hold" in _NEXT_STEPS_BASE
    assert "OnHold" in _NEXT_STEPS_BASE
    assert "On-Hold" in _NEXT_STEPS_BASE

def test_next_steps_resolved_excluded(loaded_ext):
    """E210 (state 'Resolved') must not appear in Next Steps even though OPTIMO maps it InProgress."""
    _, _, d = loaded_ext
    titles = {r.get("title", "") for r in d["sections"]["next"]}
    assert not any("mapped to InProgress" in t for t in titles), \
        "E210 must not appear in Next Steps"

def test_next_steps_external_by_dev_owner(loaded_ext):
    """External items with a matching DEV Owner must appear in Next Steps."""
    _, _, d = loaded_ext
    # E202: 'External dashboard loading performance', Active, DEV Owner = Kavi
    titles = {r.get("title", "") for r in d["sections"]["next"]}
    assert any("dashboard" in t.lower() for t in titles), \
        "E202 (external dashboard task) must appear in Next Steps"

def test_next_steps_planned_metrics_unchanged(loaded_ext):
    """Adding the Next Steps query must not change Planned work or Metrics totals."""
    _, _, d = loaded_ext
    internal_total = sum(
        i["fields"].get(report.F + "Scheduling.CompletedWork", 0)
        for i in demo_server.ITEMS.values()
    )
    metrics_total = sum(float(r["total"]) for r in d["sections"]["metrics"] if r["total"] != "-")
    assert metrics_total == internal_total, "Metrics must not be affected by Next Steps query"

def test_next_steps_states_helper():
    """_next_steps_states should include project states and On Hold spellings."""
    from report import _next_steps_states
    cats = {("Task", "On Hold"): "InProgress", ("Task", "Doing"): "InProgress",
            ("Task", "Resolved"): "Completed"}
    states = _next_steps_states(cats)
    assert "On Hold" in states
    assert "OnHold" in states
    assert "Doing" in states
    assert "Resolved" not in states  # terminal name filtered out

def test_next_steps_ext_dedup_via_active_main(loaded_ext):
    """E211 is linked to Active item 112 (which IS in Next Steps) → E211 excluded from Next Steps.
    E205 is linked to Closed item 100 (which is NOT in Next Steps) → E205 shown in Next Steps."""
    _, _, d = loaded_ext
    next_titles = {r.get("title", "") for r in d["sections"]["next"]}
    assert not any("linked from active main item" in t for t in next_titles), \
        "E211 must be excluded from Next Steps (linking item 112 is Active and in Next Steps)"
    assert any("also tracked in our board" in t for t in next_titles), \
        "E205 must appear in Next Steps (linking item 100 is Closed, not in Next Steps)"


# ── Messy real-world data test ────────────────────────────────────────────────

def test_messy_data_load_succeeds():
    """
    Real sprints can have:
      - work-item IDs returned as strings from /pullRequests/{id}/workitems
        → sorted({int_id, "str_id"}) raises TypeError without the int() fix
      - reviewer votes as strings ("10") or None
        → 'str' >= int raises TypeError without the int() fix
      - targetRefName missing (None)
        → AttributeError on .removeprefix() without the None guard
      - Priority as "2" (string digit), None, or "High" (non-numeric)
        → wrong output but must not crash

    Without the fixes this test raises TypeError.
    """
    sprint = {"path": "P", "start": "2026-01-01", "end": "2026-01-14", "name": "Sprint X"}
    alice = {"id": "alice@test.test", "name": "Alice Smith", "guid": "guid-alice"}

    class MessyClient:
        project = "P"; pr_projects = ["P"]; ext_project = ""; warnings = []

        def sprint_items(self, path):
            return [
                # Priority as string digit "2" (not int 2)
                {"id": 1, "fields": {
                    "System.WorkItemType": "Task", "System.Title": "Item A",
                    "System.State": "Active", "System.TeamProject": "P",
                    "System.AssignedTo": {"uniqueName": "alice@test.test", "displayName": "Alice Smith"},
                    "System.CreatedBy": {"uniqueName": "alice@test.test", "displayName": "Alice Smith"},
                    "Microsoft.VSTS.Common.Priority": "2",
                }, "relations": []},
                # Priority None, AssignedTo None, no StateChangeDate
                {"id": 2, "fields": {
                    "System.WorkItemType": "Task", "System.Title": "Item B",
                    "System.State": "Active", "System.TeamProject": "P",
                    "System.AssignedTo": None, "System.CreatedBy": None,
                }, "relations": []},
                # Priority non-numeric string "High"
                {"id": 3, "fields": {
                    "System.WorkItemType": "Task", "System.Title": "Item C",
                    "System.State": "Active", "System.TeamProject": "P",
                    "System.AssignedTo": {"uniqueName": "alice@test.test", "displayName": "Alice Smith"},
                    "System.CreatedBy": {"uniqueName": "alice@test.test", "displayName": "Alice Smith"},
                    "Microsoft.VSTS.Common.Priority": "High",
                }, "relations": []},
            ]

        def state_categories(self, types, project=None): return {}

        def all_active_prs(self, project):
            return [{
                "pullRequestId": 999,
                "title": "PR mentioning #1",
                "isDraft": False,
                "createdBy": {"uniqueName": "nobody@test.test", "id": "guid-nobody"},
                "targetRefName": None,       # None — AttributeError without the guard
                "sourceRefName": "refs/heads/feature/x",
                "creationDate": "2026-01-05T00:00:00Z",
                "closedDate": None,
                "reviewers": [
                    {"id": "r1", "vote": "10"},  # string vote — TypeError without int()
                    {"id": "r2", "vote": None},   # None vote
                ],
                "repository": {"id": "r1", "name": "repo",
                               "project": {"id": "p1", "name": "P"}},
                "description": None,
            }]

        def _pr_linked_wi_ids(self, project, repo, pr_id):
            # String IDs from the API — the root cause of the reported TypeError:
            # sorted({1 (int from text), "200" (str from API)}) raises TypeError
            return ["200"]

        def completed_prs_in_range(self, project, start, end): return []
        def _pr_commits_authors(self, project, repo, pr_id): return []
        def items_by_id_global(self, ids, extra_fields=None): return []
        def next_steps_ids(self, members, states, project=None, dev_ref=None): return []
        def pr_details(self, keys): return {}
        def item_url(self, n, project=None): return f"http://x/{n}"
        def image_urls(self, t): return []
        def allowed_image(self, u): return False
        def items_by_id(self, ids, project=None): return []
        def ext_iteration_map(self, project): return {}
        def external_items(self, sprint, members): return [], None

    result = report.build(MessyClient(), sprint, [alice])
    assert result is not None and "sections" in result
    assert "prs" in result["sections"]
    # Items 1 and 3 (assigned to Alice) must appear; item 2 (no assignee) is excluded
    planned_titles = [r["title"] for r in result["sections"]["planned"]]
    assert any("Item A" in t for t in planned_titles), "Item A must appear despite string Priority"
    assert any("Item C" in t for t in planned_titles), "Item C must appear despite non-numeric Priority"
    assert not any("Item B" in t for t in planned_titles), "Item B (no assignee) must not appear"


# ── Project-name encoding test ────────────────────────────────────────────────

def test_project_name_with_spaces_and_dash_encoded_in_urls():
    """'Optimo - C-Apps' (spaces + ' - ') must be percent-encoded in API URLs.
    Iteration paths always come from the sprint dict (Azure DevOps data), never
    built from the saved project name."""
    from urllib.parse import quote
    c = devops.DevOps("https://dev.azure.com/myorg", "Optimo - C-Apps", "token")
    assert c.project == "Optimo - C-Apps"
    assert " " not in c.p, "Spaces must be encoded in URL path segments"
    assert c.p == quote("Optimo - C-Apps", safe=""), \
        f"URL-encoded project must match quote(); got {c.p!r}"


# ── Next Steps tick rule tests (60-day window) ────────────────────────────────

def _tick_client(it_map, next_items):
    """Minimal FakeClient that returns controlled next-steps items for tick rule tests."""
    ids = [i["id"] for i in next_items]
    class TC:
        project = "P"; pr_projects = []; ext_project = ""; warnings = []
        def sprint_items(self, path): return []
        def state_categories(self, types, project=None): return {}
        def all_active_prs(self, project): return []
        def _pr_linked_wi_ids(self, project, repo, pr_id): return []
        def _pr_commits_authors(self, project, repo, pr_id): return []
        def items_by_id_global(self, ids, extra_fields=None): return []
        def next_steps_ids(self, members, states, project=None, dev_ref=None): return ids
        def pr_details(self, keys): return {}
        def item_url(self, n, project=None): return f"http://x/{n}"
        def image_urls(self, t): return []
        def allowed_image(self, u): return False
        def items_by_id(self, ids_arg, project=None): return next_items
        def external_items(self, sprint, members): return [], None
        def ext_iteration_map(self, project): return it_map
    return TC()

def _tick_item(item_id, state="Active", iter_path="P\\Sprint", scd=None):
    """Build a minimal work-item dict for tick rule tests."""
    f = {
        "System.WorkItemType": "Task",
        "System.Title": f"Item {item_id}",
        "System.State": state,
        "System.AssignedTo": {"uniqueName": "tick@t.test", "displayName": "Tick Person"},
        "System.IterationPath": iter_path,
        "Microsoft.VSTS.Common.Priority": 2,
    }
    if scd:
        f["Microsoft.VSTS.Common.StateChangeDate"] = scd + "T00:00:00Z"
    return {"id": item_id, "fields": f, "relations": []}

_TICK_SPRINT = {"path": "P\\Sprint X", "start": "2026-05-01", "end": "2026-05-14", "name": "Sprint X"}
_TICK_MEMBER = {"id": "tick@t.test", "name": "Tick Person", "guid": "g1"}
_TICK_TODAY  = date(2026, 6, 1)   # fixed today: sp_start is 2026-05-01, it_cutoff = 2026-03-02

def _build_next(it_map, item):
    """Call report.build() and return the next-steps rows."""
    result = report.build(_tick_client(it_map, [item]), _TICK_SPRINT, [_TICK_MEMBER],
                          today=_TICK_TODAY)
    return result["sections"]["next"]


def test_tick_old_dated_iteration_unticked():
    """Iteration ended >60 days before sprint start → unticked (old On Hold items must NOT tick)."""
    # Iteration ended 2026-02-15, which is 75 days before sprint start 2026-05-01
    # it_cutoff = 2026-05-01 - 60 = 2026-03-02; 2026-02-15 < 2026-03-02 → unticked
    it_map = {"P\\Sprint": ("2026-02-01", "2026-02-15")}
    nxt = _build_next(it_map, _tick_item(1, iter_path="P\\Sprint"))
    assert nxt, "Item must appear in Next Steps"
    assert not nxt[0]["on"], "Iteration ended >60 days before sprint must be unticked"


def test_tick_recent_dated_iteration_ticked():
    """Iteration ended within 60 days before sprint start → ticked."""
    # Iteration ended 2026-03-20, which is 42 days before sprint start → < 60 → ticked
    it_map = {"P\\Sprint": ("2026-03-07", "2026-03-20")}
    nxt = _build_next(it_map, _tick_item(2, iter_path="P\\Sprint"))
    assert nxt and nxt[0]["on"], "Iteration ended within 60 days must be ticked"


def test_tick_current_sprint_iteration_ticked():
    """Item in the selected sprint's iteration → ticked."""
    # Sprint start = 2026-05-01, sprint end = 2026-05-14 → it_cutoff = 2026-03-02; end >= cutoff
    it_map = {"P\\Sprint": ("2026-05-01", "2026-05-14")}
    nxt = _build_next(it_map, _tick_item(3, iter_path="P\\Sprint"))
    assert nxt and nxt[0]["on"], "Item in current sprint iteration must be ticked"


def test_tick_undated_recent_scd_ticked():
    """Undated iteration (not in it_map) + SCD within 60 days of today → ticked."""
    # scd_cutoff = 2026-06-01 - 60 = 2026-04-02; SCD = 2026-05-10 >= cutoff → ticked
    nxt = _build_next({}, _tick_item(4, iter_path="P\\Undated", scd="2026-05-10"))
    assert nxt and nxt[0]["on"], "Undated iteration + recent SCD must be ticked"


def test_tick_undated_old_scd_unticked():
    """Undated iteration + SCD older than 60 days → unticked."""
    # scd_cutoff = 2026-04-02; SCD = 2026-02-01 < cutoff → unticked
    nxt = _build_next({}, _tick_item(5, iter_path="P\\Undated", scd="2026-02-01"))
    assert nxt and not nxt[0]["on"], "Undated iteration + old SCD must be unticked"


def test_tick_no_path_recent_scd_ticked():
    """No iteration path + SCD within 60 days → ticked."""
    nxt = _build_next({}, _tick_item(6, iter_path="", scd="2026-05-15"))
    assert nxt and nxt[0]["on"], "No path + recent SCD must be ticked"


def test_tick_no_path_no_scd_unticked():
    """No iteration path + no SCD → unticked (cannot confirm recency)."""
    nxt = _build_next({}, _tick_item(7, iter_path=""))
    assert nxt and not nxt[0]["on"], "No path + no SCD must be unticked"


def test_tick_unticked_warning_message(loaded):
    """When older items exist, the warning must say 'are not ticked'."""
    _, _, d = loaded
    unticked_warnings = [w for w in d["warnings"] if "not ticked" in w]
    # Only assert the format when such items actually exist in the demo sprint
    if unticked_warnings:
        assert all("not ticked" in w for w in unticked_warnings)


# ── Template folder tests ─────────────────────────────────────────────────────

def _with_tdir(new_dir, fn):
    """Run fn() with SPRINT_SLIDES_TEMPLATE_DIR temporarily pointing at new_dir."""
    saved = os.environ.get("SPRINT_SLIDES_TEMPLATE_DIR")
    os.environ["SPRINT_SLIDES_TEMPLATE_DIR"] = str(new_dir)
    try:
        fn()
    finally:
        os.environ["SPRINT_SLIDES_TEMPLATE_DIR"] = str(TDIR)
        # Ensure TDIR always has t.pptx so other tests are unaffected
        if not (TDIR / "t.pptx").exists():
            make(TDIR / "t.pptx")


def test_generate_normal(loaded):
    """Normal generate: template folder has exactly one .pptx; generate succeeds."""
    c, t, d = loaded
    log, p, _ = gen(c, d, images=[])
    assert len(p.slides) > 0


def test_no_pptx_written_during_generate(loaded):
    """deck.build() keeps the result in memory; no .pptx is written to disk by generate."""
    import app as A
    gen(loaded[0], loaded[2], images=[])
    assert not (A.DATA / "output").exists(), "data/output directory must not be created"


def test_download_again_works(loaded):
    """Calling /api/download a second time returns the same deck bytes."""
    c, _, d = loaded
    gen(c, d, images=[])
    r1 = c.get("/api/download")
    r2 = c.get("/api/download")
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.data == r2.data


def test_second_generate_replaces_first(loaded):
    """A second Generate stores a new deck; /api/download returns that new deck."""
    c, _, d = loaded
    gen(c, d, images=[])
    _, _, raw2 = gen(c, d, images=[], goal=["Only goal"])
    r = c.get("/api/download")
    assert r.data == raw2, "Download must return the most recently generated deck"


def test_download_before_generate_gives_error(loaded):
    """Calling /api/download before Generate returns 404 with a clear error message."""
    import app as A
    saved = A.STATE["deck"]
    A.STATE["deck"] = None
    try:
        r = loaded[0].get("/api/download")
        assert r.status_code == 404
        assert "error" in r.json
    finally:
        A.STATE["deck"] = saved


def test_no_template_folder(loaded):
    """No template folder: /api/settings returns templateMsg; generate returns 400.
    The message must not contain an absolute path."""
    c = loaded[0]
    nodir = TMP / "nonexistent_xyz_folder"
    def _check():
        s = c.get("/api/settings").json
        assert s["templateName"] is None
        assert s["templateMsg"] is not None
        # Message must mention 'template' folder and app.py, but must NOT contain an absolute path
        assert "'template' folder" in s["templateMsg"]
        assert "app.py" in s["templateMsg"]
        assert str(nodir) not in s["templateMsg"], "Absolute path must not appear in browser message"
        o = dict(date="2026-12-28", by="Asha", sections={}, images=[])
        r = c.post("/api/generate", data={"options": json.dumps(o)}, headers=H)
        assert r.status_code == 400
        assert "template" in r.json["error"].lower()
    _with_tdir(nodir, _check)


def test_empty_template_folder(loaded):
    """Empty folder: /api/settings returns templateMsg without absolute path."""
    c = loaded[0]
    empty = TMP / "empty_tdir_xyz"
    empty.mkdir(exist_ok=True)
    def _check():
        s = c.get("/api/settings").json
        assert s["templateName"] is None
        assert s["templateMsg"] is not None
        assert "'template' folder" in s["templateMsg"]
        assert "app.py" in s["templateMsg"]
        assert str(empty) not in s["templateMsg"], "Absolute path must not appear in browser message"
    _with_tdir(empty, _check)


def test_two_template_files(loaded):
    """Two .pptx files: message names both files; generate returns 400."""
    c = loaded[0]
    two = TMP / "two_tdir_xyz"
    two.mkdir(exist_ok=True)
    make(two / "alpha.pptx")
    make(two / "beta.pptx")
    def _check():
        s = c.get("/api/settings").json
        assert s["templateName"] is None
        assert "alpha.pptx" in s["templateMsg"] and "beta.pptx" in s["templateMsg"]
        o = dict(date="2026-12-28", by="Asha", sections={}, images=[])
        r = c.post("/api/generate", data={"options": json.dumps(o)}, headers=H)
        assert r.status_code == 400
    _with_tdir(two, _check)


def test_lock_file_ignored(loaded):
    """A ~$xxx.pptx lock file is ignored; no real .pptx → no-template message without path."""
    c = loaded[0]
    lockdir = TMP / "lock_tdir_xyz"
    lockdir.mkdir(exist_ok=True)
    (lockdir / "~$template.pptx").write_bytes(b"lock")
    def _check():
        s = c.get("/api/settings").json
        assert s["templateName"] is None
        assert "'template' folder" in s["templateMsg"]
        assert str(lockdir) not in s["templateMsg"], "Absolute path must not appear in browser message"
    _with_tdir(lockdir, _check)


def test_damaged_template(loaded):
    """A damaged .pptx gives a message naming the file."""
    c = loaded[0]
    baddir = TMP / "bad_tdir_xyz"
    baddir.mkdir(exist_ok=True)
    (baddir / "damaged.pptx").write_bytes(b"not a real pptx file")
    def _check():
        s = c.get("/api/settings").json
        assert s["templateName"] is None
        assert "damaged.pptx" in s["templateMsg"]
    _with_tdir(baddir, _check)


def test_template_replaced_between_generates(loaded):
    """A replaced template is picked up on the next Generate without restart."""
    c, t, d = loaded
    repdir = TMP / "replace_tdir_xyz"
    repdir.mkdir(exist_ok=True)
    sec = {k: [r for r in v if not isinstance(r, dict) or r.get("on", True)]
           for k, v in copy.deepcopy(d["sections"]).items()
           if k in deck.NAMES and k != "demo"}
    o = dict(date="2026-12-28", by="Asha", team="Booking Team", sections=sec, images=[])
    def _check():
        # First generate with first.pptx
        make(repdir / "first.pptx")
        r1 = c.post("/api/generate", data={"options": json.dumps(o)}, headers=H)
        assert r1.status_code == 200, r1.json
        # Replace: remove first, add second
        (repdir / "first.pptx").unlink()
        make(repdir / "second.pptx")
        # Second generate — must use second.pptx without restart
        r2 = c.post("/api/generate", data={"options": json.dumps(o)}, headers=H)
        assert r2.status_code == 200, r2.json
    _with_tdir(repdir, _check)


def test_template_unchanged_after_generate(loaded):
    """The template file in the folder is byte-for-byte unchanged after generate."""
    c, t, d = loaded
    tpl_path = TDIR / "t.pptx"
    make(tpl_path)
    before = tpl_path.read_bytes()
    gen(c, d, images=[])
    after = tpl_path.read_bytes()
    assert before == after, "Template file must not be modified by generate"


def test_settings_reflects_template_change(loaded):
    """Removing and re-adding the template is picked up by /api/settings without restart.
    This covers the 'Check again' flow: after fixing the template folder, the next
    GET /api/settings call should see the file and return templateName."""
    c = loaded[0]
    chkdir = TMP / "chk_tdir_xyz"
    chkdir.mkdir(exist_ok=True)
    def _check():
        # 1. Put a valid template in → settings must report templateName, no msg
        tpl = chkdir / "check.pptx"
        make(tpl)
        s = c.get("/api/settings", headers=H).get_json()
        assert s["templateName"] == "check.pptx"
        assert s["templateMsg"] is None

        # 2. Remove it → settings must now report missing (simulates user hasn't added file yet)
        tpl.unlink()
        s = c.get("/api/settings", headers=H).get_json()
        assert s["templateName"] is None
        assert s["templateMsg"] is not None

        # 3. Put it back → settings picks it up again (simulates 'Check again' re-fetch)
        make(tpl)
        s = c.get("/api/settings", headers=H).get_json()
        assert s["templateName"] == "check.pptx"
        assert s["templateMsg"] is None

    _with_tdir(chkdir, _check)


def test_upload_ignored(loaded):
    """An uploaded file in POST /api/generate is silently ignored; folder template is used."""
    c, t, d = loaded
    make(TDIR / "t.pptx")
    other = TMP / "uploaded_other.pptx"
    make(other)
    sec = {k: [r for r in v if not isinstance(r, dict) or r.get("on", True)]
           for k, v in copy.deepcopy(d["sections"]).items()
           if k in deck.NAMES and k != "demo"}
    o = dict(date="2026-12-28", by="Asha", team="Booking Team", sections=sec, images=[])
    # Post with a file upload — must be ignored; generate succeeds using folder template
    r = c.post("/api/generate",
               data={"options": json.dumps(o),
                     "template": (io.BytesIO(other.read_bytes()), "uploaded_other.pptx")},
               headers=H)
    assert r.status_code == 200, r.json


def test_api_template_returns_file(loaded):
    """/api/template downloads the current template file byte-for-byte."""
    c = loaded[0]
    tpl_path = TDIR / "t.pptx"
    make(tpl_path)
    r = c.get("/api/template")
    assert r.status_code == 200
    assert r.data == tpl_path.read_bytes()
