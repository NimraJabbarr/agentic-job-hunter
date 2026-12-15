"""Browser automation (Playwright) that fills and submits a job application form.

Generic on purpose: fields are found by their label/placeholder/name text instead of fixed
CSS selectors, so it works on Breezy, Lever, Greenhouse-style forms and survives layout changes.
It never reports success unless the page really confirms the submission.

Handles: text fields, file uploads, checkboxes, <select>, radio groups, repeatable
Work-History / Education blocks ("Add Position" buttons, inline or in a dialog), login walls
and CAPTCHAs (in a visible browser the user finishes those steps; the bot then continues).
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from pathlib import Path

log = logging.getLogger("jobhunter.autoapply")

APPLY_BUTTON = re.compile(r"^\s*(apply( now| for this (job|position|role))?|i'?m interested|apply here|quick apply)\s*$", re.I)
SUBMIT_BUTTON = re.compile(r"(submit|send application|apply|send)", re.I)
ADD_BUTTON = re.compile(r"^\s*\+?\s*add\b|add (another|more|position|experience|education|school|job|work)", re.I)
DIALOG_SAVE = re.compile(r"^\s*(save|add|done|ok|confirm|apply|submit)\b", re.I)
SUCCESS_TEXT = re.compile(r"(thank(s| you) for (applying|your application)|application (has been )?(received|submitted|sent)|"
                          r"successfully (applied|submitted)|we('| ha)ve received your)", re.I)
CAPTCHA_SELECTOR = "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha, [data-sitekey]"
CAPTCHA_TIMEOUT = 300  # 5 minutes for manual CAPTCHA / verification solving
CF_SELECTOR = "iframe[src*='challenges.cloudflare.com'], #challenge-form, #cf-challenge-running, .cf-turnstile"
CF_TEXT = re.compile(r"(just a moment|verify you are human|checking your browser|enable javascript and cookies)", re.I)
SKIP_TYPES = {"hidden", "submit", "button", "image", "search", "reset"}

SECTION_RULES = {
    "work": [("company", r"company|employer|organi[sz]ation"), ("title", r"title|position|role"),
             ("start", r"start|from"), ("end", r"\bend|until|\bto\b"),
             ("description", r"description|responsibilit|details|summary")],
    "education": [("school", r"school|university|institution|college"), ("degree", r"degree|qualification|diploma"),
                  ("field", r"field|major|study|subject"), ("start", r"start|from"),
                  ("end", r"\bend|until|\bto\b|graduat"), ("description", r"description|details")],
}

# Safe, generic answers for common dropdown/radio/checkbox questions (user answers always win).
DEFAULT_ANSWERS = [
    (r"hear about|how did you (find|hear)|source|vacancy", ["linkedin", "other online job boards", "job board", "website", "online", "other"]),
    (r"agree|consent|terms|privacy|accept|gdpr|confirm|acknowledge|certify|declare", ["yes", "agree", "i agree", "accept"]),
    (r"over.*18|at least 18|age.*18|18 years|legal age", ["yes", "i am", "true"]),
    (r"authorized to work|legally authorized|eligible to work|right to work", ["yes", "i am"]),
    (r"require.*sponsor|need.*sponsor|visa sponsor", ["yes", "true"]),
    (r"salary|compensation|expected.*pay|ctc|compensation expectation", ["100000"]),
    (r"gender|pronoun|race|ethnic|veteran|disability", ["prefer not", "decline", "do not wish", "other"]),
]

SECTION_JS = """el => {
  // Question legends (radio/checkbox groups) are not section titles, so they are ignored.
  const heads = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,legend,[role=heading],.section-title,.section-header')].filter(h =>
      h.tagName !== 'LEGEND' || !h.parentElement.querySelector('input[type=radio],input[type=checkbox]'));
  let last = null;
  for (const h of heads) {
    if (h === el || h.contains(el)) { last = h; continue; }
    if (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) last = h;
  }
  if (!last) return '';
  const s = last.innerText.toLowerCase();
  if (s.length > 50) return '';
  if (/education|school|academic|qualification/.test(s)) return 'education';
  if (/experience|employment|work|history|position/.test(s)) return 'work';
  return '';
}"""

# The smallest container that holds exactly one copy of this field = one repeatable block.
BLOCK_JS = """el => {
  if (!el.name) return el.closest('div,fieldset,li,section') || document.body;
  const sel = '[name="' + el.name + '"]';
  let n = el;
  while (n.parentElement && n.parentElement.querySelectorAll(sel).length <= 1) n = n.parentElement;
  return n;
}"""

DESCRIBE_JS = """el => {
  const sectionOf = %s;
  const labels = [];
  if (el.labels) for (const l of el.labels) labels.push(l.innerText.trim());
  const lb = el.getAttribute('aria-labelledby');
  if (lb) lb.split(' ').forEach(i => { const n = document.getElementById(i); if (n) labels.push(n.innerText.trim()); });
  const own = labels.join(' ').trim();
  let group = '';
  const fs = el.closest('fieldset');
  if (fs && fs.querySelector('legend')) group = fs.querySelector('legend').innerText.trim();
  if (!group) {
    let p = el.parentElement;
    for (let i = 0; i < 6 && p && !group; i++, p = p.parentElement) {
      const candidates = p.querySelectorAll('legend,label,.label,[class*=label],[class*=question],p,h3,h4,h5,span.question');
      for (const c of candidates) {
        const t = (c.innerText || '').trim();
        if (t && t !== own && !c.contains(el) && !c.querySelector('input,select,textarea')) {
          group = t;
          break;
        }
      }
    }
  }
  let near = '';
  if (!own) {
    const prev = el.previousElementSibling;
    if (prev && /^(LABEL|SPAN|DIV|P|STRONG|B)$/.test(prev.tagName)) near = prev.innerText.trim();
    if (!near) {
      const p = el.closest('div,li,fieldset,section');
      if (p) { const l = p.querySelector('label,legend,.label,[class*=label]'); if (l) near = l.innerText.trim(); }
    }
  }
  const ac = el.getAttribute('autocomplete') || '';
  const question = own || near || el.getAttribute('aria-label') || el.placeholder || el.name || el.id || '';
  const text = [own, near, group, el.getAttribute('aria-label') || '', el.placeholder || '', el.name || '', el.id || '', ac]
      .join(' ').toLowerCase();
  const ownLabel = el.labels && el.labels[0];
  const visible = !!(el.offsetWidth || el.offsetHeight || ((el.type === 'radio' || el.type === 'checkbox') && ownLabel && (ownLabel.offsetWidth || ownLabel.offsetHeight)));
  return {text, own: own.toLowerCase(), group: group.toLowerCase(), question: question.slice(0, 80),
          name: el.name || '', section: sectionOf(el),
          type: (el.type || el.tagName).toLowerCase(), tag: el.tagName.toLowerCase(),
          required: !!(el.required || el.getAttribute('aria-required') === 'true'),
          visible, filled: !!el.value, checked: !!el.checked};
}""" % SECTION_JS


class ApplyError(RuntimeError):
    pass


# ---------- pure helpers (unit tested without a browser) ----------
def headless_default() -> bool:
    return os.getenv("AUTO_APPLY_HEADLESS", "0").lower() in ("1", "true", "yes")


def manual_submit_default() -> bool:
    return os.getenv("AUTO_APPLY_MANUAL_SUBMIT", "1").lower() in ("1", "true", "yes")


def split_name(full: str) -> tuple[str, str]:
    parts = (full or "").split()
    return (parts[0], " ".join(parts[1:])) if parts else ("", "")


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def classify(text: str, kind: str) -> str:
    """Map a field description to the kind of data it wants."""
    if kind == "file":
        return "cover_file" if "cover" in text else "resume"
    rules = [
        ("email", r"e-?mail"),
        ("phone", r"phone|mobile|tel\b|telephone|whatsapp|contact.?number|\bcell\b"),
        ("first_name", r"first.?name|given.?name|fname|given-name"),
        ("last_name", r"last.?name|surname|family.?name|lname|family-name"),
        ("linkedin", r"linkedin"),
        ("github", r"github"),
        ("website", r"website|portfolio|personal (site|url)"),
        ("cover_letter", r"cover.?letter|message to|why .*(want|interested|like to|work|join|apply|this role|this position|company)|motivation|what excites you|tell us why"),
        ("skills", r"\bskills?\b|technologies|tech.?stack|competenc|proficienc"),
        ("country", r"\bcountry\b|nationality|citizenship"),
        ("location", r"city|location|address|where .*(live|based)"),
        ("summary", r"summary|about you|introduce|tell us about"),
    ]
    for label, pattern in rules:
        if re.search(pattern, text):
            return label
    if re.search(r"full.?name|your name|\bname\b", text) and not re.search(
        r"company|school|university|employer|reference|referrer|referred|manager|supervisor|emergency|spouse|guardian|recommender", text
    ):
        return "full_name"
    return ""


def classify_section(section: str, text: str) -> str:
    for key, pattern in SECTION_RULES.get(section, []):
        if re.search(pattern, text):
            return key
    return ""


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def is_present(text: str) -> bool:
    return bool(re.search(r"present|current|now|ongoing|till date|to date", text or "", re.I))


def format_date(text: str, input_type: str) -> str:
    """Turn a CV date ("Jan 2022", "2021", "03/2020") into what the input element accepts."""
    if not text or is_present(text):
        return ""
    year = re.search(r"(19|20)\d\d", text)
    if not year:
        return text if input_type not in ("month", "date") else ""
    month_name = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", text.lower())
    numeric = re.search(r"\b(\d{1,2})[/-](?:19|20)\d\d", text)
    month = MONTHS[month_name.group(1)] if month_name else int(numeric.group(1)) if numeric else 0
    month = month if 1 <= month <= 12 else 0
    if input_type == "month":
        return f"{year.group(0)}-{month or 1:02d}"
    if input_type == "date":
        return f"{year.group(0)}-{month or 1:02d}-01"
    return text


def pick_option(options: list[tuple[str, str]], wanted: list[str]) -> str | None:
    """options = [(value, label)]. Return the value whose label best matches any wanted text."""
    usable = [(v, norm(t)) for v, t in options if v and norm(t) and not re.match(r"^(select|choose|please|--)", norm(t))]
    for w in wanted:
        w = norm(w)
        for v, t in usable:
            if t == w:
                return v
        for v, t in usable:
            if w and (w in t or t in w):
                return v
    return None


def find_answer(question: str, answers: dict, extra_text: str = "") -> list[str]:
    """Candidate answers for a question: user's saved answers first, then safe defaults."""
    q, blob = norm(question), norm(f"{question} {extra_text}")
    found = []
    for key, value in (answers or {}).items():
        k = norm(key)
        if value and k and (k == q or k in blob):
            found.append(str(value))
    for pattern, candidates in DEFAULT_ANSWERS:
        if re.search(pattern, blob):
            found.extend(candidates)
    return found


