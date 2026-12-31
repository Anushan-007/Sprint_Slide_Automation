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
import report
from devops import DevOps, DevOpsError

HERE = Path(__file__).parent
DATA = Path(os.environ.get("SPRINT_SLIDES_DATA", HERE / "data"))
TEMPLATE, SETTINGS = DATA / "template.pptx", DATA / "settings.json"
PORT = int(os.environ.get("PORT", 5077))
app = Flask(__name__, static_folder=str(HERE / "static"))
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
STATE = {"client": None, "report": None, "cache": {}}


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
        s.update(org=os.environ["SPRINT_SLIDES_ORG"], project="Demo", prProjects="Code")
    return jsonify(**s, demo=bool(os.environ.get("SPRINT_SLIDES_ORG")), hasTemplate=TEMPLATE.exists(), hasToken=bool(os.environ.get("AZDO_PAT")))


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
    c = DevOps(b["org"], b["project"], b.get("pat") or os.environ.get("AZDO_PAT", ""), b.get("prProjects", ""))
    teams = c.teams()
    c.check_pr_projects()
    STATE.update(client=c, report=None, cache={})
    save(org=c.org, project=c.project, prProjects=", ".join(c.pr_projects))
    return jsonify(teams=teams)


@app.post("/api/team")
def team():
    t = request.json["team"]
    out = {"sprints": client().sprints(), "members": client().members(t) if t else client().everyone()}
    save(team=t)
    return jsonify(out)


@app.post("/api/people")
def people():
    return jsonify(people=client().sprint_people(request.json["path"]))


@app.post("/api/load")
def load():
    b = request.json
    if not b.get("members"):
        raise ValueError("Select at least one team member.")
    c = client()
    c.warnings = []
    r = report.build(c, b["sprint"], b["members"])
    STATE.update(report=r, cache={})
    save(members=[m["id"] for m in b["members"]])
    return jsonify({**r, "images": [{k: v for k, v in i.items() if k != "url"} for i in r["images"]]})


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


@app.post("/api/generate")
def generate():
    r = STATE["report"]
    if not r:
        raise ValueError("Load the sprint first.")
    b = json.loads(request.form["options"])
    up = request.files.get("template")
    if up and up.filename:
        if not up.filename.lower().endswith(".pptx"):
            raise ValueError("The template must be a .pptx file.")
        data = up.read()
        try:
            deck.Presentation(io.BytesIO(data))
        except Exception as e:
            raise ValueError("That template could not be opened as a PowerPoint file.") from e
        DATA.mkdir(exist_ok=True)
        TEMPLATE.write_bytes(data)
        save(template=up.filename)
    if not TEMPLATE.exists():
        raise ValueError("Choose your PowerPoint template first.")

    if not b.get("date") or not b.get("by", "").strip():
        raise ValueError("Enter the presentation date and who is presenting.")
    log, shots = [], {}
    for n in b["images"]:
        meta = r["images"][int(n)]
        try:
            data, size = picture(int(n))
            shots.setdefault(meta["caption"], []).append({"data": data, "size": size})
        except DevOpsError as e:
            log.append(f"Screenshot for {meta['caption']} was skipped: {e}")
    sections = {k: b["sections"][k] for k in r["sections"]}
    sections["demo"] = list(shots.items())
    sp = r["sprint"]
    cover = {"sprint": sp, "date": b["date"], "by": b["by"].strip()}
    out = DATA / "output"
    out.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w .-]", "_", f"{sp['name']} Review") + ".pptx"
    log += deck.build(str(TEMPLATE), sections, cover, str(out / name))
    STATE["file"] = out / name
    return jsonify(log=log, name=name)


@app.get("/api/download")
def download():
    return send_file(STATE["file"], as_attachment=True) if STATE.get("file") else ("", 404)


if __name__ == "__main__":
    if "--demo" in sys.argv:
        import demo_server
        os.environ.update(SPRINT_SLIDES_ORG=demo_server.start(), AZDO_PAT="demo")
        DATA = HERE / "data-demo"
        TEMPLATE, SETTINGS = DATA / "template.pptx", DATA / "settings.json"
    if "--no-browser" not in sys.argv:
        threading.Timer(1, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    print(f"Sprint Slides: http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    app.run("127.0.0.1", PORT, threaded=True)
