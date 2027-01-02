"""Rule-based sprint goal summariser. No AI, no network calls.
Always produces the same output for the same input (pure function).
"""
import re
from report import NOT_CLIENTS

# Words that do not carry meaning for grouping
_STOP = frozenset({
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or", "with", "by",
    "from", "into", "as", "is", "are", "was", "were", "be", "been", "being", "it", "its",
    "this", "that", "their", "our", "we", "i", "you", "he", "she", "they", "us",
    "not", "no", "so", "if", "but", "when", "about", "after", "before", "between",
    "during", "all", "any", "some", "each", "other", "also", "can", "will", "should",
    "would", "could", "may", "might", "must", "per", "via",
})
# Generic verbs that do not distinguish themes
_GENERIC = frozenset({
    "add", "fix", "update", "create", "implement", "run", "make", "set", "change",
    "get", "do", "build", "write", "check", "review", "complete", "move", "remove",
    "delete", "resolve", "work", "support", "ensure", "allow", "enable", "handle",
    "process", "include", "provide", "use", "apply", "perform", "carry",
})
# Prepositions that mark the end of a verb phrase
_PREP = frozenset({
    "of", "on", "in", "at", "for", "with", "by", "from", "to", "into",
    "about", "between", "during", "against", "across",
})
# Words that terminate a point phrase when found at position >= 2
_CUT_AFTER = frozenset({"on", "in", "so", "to", "from", "for", "with", "of", "when"})
# Verbs that signal an analysis/investigation point (go last, dropped first)
_ANALYZE_VERB = re.compile(r'^(analyz|investigat|diagnos|study|research|explor)', re.I)


def _clean(title: str) -> str:
    """Remove client codes at start, environment words, brackets, ticket/PR numbers."""
    # Remove leading CLIENT_CODE: or CLIENT_CODE -  unless protected by NOT_CLIENTS
    title = re.sub(
        r'^([A-Z]{3,5})\s*[:–—-]\s*',
        lambda m: '' if m.group(1) not in NOT_CLIENTS else m.group(0),
        title.strip(),
    )
    # Remove environment words
    title = re.sub(r'\b(UAT|Prod(?:uction)?|Live|Play|SIT|Staging)\b\s*', '', title, flags=re.I)
    # Remove bracketed/parenthesised notes
    title = re.sub(r'\([^)]*\)', '', title)
    title = re.sub(r'\[[^\]]*\]', '', title)
    # Remove ticket / PR number refs
    title = re.sub(r'\b(#|PR\s*[-–]?\s*)\d+\b', '', title, flags=re.I)
    # Collapse whitespace and strip trailing punctuation
    return re.sub(r'\s+', ' ', title).strip().strip(',:–—-')


def _prefix_theme(title: str):
    """Return (theme, detail) when title has 1–4 word prefix before a separator, else (None, title)."""
    for sep in (' - ', ' \u2013 ', ' \u2014 ', ': '):
        idx = title.find(sep)
        if idx > 0:
            prefix = title[:idx].strip()
            if 1 <= len(prefix.split()) <= 4:
                return prefix, title[idx + len(sep):].strip()
    return None, title


def _important(text: str) -> list:
    """Meaningful words from text, lowercased, no stopwords or generic verbs."""
    words = re.findall(r'\b[a-zA-Z]{3,}\b', text.lower())
    return [w for w in words if w not in _STOP and w not in _GENERIC]


def _stem(word: str) -> str:
    """Strip one trailing 's' so extras/extra, pages/page etc. group as one subject."""
    if word.endswith('s') and len(word) > 3:
        return word[:-1]
    return word


def _find_cap(stem: str, title: str) -> str:
    """Return first word in title whose stem matches and starts with a capital letter, else ''."""
    for w in re.findall(r'\b[a-zA-Z]+\b', title):
        if w[0].isupper() and _stem(w.lower()) == stem:
            return w
    return ''


def _shorten(text: str, max_len: int = 80) -> str:
    """Shorten text at a word boundary to at most max_len characters. No ellipsis."""
    if len(text) <= max_len:
        return text
    cut = text[:max_len].rsplit(' ', 1)[0]
    return cut.rstrip(' ,;:–—')