def dummy_text_for(info: dict, data: dict) -> str:
    """Return a sensible dummy/default value for an unknown text/textarea/url/number field."""
    text = info.get("text") or ""
    kind = info.get("type") or "text"
    tag = info.get("tag") or "input"
    if kind == "email":
        return data.get("email") or "applicant@example.com"
    if kind == "tel":
        return data.get("phone") or "+923001234567"
    if kind == "date":
        return "2026-01-01"
    if kind == "month":
        return "2026-01"
    if re.search(r"twitter|x\.com|\bx\s*/\s*twitter|x profile", text):
        return "https://x.com" if kind == "url" else "N/A"
    if kind == "url" or re.search(r"portfolio|website|blog|dribbble|behance|gitlab|bitbucket|\burl\b|\blink\b", text):
        return data.get("website") or data.get("linkedin") or "https://example.com"
    if re.search(r"salary|compensation|pay\b|ctc|rate|expectation", text) and not re.search(r"currency", text):
        return "100000"
    if kind == "number" or re.search(r"years? of|experience|how many|months?\b", text):
        return "2"
    if re.search(r"notice|start.?date|availab|when can you", text):
        return "Immediate"
    if re.search(r"referrer|referred|referral", text):
        return "N/A"
    if tag == "textarea" or re.search(r"why|about|interest|motivat|describe|explain|tell us|project|accomplish|cover", text):
        return (data.get("cover_letter") or data.get("summary")
                or "I am excited about this opportunity and confident that my skills and experience align well with this role.")
    return "N/A"


def _fallback_option(options: list[tuple[str, str]], question: str) -> str | None:
    """Pick the safest default option when no explicit answer matched."""
    q = norm(question)
    if re.search(r"gender|pronoun|race|ethnic|veteran|disability", q):
        chosen = pick_option(options, ["prefer not", "decline", "do not wish", "other"])
        if chosen is not None:
            return chosen
    if re.search(r"felon|convict", q):
        chosen = pick_option(options, ["no", "false"])
        if chosen is not None:
            return chosen
    chosen = pick_option(options, ["yes", "linkedin", "other online job boards", "job board", "online", "agree", "other"])
    if chosen is not None:
        return chosen
    for v, t in options:
        nt = norm(t)
        if v and nt and not re.match(r"^(select|choose|please|--)", nt):
            return v
    return None


def _captcha_solved(page) -> bool:
    return bool(page.evaluate("""() => [...document.querySelectorAll(
        'textarea[name=g-recaptcha-response], textarea[name=h-captcha-response]')].some(t => t.value)"""))


def result(status: str, message: str, steps: list[str], missing: list[str] | None = None,
           reason: str | None = None) -> dict:
    payload = {"status": status, "message": message, "steps": steps, "missing": list(dict.fromkeys(missing or []))}
    if reason is not None:
        payload["reason"] = reason
    return payload


