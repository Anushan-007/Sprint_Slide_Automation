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


def _detail_short(detail: str) -> str:
    """Compress a detail phrase to 'verb keyword'.
    Rule: take the first word (verb), then the last non-preposition word
    among the second and third words.
    e.g. 'Restrict editing of prices' -> 'restrict editing'
         'Validate overlapping periods' -> 'validate periods'
         'Verify rollback on saves'    -> 'verify rollback'
    """
    words = detail.split()
    if not words:
        return ''
    verb = words[0].lower()
    obj = None
    for w in words[1:3]:
        if w.lower() not in _PREP:
            obj = w.lower()
    if obj and obj != verb:
        return f'{verb} {obj}'
    return verb


def _shorten(text: str, max_len: int = 80) -> str:
    """Shorten text at a word boundary to at most max_len characters. No ellipsis."""
    if len(text) <= max_len:
        return text
    cut = text[:max_len].rsplit(' ', 1)[0]
    return cut.rstrip(' ,;:–—')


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
    groups = {}      # group_key -> {'display': str|None, 'word': str|None, 'items': list, 'by_prefix': bool}
    orig_order = {}  # group_key -> first appearance index (for stable sort)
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

    # ── Step 3: group no-prefix items by most common important word ────────
    if no_prefix:
        word_hits = {}  # word -> [(original_idx, item)]
        for idx, it in no_prefix:
            seen = set()
            for w in _important(it['ctitle']):
                if w not in seen:
                    word_hits.setdefault(w, []).append((idx, it))
                    seen.add(w)

        assigned = set()  # id(row) for rows already in a word-group
        # Sort words: highest frequency first, then alphabetically for determinism
        for word, hits in sorted(word_hits.items(), key=lambda x: (-len(x[1]), x[0])):
            unassigned = [(i, it) for i, it in hits if id(it['row']) not in assigned]
            if len(unassigned) < 2:
                continue
            key = '__w__' + word
            if key not in groups:
                groups[key] = {'display': None, 'word': word, 'items': [], 'by_prefix': False}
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
            # "Theme: detail1, detail2, detail3"
            details = [_detail_short(it['detail']) for it in g['items']]
            # Deduplicate, preserve order
            seen_d: list = []
            for d in details:
                if d and d not in seen_d:
                    seen_d.append(d)
            body = ', '.join(seen_d[:3])
            goal_text = f"{g['display']}: {body}" if body else g['display']
        elif g['word']:
            # Collect the first unique differentiating word from each item (not the shared word)
            diff_words: list = []
            for it in g['items']:
                for w in _important(it['ctitle']):
                    if w != g['word'] and w not in diff_words:
                        diff_words.append(w)
                        break
            if len(diff_words) == 0:
                goal_text = g['word'].capitalize()
            elif len(diff_words) == 1:
                goal_text = f"{diff_words[0]} {g['word']}".capitalize()
            elif len(diff_words) == 2:
                goal_text = f"{diff_words[0]} and {diff_words[1]} {g['word']}".capitalize()
            else:
                joined = ', '.join(diff_words[:-1]) + ' and ' + diff_words[-1]
                goal_text = f"{joined} {g['word']}".capitalize()
        else:
            # Singleton with no detectable theme
            goal_text = g['items'][0]['ctitle']

        # Length: aim for ≤60, hard limit 80
        goal_text = _shorten(goal_text, 80)
        short60 = _shorten(goal_text, 60)
        if len(goal_text) > 60 and len(short60) >= 10:
            goal_text = short60

        goals.append({
            'goal': goal_text,
            'sources': [it['row']['title'] for it in g['items']],
        })
        for it in g['items']:
            covered_ids.add(id(it['row']))

    uncovered = sum(1 for it in items if id(it['row']) not in covered_ids)
    return goals, uncovered
