"""Free, instant scoring that runs before any AI."""
import hashlib
import re

WEIGHTS = {"relevance": 0.40, "chance": 0.35, "financial": 0.15, "living": 0.10}
WORLDWIDE = ("worldwide", "anywhere", "global", "remote")


def _has(term, text):
    return re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text) is not None


def fingerprint(title, company, url, description=""):
    clean = lambda s: re.sub(r"[^\w]+", " ", (s or "").lower()).strip()
    if clean(company):
        key = clean(title) + "|" + clean(company)
        if "freelancer com" in key:
            key += "|" + url
    else:
        key = clean(title) + "|" + (url.split("?")[0].rstrip("/").lower() if url else clean(description)[:400])
    return hashlib.sha256(key.encode()).hexdigest()


def open_to(v, places):
    """False when a remote job is limited to places the user can't work from."""
    place = (v.get("location") or "").lower()
    if not places or not v.get("remote") or not place or any(w in place for w in WORLDWIDE):
        return True
    if "south africa" not in places:
        place = place.replace("south africa", "")
    return any(_has(p, place) for p in places)


def keyword_match(v, skill_set, profile_skills):
    """0-100 for one skill set. 0 means the skill set's own rules exclude it."""
    title, body = v["title"].lower(), (v.get("description") or "").lower()
    whole = f"{title}\n{body}"
    place = (v.get("location") or "").lower()
    if any(_has(w, title) for w in skill_set.exclude_list):
        return 0
    if skill_set.work != "both" and v.get("kind", "job") != skill_set.work:
        return 0
    remote = v.get("remote")
    if skill_set.place == "remote" and remote is False:
        return 0
    if skill_set.place == "onsite" and remote is True:
        return 0
    places = skill_set.location_list
    if places and place and not any(p in place for p in places) and not any(w in place for w in WORLDWIDE):
        return 0
    keys = list(dict.fromkeys([skill_set.name.lower(), *skill_set.keyword_list]))
    in_title = sum(_has(k, title) for k in keys)
    in_body = sum(_has(k, body) for k in keys)
    if not in_title and not in_body:
        return 0
    score = (45 if in_title else 0) + min(in_title - 1, 2) * 5 * bool(in_title) + min(in_body, 4) * 7
    skills = [s.lower() for s in profile_skills if len(s) > 1]
    score += min(sum(_has(s, whole) for s in skills), 6) * 4
    return min(score, 100)


def best_skill_set(v, skill_sets, profile_skills):
    scored = [(keyword_match(v, s, profile_skills), s) for s in skill_sets]
    return max(scored, key=lambda x: x[0], default=(0, None))


def overall_score(scores):
    known = {k: scores[k] for k in WEIGHTS if scores.get(k) is not None}
    if "relevance" not in known or "chance" not in known:
        return None
    return round(sum(known[k] * WEIGHTS[k] for k in known) / sum(WEIGHTS[k] for k in known))