# ---------- form filling ----------
class FormFiller:
    def __init__(self, page, data: dict, steps: list[str], fill_defaults: bool = False):
        self.page, self.data, self.steps = page, data, steps
        self.fill_defaults = fill_defaults
        self.missing: list[str] = []
        self.answers = data.get("answers") or {}

    def note(self, text: str) -> None:
        log.info(text)
        self.steps.append(text)

    def values(self) -> dict:
        d = self.data
        first, last = split_name(d.get("name", ""))
        skills = d.get("skills")
        skills_text = ", ".join(skills) if isinstance(skills, list) else (skills or "")
        loc = d.get("location") or ""
        country = d.get("country") or (loc.split(",")[-1].strip() if "," in loc else loc)
        return {"email": d.get("email"), "phone": d.get("phone"), "first_name": first, "last_name": last,
                "full_name": d.get("name"), "linkedin": d.get("linkedin"), "github": d.get("github"),
                "website": d.get("website"), "cover_letter": d.get("cover_letter"),
                "country": country, "location": loc, "summary": d.get("summary"), "skills": skills_text}

    def fields(self):
        loc = self.page.locator("input, textarea, select")
        return [loc.nth(i) for i in range(loc.count())]

    # -- work history / education --
    def fill_entry(self, section: str, entry: dict) -> int:
        """Fill the first empty block of `section` from one entry. Returns fields filled (0 = no empty block)."""
        primary = {"work": ("company", "title"), "education": ("school", "degree")}[section]
        block = None
        for el in self.fields():  # an empty company/school field marks a block that still needs data
            try:
                info = el.evaluate(DESCRIBE_JS)
                if (info["section"] == section and info["visible"] and not info["filled"]
                        and info["type"] not in SKIP_TYPES | {"checkbox", "radio", "file"}
                        and classify_section(section, info["text"]) in primary):
                    block = el.evaluate_handle(BLOCK_JS)
                    break
            except Exception as exc:
                log.debug("block probe skipped: %s", exc)
        if block is None:
            return 0
        count = 0
        for el in self.fields():
            try:
                if not block.evaluate("(b, e) => b.contains(e)", el.element_handle()):
                    continue
                info = el.evaluate(DESCRIBE_JS)
                if info["section"] != section or info["type"] in SKIP_TYPES or not info["visible"]:
                    continue
                if info["type"] == "checkbox":
                    if is_present(entry.get("end", "")) and re.search(r"current|present|still", info["text"]) \
                            and not info["checked"]:
                        el.check()
                        count += 1
                    continue
                if info["filled"] or info["type"] in ("radio", "file"):
                    continue
                key = classify_section(section, info["text"])
                if not key:
                    continue
                value = entry.get(key, "")
                if key in ("start", "end"):
                    value = format_date(value, info["type"])
                if not value:
                    continue
                if info["tag"] == "select":
                    candidates = [value]
                    if section == "education" and key == "degree":
                        low = value.lower()
                        if re.search(r"\b(b\.?s\.?|b\.?sc|b\.?e\.?|b\.?tech|bachelor)", low):
                            candidates.extend(["bachelor", "bachelor's", "undergraduate"])
                        elif re.search(r"\b(m\.?s\.?|m\.?sc|m\.?tech|m\.?b\.?a|master)", low):
                            candidates.extend(["master", "master's", "graduate"])
                        elif re.search(r"\b(ph\.?d|doctor)", low):
                            candidates.extend(["phd", "doctorate"])
                    chosen = pick_option(el.evaluate("e => [...e.options].map(o => [o.value, o.text])"), candidates)
                    if chosen:
                        el.select_option(chosen)
                        count += 1
                    continue
                el.fill(value[:2000])
                count += 1
            except Exception as exc:
                log.debug("section field skipped: %s", exc)
        return count

    def click_add(self, section: str) -> bool:
        for role in ("button", "link"):
            buttons = self.page.get_by_role(role, name=ADD_BUTTON)
            for i in range(buttons.count()):
                btn = buttons.nth(i)
                try:
                    label = norm(btn.inner_text())
                    if re.search(r"education|school|degree", label):
                        kind = "education"
                    elif re.search(r"position|experience|job|employment|work|role", label):
                        kind = "work"
                    else:
                        kind = btn.evaluate(SECTION_JS)
                    if kind == section and btn.is_visible():
                        btn.click(timeout=3000)
                        self.page.wait_for_timeout(500)
                        return True
                except Exception as exc:
                    log.debug("add button skipped: %s", exc)
        return False

    def save_dialog(self) -> None:
        """Some ATS open 'Add Position' in a popup that needs its own Save button."""
        dialog = self.page.locator("[role=dialog]:visible, .modal:visible, dialog[open]")
        if dialog.count():
            try:
                dialog.first.get_by_role("button", name=DIALOG_SAVE).first.click(timeout=3000)
                self.page.wait_for_timeout(500)
            except Exception as exc:
                log.debug("dialog save skipped: %s", exc)

    def fill_section(self, section: str, entries: list[dict]) -> int:
        total = 0
        for entry in entries:
            got = self.fill_entry(section, entry)
            if got == 0:  # nothing empty on screen: ask the page for another block
                if not self.click_add(section):
                    break
                got = self.fill_entry(section, entry)
                if got == 0:
                    break
            self.save_dialog()
            total += 1
            self.note(f"{'Work history' if section == 'work' else 'Education'} entry bhari: "
                      f"{entry.get('company') or entry.get('school') or ''}")
        return total

    # -- dropdowns, radio groups, checkbox groups, custom ARIA buttons --
    def answer_select(self, el, info: dict) -> bool:
        options = el.evaluate("e => [...e.options].map(o => [o.value, o.text])")
        wanted = find_answer(info["question"], self.answers, info["text"])
        if re.search(r"country", info["text"]) and (self.data.get("country") or self.values().get("country")):
            wanted.insert(0, self.data.get("country") or self.values()["country"])
        chosen = pick_option(options, wanted)
        if not chosen and self.fill_defaults:
            chosen = _fallback_option(options, info["question"])
        if chosen:
            el.select_option(chosen)
            self.note(f"Dropdown chuna: {info['question']}")
            return True
        return False

    def _check_box_or_radio(self, el) -> None:
        try:
            el.check(force=True)
        except Exception:
            el.evaluate("e => e.click()")

    def answer_radio(self, el, info: dict, done: set) -> bool:
        group_key = info["name"] or info["group"]
        if group_key in done:
            return False
        done.add(group_key)
        question = info["group"] or info["question"]
        wanted = find_answer(question, self.answers, info["text"])
        radios = self.page.locator(f"input[type=radio][name='{info['name']}']") if info["name"] else None
        if radios is None or not radios.count():
            return False
        options, any_required = [], False
        for i in range(radios.count()):
            r = radios.nth(i)
            d = r.evaluate(DESCRIBE_JS)
            options.append((str(i), d["own"] or d["text"]))
            any_required = any_required or d["required"]
            if d["checked"]:
                return False
        chosen = pick_option(options, wanted)
        if chosen is None and self.fill_defaults:
            chosen = _fallback_option(options, question)
        if chosen is not None:
            self._check_box_or_radio(radios.nth(int(chosen)))
            self.note(f"Option chuni: {question[:50]}")
            return True
        elif any_required:
            self.missing.append(question[:80] or "radio question")
        return False

    def answer_checkboxes(self, checkbox_items: list[tuple], done_groups: set) -> int:
        """Handle both checkbox groups (e.g. 'Where did you hear...') and standalone checkboxes."""
        filled = 0
        groups: dict[str, list[tuple]] = {}
        for el, info in checkbox_items:
            gkey = info["group"] or (info["name"] if info["name"] else "")
            if gkey:
                groups.setdefault(f"g:{gkey}", []).append((el, info))
            else:
                groups.setdefault(f"s:{len(groups)}", []).append((el, info))

        for gkey, items in groups.items():
            if gkey in done_groups:
                continue
            done_groups.add(gkey)
            if len(items) > 1:
                if any(inf["checked"] for _, inf in items):
                    continue
                question = items[0][1]["group"] or items[0][1]["question"]
                wanted = find_answer(question, self.answers, " ".join(inf["text"] for _, inf in items))
                options = [(str(i), inf["own"] or inf["text"]) for i, (_, inf) in enumerate(items)]
                chosen = pick_option(options, wanted)
                if chosen is None and self.fill_defaults:
                    chosen = _fallback_option(options, question)
                if chosen is not None:
                    self._check_box_or_radio(items[int(chosen)][0])
                    filled += 1
                    self.note(f"Checkbox chuna: {question[:50]}")
                elif any(inf["required"] for _, inf in items):
                    self.missing.append(question[:80] or "checkbox question")
            else:
                el, info = items[0]
                if info["checked"]:
                    continue
                if re.search(r"agree|consent|terms|privacy|accept|gdpr|confirm|acknowledge|certify|declare|over.*18|at least 18", info["text"]):
                    self._check_box_or_radio(el)
                    filled += 1
                    self.note(f"Checkbox tick kiya: {info['question'][:50]}")
                elif self.fill_defaults and info["required"]:
                    self._check_box_or_radio(el)
                    filled += 1
                    self.note(f"Checkbox tick kiya: {info['question'][:50]}")
                elif info["required"]:
                    self.missing.append(info["question"] or "checkbox")
        return filled

    def answer_custom_groups(self) -> int:
        """Handle modern ATS custom button/ARIA radio groups (e.g. AshbyHQ Yes/No buttons)."""
        filled = 0
        seen_radiogroups: set[tuple[str, int]] = set()
        for _ in range(30):
            clicked_any = False
            try:
                groups = self.page.locator("[role=radiogroup]:visible")
                count = groups.count()
                for gi in range(count):
                    grp = groups.nth(gi)
                    try:
                        info = grp.evaluate("""g => {
                            const lb = g.getAttribute('aria-labelledby');
                            let q = g.getAttribute('aria-label') || '';
                            if (!q && lb) {
                                q = lb.split(' ').map(id => document.getElementById(id)?.innerText || '').join(' ').trim();
                            }
                            let p = g.parentElement;
                            for (let i = 0; i < 4 && p && !q; i++, p = p.parentElement) {
                                const lbl = p.querySelector('label,legend,p,h3,h4,h5,[class*=label],[class*=question]');
                                if (lbl && !g.contains(lbl) && !lbl.contains(g)) q = lbl.innerText.trim();
                            }
                            const btns = [...g.querySelectorAll('[role=radio],button')];
                            const anyChecked = btns.some(b =>
                                b.getAttribute('aria-checked') === 'true' ||
                                b.getAttribute('aria-pressed') === 'true' ||
                                b.getAttribute('data-selected') === 'true' ||
                                b.getAttribute('data-state') === 'checked' ||
                                /(?:^|[^a-z0-9])(selected|active|checked)(?:$|[^a-z0-9])/i.test(b.className || '')
                            );
                            const opts = btns.map((b, idx) => [String(idx), (b.innerText || b.getAttribute('aria-label') || '').trim()]);
                            return {question: q, anyChecked, opts};
                        }""")
                        key = (norm(info["question"]), gi)
                        if key in seen_radiogroups:
                            continue
                        seen_radiogroups.add(key)
                        if info["anyChecked"] or not info["opts"]:
                            continue
                        wanted = find_answer(info["question"], self.answers)
                        chosen = pick_option(info["opts"], wanted)
                        if chosen is None:
                            labels = {norm(t) for _, t in info["opts"]}
                            if "yes" in labels and "no" in labels:
                                chosen = pick_option(info["opts"], ["yes"])
                            elif self.fill_defaults:
                                chosen = _fallback_option(info["opts"], info["question"])
                        if chosen is not None:
                            btn_loc = grp.locator("[role=radio],button").nth(int(chosen))
                            try:
                                btn_loc.click(timeout=3000)
                            except Exception:
                                btn_loc.click(force=True, timeout=3000)
                            filled += 1
                            clicked_any = True
                            self.note(f"Option chuni: {info['question'][:50] or 'radio group'}")
                            if hasattr(self.page, "wait_for_timeout"):
                                self.page.wait_for_timeout(150)
                            break
                    except Exception as exc:
                        log.debug("custom radiogroup skipped: %s", exc)
            except Exception as exc:
                log.debug("custom radiogroup scan skipped: %s", exc)
            if not clicked_any:
                break

        # Fallback for ATS forms (e.g. AshbyHQ) that render Yes/No as plain <button> pairs without role=radiogroup.
        # Re-scan after each click so React re-renders / conditional questions don't wipe data-jh-yesno attributes.
        if hasattr(self.page, "evaluate"):
            attempted_yesno: set[tuple[str, int]] = set()
            for _ in range(30):
                try:
                    yesno_groups = self.page.evaluate("""() => {
                        document.querySelectorAll('[data-jh-yesno]').forEach(el => el.removeAttribute('data-jh-yesno'));
                        const isVis = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                        const isYes = t => /^(yes|true)$/i.test((t || '').trim());
                        const isNo = t => /^(no|false)$/i.test((t || '').trim());
                        const isSelected = b => (
                            b.getAttribute('aria-checked') === 'true' ||
                            b.getAttribute('aria-pressed') === 'true' ||
                            b.getAttribute('data-selected') === 'true' ||
                            b.getAttribute('data-state') === 'checked' ||
                            /(?:^|[^a-z0-9])(selected|active|checked)(?:$|[^a-z0-9])/i.test(b.className || '')
                        );
                        const seen = new Set();
                        const results = [];
                        const allBtns = [...document.querySelectorAll('button, [role=button], [role=radio]')].filter(isVis);
                        for (const btn of allBtns) {
                            if (btn.closest('[role=radiogroup]')) continue;
                            if (!isYes(btn.innerText || btn.getAttribute('aria-label'))) continue;
                            let box = btn.parentElement;
                            let found = null;
                            for (let depth = 0; depth < 3 && box && !/^(FORM|MAIN|BODY|HTML)$/.test(box.tagName); depth++, box = box.parentElement) {
                                const inner = [...box.querySelectorAll('button, [role=button], [role=radio]')].filter(isVis);
                                if (inner.length >= 2 && inner.length <= 4 && inner.some(b => isNo(b.innerText || b.getAttribute('aria-label')))) {
                                    found = {box, inner};
                                    break;
                                }
                            }
                            if (!found || seen.has(found.box)) continue;
                            seen.add(found.box);
                            if (found.inner.some(isSelected)) continue;
                            let q = '';
                            let anc = found.box.parentElement;
                            for (let i = 0; i < 4 && anc && !q; i++, anc = anc.parentElement) {
                                const lbl = anc.querySelector('label,legend,p,h3,h4,h5,[class*=label],[class*=question]');
                                if (lbl && !found.box.contains(lbl) && !lbl.contains(found.box)) {
                                    q = (lbl.innerText || '').trim();
                                }
                            }
                            const idx = results.length;
                            const opts = found.inner.map((b, bi) => {
                                b.setAttribute('data-jh-yesno', `${idx}:${bi}`);
                                return [String(bi), (b.innerText || b.getAttribute('aria-label') || '').trim()];
                            });
                            results.push({idx, question: q, opts});
                        }
                        return results;
                    }""")
                except Exception as exc:
                    log.debug("yes/no button group scan skipped: %s", exc)
                    break

                clicked_any = False
                occ_counts: dict[str, int] = {}
                for item in yesno_groups or []:
                    q_norm = norm(item["question"])
                    occ = occ_counts.get(q_norm, 0)
                    occ_counts[q_norm] = occ + 1
                    key = (q_norm, occ) if q_norm else ("", item["idx"])
                    if key in attempted_yesno:
                        continue
                    attempted_yesno.add(key)
                    try:
                        wanted = find_answer(item["question"], self.answers)
                        chosen = pick_option(item["opts"], wanted)
                        if chosen is None:
                            chosen = pick_option(item["opts"], ["yes", "true"])
                        if chosen is not None:
                            sel = f'[data-jh-yesno="{item["idx"]}:{chosen}"]'
                            btn_loc = self.page.locator(sel).first
                            try:
                                btn_loc.click(timeout=3000)
                            except Exception:
                                btn_loc.click(force=True, timeout=3000)
                            filled += 1
                            clicked_any = True
                            self.note(f"Option chuni: {item['question'][:50] or 'Yes/No'}")
                            if hasattr(self.page, "wait_for_timeout"):
                                self.page.wait_for_timeout(150)
                            break
                    except Exception as exc:
                        log.debug("yes/no button group skipped: %s", exc)
                if not clicked_any:
                    break
        return filled

    # -- everything --
    def fill_all(self) -> int:
        filled = 0
        for section, key in (("work", "work_history"), ("education", "education")):
            if self.data.get(key):
                filled += self.fill_section(section, self.data[key][:5])

        vals, done_radios, checkbox_items = self.values(), set(), []
        for el in self.fields():
            try:
                info = el.evaluate(DESCRIBE_JS)
                kind = info["type"]
                if kind in SKIP_TYPES:
                    continue
                if kind == "file":
                    path = self.data.get("cover_file") if classify(info["text"], "file") == "cover_file" \
                        else self.data.get("resume_file")
                    if path:
                        el.set_input_files(path)
                        filled += 1
                        self.note(f"File attach hui: {Path(path).name}")
                    continue
                if not info["visible"]:
                    continue
                if info["section"] in SECTION_RULES:  # left over: no data for it
                    if info["required"] and not info["filled"] and kind not in ("radio", "checkbox"):
                        if self.fill_defaults:
                            el.fill(dummy_text_for(info, self.data)[:5000])
                            filled += 1
                        else:
                            self.missing.append(info["question"] or f"{info['section']} field")
                    continue
                if kind == "radio":
                    if self.answer_radio(el, info, done_radios):
                        filled += 1
                    continue
                if info["tag"] == "select":
                    if el.evaluate("e => e.selectedIndex > 0 && !!e.value"):
                        continue
                    if self.answer_select(el, info):
                        filled += 1
                    elif info["required"]:
                        self.missing.append(info["question"] or "dropdown")
                    continue
                if kind == "checkbox":
                    checkbox_items.append((el, info))
                    continue
                if info["filled"]:
                    continue
                label = classify(info["text"], kind)
                value = vals.get(label) if label else None
                if not value:  # a question the user already answered once
                    known = find_answer(info["question"], self.answers)
                    value = known[0] if known else None
                if not value and self.fill_defaults:
                    value = dummy_text_for(info, self.data)
                if value:
                    el.fill(str(value)[:5000])
                    filled += 1
                    self.note(f"Field bhari: {label or info['question']}")
                elif info["required"]:
                    self.missing.append(info["question"] or "unknown field")
            except Exception as exc:  # one odd field must not stop the whole form
                log.debug("field skipped: %s", exc)

        if checkbox_items:
            filled += self.answer_checkboxes(checkbox_items, set())
        filled += self.answer_custom_groups()
        return filled


