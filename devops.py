"""Read-only Azure DevOps client. Only GET, plus the two POST *query* endpoints
(WIQL and workitemsbatch) that Azure DevOps exposes for reading."""
import re
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urljoin, urlparse

import requests

API = "6.0"
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")
MAX_IMAGE = 20 * 1024 * 1024


class DevOpsError(Exception):
    pass


class DevOps:
    def __init__(self, org_url, project, pat, pr_projects=""):
        u = urlparse(org_url.strip().rstrip("/"))
        if not u.hostname or (u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1")):
            raise DevOpsError("Organization URL must start with https://, for example https://dev.azure.com/your-org")
        self.org = f"{u.scheme}://{u.netloc}{u.path}"
        self.project = unquote(project.strip())
        if not self.project or not pat:
            raise DevOpsError("Project and token are both required.")
        self.pr_projects = [x.strip() for x in pr_projects.split(",") if x.strip()] or [self.project]
        self.s = requests.Session()
        self.s.auth = ("", pat.strip())
        self.warnings = []

    # ---------- transport ----------
    def _call(self, method, path, params=None, json=None):
        url = f"{self.org}/{path}"
        try:
            r = self.s.request(method, url, params={"api-version": API, **(params or {})},
                               json=json, timeout=40, allow_redirects=False)
        except requests.RequestException as e:
            raise DevOpsError(f"Could not reach Azure DevOps: {type(e).__name__}") from e
        if r.status_code in (203, 302, 401):
            raise DevOpsError("Azure DevOps rejected the token. It may be expired or mistyped.")
        if r.status_code == 403:
            raise DevOpsError("The token lacks a read scope. It needs Work Items (Read), Code (Read) and Project and Team (Read).")
        if r.status_code == 404:
            raise DevOpsError("Not found (404). Check the organization URL, project and team names.")
        if not r.ok:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = ""
            raise DevOpsError(f"Azure DevOps error {r.status_code}. {msg}"[:400])
        try:
            return r.json()
        except ValueError as e:
            raise DevOpsError("Azure DevOps did not return JSON. Check the organization URL.") from e

    def get(self, path, **params):
        return self._call("GET", path, params)

    @property
    def p(self):
        return quote(self.project, safe="")

    # ---------- pickers ----------
    def teams(self):
        return [t["name"] for t in self.get(f"_apis/projects/{self.p}/teams", **{"$top": 500})["value"]]

    def members(self, team):
        v = self.get(f"_apis/projects/{self.p}/teams/{quote(team, safe='')}/members", **{"$top": 500})["value"]
        people = [m["identity"] for m in v if not m["identity"].get("isContainer")]
        return sorted(({"name": i["displayName"], "id": i["uniqueName"].lower(), "guid": i.get("id")} for i in people),
                      key=lambda x: x["name"].lower())

    def everyone(self):
        """Members of every team in the project, each person once."""
        with ThreadPoolExecutor(8) as ex:
            found = {m["id"]: m for team in ex.map(self.members, self.teams()) for m in team}
        return sorted(found.values(), key=lambda m: m["name"].lower())

    def sprint_people(self, path):
        """Everyone with work in the sprint, with their item count, whatever team they are in."""
        ids, found = self.sprint_ids(path), {}
        for i in range(0, len(ids), 200):
            v = self._call("POST", f"{self.p}/_apis/wit/workitemsbatch", json={
                "ids": ids[i:i + 200], "errorPolicy": "omit", "fields": ["System.AssignedTo", "System.State"]})["value"]
            for w in filter(None, v):
                a = w["fields"].get("System.AssignedTo")
                if a and w["fields"].get("System.State") != "Removed":
                    uid = a["uniqueName"].lower()
                    found.setdefault(uid, {"id": uid, "name": a["displayName"], "guid": a.get("id"), "count": 0})["count"] += 1
        return sorted(found.values(), key=lambda m: m["name"].lower())

    def sprints(self, today=None):
        """Every dated sprint in the project. The team's own list is not used because it only has
        the sprints someone remembered to add in the team settings."""
        today = (today or date.today()).isoformat()
        out = []

        def walk(node, path):
            a = node.get("attributes") or {}
            start, end = (a.get("startDate") or "")[:10], (a.get("finishDate") or "")[:10]
            if start and end:
                out.append({"name": node["name"], "path": path, "start": start, "end": end,
                            "current": start <= today <= end})
            for c in node.get("children") or []:
                walk(c, path + "\\" + c["name"])

        root = self.get(f"{self.p}/_apis/wit/classificationnodes/iterations", **{"$depth": 10})
        walk(root, root["name"])
        out.sort(key=lambda s: s["start"], reverse=True)
        # preselect the current sprint, or on a weekend the one that just ended
        pick = next((s for s in out if s["current"]), None) or next((s for s in out if s["start"] <= today), None)
        for s in out:
            s["pick"] = s is pick
        return out

    # ---------- work items ----------
    def items_by_id(self, ids):
        out = []
        for i in range(0, len(ids), 200):
            out += self._call("POST", f"{self.p}/_apis/wit/workitemsbatch",
                              json={"ids": ids[i:i + 200], "$expand": "relations", "errorPolicy": "omit"})["value"]
        return [w for w in out if w]

    def sprint_ids(self, path):
        q = ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
             "AND [System.IterationPath] = '%s' ORDER BY [System.Id]" % path.replace("'", "''"))
        return [w["id"] for w in self._call("POST", f"{self.p}/_apis/wit/wiql", json={"query": q})["workItems"]]

    def sprint_items(self, path):
        ids = self.sprint_ids(path)
        return self.items_by_id(ids) if ids else []

    def state_categories(self, types):
        """{(type, state): Proposed|InProgress|Resolved|Completed|Removed} - works with custom processes."""
        out = {}
        for t in types:
            try:
                for s in self.get(f"{self.p}/_apis/wit/workitemtypes/{quote(t, safe='')}/states")["value"]:
                    out[(t, s["name"])] = s["category"]
            except DevOpsError:
                self.warnings.append(f"Could not read the states of '{t}'; used the standard state names instead.")
        return out

    # ---------- pull requests ----------
    def item_url(self, n):
        return f"{self.org}/{self.p}/_workitems/edit/{n}"

    def pr_url(self, p):
        repo = p["repository"]
        return f"{self.org}/{quote(repo['project']['name'], safe='')}/_git/{quote(repo['name'], safe='')}/pullrequest/{p['pullRequestId']}"

    def pull_requests(self, status, guids):
        """Pull requests by these people, in the project(s) where the team creates them."""
        def one(job):
            project, guid = job
            out = []
            while True:
                v = self.get(f"{quote(project, safe='')}/_apis/git/pullrequests", **{
                    "searchCriteria.status": status, "searchCriteria.creatorId": guid, "$top": 100, "$skip": len(out)})["value"]
                out += v
                if len(v) < 100 or status != "active":      # newest 100 finished ones per person are plenty for one sprint
                    return out
        with ThreadPoolExecutor(8) as ex:
            found = [p for ps in ex.map(one, [(p, g) for p in self.pr_projects for g in guids]) for p in ps]
        return list({p["pullRequestId"]: p for p in found}.values())

    def check_pr_projects(self):
        for p in self.pr_projects:
            try:
                self.get(f"_apis/projects/{quote(p, safe='')}")
            except DevOpsError as e:
                raise DevOpsError(f"PR project '{p}': {e}") from e

    def _pr_texts(self, key):
        proj, repo, pid = key
        base = f"{quote(proj, safe='')}/_apis/git/repositories/{quote(repo, safe='')}/pullRequests/{pid}"
        try:
            pr = self.get(base)
            texts = [pr.get("description") or ""]
            for t in self.get(base + "/threads").get("value", []):
                texts += [c.get("content") or "" for c in t.get("comments", []) if c.get("commentType") != "system"]
            return pr, texts
        except DevOpsError:
            return None, []

    def pr_details(self, keys):
        with ThreadPoolExecutor(8) as ex:
            return dict(zip(keys, ex.map(self._pr_texts, keys)))

    # ---------- images ----------
    def allowed_image(self, url):
        """The token may only ever travel to the user's own organization."""
        allowed = [self.org + "/"]
        u = urlparse(self.org)
        if u.hostname == "dev.azure.com":
            allowed.append(f"https://{u.path.strip('/').split('/')[0]}.visualstudio.com/")
        return url.lower().startswith(tuple(a.lower() for a in allowed)) and "/../" not in unquote(url)

    def image_urls(self, text):
        found = re.findall(r"<img[^>]+src=[\"']([^\"']+)", text or "", re.I)
        found += re.findall(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)", text or "")
        out = []
        for u in found:
            u = urljoin(self.org + "/", u.replace("&amp;", "&"))
            if self.allowed_image(u) and u not in out:
                out.append(u)
        return out

    def download(self, url):
        if not self.allowed_image(url):
            raise DevOpsError("Image is outside your organization.")
        try:
            # requests drops the credentials itself if this redirects to another host
            with self.s.get(url, timeout=40, stream=True) as r:
                if r.status_code != 200:
                    raise DevOpsError(f"Image download failed ({r.status_code}).")
                data = b""
                for chunk in r.iter_content(65536):
                    data += chunk
                    if len(data) > MAX_IMAGE:
                        raise DevOpsError("Image is larger than 20 MB.")
                return data
        except requests.RequestException as e:
            raise DevOpsError("Image download failed.") from e
