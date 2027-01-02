"""Sprint Slides - local web app. Run it, then open http://127.0.0.1:5077"""
import io
import json
import os
import re
import sys
import threading
import webbrowser
from pathlib import Path

try:
    import truststore
    truststore.inject_into_ssl()        # use the Windows certificate store (company proxies / on-prem)
except ImportError:
    pass
from flask import Flask, jsonify, request, send_file
from PIL import Image

import deck
import goals as goals_mod
import report
from devops import DevOps, DevOpsError

HERE = Path(__file__).parent
DATA = Path(os.environ.get("SPRINT_SLIDES_DATA", HERE / "data"))
SETTINGS = DATA / "settings.json"
PORT = int(os.environ.get("PORT", 5077))
app = Flask(__name__, static_folder=str(HERE / "static"))
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
STATE = {"client": None, "report": None, "cache": {}, "deck": None}


def _template_dir():
    """Return the template directory. Re-evaluated on every call so env-var changes take effect."""
    return Path(os.environ.get("SPRINT_SLIDES_TEMPLATE_DIR", HERE / "template"))


_NO_TEMPLATE = "Put your PowerPoint template (.pptx) in the 'template' folder next to app.py."


def _find_template():
    """Return (path, message).  Exactly one of the two values is None.
    Never writes to, renames, or deletes anything in the template folder.
    Messages shown in the browser contain no absolute paths; full paths go to the console only.
    """
    d = _template_dir()
    if not d.exists() or not d.is_dir():
        print(f"[Sprint Slides] Template folder not found: {d}", flush=True)
        return None, _NO_TEMPLATE
    files = [f for f in sorted(d.iterdir())
             if f.suffix.lower() == ".pptx" and not f.name.startswith("~$")]
    if not files:
        print(f"[Sprint Slides] No template in: {d}", flush=True)
        return None, _NO_TEMPLATE
    if len(files) > 1:
        names = ", ".join(f.name for f in files)
        print(f"[Sprint Slides] Multiple templates in {d}: {names}", flush=True)
        return None, (f"Multiple templates found: {names}. "
                      "Put only one .pptx file in the 'template' folder next to app.py.")
    path = files[0]
    try:
        deck.Presentation(str(path))
    except Exception:
        print(f"[Sprint Slides] Cannot read template: {path}", flush=True)
        return None, (f"Template \"{path.name}\" could not be read. "
                      "If Windows blocks access, close it in PowerPoint.")
    return path, None


@app.before_request
def only_this_computer():
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        return jsonify(error="Local use only."), 403
    if request.method == "POST" and request.headers.get("X-Sprint-Slides") != "1":
        return jsonify(error="Bad request."), 403     # stops other websites posting here


@app.errorhandler(DevOpsError)
@app.errorhandler(ValueError)
def shown(e):
    return jsonify(error=str(e)), 400


@app.errorhandler(500)
def unexpected(e):
    return jsonify(error=f"Unexpected error: {getattr(e, 'original_exception', e)!r}. Details are in the console window."), 500


@app.get("/")
def home():
    return send_file(HERE / "static" / "index.html")


@app.get("/api/settings")
def settings():
    s = json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}
    if os.environ.get("SPRINT_SLIDES_ORG"):
        s.update(org=os.environ["SPRINT_SLIDES_ORG"], project="Demo", prProjects="Code", extProject="OPTIMO")
    tpl_path, tpl_msg = _find_template()
    return jsonify(**s, demo=bool(os.environ.get("SPRINT_SLIDES_ORG")),
                   templateName=tpl_path.name if tpl_path else None,
                   templateMsg=tpl_msg,
                   hasToken=bool(os.environ.get("AZDO_PAT")))


def save(**kw):
    DATA.mkdir(exist_ok=True)
    s = json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}
    SETTINGS.write_text(json.dumps({**s, **kw}, indent=2), "utf-8")   # the token is never written


def client():
    if not STATE["client"]:
        raise DevOpsError("Connect to Azure DevOps first.")
    return STATE["client"]


@app.post("/api/connect")
def connect():
    b = request.json
    c = DevOps(b["org"], b["project"], b.get("pat") or os.environ.get("AZDO_PAT", ""),
               b.get("prProjects", ""), b.get("extProject", ""))
    teams = c.teams()
    c.check_pr_projects()
    STATE.update(client=c, report=None, cache={})
    save(org=c.org, project=c.project, prProjects=", ".join(c.pr_projects),
         extProject=c.ext_project)
    return jsonify(teams=teams)


@app.post("/api/team")
def team():
    t = request.json["team"]
    out = {"sprints": client().sprints(), "members": client().members(t) if t else client().everyone()}
    save(team=t)
    return jsonify(out)