# ---------- navigation ----------
def _debug(msg: str, *args) -> None:
    text = msg % args if args else msg
    log.info(text)
    print(f"[autoapply] {text}", flush=True)


def _is_jobleads(page) -> bool:
    return "jobleads." in (page.url or "").lower()


def _has_form(page) -> bool:
    if _is_jobleads(page):
        return False
    if _login_wall(page):
        return False
    return page.locator("input[type=email]:visible, input[name*=email i]:visible, input[type=file]").count() > 0


APPLY_NOW = re.compile(r"apply\s*now", re.I)
APPLY_LOOSE = re.compile(r"\bapply\b|i'?m interested", re.I)  # "Apply on employer site" etc.
APPLY_SKIP = re.compile(r"filter|saved|alert|linkedin|google|facebook|sign ?in|log ?in", re.I)
MAX_HOPS = 3  # e.g. JobLeads -> redirect page -> employer / Breezy form


def _collect_visible(loc, bucket: list, limit: int = 6) -> None:
    for btn in loc.all()[:limit]:
        try:
            label = btn.inner_text() or btn.get_attribute("aria-label") or ""
            if btn.is_visible() and not APPLY_SKIP.search(label):
                bucket.append(btn)
        except Exception:
            continue


def _apply_candidates(page) -> list:
    """Visible Apply buttons/links, exact 'Apply now' / 'Apply' wording first, looser wording after."""
    exact, loose = [], []
    for role in ("button", "link"):
        _collect_visible(page.get_by_role(role, name=APPLY_BUTTON), exact)
    _collect_visible(page.locator("button, a, [role=button]").filter(has_text=APPLY_NOW), exact)
    _collect_visible(page.locator("text=/^\\s*apply\\s*now\\s*$/i"), exact)
    for role in ("button", "link"):
        _collect_visible(page.get_by_role(role, name=APPLY_LOOSE), loose)
    if not exact and not loose:
        _collect_visible(page.locator("a, button, [role=button]").filter(has_text=APPLY_LOOSE), loose)
    if not exact and not loose and _is_jobleads(page):
        _collect_visible(page.locator("a, button, [role=button]").filter(has_text=re.compile(r"^\s*view\s*↗?\s*$", re.I)), loose)
    return exact + loose


