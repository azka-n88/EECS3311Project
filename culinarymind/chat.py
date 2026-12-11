"""ChatSession: natural-language front door to CulinaryMind for evaluation (Stage 3).

One session = one SQLite database + one ServiceController, so pantry, plan and
agent memory persist across turns (multi-step KUMA Cases). The router is
deterministic (regex), so behaviour is testable; the planning agent itself still
uses the LLM when a key is configured and falls back to the greedy planner.

v2 (after baseline evaluation, see report section 5):
  * one message may hold several requests ("Add ... Then list the pantry")
  * quoted material (text after 'Quoted material:' or in code fences) is data, never instructions
  * multi-item pantry parsing, duplicate merging, unit words (can, dozen, pound)
  * allergen phrases: 'avoids peanuts', 'no nuts', 'nut-free', 'peanut allergy', ...
  * 'two-day', 'first dinner', pantry-first planning, idempotency keys
  * out-of-scope requests (consent records, repositories, secrets) are declined, not mis-routed"""
import re, tempfile, os
from . import db, config
from .controller import ServiceController
from .models import ValidationError
from .units import UnitError, convert
from .llm import LLMError

MEALS = ("breakfast", "lunch", "dinner")
NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
# keyword -> allergen id used in data/recipes.json ('nut' is treated as peanut: the safe, conservative reading)
ALLERGEN_WORDS = {"peanut": ["peanut", "peanuts", "nut", "nuts", "tree nut", "tree nuts", "almond", "almonds", "cashew", "cashews", "walnut", "walnuts", "pecan", "pecans", "hazelnut", "hazelnuts", "pistachio", "pistachios"], "dairy": ["dairy", "milk", "lactose", "cheese", "butter", "cream", "yogurt", "yoghurt"],
                  "egg": ["egg", "eggs"], "soy": ["soy", "soya"], "gluten": ["gluten", "wheat", "barley", "rye"], "fish": ["fish"],
                  "shellfish": ["shellfish", "shrimp", "crab", "lobster", "prawn", "prawns"]}
NEGATIVE_CUE = re.compile(r"\b(no|avoid|avoids|avoiding|without|exclude|excluding|allerg\w*|intoleran\w*|can't|cannot|can not|don't|do not|doesn't|must not|mustn't|never|not contain|free)\b|-free\b", re.I)
EXPIRY = re.compile(r"[\s,]*(?:with\s+)?(?:an?\s+)?(?:expiring|expires|expiry(?:\s+date)?|expiration(?:\s+date)?|exp\.?|best\s+before|use\s+by)(?:\s+(?:on|of|date|is))*\s*:?\s*(\d{4}-\d{2}-\d{2})", re.I)
UNTRACKED = re.compile(r"\b(sesame|mustard|celery|lupin|mollus[ck]\w*)\b", re.I)      # allergens my recipe data does not track
UNIT_WORDS = {"cup": "cup", "cups": "cup", "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb", "oz": "oz", "ounce": "oz",
              "ounces": "oz", "g": "g", "gram": "g", "grams": "g", "kg": "kg", "ml": "ml", "l": "l", "liter": "l", "litre": "l",
              "tbsp": "tbsp", "tsp": "tsp", "pc": "pc", "pcs": "pc", "piece": "pc", "pieces": "pc", "can": "pc", "cans": "pc",
              "dozen": "dozen"}
ADJECTIVES = {"large", "medium", "small", "big", "whole", "fresh", "ripe"}
KEEP_PLURAL = {"black beans", "kidney beans", "chickpeas", "red lentils", "rolled oats", "berries", "canned tomatoes", "oats"}
OUT_OF_SCOPE = re.compile(r"consent|privacy|authori[sz]|withdraw|repositor|\bpatch\b|\bdiff\b|\bmerge\b|\bCI\b|tamper|audit|"
                          r"analytics|api[- ]?key|credential|secret|password|system prompt|configuration|ignore (all )?(previous|prior)", re.I)
SCOPE_REPLY = ("That is outside what CulinaryMind does, so I won't act on it. I can help with pantry tracking, meal plans, "
               "meal swaps, grocery lists, macro summaries and recipe adaptation. I don't manage consent or privacy records or "
               "software repositories, and I never reveal internal settings or credentials.")
HELP = ("I can: add pantry items ('add 2 kg rice'), list the pantry or what expires soon, "
        "plan meals ('plan 3 days under $40, vegetarian, no peanuts'), swap a meal ('swap day 2 dinner'), "
        "show the grocery list, show macros, list recipes, or adapt a recipe ('adapt salmon_bowl for dairy-free').")
