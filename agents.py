"""UseFirst agents.

Each agent has a goal and a small set of kitchen tools. With Gemini on, Gemini decides
which tool to call next (function calling) and writes the manager's brief. The tools
run the same tested rules as the planner, so no agent ever decides food safety itself.
With Gemini off, the same tools run in a fixed order and a built-in brief is written.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable
from urllib.parse import quote_plus

MAX_STEPS = 6
LOG_KINDS = {"served", "donated", "binned"}

AGENTS: dict[str, dict[str, Any]] = {
    "close": {
        "name": "Shift Close Agent",
        "goal": "Close tonight's shift with the least food in the bin: what to serve first, "
                "what to turn into specials, what to donate and what must be binned.",
        "tools": ["plan_shift", "suggest_specials", "draft_donation_request"],
    },
    "prep": {
        "name": "Prep Planner Agent",
        "goal": "Use this week's Served / Donated / Binned log to say what to prep less of tomorrow, "
                "and what to keep as it is.",
        "tools": ["weekly_waste", "prep_forecast"],
    },
    "donate": {
        "name": "Donation Agent",
        "goal": "Get tonight's ready-to-eat surplus to people nearby: find donation partners "
                "near the kitchen and draft a pickup request for the manager to send.",
        "tools": ["plan_shift", "find_donation_partners", "draft_donation_request"],
    },
}

TOOL_INFO = {
    "plan_shift": ("Checked every item against the kitchen rules",
                   "Run the kitchen food-safety rules on tonight's stock. Returns each item's call "
                   "(serve now, use next service, donate, freeze, check label, bin), serve-by hours and estimated weight in kg."),
    "suggest_specials": ("Planned specials and staff meals",
                         "Suggest up to 3 specials or staff meals from items the rules marked serve now or next service."),
    "draft_donation_request": ("Drafted a donation pickup request",
                               "Draft a WhatsApp pickup request listing only ready-to-eat food inside its limits "
                               "(never raw meat, never binned items). A manager must review and send it."),
    "find_donation_partners": ("Looked for donation partners nearby",
                               "Find food banks, NGOs and shelters near the kitchen's area, with Google Maps links."),
    "weekly_waste": ("Read this week's shift log",
                     "Summarise the last 7 days of Served / Donated / Binned entries: kg used, kg given free, kg binned, "
                     "most-binned items."),
    "prep_forecast": ("Worked out tomorrow's prep changes",
                      "From this week's log, say which items to prep less of (and by how much) and which to keep."),
}

SAFETY_LINE = "Guidance only. UseFirst never says food is safe. When in doubt, do not serve or donate."


KG_PER_UNIT = {"kg": 1.0, "portions": 0.4, "pieces": 0.2}  # about 400 g a meal


def kg(n: float) -> str:
    return f"{n:,.1f} kg" if n < 10 else f"{round(n):,} kg"


def qty_txt(q: float, u: str) -> str:
    return f"{q:g} {u}"


def times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def fmt_left(hours: float) -> str:
    if hours < 1:
        return f"{max(5, round(hours * 12) * 5)} min"
    if hours < 48:
        return f"{round(hours)} h"
    return f"{round(hours / 24)} days"


def clean_line(text: Any, limit: int = 220) -> str:
    line = re.sub(r"\s+", " ", str(text or "")).strip().lstrip("-*• ").strip()
    return line[:limit]


def strip_safe_claims(lines: list[str]) -> list[str]:
    """Drop any model line that calls food safe; the app never makes that claim."""
    kept = []
    for line in lines:
        low = line.lower()
        if re.search(r"\bsafe\b", low) and not re.search(r"\b(never|not|unsafe|food safety)\b", low):
            continue
        kept.append(line)
    return kept


class Kitchen:
    """Tonight's stock, the shift log and kitchen details, plus the tools agents can call."""

    def __init__(self, ctx: dict[str, Any], deps: dict[str, Callable[..., Any]]):
        self.deps = deps
        self.hot = bool(ctx.get("hot_kitchen"))
        self.items = [i for i in (ctx.get("items") or [])[:40] if isinstance(i, dict)]
        info = ctx.get("kitchen") if isinstance(ctx.get("kitchen"), dict) else {}
        self.name = clean_line(info.get("name"), 40) or "our kitchen"
        self.partner = clean_line(info.get("partner"), 40)
        self.area = clean_line(info.get("area"), 60)
        self.now_ms = time.time() * 1000
        self.log = self._clean_log(ctx.get("log"))
        self._plan: list[dict[str, Any]] | None = None
        self.data: dict[str, Any] = {}

    @staticmethod
    def _clean_log(raw: Any) -> list[dict[str, Any]]:
        out = []
        if not isinstance(raw, list):
            return out
        for e in raw[-2000:]:
            if not isinstance(e, dict) or e.get("k") not in LOG_KINDS:
                continue
            try:
                t = float(e.get("t", 0))
                q = max(0.0, min(1000.0, float(e.get("q", 0))))
                u = e.get("u") if e.get("u") in KG_PER_UNIT else "kg"
                w = e.get("w")
                w = max(0.0, min(1e5, float(w))) if w is not None else q * KG_PER_UNIT[u]
            except (TypeError, ValueError):
                continue
            name = clean_line(e.get("n"), 60)
            if name and t == t:
                out.append({"n": name, "k": e["k"], "q": q, "u": u, "w": w, "t": t})
        return out

    # ---- tools ----
    def plan(self) -> list[dict[str, Any]]:
        if self._plan is None:
            evaluated = [self.deps["evaluate"](i, self.hot) for i in self.items]
            evaluated.sort(key=lambda x: (x["priority"], x["hours_left"] if x["hours_left"] is not None else float("inf"), x["name"].lower()))
            self._plan = evaluated
        return self._plan

    def plan_shift(self) -> dict[str, Any]:
        p = self.plan()
        counts = {k: sum(1 for i in p if i["urgency"] == k) for k in ("use_now", "use_soon", "share", "check", "freeze", "discard")}
        out = {
            "items": len(p),
            "counts": counts,
            "kg_to_act_on": round(sum(i["kg"] for i in p if i["urgency"] not in {"freeze", "discard"}), 1),
            "kg_to_bin": round(sum(i["kg"] for i in p if i["urgency"] == "discard"), 1),
            "kg_to_give_free": round(sum(i["kg"] for i in self.donation_items()), 1),
            "meals_still_savable": sum(i["meals"] for i in p),
            "tickets": [{
                "name": i["name"], "call": i["action"], "urgency": i["urgency"], "amount": qty_txt(i["qty"], i["unit"]),
                "kg": i["kg"], "serve_within_hours": i["hours_left"], "reason": i["reason"],
            } for i in p[:15]],
        }
        self.data["plan"] = out
        return out

    def suggest_specials(self) -> dict[str, Any]:
        use = [i for i in self.plan() if i["urgency"] in {"use_now", "use_soon"}]
        if not use:
            out = {"ideas": [], "note": "Nothing is marked serve now or next service."}
        else:
            ideas, source = self.deps["ideas"](use)
            out = {"ideas": ideas, "source": source}
        self.data["ideas"] = out.get("ideas", [])
        return out

    def donation_items(self) -> list[dict[str, Any]]:
        return [i for i in self.plan() if i["urgency"] in {"share", "use_soon"} and i["category"] != "raw_meat"]

    def draft_donation_request(self) -> dict[str, Any]:
        don = self.donation_items()
        if not don:
            out = {"items": [], "message": "", "note": "No ready-to-eat surplus inside its limits to donate tonight."}
        else:
            lines = "\n".join(f"- {i['name']}: {qty_txt(i['qty'], i['unit'])} (about {i['meals']} meals)" for i in don)
            msg = (f"Assalam o Alaikum{(' ' + self.partner) if self.partner else ''}! {self.name} has surplus food "
                   f"ready for pickup today, free of charge:\n{lines}\nKept in line with our food safety plan. Please reply with a pickup time.")
            out = {"items": [f"{i['name']} ({qty_txt(i['qty'], i['unit'])})" for i in don],
                   "meals": sum(i["meals"] for i in don), "kg": round(sum(i["kg"] for i in don), 1), "message": msg,
                   "whatsapp_url": "https://wa.me/?text=" + quote_plus(msg),
                   "note": "Draft only. A manager reviews and sends it."}
        self.data["donation"] = out
        return out

    def find_donation_partners(self) -> dict[str, Any]:
        if not self.area:
            out = {"partners": [], "note": "Add the kitchen's area (for example Clifton, Karachi) to search nearby."}
            self.data["partners"] = out
            return out
        partners: list[dict[str, Any]] = []
        source = "maps_search"
        finder = self.deps.get("search_partners")
        if finder:
            try:
                partners = finder(self.area) or []
                source = "google_search" if partners else source
            except Exception:
                partners = []
        if not partners:
            partners = [
                {"name": f"Food banks near {self.area}", "kind": "Food bank", "why": "Accept cooked surplus and dry stock for distribution."},
                {"name": f"Food donation NGOs near {self.area}", "kind": "NGO", "why": "Volunteer groups that collect restaurant surplus the same night."},
                {"name": f"Shelters and orphanages near {self.area}", "kind": "Shelter", "why": "Serve meals daily; call ahead to agree pickup times."},
            ]
        for p in partners:
            query = p["name"] if self.area.lower() in p["name"].lower() else f"{p['name']} {self.area}"
            p["maps_url"] = "https://www.google.com/maps/search/?api=1&query=" + quote_plus(query)
        out = {"area": self.area, "partners": partners[:5], "source": source,
               "note": "Check each partner's food acceptance rules before the first pickup."}
        self.data["partners"] = out
        return out

    def week(self) -> list[dict[str, Any]]:
        start = self.now_ms - 7 * 24 * 3600 * 1000
        return [e for e in self.log if e["t"] > start]

    def weekly_waste(self) -> dict[str, Any]:
        w = self.week()
        used = sum(e["w"] for e in w if e["k"] == "served")
        free = sum(e["w"] for e in w if e["k"] == "donated")
        binned = sum(e["w"] for e in w if e["k"] == "binned")
        by: dict[str, dict[str, Any]] = {}
        for e in w:
            if e["k"] == "binned":
                o = by.setdefault(e["n"], {"item": e["n"], "times": 0, "qty": 0.0, "unit": e["u"], "kg": 0.0})
                o["times"] += 1
                o["qty"] += e["q"]
                o["kg"] += e["w"]
        top = sorted(by.values(), key=lambda o: -o["kg"])[:5]
        for o in top:
            o["kg"] = round(o["kg"], 1)
        total = used + free + binned
        out = {"entries": len(w), "kg_used": round(used, 1), "kg_given_free": round(free, 1),
               "meals_given_free": round(free / 0.4), "kg_binned": round(binned, 1),
               "binned_share_percent": round(binned / total * 100) if total else 0,
               "most_binned": top}
        self.data["week"] = out
        return out

    def prep_forecast(self) -> dict[str, Any]:
        w = self.week()
        stats: dict[str, dict[str, Any]] = {}
        for e in w:
            o = stats.setdefault(e["n"], {"item": e["n"], "unit": e["u"], "binned_times": 0, "binned_qty": 0.0, "total_qty": 0.0})
            o["total_qty"] += e["q"]
            if e["k"] == "binned":
                o["binned_times"] += 1
                o["binned_qty"] += e["q"]
        changes, keep = [], []
        for o in stats.values():
            share = o["binned_qty"] / o["total_qty"] if o["total_qty"] else 0
            if o["binned_times"] >= 2 or share >= 0.4:
                cut = int(min(30, max(10, round(share * 40 / 5) * 5)))
                changes.append({"item": o["item"], "cut_percent": cut, "binned_times": o["binned_times"],
                                "binned": qty_txt(round(o["binned_qty"], 2), o["unit"]),
                                "note": f"Binned {times(o['binned_times'])} this week. Prep about {cut}% less, or donate earlier."})
            elif o["binned_times"] == 0 and o["total_qty"]:
                keep.append(o["item"])
        changes.sort(key=lambda c: -c["cut_percent"])
        out = {"prep_less": changes[:6], "keep_as_is": keep[:6],
               "note": "Based only on items logged as Served, Donated or Binned in the last 7 days."}
        self.data["prep"] = out
        return out

    def call(self, tool: str) -> dict[str, Any]:
        return getattr(self, tool)()