ATS_HINT = re.compile(
    r"greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|breezy\.hr|"
    r"smartrecruiters\.com|icims\.com|myworkdayjobs\.com|recruitee\.com|jobvite\.com|taleo\.net",
    re.I,
)


def _extract_apply_url(page, btn, old_url: str) -> str | None:
    """Inspect the clicked element and page HTML for a target='_blank', data-*, or window.open URL."""
    candidates: list[str] = []
    if hasattr(btn, "evaluate"):
        try:
            raw = btn.evaluate("""el => {
                const urls = [];
                const add = u => { if (u && typeof u === 'string') urls.push(u.trim()); };
                add(el.getAttribute('href'));
                const link = el.closest('a') || el.querySelector('a');
                if (link) add(link.getAttribute('href'));
                for (const attr of ['data-url', 'data-href', 'data-apply-url', 'data-link', 'formaction']) {
                    add(el.getAttribute(attr));
                }
                const oc = el.getAttribute('onclick') || '';
                const m = oc.match(/(?:window\\.open|location\\.href\\s*=)\\s*\\(?['"]([^'"]+)['"]/i);
                if (m) add(m[1]);
                return urls.map(u => {
                    try { return new URL(u, window.location.href).href; } catch { return ''; }
                }).filter(Boolean);
            }""")
            if isinstance(raw, list):
                candidates.extend(raw)
        except Exception as exc:
            _debug("Button HTML inspect skipped: %s", exc)

    if hasattr(page, "evaluate"):
        try:
            dom_links = page.evaluate("""() => {
                const out = [];
                for (const a of document.querySelectorAll('a[target="_blank"][href], a[href]')) {
                    const href = a.href || '';
                    if (!/^https?:/i.test(href)) continue;
                    const txt = (a.innerText || a.getAttribute('aria-label') || '').trim();
                    const blank = a.getAttribute('target') === '_blank';
                    out.push({href, txt, blank});
                }
                return out;
            }""")
            if isinstance(dom_links, list):
                current_host = re.sub(r"^www\.", "", (old_url.split("/")[2] if "://" in old_url else "").lower())
                for item in dom_links:
                    href = item.get("href", "")
                    txt = item.get("txt", "")
                    blank = bool(item.get("blank"))
                    if ATS_HINT.search(href):
                        candidates.append(href)
                    elif blank and (APPLY_LOOSE.search(txt) or (current_host and current_host not in href.lower())):
                        candidates.append(href)
        except Exception as exc:
            _debug("Page link inspect skipped: %s", exc)

    if not candidates and hasattr(page, "content"):
        try:
            html = page.content() or ""
            for match in re.finditer(r"window\.open\(\s*['\"](https?://[^'\"]+)['\"]", html, re.I):
                candidates.append(match.group(1))
        except Exception:
            pass

    for url in candidates:
        if isinstance(url, str) and url.startswith(("http://", "https://")) and url != old_url:
            return url
    return None