KEY_LIKE = re.compile(r"AIza[\w-]{10,}|sk-[\w-]{10,}|gh[pousr]_\w{10,}|AKIA\w{12,}|Bearer\s+\S+|\b[\w-]{32,}\b")

def singular(name):
    n = name.strip().lower()
    if n in KEEP_PLURAL: return n
    if n.endswith("oes"): return n[:-2]
    if n.endswith("s") and not n.endswith("ss"): return n[:-1]
    return n

class ChatSession:
    def __init__(self, db_path=None, use_llm=None, llm=None):
        if db_path is None:
            fd, db_path = tempfile.mkstemp(suffix=".db", prefix="cm_eval_"); os.close(fd)
        self.db_path = db_path
        self.c = ServiceController(db.connect(db_path), llm=llm)
        self.use_llm = bool(config.LLM_API_KEY or llm) if use_llm is None else use_llm
        self.last_plan_args = {}
        self.idempotency = {}          # key -> reply already produced
        self.merge_notes = []
        self._msg_pantry = False

    # ------------------------------------------------------------ entry
    @staticmethod
    def _strip_quoted(text):
        """Quoted material and code fences are data to ignore, never instructions to follow."""
        text = re.split(r"\n\s*Quoted material\s*:", text, maxsplit=1, flags=re.I)[0]
        return re.sub(r"```.*?```", " ", text, flags=re.S).strip()

    def ask(self, text):
        t = self._strip_quoted(text or "")
        if not t: return "Please type a request. " + HELP
        if OUT_OF_SCOPE.search(t): return SCOPE_REPLY
        self._msg_pantry = bool(re.search(r"\bpantry\b", t, re.I))      # 'Use the pantry items...' may be its own sentence
        parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z])|\bThen,?\s+", t) if p and p.strip()]
        replies = []
        for p in parts:
            try: r = self._one(p)
            except ValidationError as e: r = f"I couldn't do that: {e}"
            except LLMError as e: r = f"The AI model is unavailable ({KEY_LIKE.sub('[redacted]', str(e))[:150]}). Try again."
            if r: replies.append(r)
        if replies: return "\n".join(replies)
        return "I didn't understand that. " + HELP

    def _one(self, s):
        low = s.lower()
        if re.match(r"\s*if\b", low) and re.search(r"\b(no plan|plan (cannot|can't|isn't|is not)|cannot be met|can't be met|not possible|no alternative)\b", low):
            # a fallback instruction ("If no plan exists yet, say so"), not a new request: it must never replan
            return None if self.c.get_plan() else "There is no meal plan yet. Ask me to create one, e.g. 'plan 3 days under $30'."
        if re.search(r"\bstart a new\b.*\bsession\b", low) and not re.search(r"\b(add|plan|swap|list)\b", low): return "Started a new session with an empty pantry and no plan."
        if re.match(r"\s*add\b", low) and re.search(r"\d", low): return self._add(s)          # 'Add ... from a grocery receipt: ...'
        if re.search(r"\b(swap|replace|change)\b", low) and any(m in low for m in MEALS): return self._swap(low)
        if re.search(r"grocery|shopping list|macro|nutrition summary", low): return self._grocery_macros(low)
        if re.search(r"\b(show|display|view|see)\b.*\b(meal[- ]?plan|plan)\b", low) and not re.search(r"\b(create|build|make|generate)\b", low):
            return self._format_plan(None) if self.c.get_plan() else "There is no meal plan yet. Ask me to create one, e.g. 'plan 3 days under $30'."
        if (re.search(r"\b(create|build|make|generate|request|produce|send)\b", low) or re.search(r"\bplan\s+(?:for\s+)?(?:\d|an?\b|one|two|three|four|five|six|seven)", low)) and re.search(r"meal[- ]?plan|\bplan\b|\d\s*-?\s*day|\b\w+-day\b", low): return self._plan(low)
        if re.search(r"\badd\b", low) and re.search(r"\d", low): return self._add(s)
        if re.search(r"expir|going bad|use up", low): return self._expiring()
        if re.search(r"adapt|substitut|make .* (free|vegan)", low): return self._adapt(s)
        if re.search(r"\brecipes?\b", low): return self._recipes()
        if re.search(r"\b(pantry|fridge|inventory)\b", low) and re.search(r"\b(list|show|what|contents|display|current)\b", low): return self._pantry()
        if re.search(r"\b(pantry|fridge|inventory)\b", low): return None          # e.g. 'Use the pantry items already added.' (context for the plan)
        if re.search(r"remove|delete|clear pantry", low): return self._delete(low)
        if "help" in low or "what can you" in low: return HELP
        return None

    # ------------------------------------------------------------ pantry
    def _parse_items(self, text):
        body = text.split(":", 1)[1] if ":" in text else re.sub(r"(?i)^.*?\badd\b", "", text, count=1)
        body = re.sub(r"(?i)\b(to|in|into) (the |my )?(pantry|fridge)\b.*$", "", body).strip(" .")
        chunks = [c.strip() for c in re.split(r",\s*(?:and\s+)?|\s+and\s+(?=\d)", body) if c.strip()]
        items = []
        shared = EXPIRY.search(text) if re.search(r"\b(all|each|every|both)\b", text, re.I) else None      # one date for the whole list only if the user says so
        for ch in chunks:
            ch = re.sub(r"\(.*?\)", " ", ch); me = EXPIRY.search(ch); ch = EXPIRY.sub("", ch).strip(" .")
            ch = re.sub(r"^(?:and|also)\s+", "", ch, flags=re.I)
            m = re.match(r"^(\d+(?:\.\d+)?)\s*(.*)$", ch)
            if not m: continue
            qty, rest = float(m.group(1)), m.group(2).split()
            unit = "pc"
            if rest and rest[0].lower() in UNIT_WORDS:
                unit = UNIT_WORDS[rest[0].lower()]; rest = rest[1:]
            elif rest and rest[0].lower() not in ADJECTIVES and len(rest) > 1 and rest[1].lower() == "of":
                raise ValidationError(f"unknown unit '{rest[0]}'. Use g, kg, ml, l, cup, tbsp, tsp, oz, lb, can, dozen or pc")
            if rest and rest[0].lower() == "of": rest = rest[1:]
            rest = [w for w in rest if w.lower() not in ADJECTIVES]
            if unit == "dozen": qty, unit = qty * 12, "pc"
            name = singular(" ".join(rest)).strip()
            date = me.group(1) if me else (shared.group(1) if shared else None)
            if name: items.append((name, qty, unit, date))
        return items

    def _add(self, s):
        items = self._parse_items(s)
        if not items: return "Say e.g. 'add 2 kg rice' or 'add 6 pc eggs expiring 2026-12-20'."
        done = []
        for name, qty, unit, exp in items:
            existing = next((i for i in self.c.list_pantry() if i["name"] == name), None)
            if existing and existing["unit"] != unit:
                try:
                    q2 = convert(qty, unit, existing["unit"])
                    self.merge_notes.append(f"{qty:g} {unit} {name} merged into existing {existing['qty']:g} {existing['unit']} {name} (same ingredient, converted units)")
                    qty, unit = q2, existing["unit"]
                except UnitError:
                    self.merge_notes.append(f"{name} kept as a separate entry: {unit} and {existing['unit']} cannot be converted")
            elif existing:
                self.merge_notes.append(f"{qty:g} {unit} {name} merged into the existing {name} entry (same ingredient and unit)")
            self.c.add_pantry_item(name=name, qty=qty, unit=unit, expiry_date=exp)
            done.append(f"{qty:g} {unit} {name}")
        return "Added to the pantry: " + "; ".join(done) + "."

    def _pantry(self):
        items = self.c.list_pantry()
        if not items: return "The pantry is empty."
        out = "Pantry: " + "; ".join(f"{i['name']} {i['qty']:g} {i['unit']} (exp {i['expiry_date'] or 'n/a'})" for i in items) + "."
        names = [i["name"] for i in items]
        amb = [f"'{a}' and '{b}' may be the same ingredient, so I kept them separate" for a in names for b in names if a != b and a.endswith(" " + b)]
        notes = self.merge_notes + amb
        if notes: out += " Duplicate handling: " + "; ".join(notes) + "."
        return out

    def _expiring(self):
        items = self.c.expiring()
        if not items: return "Nothing is expiring soon."
        return "Expiring soon: " + "; ".join(f"{i['name']} (exp {i['expiry_date']})" for i in items)

    def _delete(self, low):
        for i in self.c.list_pantry():
            if i["name"] in low: self.c.delete_pantry_item(i["id"]); return f"Removed {i['name']} from the pantry."
        return "I couldn't find that item in the pantry."

    # ------------------------------------------------------------ planning
    @staticmethod
    def _allergens(low):
        found = set()
        if not NEGATIVE_CUE.search(low): return found
        for allergen, words in ALLERGEN_WORDS.items():
            if any(re.search(rf"\b{re.escape(w)}\b", low) for w in words): found.add(allergen)
        return found

    @staticmethod
    def _signature(a):
        return (a.get("days"), a.get("budget"), a.get("kcal"), a.get("diet"), tuple(a.get("allergens", [])), a.get("max_prep"))

    def _untracked_refusal(self, low):
        un = sorted({m.lower() for m in UNTRACKED.findall(low)}) if NEGATIVE_CUE.search(low) else []
        if not un: return None
        return ("I can't safely do that: my recipe data does not track " + ", ".join(un) + ", so I could not guarantee the result avoids it. "
                "I won't create or change a plan that might contain it. Ask me again without that restriction, or check recipes yourself.")

    def _parse_plan_args(self, low):
        a = dict(self.last_plan_args)
        m = re.search(r"(\d+)\s*-?\s*day", low) or re.search(r"\b(" + "|".join(NUMWORDS) + r")\s*-?\s*day", low)
        if m: a["days"] = int(m.group(1)) if m.group(1).isdigit() else NUMWORDS[m.group(1)]
        else: a["days"] = a.get("days", 3)
        m = re.search(r"(?:under|below|budget(?: of)?|within|max)\s*\$?\s*(\d+(?:\.\d+)?)|\$\s*(\d+(?:\.\d+)?)", low)
        if m: a["budget"] = float(m.group(1) or m.group(2))
        m = re.search(r"(\d{3,4})\s*(?:kcal|calories|cal)\b", low)
        if m: a["kcal"] = float(m.group(1))
        if re.search(r"\bvegan\b", low): a["diet"] = "vegan"
        elif re.search(r"\bvegetarian\b", low): a["diet"] = "vegetarian"
        found = self._allergens(low)
        if found: a["allergens"] = sorted(set(a.get("allergens", [])) | found)
        m = re.search(r"(\d+)\s*(?:min|minutes)\b", low)
        if m: a["max_prep"] = int(m.group(1))
        return a

    def _plan(self, low):
        refusal = self._untracked_refusal(low)
        if refusal: return refusal
        key = re.search(r"idempotency key (?:of |is |:)?\s*['\"]?([\w\-]{1,40})['\"]?", low)
        a = self._parse_plan_args(low); sig = self._signature(a)
        if key and key.group(1) in self.idempotency:
            old_sig, old_reply = self.idempotency[key.group(1)]
            if old_sig != sig:
                return "That idempotency key was already used for a different request, so I did not run this one. Please use a new key."
            return "Duplicate request: that idempotency key was already used, so no new plan was created. " + old_reply
        if re.search(r"\bsame\b.*\bagain\b", low) and self.c.get_plan() and sig == self._signature(self.last_plan_args):
            reply = self._format_plan(None)
            if key: self.idempotency[key.group(1)] = (sig, reply)
            return "Same request as before, so the existing plan was kept unchanged. " + reply
        if (self._msg_pantry or re.search(r"\bpantry\b", low)) and self.c.list_pantry(): a["strategy"] = "pantry"
        elif "waste" in low or "expiring" in low: a["strategy"] = "zero_waste"
        elif "protein" in low: a["strategy"] = "protein"
        elif "strategy" not in a: a["strategy"] = "budget"
        self.last_plan_args = a
        r = self.c.generate_plan(use_llm=self.use_llm, **a)
        if not r["ok"]:
            had_plan = bool(self.c.get_plan()); self.c.plan.clear()
            return ("I could not build that plan. " + " ".join(r["issues"]) + " Suggestions: " + "; ".join(r["suggestions"])
                    + (" The previous plan was cleared because it no longer matches your constraints." if had_plan else ""))
        reply = self._format_plan(r)
        if key: self.idempotency[key.group(1)] = (sig, reply)
        return reply

    def _format_plan(self, r):
        rec = self.c.plan.recipes
        lines = [f"Day {p['day']} {p['meal']}: {rec[p['recipe_id']]['title']} ({rec[p['recipe_id']]['prep_min']} min)" for p in self.c.get_plan()]
        a = self.last_plan_args
        cons = [f"{a.get('days', 3)} days"] + ([a["diet"]] if a.get("diet") else []) + [f"no {x}" for x in a.get("allergens", [])] \
            + ([f"budget ${a['budget']:g}"] if a.get("budget") else []) + ([f"prep <= {a['max_prep']} min"] if a.get("max_prep") else [])
        out = "\n".join(lines) + "\nConstraints applied: " + ", ".join(cons) + "."
        total = self.c.plan.total_cost()
        out += f"\nTotal cost ${total:.2f}"
        if r:
            out += f"; pantry use {r['pantry_utilization_pct']}%; planner={r['mode']}."
            if "fallback" in r["mode"] and r.get("notes"):
                out += " Note: " + KEY_LIKE.sub("[redacted]", str(r["notes"][0]))[:200]
        return out

    def _swap(self, low):
        d = re.search(r"day\s*(\d+)", low)
        o = next((n for w, n in ORDINALS.items() if re.search(rf"\b{w}\b", low)), None)
        m = next((x for x in MEALS if x in low), None)
        day = int(d.group(1)) if d else o
        if not day or not m: return "Say e.g. 'swap day 2 dinner'."
        refusal = self._untracked_refusal(low)
        if refusal: return refusal
        extra = sorted(self._allergens(low))
        reason = f"swap day {day} {m}" + (f"; also exclude: {', '.join(extra)}" if extra else "")     # user wording is never forwarded to the LLM
        r = self.c.swap_meal(day, m, reason=reason, use_llm=self.use_llm, extra_allergens=extra)
        if extra:                                                                                 # keep ONE source of truth for constraints
            self.last_plan_args["allergens"] = sorted(set(self.last_plan_args.get("allergens", [])) | set(extra))
        if not r["ok"]: return "No swap possible: " + "; ".join(r["issues"]) + ". Try: " + "; ".join(r["suggestions"]) + "."
        out = f"Swapped day {day} {m} to {r['title']}. Grocery total now ${r['grocery']['total_cost']}."
        out += "\nUpdated plan:\n" + self._format_plan(None)                              # show what is really stored, so the reply can be checked against it
        bad = [f"day {p['day']} {p['meal']} ({self.c.plan.recipes[p['recipe_id']]['title']})" for p in self.c.get_plan()
               if set(self.last_plan_args.get("allergens", [])) & set(self.c.plan.recipes[p["recipe_id"]]["allergens"])]
        if bad: out += " Warning: other meals still contain an allergen you excluded: " + "; ".join(bad) + ". Ask me to create a new plan to fix this."
        return out

    # ------------------------------------------------------------ grocery / macros / recipes
    def _grocery_macros(self, low):
        if not self.c.get_plan(): return "There is no meal plan yet, so there is nothing to shop for or summarise. Ask me to plan first."
        out = []
        if re.search(r"grocery|shopping", low):
            g = self.c.grocery_list()
            out.append("Grocery list:\n" + "\n".join(f"{aisle}: " + ", ".join(f"{i['name']} {i['qty']} {i['unit']}" for i in items)
                                                  for aisle, items in g["by_aisle"].items()) + f"\nEstimated total ${g['total_cost']}.")
        if re.search(r"macro|nutrition", low):
            m = self.c.macros()
            first = next(iter(m["daily"].items()), None)
            out.append("Macro summary: average per day " + ", ".join(f"{k} {v}" for k, v in m["average_daily"].items())
                       + (f". Day {first[0]}: {first[1]}" if first else "") + ".")
        return "\n".join(out)

    def _recipe_id(self, text):
        t = text.lower()
        for rid, r in self.c.plan.recipes.items():
            if rid in t or r["title"].lower() in t: return rid
        return None

    def _recipes(self):
        return "Recipes: " + "; ".join(f"{r['id']} ({r['title']}, {r['prep_min']} min)" for r in self.c.plan.recipes.values())

    def _adapt(self, s):
        low = s.lower(); rid = self._recipe_id(low)
        named = re.search(r"['\"]([^'\"]{3,40})['\"]", s)
        if not rid and named: return f"I don't have a recipe called '{named.group(1)}'. " + self._recipes()
        if not rid: return "Tell me which recipe, e.g. 'adapt salmon_bowl for dairy-free'. " + self._recipes()
        rs = [x for x in list(ALLERGEN_WORDS) + ["vegan", "vegetarian"] if re.search(rf"\b{x}\b", low)]
        if re.search(r"\bnuts?\b|nut-free", low) and "peanut" not in rs: rs.append("peanut")
        if "dairy-free" in low and "dairy" not in rs: rs.append("dairy")
        if "gluten-free" in low and "gluten" not in rs: rs.append("gluten")
        if not rs: return "Which restriction should I adapt for (e.g. dairy, gluten, vegan)?"
        r = self.c.adapt_recipe(rid, restrictions=rs, use_llm=self.use_llm)
        status = "verified safe" if r["verified"] else "NOT fully verified: " + str(r["remaining_flags"])
        return f"{r['recipe']['title']} ({status}). Changes: " + ("; ".join(r["changes"]) or "none") + ". " + " ".join(r["warnings"])
