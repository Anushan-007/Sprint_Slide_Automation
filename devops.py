"""Read-only Azure DevOps client. Only GET, plus the two POST *query* endpoints
(WIQL and workitemsbatch) that Azure DevOps exposes for reading."""
import re
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urljoin, urlparse

import requests

API = "6.0"
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")
MAX_IMAGE = 20 * 1024 * 1024


class DevOpsError(Exception):
    pass


class DevOps:
    def __init__(self, org_url, project, pat, pr_projects="", ext_project=""):
        u = urlparse(org_url.strip().rstrip("/"))
        if not u.hostname or (u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1")):
            raise DevOpsError("Organization URL must start with https://, for example https://dev.azure.com/your-org")
        self.org = f"{u.scheme}://{u.netloc}{u.path}"
        self.project = unquote(project.strip())
        if not self.project or not pat:
            raise DevOpsError("Project and token are both required.")
        self.pr_projects = [x.strip() for x in pr_projects.split(",") if x.strip()] or [self.project]
        self.ext_project = ext_project.strip() if ext_project else ""
        self.s = requests.Session()
        self.s.auth = ("", pat.strip())
        self.warnings = []
        self._dev_owner_cache = {}   # project -> field reference name or None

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

    def _pq(self, project):
        """URL-quoted project name."""
        return quote(project, safe="")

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

    def sprint_people(self, path, sprint_start=None, sprint_end=None):
        """Everyone with work in the sprint, with their item count, whatever team they are in.
        sprint_start / sprint_end (YYYY-MM-DD strings) enable counting of external items too."""
        ids, found = self.sprint_ids(path), {}
        need_ext = bool(self.ext_project and sprint_start and sprint_end)
        main_related_ids = set()
        for i in range(0, len(ids), 200):
            # Never mix $expand and fields: use $expand-only when we need relations.
            if need_ext:
                body = {"ids": ids[i:i + 200], "errorPolicy": "omit", "$expand": "relations"}
            else:
                body = {"ids": ids[i:i + 200], "errorPolicy": "omit",
                        "fields": ["System.AssignedTo", "System.State"]}
            v = self._call("POST", f"{self.p}/_apis/wit/workitemsbatch", json=body)["value"]
            for w in filter(None, v):
                a = w["fields"].get("System.AssignedTo")
                if a and w["fields"].get("System.State") != "Removed":
                    uid = a["uniqueName"].lower()
                    found.setdefault(uid, {"id": uid, "name": a["displayName"], "guid": a.get("id"), "count": 0})["count"] += 1
                if need_ext:
                    for rel in (w.get("relations") or []):
                        m = re.search(r"/workItems/(\d+)$", rel.get("url", ""), re.I)
                        if m:
                            main_related_ids.add(int(m.group(1)))

        # Count external items too so a person with only external work appears here
        if need_ext:
            dev_ref = self.dev_owner_field(self.ext_project)
            if dev_ref:
                try:
                    it_map = self.ext_iteration_map(self.ext_project)
                    ext_cats = self.state_categories(["Task", "Bug"], self.ext_project)
                    in_progress_states = _inprogress_states(ext_cats)
                    ext_ids = self._ext_candidate_ids(dev_ref, [], sprint_start, sprint_end,
                                                       it_map, in_progress_states)
                    if ext_ids:
                        raw = self.items_by_id(ext_ids, self.ext_project)
                        sc_field = "Microsoft.VSTS.Common.StateChangeDate"
                        for w in raw:
                            if not w:
                                continue
                            f = w["fields"]
                            if f.get("System.State") == "Removed":
                                continue
                            if w["id"] in main_related_ids:
                                continue  # main item already covered by a main-project item
                            if not _qualifies_for_sprint(f, it_map, sprint_start, sprint_end,
                                                         sc_field, in_progress_states):
                                continue
                            dev = f.get(dev_ref)
                            uid, name = _resolve_dev_owner(dev)
                            if uid:
                                found.setdefault(uid, {"id": uid, "name": name, "guid": None, "count": 0})["count"] += 1
                except DevOpsError as e:
                    self.warnings.append(
                        f"External work: could not count people from '{self.ext_project}': {e}")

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
    def items_by_id(self, ids, project=None):
        """Fetch full work items by ID. project defaults to the main project."""
        pq = self._pq(project) if project else self.p
        out = []
        for i in range(0, len(ids), 200):
            out += self._call("POST", f"{pq}/_apis/wit/workitemsbatch",
                              json={"ids": ids[i:i + 200], "$expand": "relations", "errorPolicy": "omit"})["value"]
        return [w for w in out if w]

    def sprint_ids(self, path, project=None):
        pq = self._pq(project) if project else self.p
        proj_name = project or self.project
        q = ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
             "AND [System.IterationPath] = '%s' ORDER BY [System.Id]" % path.replace("'", "''"))
        return [w["id"] for w in self._call("POST", f"{pq}/_apis/wit/wiql", json={"query": q})["workItems"]]

    def sprint_items(self, path):
        ids = self.sprint_ids(path)
        return self.items_by_id(ids) if ids else []

    def state_categories(self, types, project=None):
        """{(type, state): Proposed|InProgress|Resolved|Completed|Removed} - works with custom processes."""
        pq = self._pq(project) if project else self.p
        out = {}
        for t in types:
            try:
                for s in self.get(f"{pq}/_apis/wit/workitemtypes/{quote(t, safe='')}/states")["value"]:
                    out[(t, s["name"])] = s["category"]
            except DevOpsError:
                proj_label = project or self.project
                self.warnings.append(f"Could not read the states of '{t}' in '{proj_label}'; used the standard state names instead.")
        return out

    # ---------- pull requests ----------
    def item_url(self, n, project=None):
        pq = self._pq(project) if project else self.p
        return f"{self.org}/{pq}/_workitems/edit/{n}"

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

    def all_active_prs(self, project):
        """Fetch ALL active PRs in the project, paginated ($top=100). No creator filter."""
        pq = self._pq(project)
        out = []
        while True:
            v = self.get(f"{pq}/_apis/git/pullrequests", **{
                "searchCriteria.status": "active",
                "$top": 100,
                "$skip": len(out),
            })["value"]
            out += v
            if len(v) < 100:
                return out

    def completed_prs_in_range(self, project, sprint_start, sprint_end):
        """Completed PRs with closedDate in [sprint_start, sprint_end] for one project.
        No creatorId filter — uses the same 4-signal matching in report.py.

        Primary: api-version 7.1 closed-date range filter
          searchCriteria.queryTimeRangeType=closed
          searchCriteria.minTime={sprint_start}T00:00:00Z
          searchCriteria.maxTime={day_after_sprint_end}T00:00:00Z
        Paginates with $top/$skip until the page is shorter than 100.
        Falls back to a creation-date scan (180-day lookback) if the server
        rejects the date-filter parameters, adding a warning."""
        pq = self._pq(project)
        max_time = (date.fromisoformat(sprint_end) + timedelta(1)).isoformat() + "T00:00:00Z"
        min_time = sprint_start + "T00:00:00Z"
        out = []
        use_date_filter = True
        try:
            while True:
                v = self._call("GET", f"{pq}/_apis/git/pullrequests", {
                    "api-version": "7.1",
                    "searchCriteria.status": "completed",
                    "searchCriteria.queryTimeRangeType": "closed",
                    "searchCriteria.minTime": min_time,
                    "searchCriteria.maxTime": max_time,
                    "$top": 100,
                    "$skip": len(out),
                })["value"]
                out += v
                if len(v) < 100:
                    break
        except DevOpsError:
            use_date_filter = False
            self.warnings.append(
                "PRs: server does not support closed-date filter; "
                "falling back to creation-date scan.")
        if not use_date_filter:
            lookback = (date.fromisoformat(sprint_start) - timedelta(180)).isoformat()
            out = []
            while True:
                v = self._call("GET", f"{pq}/_apis/git/pullrequests", {
                    "searchCriteria.status": "completed",
                    "$top": 100,
                    "$skip": len(out),
                })["value"]
                out += v
                if len(v) < 100:
                    break
                oldest = min(
                    ((p.get("creationDate") or "")[:10] for p in v
                     if (p.get("creationDate") or "")[:10]),
                    default=""
                )
                if oldest and oldest < lookback:
                    break
        return [p for p in out if sprint_start <= (p.get("closedDate") or "")[:10] <= sprint_end]

    def _pr_linked_wi_ids(self, project, repo, pr_id):
        """Work item IDs linked to a PR via the /workitems endpoint.
        Returns list[int] on success, None on network/permission error."""
        pq = self._pq(project)
        try:
            v = self.get(
                f"{pq}/_apis/git/repositories/{quote(repo, safe='')}"
                f"/pullRequests/{pr_id}/workitems"
            ).get("value", [])
            return [int(w["id"]) for w in v]  # Azure DevOps may return string IDs
        except DevOpsError:
            return None

    def _pr_commits_authors(self, project, repo, pr_id):
        """Commit authors for a PR (merge commits excluded).
        Returns list[(email_lower, name)] on success, None on error."""
        pq = self._pq(project)
        try:
            v = self.get(
                f"{pq}/_apis/git/repositories/{quote(repo, safe='')}"
                f"/pullRequests/{pr_id}/commits"
            ).get("value", [])
            result = []
            for c in v:
                if (c.get("comment") or "").lower().startswith("merge "):
                    continue
                a = c.get("author") or {}
                email = (a.get("email") or "").lower()
                name = a.get("name") or ""
                if email or name:
                    result.append((email, name))
            return result
        except DevOpsError:
            return None

    def items_by_id_global(self, ids, extra_fields=None):
        """Fetch work items by ID at org level (no project prefix).
        Uses fields-only batch so it is compatible with the batch endpoint restriction."""
        fields = ["System.AssignedTo"] + [f for f in (extra_fields or []) if f != "System.AssignedTo"]
        out = []
        for i in range(0, len(ids), 200):
            try:
                batch = self._call(
                    "POST", "_apis/wit/workitemsbatch",
                    json={"ids": ids[i:i + 200], "fields": fields, "errorPolicy": "omit"},
                )["value"]
                out += [w for w in batch if w]
            except DevOpsError:
                pass
        return out

    def next_steps_ids(self, members, states, project=None, dev_ref=None):
        """WIQL for unfinished Tasks/Bugs in any iteration.
        Main project: AssignedTo = member.  External: dev_ref field = member.
        Returns [] on WIQL error (warning added)."""
        pq = self._pq(project) if project else self.p
        proj_label = project or self.project
        if not states:
            return []
        escaped_states = ", ".join(f"'{s}'" for s in sorted(states))
        state_cond = f"AND [System.State] IN ({escaped_states})"
        field = dev_ref if (dev_ref and project) else "System.AssignedTo"
        parts = []
        for m in members:
            for val in filter(None, [m.get("id", ""), m.get("name", "")]):
                parts.append(f"[{field}] = '{val.replace(chr(39), chr(39)*2)}'")
        if not parts:
            return []
        person_cond = f"AND ({' OR '.join(parts)})"
        q = (f"SELECT [System.Id] FROM WorkItems "
             f"WHERE [System.TeamProject] = @project "
             f"AND [System.WorkItemType] IN ('Task', 'Bug') "
             f"AND [System.State] <> 'Removed' "
             f"{person_cond} "
             f"{state_cond} "
             f"ORDER BY [System.Id]")
        try:
            return [w["id"] for w in
                    self._call("POST", f"{pq}/_apis/wit/wiql", json={"query": q})["workItems"]]
        except DevOpsError as e:
            self.warnings.append(f"Next Steps: WIQL failed for '{proj_label}': {e}")
            return []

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

    # ---------- external project ----------
    def dev_owner_field(self, project):
        """Find the DEV Owner field reference name in the given project (cached).
        Returns the reference name string, or None if not found (a warning is added)."""
        if project in self._dev_owner_cache:
            return self._dev_owner_cache[project]
        try:
            fields = self.get(f"{self._pq(project)}/_apis/wit/fields")["value"]
        except DevOpsError as e:
            self.warnings.append(f"External work: could not read fields for '{project}': {e}")
            self._dev_owner_cache[project] = None
            return None
        matches = [f for f in fields if re.search(r'dev\s*owner', f.get("name", ""), re.I)]
        if not matches:
            self.warnings.append(
                f"External work: no 'DEV Owner' field found in project '{project}'. "
                "External items will not be included.")
            self._dev_owner_cache[project] = None
            return None
        # Prefer identity fields; if several, pick the first identity one
        identity = [f for f in matches if f.get("isIdentity") or f.get("type", "").lower() == "identity"]
        chosen = identity[0] if identity else matches[0]
        ref = chosen.get("referenceName") or chosen.get("name")
        self._dev_owner_cache[project] = ref
        return ref

    def ext_iteration_map(self, project):
        """Return {iteration_path: (start_date, end_date)} for the external project.
        Paths that have no dates are absent from the dict."""
        pq = self._pq(project)
        out = {}

        def walk(node, path):
            a = node.get("attributes") or {}
            start, end = (a.get("startDate") or "")[:10], (a.get("finishDate") or "")[:10]
            if start and end:
                out[path] = (start, end)
            for c in node.get("children") or []:
                walk(c, path + "\\" + c["name"])

        try:
            root = self.get(f"{pq}/_apis/wit/classificationnodes/iterations", **{"$depth": 10})
            walk(root, root["name"])
        except DevOpsError as e:
            self.warnings.append(f"External work: could not read iterations for '{project}': {e}")
        return out

    def _ext_candidate_ids(self, dev_owner_ref, members, sprint_start, sprint_end, it_map,
                           in_progress_states=None):
        """WIQL query for external project: Tasks/Bugs scoped to the sprint.
        members: list of dicts with 'id' (email) and 'name'.
                 Empty → [field] <> '' (all items with any DEV Owner value).
        sprint_start / sprint_end: YYYY-MM-DD strings, required.
        it_map: {path: (start, end)} from ext_iteration_map.
        in_progress_states: set of state names treated as in-progress; falls back to defaults.
        The query always has three parts: DEV Owner condition, type/state filter, sprint limit."""
        pq = self._pq(self.ext_project)

        # 1. DEV Owner condition
        if members:
            parts = []
            for m in members:
                for val in {m.get("id", ""), m.get("name", "")}:
                    if val:
                        escaped = val.replace("'", "''")
                        parts.append(f"[{dev_owner_ref}] = '{escaped}'")
            dev_cond = (f"AND ({' OR '.join(parts)})" if parts
                        else f"AND [{dev_owner_ref}] <> ''")
        else:
            dev_cond = f"AND [{dev_owner_ref}] <> ''"

        # 2. Sprint limit (OR of three rules — Python still applies the strict rules afterwards)
        sprint_end_next = (date.fromisoformat(sprint_end) + timedelta(1)).isoformat()
        sprint_parts = []
        for path, (it_start, it_end) in (it_map or {}).items():
            if it_start <= sprint_end and it_end >= sprint_start:
                escaped = path.replace("'", "''")
                sprint_parts.append(f"[System.IterationPath] UNDER '{escaped}'")
        sprint_parts.append(
            f"([Microsoft.VSTS.Common.StateChangeDate] >= '{sprint_start}'"
            f" AND [Microsoft.VSTS.Common.StateChangeDate] < '{sprint_end_next}')"
        )
        states_in = sorted(in_progress_states or {"Active", "In Progress"})
        escaped_states = ", ".join(f"'{s}'" for s in states_in)
        sprint_parts.append(f"[System.State] IN ({escaped_states})")
        sprint_cond = f"AND ({' OR '.join(sprint_parts)})"

        q = (f"SELECT [System.Id] FROM WorkItems "
             f"WHERE [System.TeamProject] = @project "
             f"AND [System.WorkItemType] IN ('Task', 'Bug') "
             f"AND [System.State] <> 'Removed' "
             f"{dev_cond} "
             f"{sprint_cond} "
             f"ORDER BY [System.Id]")
        try:
            return [w["id"] for w in self._call("POST", f"{pq}/_apis/wit/wiql", json={"query": q})["workItems"]]
        except DevOpsError as e:
            self.warnings.append(f"External work: WIQL query failed for '{self.ext_project}': {e}")
            return []

    def external_items(self, sprint, members):
        """Fetch external items for the sprint.
        Returns (list_of_simplified_items, dev_owner_ref_or_None).
        Any DevOpsError is caught: a warning is added and an empty list is returned so the
        main board always loads even when the external project is unavailable."""
        if not self.ext_project:
            return [], None
        dev_ref = self.dev_owner_field(self.ext_project)
        if dev_ref is None:
            return [], None
        try:
            it_map = self.ext_iteration_map(self.ext_project)
            ext_cats = self.state_categories(["Task", "Bug"], self.ext_project)
            in_progress_states = _inprogress_states(ext_cats)
            ids = self._ext_candidate_ids(dev_ref, members, sprint["start"], sprint["end"],
                                          it_map, in_progress_states)
            if not ids:
                return [], dev_ref
            raw = self.items_by_id(ids, self.ext_project)
            sc_field = "Microsoft.VSTS.Common.StateChangeDate"
            member_keys = ({_norm_identity(m["id"]) for m in members}
                           | {_norm_identity(m["name"]) for m in members})
            kept = []
            for w in raw:
                if not w:
                    continue
                f = w["fields"]
                if f.get("System.State") == "Removed":
                    continue
                dev = f.get(dev_ref)
                uid, who = _resolve_dev_owner(dev)
                if not uid:
                    continue
                # Only items whose DEV Owner is a selected member
                if (_norm_identity(uid) not in member_keys
                        and _norm_identity(who) not in member_keys):
                    continue
                if not _qualifies_for_sprint(f, it_map, sprint["start"], sprint["end"], sc_field,
                                             in_progress_states):
                    continue
                kept.append((w, uid, who))
            return kept, dev_ref
        except DevOpsError as e:
            self.warnings.append(
                f"External work: could not load items from '{self.ext_project}': {e}")
            return [], dev_ref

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