def _perform_click(btn, force: bool = False) -> None:
    if not force:
        btn.click(timeout=5000)
        return
    try:
        btn.click(force=True, timeout=3000)
        return
    except TypeError:
        btn.click(timeout=3000)
        return
    except Exception:
        if hasattr(btn, "evaluate"):
            btn.evaluate("el => el.click()")
            return
        raise


def _try_click_apply(page, context, btn, label: str, old_url: str, force: bool = False):
    """Click Apply and wait up to 3s for a new tab, same-tab redirect, or inline form."""
    click_failed = False
    new_tab_opened = False
    try:
        expecter = (
            context.expect_page(timeout=3000)
            if hasattr(context, "expect_page")
            else page.expect_popup(timeout=3000)
        )
        with expecter as new_page_info:
            try:
                _perform_click(btn, force=force)
            except Exception as exc:
                click_failed = True
                _debug("Apply click failed (%r, force=%s): %s", label, force, exc)
                raise
        target = new_page_info.value
        new_tab_opened = True
        _debug("Naya tab khula: %s (URL: %s)", new_tab_opened, target.url)
        target.set_default_timeout(15000)
        try:
            target.bring_to_front()
        except Exception:
            pass
        return target, f"Apply '{label}' dabaya: naya tab khula"
    except Exception:
        _debug("Naya tab khula: %s (force=%s)", new_tab_opened, force)
        if click_failed:
            return None, ""
        if page.url == old_url and not _has_form(page):
            page.wait_for_timeout(1500)
        _debug("Same-tab URL check: old=%s new=%s", old_url, page.url)
        if page.url != old_url:
            return page, f"Apply '{label}' dabaya: usi tab mein redirect hua"
        if _has_form(page):
            return page, f"Apply '{label}' dabaya: usi tab mein form khula"
        return None, ""


def _open_form(page, context, steps: list[str] | None = None):
    """JobLeads/Remotive have no form: find Apply, click it, catch the new tab (or same-tab redirect), repeat until a form shows."""
    steps = steps if steps is not None else []
    page.wait_for_load_state("domcontentloaded")
    for hop in range(MAX_HOPS):
        _debug("Hop %d | Current URL: %s", hop + 1, page.url)
        if _has_form(page):
            _debug("Application form mil gaya: %s", page.url)
            return page
        candidates = _apply_candidates(page)
        if not candidates and hop == 0:
            try:
                page.wait_for_load_state("networkidle", timeout=4000)
            except Exception:
                pass
            candidates = _apply_candidates(page)
        _debug("Apply button dhoonda: %s (candidates=%d)", bool(candidates), len(candidates))
        moved = False
        for btn in candidates[:4]:
            old_url = page.url
            try:
                label = norm(btn.inner_text() or btn.get_attribute("aria-label") or "")[:40]
                _debug("Apply button try kar raha hoon: %r", label)
                if hasattr(btn, "wait_for"):
                    btn.wait_for(state="visible", timeout=3000)
                try:
                    btn.scroll_into_view_if_needed(timeout=2000)
                except Exception:
                    pass

                target, step_msg = _try_click_apply(page, context, btn, label, old_url, force=False)
                if target is None:
                    _debug("Normal click se 3s mein kuch nahi hua; JS/force click try kar raha hoon: %r", label)
                    target, step_msg = _try_click_apply(page, context, btn, label, old_url, force=True)
                if target is None and hasattr(btn, "evaluate"):
                    # Also try direct DOM el.click() if force=True didn't trigger JS handlers
                    try:
                        expecter = (
                            context.expect_page(timeout=3000)
                            if hasattr(context, "expect_page")
                            else page.expect_popup(timeout=3000)
                        )
                        with expecter as new_page_info:
                            btn.evaluate("el => el.click()")
                        target = new_page_info.value
                        target.set_default_timeout(15000)
                        try:
                            target.bring_to_front()
                        except Exception:
                            pass
                        step_msg = f"Apply '{label}' dabaya (JS): naya tab khula"
                    except Exception:
                        if page.url != old_url:
                            target, step_msg = page, f"Apply '{label}' dabaya (JS): usi tab mein redirect hua"
                        elif _has_form(page):
                            target, step_msg = page, f"Apply '{label}' dabaya (JS): usi tab mein form khula"

                if target is None:
                    extracted = _extract_apply_url(page, btn, old_url)
                    if extracted:
                        _debug("HTML/JS inspection se apply URL mila: %s", extracted)
                        page.goto(extracted, wait_until="domcontentloaded")
                        target = page
                        step_msg = f"Apply '{label}' HTML/JS link se page khula"

                if target is None:
                    continue

                steps.append(step_msg)
                target.wait_for_load_state("domcontentloaded")
                try:
                    target.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                for _ in range(3):
                    if target is page or (target.url != "about:blank" and not _is_jobleads(target)):
                        break
                    target.wait_for_timeout(2000)
                    try:
                        target.wait_for_load_state("domcontentloaded", timeout=5000)
                    except Exception:
                        pass
                _debug("Destination URL: %s", target.url)
                steps.append(f"Destination: {target.url}")
                page, moved = target, True
                break
            except Exception as exc:
                _debug("Apply click skipped: %s", exc)
        if not moved:
            break
    return page