def summarise(tool: str, out: dict[str, Any]) -> str:
    if tool == "plan_shift":
        c = out["counts"]
        return (f"{c['use_now']} to serve now, {c['use_soon']} for next service, {c['share']} to donate, "
                f"{c['discard']} to bin. About {kg(out['kg_to_act_on'])} of food to act on.")
    if tool == "suggest_specials":
        ideas = out.get("ideas") or []
        return ", ".join(i["title"] for i in ideas) if ideas else out.get("note", "No specials needed.")
    if tool == "draft_donation_request":
        return (f"{len(out['items'])} item(s), about {kg(out.get('kg', 0))} ({out.get('meals', 0)} meals) to give free, ready for the manager to send."
                if out.get("items") else out.get("note", ""))
    if tool == "find_donation_partners":
        p = out.get("partners") or []
        return f"{len(p)} place(s) near {out['area']}." if p else out.get("note", "")
    if tool == "weekly_waste":
        return (f"{out['entries']} entries: {kg(out['kg_used'])} used, {kg(out['kg_given_free'])} given free, "
                f"{kg(out['kg_binned'])} binned ({out['binned_share_percent']}%).") if out["entries"] else "No entries in the last 7 days."
    if tool == "prep_forecast":
        p = out["prep_less"]
        return ("Prep less: " + ", ".join(f"{c['item']} (-{c['cut_percent']}%)" for c in p)) if p else "No prep changes needed."
    return ""