@app.post("/api/people")
def people():
    b = request.json
    sprint = b.get("sprint")  # optional; enables external item counting when provided
    start = (sprint or {}).get("start")
    end = (sprint or {}).get("end")
    return jsonify(people=client().sprint_people(b["path"], start, end))


@app.post("/api/load")
def load():
    b = request.json
    if not b.get("members"):
        raise ValueError("Select at least one team member.")
    c = client()
    c.warnings = []
    count_ext = bool(b.get("countExtHours", False))
    r = report.build(c, b["sprint"], b["members"], count_ext_hours=count_ext)
    STATE.update(report=r, cache={}, deck=None)
    save(members=[m["id"] for m in b["members"]])
    # Replace raw goal titles with summarised goals; include sources for immediate display
    ticked = [row for row in r["sections"]["planned"] if row.get("on") is not False]
    if ticked:
        goal_data, goal_uncovered = goals_mod.summarise_goals(ticked)
        r["sections"]["goal"] = [g["goal"] for g in goal_data]
        r["goalSources"] = goal_data
        r["goalUncovered"] = goal_uncovered
    else:
        r["goalSources"] = []
        r["goalUncovered"] = 0
    return jsonify({**r, "images": [{k: v for k, v in i.items() if k != "url"} for i in r["images"]]})


@app.post("/api/goals")
def api_goals():
    """Accept ticked planned rows and return a goal summary."""
    b = request.json
    rows = b.get("rows", [])
    limit = int(b.get("limit", 6))
    try:
        result, uncovered = goals_mod.summarise_goals(rows, limit)
    except Exception:
        return jsonify(goals=[], uncovered=0)
    return jsonify(goals=result, uncovered=uncovered)


def picture(n):
    """Download, verify it really is an image, shrink it, and cache."""
    if n not in STATE["cache"]:
        raw = client().download(STATE["report"]["images"][n]["url"])
        try:
            im = Image.open(io.BytesIO(raw))
            im.load()
        except Exception as e:
            raise DevOpsError("Not a readable image.") from e
        im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
        im.thumbnail((1920, 1920))
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        STATE["cache"][n] = (buf.getvalue(), im.size)
    return STATE["cache"][n]


@app.get("/api/image/<int:n>")
def image(n):
    if not STATE["report"] or n >= len(STATE["report"]["images"]):
        return "", 404
    return send_file(io.BytesIO(picture(n)[0]), mimetype="image/png")


@app.get("/api/template")
def api_template():
    """Download the current template file.  Takes no file name or path from the request."""
    tpl_path, tpl_msg = _find_template()
    if not tpl_path:
        return jsonify(error=tpl_msg), 400
    return send_file(tpl_path, as_attachment=True)


@app.post("/api/generate")
def generate():
    r = STATE["report"]
    if not r:
        raise ValueError("Load the sprint first.")
    b = json.loads(request.form["options"])
    # Any file uploaded in the request is silently ignored; the template comes from the folder.
    tpl_path, tpl_msg = _find_template()
    if not tpl_path:
        raise ValueError(tpl_msg)

    if not b.get("date") or not b.get("by", "").strip() or not b.get("team", "").strip():
        raise ValueError("Enter the presentation date, who is presenting, and the team name.")
    log, shots = [], {}
    for n in b["images"]:
        meta = r["images"][int(n)]
        try:
            data, size = picture(int(n))
            shots.setdefault(meta["caption"], []).append({"data": data, "size": size})
        except DevOpsError as e:
            log.append(f"Screenshot for {meta['caption']} was skipped: {e}")
    sections = {k: b["sections"].get(k, []) for k in deck.NAMES if k != "demo"}
    sections["demo"] = list(shots.items())
    sp = r["sprint"]
    cover = {"sprint": sp, "date": b["date"], "by": b["by"].strip(), "team": b.get("team", "").strip()}
    name = re.sub(r"[^\w .-]", "_", f"{sp['name']} Review") + ".pptx"
    log2, raw = deck.build(str(tpl_path), sections, cover)
    log += log2
    STATE["deck"] = (raw, name)
    return jsonify(log=log, name=name)


@app.get("/api/download")
def download():
    if not STATE["deck"]:
        return jsonify(error="No deck generated yet. Click Generate slides first."), 404
    raw, name = STATE["deck"]
    return send_file(io.BytesIO(raw), as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.presentationml.presentation")


if __name__ == "__main__":
    if "--demo" in sys.argv:
        import demo_server
        os.environ.update(SPRINT_SLIDES_ORG=demo_server.start(), AZDO_PAT="demo")
        DATA = HERE / "data-demo"
        SETTINGS = DATA / "settings.json"
    if "--no-browser" not in sys.argv:
        threading.Timer(1, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    print(f"Sprint Slides: http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    app.run("127.0.0.1", PORT, threaded=True)