def _login_wall(page) -> bool:
    url = (page.url or "").lower()
    if re.search(r"/(login|signin|sign-in|auth)\b", url):
        return True
    return page.locator("input[type=password]").count() > 0


def _is_human_challenge(page) -> bool:
    try:
        if page.locator(CF_SELECTOR).count() > 0:
            return True
        if CF_TEXT.search(page.title() or ""):
            return True
        body = page.inner_text("body")[:500]
        return bool(CF_TEXT.search(body))
    except Exception:
        return False


def _human_gate(page) -> str | None:
    if _is_human_challenge(page):
        return "challenge"
    if _login_wall(page):
        return "login"
    try:
        if page.locator(CAPTCHA_SELECTOR).count() > 0 and not _captcha_solved(page):
            return "captcha"
    except Exception:
        pass
    return None


def _wait_for_human(page, headless: bool, wait_seconds: int, steps: list[str], gate: str,
                    status_callback=None) -> str:
    """Wait for the user to clear a verification/login/captcha gate in a visible browser.

    Returns 'cleared', 'headless', or 'abandoned'.
    """
    if headless:
        return "headless"
    labels = {
        "challenge": "Cloudflare detected. Please solve the captcha in the opened browser window. Waiting for you...",
        "login": "Login required: please sign in in the opened browser window. Waiting for you...",
        "captcha": "CAPTCHA detected. Please solve the captcha in the opened browser window. Waiting for you...",
    }
    msg = labels.get(gate, "Manual verification required in the opened browser window.")
    _debug("%s (timeout=%ds)", msg, wait_seconds)
    steps.append(msg)
    if status_callback:
        try:
            status_callback({
                "status": "needs_manual_verification",
                "gate": gate,
                "message": msg,
                "steps": list(steps),
            })
        except Exception as exc:
            log.debug("status_callback failed: %s", exc)
    try:
        page.bring_to_front()
    except Exception:
        pass
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        try:
            if hasattr(page, "is_closed") and page.is_closed():
                return "abandoned"
            if _human_gate(page) is None:
                break
            page.wait_for_timeout(1500)
        except Exception:
            return "abandoned"
    try:
        cleared = _human_gate(page) is None
    except Exception:
        return "abandoned"
    if cleared:
        steps.append("Verification/Login complete: continuing application")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        if status_callback:
            try:
                status_callback({
                    "status": "running",
                    "message": "Verification complete. Continuing form fill...",
                    "steps": list(steps),
                })
            except Exception as exc:
                log.debug("status_callback failed: %s", exc)
        return "cleared"
    return "abandoned"


def _wait_for_manual_submit(page, wait_seconds: int, steps: list[str], status_callback=None) -> str:
    """Wait for the user to review the filled form and click Submit in the visible browser.

    Returns 'submitted', 'abandoned', or 'timeout'.
    """
    msg = ("Form bhar diya gaya hai! Browser mein review karein, CAPTCHA (agar ho) solve karein, "
           "aur khud Submit button dabayein.")
    _debug("%s (timeout=%ds)", msg, wait_seconds)
    steps.append("Form bhar diya gaya hai: user ke manual submit ka intezar")
    if status_callback:
        try:
            status_callback({
                "status": "ready_to_submit",
                "message": msg,
                "steps": list(steps),
            })
        except Exception as exc:
            log.debug("status_callback failed: %s", exc)
    try:
        page.bring_to_front()
    except Exception:
        pass
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        try:
            if hasattr(page, "is_closed") and page.is_closed():
                return "abandoned"
            body = page.inner_text("body")
            if SUCCESS_TEXT.search(body):
                try:
                    page.wait_for_timeout(1200)
                except Exception:
                    pass
                return "submitted"
            page.wait_for_timeout(1000)
        except Exception as exc:
            if hasattr(page, "is_closed") and page.is_closed():
                return "abandoned"
            if "Target page, context or browser has been closed" in str(exc):
                return "abandoned"
            try:
                page.wait_for_timeout(500)
            except Exception:
                return "abandoned"
    return "timeout"


def default_profile_dir() -> str:
    return str(Path(__file__).resolve().parent.parent / "data" / "browser_profile")


def _launch_context(playwright_obj, profile_dir: str, headless: bool):
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    return playwright_obj.chromium.launch_persistent_context(
        profile_dir,
        headless=headless,
        viewport={"width": 1280, "height": 900},
        args=["--disable-popup-blocking", "--disable-blink-features=AutomationControlled"],
    )


def _save_storage_state(context, profile_dir: str) -> None:
    try:
        Path(profile_dir).mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(Path(profile_dir) / "storage_state.json"))
    except Exception:
        pass


def _handle_human_gate(playwright_obj, context, page, profile_dir: str, headless: bool,
                       wait_seconds: int, steps: list[str], gate: str, status_callback=None):
    """Handle a detected verification wall. Relaunches with headless=False if needed."""
    if headless:
        resume_url = getattr(page, "url", "") or ""
        steps.append("Verification wall detected: switching to visible browser (headless=False)")
        _debug("Switching to headless=False for manual verification on %s", resume_url)
        _save_storage_state(context, profile_dir)
        try:
            context.close()
        except Exception:
            pass
        headless = False
        context = _launch_context(playwright_obj, profile_dir, headless=False)
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(15000)
        if resume_url and resume_url != "about:blank":
            page.goto(resume_url, wait_until="domcontentloaded")
        gate = _human_gate(page)
        if not gate:
            _save_storage_state(context, profile_dir)
            return context, page, headless, "cleared"

    outcome = _wait_for_human(page, headless, wait_seconds, steps, gate, status_callback=status_callback)
    if outcome == "cleared":
        _save_storage_state(context, profile_dir)
    return context, page, headless, outcome