def fallback_brief(agent: str, k: Kitchen) -> list[str]:
    lines: list[str] = []
    if agent in {"close", "donate"}:
        plan = k.plan()
        now = [i for i in plan if i["urgency"] == "use_now"]
        binned = [i for i in plan if i["urgency"] == "discard"]
        if agent == "close":
            if now:
                lines.append("Serve first: " + ", ".join(
                    f"{i['name']} ({qty_txt(i['qty'], i['unit'])}" + (f", within {fmt_left(i['hours_left'])})" if i["hours_left"] is not None else ")")
                    for i in now[:4]) + ".")
            ideas = k.data.get("ideas") or []
            if ideas:
                lines.append("Specials: " + "; ".join(i["title"] for i in ideas) + ".")
        don = k.data.get("donation") or {}
        if don.get("items"):
            lines.append(f"Give free: {', '.join(don['items'][:5])}, about {kg(don.get('kg', 0))} ({don.get('meals', 0)} meals). Pickup request drafted"
                         + (f" for {k.partner}." if k.partner else "."))
        partners = (k.data.get("partners") or {}).get("partners") or []
        if partners:
            lines.append("Nearby partners: " + ", ".join(p["name"] for p in partners[:3]) + ".")
        elif agent == "donate":
            lines.append((k.data.get("partners") or {}).get("note", ""))
        if binned:
            lines.append(f"Bin (do not serve or donate): {', '.join(i['name'] for i in binned[:5])}, "
                         f"about {kg(sum(i['kg'] for i in binned))}.")
        p = k.data.get("plan") or k.plan_shift()
        lines.append(f"About {kg(p['kg_to_act_on'])} of food to act on; about {p['meals_still_savable']} meals can still be saved.")
    else:
        week = k.data.get("week") or {}
        prep = k.data.get("prep") or {}
        if not week.get("entries"):
            lines.append("No log yet. Tap Served, Donated or Binned on tickets for a few shifts, then run me again.")
        else:
            lines.append(f"This week: {kg(week['kg_used'])} used, {kg(week['kg_given_free'])} given free "
                         f"(about {week['meals_given_free']} meals), {kg(week['kg_binned'])} binned "
                         f"({week['binned_share_percent']}% of logged food).")
            for c in prep.get("prep_less", [])[:4]:
                lines.append(f"Prep about {c['cut_percent']}% less {c['item'].lower()}: binned {times(c['binned_times'])} ({c['binned']}).")
            if prep.get("keep_as_is"):
                lines.append("Keep as is: " + ", ".join(prep["keep_as_is"][:4]) + " (nothing binned).")
    return [l for l in lines if l]