# ---------- helpers used by both devops.py and report.py ----------

def _norm_identity(value):
    """Normalise an identity key (email or display name) for comparison."""
    return (value or "").strip().lower()


def _resolve_dev_owner(dev):
    """Extract (uid/email, display_name) from a DEV Owner field value.
    The value may be an identity dict, an email string, or a display-name string."""
    if not dev:
        return "", ""
    if isinstance(dev, dict):
        uid = dev.get("uniqueName", "").lower()
        name = dev.get("displayName", "")
        return uid or name.lower(), name
    s = str(dev).strip()
    # treat as email when it contains '@'
    if "@" in s:
        return s.lower(), s
    return s.lower(), s


_INPROGRESS_EXCLUDE = re.compile(
    r"resolved|closed|done|completed|verified|removed", re.I)


def _inprogress_states(cats):
    """Build the set of InProgress state names from state_categories output.
    States whose names contain terminal-sounding words (resolved, closed, done,
    completed, verified, removed) are excluded even when their category is InProgress,
    guarding against custom processes that mis-categorise terminal states.
    Falls back to {"Active", "In Progress"} when the filtered result is empty."""
    names = {s for (t, s), cat in cats.items()
             if cat == "InProgress" and not _INPROGRESS_EXCLUDE.search(s)}
    return names or {"Active", "In Progress"}


