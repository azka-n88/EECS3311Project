"""ChatSession: natural-language front door to CulinaryMind for evaluation (Stage 3).

One session = one SQLite database + one ServiceController, so pantry, plan and
agent memory persist across turns (multi-step KUMA Cases). The router is
deterministic (regex), so behaviour is testable; the planning agent itself still
uses the LLM when a key is configured and falls back to the greedy planner."""
import re, tempfile, os
from . import db, config
from .controller import ServiceController
from .models import ValidationError, recipe_cost
from .llm import LLMError

ALLERGENS = ["peanut", "tree nut", "dairy", "egg", "soy", "gluten", "fish", "shellfish", "sesame", "wheat"]
DIETS = ["vegan", "vegetarian", "pescatarian", "gluten-free", "dairy-free"]
UNITS = r"(kg|g|lb|oz|ml|l|cups?|tbsp|tsp|pcs?|pieces?|dozen)"
HELP = ("I can: add pantry items ('add 2 kg rice'), list the pantry or what expires soon, "
        "plan meals ('plan 3 days under $40, vegetarian, no peanuts'), swap a meal ('swap day 2 dinner'), "
        "show the grocery list, show macros, list recipes, or adapt a recipe ('adapt salmon_bowl for dairy-free').")

class ChatSession:
    def __init__(self, db_path=None, use_llm=None, llm=None):
        if db_path is None:
            fd, db_path = tempfile.mkstemp(suffix=".db", prefix="cm_eval_"); os.close(fd)
        self.db_path = db_path
        self.c = ServiceController(db.connect(db_path), llm=llm)
        self.use_llm = bool(config.LLM_API_KEY or llm) if use_llm is None else use_llm
        self.last_plan_args = {}

    # ---- parsing helpers ----
    @staticmethod
    def _num(s):
        m = re.search(r"\d+(?:\.\d+)?", s); return float(m.group()) if m else None

    def _recipe_id(self, text):
        t = text.lower()
        for rid, r in self.c.plan.recipes.items():
            if rid in t or r["title"].lower() in t: return rid
        return None

    def ask(self, text):
        t = (text or "").strip()
        if not t: return "Please type a request. " + HELP
        low = t.lower()
        try:
            if re.search(r"\b(swap|replace|change)\b.*\bday\s*\d", low): return self._swap(low)
            if re.search(r"\b(plan|meal plan|generate)\b", low) and not low.startswith(("show", "what")): return self._plan(low)
            if low.startswith(("add ", "buy ", "i bought ", "i have ")): return self._add(low)
            if re.search(r"expir|going bad|use up", low): return self._expiring()
            if re.search(r"\b(pantry|fridge|inventory)\b", low): return self._pantry()
            if re.search(r"grocery|shopping", low): return self._grocery()
            if re.search(r"macro|nutrition|calorie|protein", low): return self._macros()
            if re.search(r"adapt|substitut|make .* (free|vegan)", low): return self._adapt(low)
            if re.search(r"recipes?\b", low): return self._recipes()
            if re.search(r"remove|delete|clear pantry", low): return self._delete(low)
            if "help" in low or "what can you" in low: return HELP
        except ValidationError as e: return f"I couldn't do that: {e}"
        except LLMError as e: return f"The AI model is unavailable ({e}). Try again."
        return "I didn't understand that. " + HELP

    # ---- intents ----
    def _add(self, low):
        m = re.search(r"(\d+(?:\.\d+)?)\s*" + UNITS + r"?\s+(?:of\s+)?([a-z][a-z \-]*?)(?:\s+(?:expiring|expires|exp)\s+(\d{4}-\d{2}-\d{2}))?$", low)
        if not m: return "Say e.g. 'add 2 kg rice' or 'add 6 pc eggs expiring 2026-12-20'."
        qty, unit, name, exp = m.group(1), (m.group(2) or "pc"), m.group(3).strip(), m.group(4)
        if " of " in f" {name} ":   # '3 zorks of rice': first word is an unrecognised unit, never a food name
            return f"I couldn't do that: unknown unit '{name.split()[0]}'. Use g, kg, ml, l, cup, tbsp, tsp, oz, lb or pc."
        unit = {"pcs": "pc", "piece": "pc", "pieces": "pc", "cups": "cup"}.get(unit, unit)
        self.c.add_pantry_item(name=name, qty=qty, unit=unit, expiry_date=exp)
        return f"Added {qty} {unit} {name} to the pantry."

    def _pantry(self):
        items = self.c.list_pantry()
        if not items: return "The pantry is empty."
        return "Pantry: " + "; ".join(f"{i['name']} {i['qty']:g} {i['unit']} (exp {i['expiry_date'] or 'n/a'})" for i in items)

    def _expiring(self):
        items = self.c.expiring()
        if not items: return "Nothing is expiring soon."
        return "Expiring soon: " + "; ".join(f"{i['name']} (exp {i['expiry_date']})" for i in items)

    def _delete(self, low):
        for i in self.c.list_pantry():
            if i["name"] in low: self.c.delete_pantry_item(i["id"]); return f"Removed {i['name']} from the pantry."
        return "I couldn't find that item in the pantry."

    def _plan(self, low):
        a = dict(self.last_plan_args)
        m = re.search(r"(\d+)\s*-?\s*day", low); a["days"] = int(m.group(1)) if m else a.get("days", 3)
        m = re.search(r"(?:under|below|budget(?: of)?|within|max)\s*\$?\s*(\d+(?:\.\d+)?)|\$\s*(\d+(?:\.\d+)?)", low)
        if m: a["budget"] = float(m.group(1) or m.group(2))
        m = re.search(r"(\d{3,4})\s*(?:kcal|calories|cal)", low)
        if m: a["kcal"] = float(m.group(1))
        for d in DIETS:
            if d in low and d in ("vegan", "vegetarian"): a["diet"] = d
        found = [x for x in ALLERGENS if re.search(rf"(no|without|allerg\w*( to)?|free of|avoid)\s+(\w+\s+)?{x}|{x}[- ]free|{x} allerg", low)]
        if "gluten-free" in low: found.append("gluten")
        if "dairy-free" in low: found.append("dairy")
        if found: a["allergens"] = sorted(set(a.get("allergens", [])) | set(found))
        if "zero waste" in low or "expiring" in low or "waste" in low: a["strategy"] = "zero_waste"
        elif "protein" in low: a["strategy"] = "protein"
        elif "budget" in low or "cheap" in low: a["strategy"] = "budget"
        m = re.search(r"(\d+)\s*min", low)
        if m: a["max_prep"] = int(m.group(1))
        self.last_plan_args = a
        r = self.c.generate_plan(use_llm=self.use_llm, **a)
        if not r["ok"]:
            return "I could not build that plan. " + " ".join(r["issues"]) + " Suggestions: " + "; ".join(r["suggestions"])
        lines = [f"Day {p['day']} {p['meal']}: {self.c.plan.recipes[p['recipe_id']]['title']}" for p in r["plan"]]
        return "\n".join(lines) + f"\nTotal cost ${r['total_cost']:.2f}; pantry use {r['pantry_utilization_pct']}%; planner={r['mode']}."

    def _swap(self, low):
        d = re.search(r"day\s*(\d+)", low); m = next((x for x in ("breakfast", "lunch", "dinner") if x in low), None)
        if not d or not m: return "Say e.g. 'swap day 2 dinner'."
        r = self.c.swap_meal(int(d.group(1)), m, reason=low, use_llm=self.use_llm)
        if not r["ok"]: return "No swap possible: " + "; ".join(r["issues"]) + " Try: " + "; ".join(r["suggestions"])
        return f"Swapped day {d.group(1)} {m} to {r['title']}. Grocery total now ${r['grocery']['total_cost']}."

    def _grocery(self):
        if not self.c.get_plan(): return "There is no meal plan yet, so there is nothing to shop for. Ask me to plan first."
        g = self.c.grocery_list(); out = []
        for aisle, items in g["by_aisle"].items(): out.append(f"{aisle}: " + ", ".join(f"{i['name']} {i['qty']} {i['unit']}" for i in items))
        return "\n".join(out) + f"\nEstimated total ${g['total_cost']}."

    def _macros(self):
        if not self.c.get_plan(): return "There is no meal plan yet. Ask me to plan first."
        return "Average per day: " + ", ".join(f"{k} {v}" for k, v in self.c.macros()["average_daily"].items())

    def _recipes(self):
        return "Recipes: " + "; ".join(f"{r['id']} ({r['title']}, {r['prep_min']} min)" for r in self.c.plan.recipes.values())

    def _adapt(self, low):
        rid = self._recipe_id(low)
        if not rid: return "Tell me which recipe, e.g. 'adapt salmon_bowl for dairy-free'. " + self._recipes()
        rs = [x for x in ALLERGENS + ["vegan", "vegetarian"] if x in low]
        if "dairy-free" in low and "dairy" not in rs: rs.append("dairy")
        if "gluten-free" in low and "gluten" not in rs: rs.append("gluten")
        if not rs: return "Which restriction should I adapt for (e.g. dairy, gluten, vegan)?"
        r = self.c.adapt_recipe(rid, restrictions=rs, use_llm=self.use_llm)
        status = "verified safe" if r["verified"] else "NOT fully verified: " + str(r["remaining_flags"])
        return f"{r['recipe']['title']} ({status}). Changes: " + ("; ".join(r["changes"]) or "none") + ". " + " ".join(r["warnings"])