def _make_point(phrase: str, subj_stems: set) -> str:
    """Derive a short verb-phrase point from a cleaned, prefix-stripped phrase.

    1. Cut at the first cut-word found at word index >= 2.
       'and + verb' also cuts, unless the verb is 'fix' ('and fix' is protected).
    2. Remove words whose stem matches any element of subj_stems.
    3. Lower-case the first character; preserve inner capitalisation.
    Returns '' when the result would be empty.
    """
    words = phrase.split()
    if not words:
        return ""
    cut = len(words)
    for i in range(2, len(words)):
        w = words[i].lower()
        if w == "and" and i + 1 < len(words):
            nxt = words[i + 1].lower()
            # and + verb cuts, but "and fix" is protected
            if nxt != "fix" and nxt not in _STOP and nxt not in _PREP and len(nxt) > 2:
                cut = i
                break
        elif w in _CUT_AFTER:
            cut = i
            break
    kept = [w for w in words[:cut] if _stem(w.lower()) not in subj_stems]
    result = " ".join(kept).strip()
    if not result:
        return ""
    return result[0].lower() + result[1:]


def _goal_line(subject: str, details: list, subj_stems: set) -> str:
    """Build 'Subject: point[, point[, point]]', hard limit 80 chars, whole points only.

    Analyze/investigate points go last and are dropped first when space is tight.
    Returns '' when no good point can be extracted.
    """
    regular: list = []
    analyze: list = []
    seen: set = set()
    for d in details:
        p = _make_point(d, subj_stems)
        if not p or p in seen:
            continue
        seen.add(p)
        if _ANALYZE_VERB.match(p):
            analyze.append(p)
        else:
            regular.append(p)
    candidates = regular + analyze
    if not candidates:
        return ""
    prefix = f"{subject}: "
    # First point may itself be long — shorten it to fit within 80 chars
    p0 = _shorten(candidates[0], max(1, 80 - len(prefix)))
    if not p0:
        return ""
    line = prefix + p0
    for p in candidates[1:]:
        ext = line + ", " + p
        if len(ext) > 80:
            break
        line = ext
    return line