def _qualifies_for_sprint(fields, it_map, sprint_start, sprint_end, sc_field,
                          in_progress_states=None, today=None):
    """Return True when an external item should be included for the sprint.
    Rules (any one is sufficient):
      1. Its iteration dates overlap [sprint_start, sprint_end].
      2. Its StateChangeDate falls within [sprint_start, sprint_end].
      3a. It is in progress now AND its iteration has no dates.
      3b. It is in progress now AND the sprint is current or most recently ended
          (sprint_end is no more than 7 days in the past relative to today).
    in_progress_states: set of state names that count as in-progress; falls back to
                        {"Active", "In Progress"} when None or empty.
    today: date object for rule 3b; defaults to date.today().
    """
    in_progress_names = {s.lower() for s in (in_progress_states or {"Active", "In Progress"})}
    iter_path = fields.get("System.IterationPath", "")
    dates = it_map.get(iter_path)

    # Rule 1: iteration overlap
    if dates:
        it_start, it_end = dates
        if it_start <= sprint_end and it_end >= sprint_start:
            return True

    # Rule 2: state change during sprint (whole last day included via WIQL < next-day boundary)
    scd = (fields.get(sc_field) or "")[:10]
    if scd and sprint_start <= scd <= sprint_end:
        return True

    state = fields.get("System.State", "").lower()
    in_progress = state in in_progress_names

    # Rule 3a: in progress with undated iteration
    if in_progress and not dates:
        return True

    # Rule 3b: in progress and sprint is current or most recently ended (within 7 days).
    # Requires sprint_start <= today so the rule does not fire for future sprints.
    if in_progress:
        _today = today or date.today()
        if (date.fromisoformat(sprint_start) <= _today
                <= date.fromisoformat(sprint_end) + timedelta(7)):
            return True

    return False