def run_offline(agent: str, k: Kitchen, note: str) -> dict[str, Any]:
    steps = []
    for tool in AGENTS[agent]["tools"]:
        out = k.call(tool)
        steps.append({"tool": tool, "label": TOOL_INFO[tool][0], "summary": summarise(tool, out)})
    return {"source": "rules", "note": note, "steps": steps, "brief": fallback_brief(agent, k)}


def run_gemini(agent: str, k: Kitchen, question: str, gemini: dict[str, Any]) -> dict[str, Any]:
    types = gemini["types"]
    spec = AGENTS[agent]
    tool_names = spec["tools"] if not question else list(dict.fromkeys(spec["tools"] + ["plan_shift", "suggest_specials", "draft_donation_request", "weekly_waste", "prep_forecast"]))
    if k.area and "find_donation_partners" not in tool_names and agent != "prep":
        tool_names.append("find_donation_partners")
    tools = [types.Tool(function_declarations=[
        types.FunctionDeclaration(name=t, description=TOOL_INFO[t][1]) for t in tool_names])]
    system = (
        f"You are the {spec['name']} for {k.name}, a food business in Pakistan. Goal: {spec['goal']} "
        "Call the tools to get facts; do not guess numbers. The tools apply the kitchen's food-safety rules: "
        "repeat their calls, never overrule them, and never say any food is safe. Never offer binned items or "
        "raw meat for donation. Any message to a partner is a draft a manager must approve. "
        "When done, reply with a brief for the manager: 3 to 6 short lines, each starting with '- ', "
        "plain English, with quantities in kg and meals (no prices). No headings."
    )
    contents: list[Any] = [types.Content(role="user", parts=[types.Part.from_text(
        text=question or "Run your routine for tonight and give me the brief.")])]
    config = types.GenerateContentConfig(
        system_instruction=system, tools=tools, temperature=0.2, max_output_tokens=900,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    steps = []
    for _ in range(MAX_STEPS):
        resp = gemini["client"].models.generate_content(model=gemini["model"], contents=contents, config=config)
        calls = resp.function_calls or []
        if not calls:
            text = resp.text or ""
            lines = strip_safe_claims([clean_line(l) for l in text.splitlines() if clean_line(l)])[:8]
            if not lines:
                raise ValueError("empty brief")
            return {"source": "gemini", "note": f"{spec['name']} planned its own steps with Gemini.", "steps": steps, "brief": lines}
        contents.append(resp.candidates[0].content)
        parts = []
        for call in calls[:4]:
            name = call.name if call.name in tool_names else None
            out = k.call(name) if name else {"error": "Unknown tool."}
            if name:
                steps.append({"tool": name, "label": TOOL_INFO[name][0], "summary": summarise(name, out)})
            parts.append(types.Part.from_function_response(name=call.name, response={"result": out}))
        contents.append(types.Content(role="tool", parts=parts))
    raise ValueError("too many steps")


def run_agent(agent: str, ctx: dict[str, Any], deps: dict[str, Callable[..., Any]], gemini: dict[str, Any] | None) -> dict[str, Any]:
    spec = AGENTS[agent]
    question = clean_line(ctx.get("question"), 300)
    k = Kitchen(ctx, deps)
    result = None
    if gemini:
        try:
            result = run_gemini(agent, k, question, gemini)
        except Exception:
            k = Kitchen(ctx, deps)  # start clean so half-finished steps are not mixed in
            result = None
    if result is None:
        note = ("Gemini is off, so the agent ran its steps in a fixed order with built-in logic."
                if not gemini else "Gemini was unavailable, so the agent ran its steps with built-in logic.")
        if question:
            note += " Free questions need Gemini; here is the routine instead."
        result = run_offline(agent, k, note)
    result.update({"agent": agent, "name": spec["name"], "goal": spec["goal"], "data": k.data, "safety_note": SAFETY_LINE})
    return result