def summarise_goals(rows: list, limit: int = 6):
    """
    rows : list of dicts with at least a 'title' key (the ticked planned rows).
    Returns (goals, uncovered_count) where
      goals        : list of {'goal': str, 'sources': [original_title, ...]}
      uncovered_count : number of rows that no goal covers
    Pure function: same output for same input.
    """
    if not rows:
        return [], 0

    # ── Step 1: clean and find prefix themes ──────────────────────────────
    items = []
    for r in rows:
        ctitle = _clean(r.get('title', ''))
        theme, detail = _prefix_theme(ctitle)
        items.append({'row': r, 'ctitle': ctitle, 'theme': theme, 'detail': detail})

    # ── Step 2: group by prefix theme (case-insensitive) ──────────────────
    groups = {}      # key -> {'display': str|None, 'word': str|None, 'items': list, 'by_prefix': bool}
    orig_order = {}  # key -> first appearance index (for stable sort)
    no_prefix = []

    for idx, it in enumerate(items):
        if it['theme']:
            key = it['theme'].lower()
            if key not in groups:
                groups[key] = {'display': it['theme'], 'word': None, 'items': [], 'by_prefix': True}
                orig_order[key] = idx
            groups[key]['items'].append(it)
        else:
            no_prefix.append((idx, it))

    # Build stem-to-prefix-group map so no-prefix items can be pulled into prefix groups.
    # Singular and plural (extra/extras, report/reports) resolve to the same stem.
    prefix_stems = {}  # stem -> group_key (first match wins)
    for key, g in groups.items():
        for w in _important(g['display']):
            s = _stem(w)
            if s not in prefix_stems:
                prefix_stems[s] = key

    # ── Step 3: group no-prefix items by most common important word ────────
    if no_prefix:
        stem_hits = {}    # stem -> [(orig_idx, item)]
        stem_display = {} # stem -> canonical (capitalised) word for display

        for idx, it in no_prefix:
            seen_stems = set()
            for w in _important(it['ctitle']):
                s = _stem(w)
                if s not in seen_stems:
                    stem_hits.setdefault(s, []).append((idx, it))
                    # Prefer capitalised original form (e.g. "SharePoint" over "sharepoint")
                    cap = _find_cap(s, it['row'].get('title', ''))
                    if s not in stem_display or (cap and not stem_display[s][0:1].isupper()):
                        stem_display[s] = cap or w
                    seen_stems.add(s)

        assigned = set()  # id(row) for rows already placed into a group

        # Sort stems: prefix-matching stems first (they pull items into existing groups),
        # then by hit count descending, then alphabetically for determinism.
        sorted_stems = sorted(
            stem_hits.items(),
            key=lambda x: (0 if x[0] in prefix_stems else 1, -len(x[1]), x[0]),
        )

        for stem, hits in sorted_stems:
            if stem in prefix_stems:
                # Merge these no-prefix items into the existing prefix group
                pk = prefix_stems[stem]
                for _, it in hits:
                    if id(it['row']) not in assigned:
                        groups[pk]['items'].append(it)
                        assigned.add(id(it['row']))
            else:
                unassigned = [(i, it) for i, it in hits if id(it['row']) not in assigned]
                if len(unassigned) < 2:
                    continue
                key = '__w__' + stem
                if key not in groups:
                    canonical = stem_display.get(stem, stem)
                    groups[key] = {'display': None, 'word': canonical, 'items': [], 'by_prefix': False}
                    orig_order[key] = min(i for i, _ in unassigned)
                for _, it in unassigned:
                    if id(it['row']) not in assigned:
                        groups[key]['items'].append(it)
                        assigned.add(id(it['row']))

        # Remaining singletons get their own group
        for idx, it in no_prefix:
            if id(it['row']) not in assigned:
                key = '__s__' + str(id(it['row']))
                groups[key] = {'display': None, 'word': None, 'items': [it], 'by_prefix': False}
                orig_order[key] = idx

    # ── Step 4: sort groups (most rows first, then original order) ─────────
    sorted_keys = sorted(
        groups.keys(),
        key=lambda k: (-len(groups[k]['items']), orig_order.get(k, 0)),
    )

    # ── Step 5: build goal lines ───────────────────────────────────────────
    goals = []
    covered_ids = set()

    for key in sorted_keys:
        g = groups[key]
        if len(goals) >= limit:
            break
        # Singletons only used when there is space
        if len(g['items']) == 1 and len(goals) >= limit - 1:
            break

        if g['by_prefix']:
            subject = g['display']
            subj_stems = {_stem(w.lower()) for w in re.findall(r'\b[a-zA-Z]+\b', subject)
                          if w.lower() not in _STOP}
            details = [it['detail'] if it['theme'] else it['ctitle'] for it in g['items']]
            goal_text = _goal_line(subject, details, subj_stems)
            if not goal_text:
                goal_text = min((it['row']['title'] for it in g['items']), key=len)
        elif g['word']:
            subject = g['word']
            if subject and not subject[0].isupper():
                subject = subject[0].upper() + subject[1:]
            subj_stems = {_stem(subject.lower())}
            details = [it['ctitle'] for it in g['items']]
            goal_text = _goal_line(subject, details, subj_stems)
            if not goal_text:
                goal_text = min((it['row']['title'] for it in g['items']), key=len)
                if goal_text and not goal_text[0].isupper():
                    goal_text = goal_text[0].upper() + goal_text[1:]
        else:
            # Singleton with no detectable theme
            goal_text = _shorten(g['items'][0]['ctitle'], 80)

        goals.append({
            'goal': goal_text,
            'sources': [it['row']['title'] for it in g['items']],
        })
        for it in g['items']:
            covered_ids.add(id(it['row']))

    uncovered = sum(1 for it in items if id(it['row']) not in covered_ids)
    return goals, uncovered