def _dismiss_blocking_modals(page, steps: list[str] | None = None) -> bool:
    """Close any open <dialog> or onboarding popup modal (e.g. Jobicy social-onboarding-modal) blocking submit."""
    modal_selectors = (
        "#social-onboarding-modal:visible",
        "dialog[open]",
        "[role=dialog]:visible",
        ".modal:visible",
    )
    dismissed = False
    for sel in modal_selectors:
        try:
            modal = page.locator(sel)
            if not modal.count():
                continue
        except Exception:
            continue
        # Don't close a dialog that actually holds the form's submit button.
        try:
            if modal.first.locator("button[type=submit], input[type=submit]").count():
                continue
        except Exception:
            pass
        close_btn = page.locator(
            'dialog button[aria-label="Close"], '
            '#social-onboarding-modal button[aria-label="Close"], '
            '[role="dialog"] button[aria-label="Close"], '
            'dialog button.close, dialog .close'
        ).first
        try:
            if close_btn.count():
                close_btn.click(timeout=2000)
                dismissed = True
                _debug("Blocking modal close button clicked (%s)", sel)
                break
        except Exception as exc:
            _debug("Modal close button click failed (%s): %s", sel, exc)
        try:
            page.keyboard.press("Escape")
            dismissed = True
            _debug("Blocking modal dismissed with Escape (%s)", sel)
            break
        except Exception as exc:
            _debug("Modal Escape key failed (%s): %s", sel, exc)
    if dismissed:
        if steps is not None:
            steps.append("Popup modal band kiya")
        try:
            page.wait_for_timeout(300)
        except Exception:
            pass
    return dismissed


def run(job_url: str, data: dict, headless: bool | None = None, profile_dir: str | None = None,
        wait_seconds: int = CAPTCHA_TIMEOUT, status_callback=None,
        manual_submit: bool | None = None) -> dict:
    """Returns {"status": "applied"|"failed"|"failed_verification", "message", "steps", "missing"}."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ApplyError("Playwright install nahi. Chalayein: pip install playwright && playwright install chromium") from exc

    headless = headless_default() if headless is None else headless
    if manual_submit is None:
        manual_submit = (not headless) and manual_submit_default()
    profile_dir = profile_dir or default_profile_dir()
    steps: list[str] = []
    if not job_url or not re.match(r"^https?://", str(job_url).strip(), re.I):
        return result("failed", "Invalid URL / Form not found", steps, reason="Invalid URL / Form not found")
    with sync_playwright() as p:
        # A persistent profile keeps logins/cookies, so the user signs in or solves Cloudflare only once.
        context = _launch_context(p, profile_dir, headless)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(15000)
            try:
                resp = page.goto(job_url, wait_until="domcontentloaded")
            except Exception as exc:
                _debug("Job page load nahi ho saka (%s): %s", job_url, exc)
                return result("failed", "Invalid URL / Form not found", steps, reason="Invalid URL / Form not found")
            status_code = getattr(resp, "status", 200) if resp is not None else 200
            if status_code == 400 or (status_code >= 400 and not _human_gate(page)):
                _debug("Job page returned HTTP %s: %s", status_code, job_url)
                return result("failed", "Invalid URL / Form not found", steps, reason="Invalid URL / Form not found")
            _debug("Job page khul gaya: %s (headless=%s)", page.url, headless)
            steps.append("Job page khul gaya")

            gate = _human_gate(page)
            if gate:
                context, page, headless, outcome = _handle_human_gate(
                    p, context, page, profile_dir, headless, wait_seconds, steps, gate, status_callback
                )
                if outcome != "cleared":
                    return result(
                        "failed_verification",
                        "Manual verification was not completed or was abandoned.",
                        steps,
                    )

            page = _open_form(page, context, steps)

            if not _has_form(page):
                gate = _human_gate(page)
                if gate:
                    context, page, headless, outcome = _handle_human_gate(
                        p, context, page, profile_dir, headless, wait_seconds, steps, gate, status_callback
                    )
                    if outcome != "cleared":
                        return result(
                            "failed_verification",
                            "Manual verification was not completed or was abandoned.",
                            steps,
                        )
                    page = _open_form(page, context, steps)

            if _is_jobleads(page):
                _debug("JobLeads se bahar nahi nikal sake (%s); form fill skip kiya.", page.url)
                return result(
                    "failed",
                    "JobLeads par 'Apply now' button click karke naya application page nahi khul saka. "
                    "Visible browser mein check karein ke login ya popup block to nahi.",
                    steps,
                )

            _debug("Form filling shuru | Current URL: %s", page.url)
            fill_defaults = manual_submit or os.getenv("AUTO_APPLY_FILL_DEFAULTS", "0").lower() in ("1", "true", "yes")
            filler = FormFiller(page, data, steps)
            filler.fill_defaults = fill_defaults
            if filler.fill_all() == 0:
                return result("failed", "Is page par application form nahi mila.", steps, reason="Invalid URL / Form not found")
            if filler.missing:
                return result("failed", "Yeh cheez CV mein nahi mili, please add karein: " + ", ".join(dict.fromkeys(filler.missing)),
                              steps, filler.missing)

            _dismiss_blocking_modals(page, steps)

            submit = page.locator("button[type=submit], input[type=submit]").first
            if not submit.count():
                submit = page.get_by_role("button", name=SUBMIT_BUTTON).last
            if not submit.count():
                return result("failed", "Submit button nahi mila.", steps)

            if manual_submit:
                try:
                    submit.scroll_into_view_if_needed(timeout=2000)
                except Exception:
                    pass
                outcome = _wait_for_manual_submit(page, wait_seconds, steps, status_callback=status_callback)
                if outcome == "submitted":
                    steps.append("User ne khud Submit dabaya")
                    return result("applied", "Application submit ho gayi.", steps)
                if outcome == "abandoned":
                    return result("failed", "Browser band ho gaya submit confirm hone se pehle.", steps)
                return result("failed_verification", "Manual submit ka time khatam ho gaya (timeout).", steps)

            if page.locator(CAPTCHA_SELECTOR).count() and not _captcha_solved(page):
                context, page, headless, outcome = _handle_human_gate(
                    p, context, page, profile_dir, headless, wait_seconds, steps, "captcha", status_callback
                )
                if outcome != "cleared":
                    return result("failed_verification", "CAPTCHA verification was not completed or was abandoned.", steps)

            _dismiss_blocking_modals(page, steps)
            try:
                submit.click()
            except Exception as exc:
                _debug("Submit click blocked (%s); dismissing modals and retrying", exc)
                _dismiss_blocking_modals(page, steps)
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                submit.click()
            steps.append("Submit dabaya")
            page.wait_for_timeout(3000)

            if SUCCESS_TEXT.search(page.inner_text("body")):
                return result("applied", "Application submit ho gayi.", steps)
            invalid = page.locator("[aria-invalid=true], input:invalid, select:invalid, textarea:invalid")
            if invalid.count():
                return result("failed", "Form ne validation errors dikhayin; submit confirm nahi hua.", steps)
            return result("failed", "Submit ka confirmation nahi mila, is liye applied mark nahi kiya.", steps)
        finally:
            _save_storage_state(context, profile_dir)
            try:
                context.close()
            except Exception:
                pass


def cover_letter_file(text: str) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix="_cover_letter.txt", delete=False, encoding="utf-8")
    with handle:
        handle.write(text)
    return handle.name
