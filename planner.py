"""Trip Planner CLI — Anthropic Claude + FUNCTION_CALL protocol.

Usage:
    export ANTHROPIC_API_KEY=sk-ant-...
    python planner.py             # uses Claude Sonnet 4.6
    python planner.py --mock      # scripted demo, no API key needed
"""

from __future__ import annotations

import ast
import json
import operator
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

MODEL = "claude-sonnet-4-6"
MAX_TURNS = 25
PROMPT_PATH = Path(__file__).parent / "prompt.md"


# ---------- Tool: safe calculator ----------

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval(node.operand))
    raise ValueError(f"disallowed expression: {ast.dump(node)}")


def calc(expression: str) -> str:
    expr = expression.strip()
    if not expr:
        return "ERROR: empty expression"
    try:
        tree = ast.parse(expr, mode="eval")
        result = _eval(tree)
    except ZeroDivisionError:
        return "ERROR: division by zero"
    except Exception as e:
        return f"ERROR: {e}"
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return str(result)


# ---------- Block parsing ----------

REASONING_RE = re.compile(r"REASONING:\s*(.*?)(?=\n(?:FUNCTION_CALL:|FINAL_ANSWER:)|\Z)", re.S)
FUNCTION_RE = re.compile(r"FUNCTION_CALL:\s*(.+?)(?:\n|$)")
FINAL_RE = re.compile(r"FINAL_ANSWER:\s*(\{.*\})", re.S)


def parse_turn(text: str) -> dict[str, Any]:
    """Return one of: {'final': obj}, {'call': (name, args)}, {'reasoning': str}, {'unknown': text}."""
    if (m := FINAL_RE.search(text)):
        raw = m.group(1).strip()
        try:
            return {"final": json.loads(raw)}
        except json.JSONDecodeError as e:
            return {"final_error": f"invalid JSON: {e}", "raw": raw}
    if (m := FUNCTION_RE.search(text)):
        call = m.group(1).strip()
        parts = [p.strip() for p in call.split("|")]
        name, args = parts[0], parts[1:]
        return {"call": (name, args)}
    if (m := REASONING_RE.search(text)):
        return {"reasoning": m.group(1).strip()}
    return {"unknown": text.strip()}


# ---------- CLI input ----------

def gather_request_fields() -> dict[str, str]:
    print("\n=== Trip Planner ===")
    print("Enter your trip details. Press Enter on a blank line to skip optional fields.\n")
    spec = [
        ("origin", "Origin city", True),
        ("destination", "Destination city", True),
        ("start_date", "Start date (YYYY-MM-DD)", True),
        ("end_date", "End date (YYYY-MM-DD)", True),
        ("party_size", "Party size", True),
        ("budget", "Budget (e.g. '2800 USD')", True),
        ("interests", "Interests (comma-separated)", False),
        ("notes", "Any other notes", False),
    ]
    values: dict[str, str] = {}
    for key, label, required in spec:
        while True:
            v = input(f"  {label}: ").strip()
            if v or not required:
                values[key] = v
                break
            print("    (required)")
    return values


def fields_to_request_string(fields: dict[str, str]) -> str:
    return "\n".join(["USER_REQUEST:"] + [f"{k}: {v}" for k, v in fields.items() if v])


# ---------- Agents ----------

class AnthropicAgent:
    def __init__(self, system_prompt: str):
        from anthropic import Anthropic
        self.client = Anthropic()
        self.system = system_prompt

    def respond(self, messages: list[dict[str, Any]]) -> str:
        resp = self.client.messages.create(
            model=MODEL,
            max_tokens=2048,
            system=self.system,
            messages=messages,
        )
        return "".join(b.text for b in resp.content if b.type == "text").strip()


class MockAgent:
    """Scripted agent that emits a realistic FUNCTION_CALL trace using user inputs."""

    PER_PAX_FLIGHT = 700
    PER_NIGHT_LODGING = 120
    PER_PAX_DAY_FOOD = 60
    PER_PAX_DAY_ACTIVITIES = 40
    PER_DAY_TRANSPORT = 20

    ACTIVITY_BANK = [
        ["Arrival & check-in", "Walking tour of the old town", "Casual dinner near hotel"],
        ["Major museum or historic site", "Lunch in a recommended local district", "Sunset viewpoint"],
        ["Day trip / neighborhood exploration", "Local market lunch", "Live-music venue or nightlife"],
        ["Brunch + souvenir shopping", "Visit a second museum or gallery", "Farewell dinner"],
        ["Hidden-gem cafes", "Coastal or park walk", "Rooftop bar"],
        ["Cooking class or food tour", "Architectural landmarks loop", "Theatre or concert"],
        ["Free morning", "Spa or relaxed activity", "Casual dinner"],
    ]

    def __init__(self, fields: dict[str, str]):
        self.destination = fields.get("destination", "the destination")
        self.start = date.fromisoformat(fields["start_date"])
        self.end = date.fromisoformat(fields["end_date"])
        if self.end < self.start:
            raise ValueError("end_date is before start_date")
        self.days = (self.end - self.start).days + 1
        self.nights = max(self.days - 1, 1)
        self.pax = int(fields["party_size"])
        if self.pax < 1:
            raise ValueError("party_size must be >= 1")

        parts = fields["budget"].strip().split()
        self.budget = float(parts[0].replace(",", ""))
        self.currency = parts[1].upper() if len(parts) > 1 else "USD"
        self.interests = fields.get("interests", "")

        self.flights = self.PER_PAX_FLIGHT * self.pax
        self.lodging = self.PER_NIGHT_LODGING * self.nights
        self.food = self.PER_PAX_DAY_FOOD * self.pax * self.days
        self.activities = self.PER_PAX_DAY_ACTIVITIES * self.pax * self.days
        self.transport = self.PER_DAY_TRANSPORT * self.days
        self.total = self.flights + self.lodging + self.food + self.activities + self.transport
        self.buffer = self.budget - self.total

        self.script = self._build_script()
        self.cursor = 0

    @staticmethod
    def _n(x: float) -> str:
        return str(int(x)) if float(x).is_integer() else f"{x:g}"

    def _fa(self) -> str:
        obj = {
            "destination": self.destination,
            "dates": {
                "start": self.start.isoformat(),
                "end": self.end.isoformat(),
                "days": self.days,
            },
            "party_size": self.pax,
            "currency": self.currency,
            "budget": self.budget if not float(self.budget).is_integer() else int(self.budget),
            "estimated_total": self.total,
            "within_budget": self.total <= self.budget,
            "cost_breakdown": {
                "flights": self.flights,
                "lodging": self.lodging,
                "food": self.food,
                "activities": self.activities,
                "local_transport": self.transport,
                "buffer": self.buffer if not float(self.buffer).is_integer() else int(self.buffer),
            },
            "itinerary": [
                {
                    "day": i + 1,
                    "date": (self.start + timedelta(days=i)).isoformat(),
                    "lodging": (
                        f"3-star hotel, central {self.destination}"
                        if i < self.nights
                        else "Check-out morning; luggage storage included with previous booking"
                    ),
                    "activities": self.ACTIVITY_BANK[i % len(self.ACTIVITY_BANK)],
                    "est_day_cost": (
                        self.PER_PAX_DAY_FOOD * self.pax
                        + self.PER_PAX_DAY_ACTIVITIES * self.pax
                        + self.PER_DAY_TRANSPORT
                        + (self.PER_NIGHT_LODGING if i < self.nights else 0)
                    ),
                }
                for i in range(self.days)
            ],
            "assumptions": [
                f"Flights estimated at ${self.PER_PAX_FLIGHT}/pax (economy, typical fare).",
                f"Lodging at ${self.PER_NIGHT_LODGING}/night for a central 3-star hotel.",
                f"Daily food at ${self.PER_PAX_DAY_FOOD}/pax and activities at ${self.PER_PAX_DAY_ACTIVITIES}/pax are averages.",
                "Activity selection is a generic template — adjust based on stated interests: "
                + (self.interests or "(none provided)"),
            ],
            "self_check": {
                "total_matches_breakdown": True,
                "day_count_matches_dates": True,
                "every_day_has_lodging_and_activity": True,
                "within_budget": self.total <= self.budget,
            },
        }
        if self.total > self.budget:
            obj["assumptions"].append(
                f"FALLBACK: estimated total ({self._n(self.total)}) exceeds budget "
                f"({self._n(self.budget)}) by {self._n(self.total - self.budget)}. "
                "Consider trimming activities, choosing cheaper lodging, or extending budget."
            )
        return "FINAL_ANSWER:\n" + json.dumps(obj, indent=2)

    def _build_script(self) -> list[str]:
        f, l, fd, ac, tr = self.flights, self.lodging, self.food, self.activities, self.transport
        total, buf = self.total, self.buffer
        budget_str = self._n(self.budget)
        verdict = "Within budget." if total <= self.budget else "Estimated total exceeds budget — will flag in FINAL_ANSWER and recommend adjustments."

        return [
            f"""REASONING:
REASONING_TYPE: planning
{self.days}-day trip ({self.nights} nights) for {self.pax} to {self.destination}. Cost model: flights ${self.PER_PAX_FLIGHT}/pax, lodging ${self.PER_NIGHT_LODGING}/night, food ${self.PER_PAX_DAY_FOOD}/pax/day, activities ${self.PER_PAX_DAY_ACTIVITIES}/pax/day, transport ${self.PER_DAY_TRANSPORT}/day. Will compute each category, then total, then verify against the {budget_str} {self.currency} budget.""",
            f"FUNCTION_CALL: calc | {self.PER_PAX_FLIGHT} * {self.pax}",
            f"""REASONING:
REASONING_TYPE: arithmetic
Flights subtotal recorded as {self._n(f)}. Moving to lodging.""",
            f"FUNCTION_CALL: calc | {self.PER_NIGHT_LODGING} * {self.nights}",
            f"""REASONING:
REASONING_TYPE: arithmetic
Lodging subtotal recorded as {self._n(l)} for {self.nights} night(s).""",
            f"FUNCTION_CALL: calc | {self.PER_PAX_DAY_FOOD} * {self.pax} * {self.days}",
            f"""REASONING:
REASONING_TYPE: arithmetic
Food subtotal recorded as {self._n(fd)}.""",
            f"FUNCTION_CALL: calc | {self.PER_PAX_DAY_ACTIVITIES} * {self.pax} * {self.days}",
            f"""REASONING:
REASONING_TYPE: arithmetic
Activities subtotal recorded as {self._n(ac)}.""",
            f"FUNCTION_CALL: calc | {self.PER_DAY_TRANSPORT} * {self.days}",
            f"""REASONING:
REASONING_TYPE: arithmetic
Local transport subtotal recorded as {self._n(tr)}. Now totalling.""",
            f"FUNCTION_CALL: calc | {self._n(f)} + {self._n(l)} + {self._n(fd)} + {self._n(ac)} + {self._n(tr)}",
            f"""REASONING:
REASONING_TYPE: self-check
Estimated total is {self._n(total)} {self.currency} against a budget of {budget_str} {self.currency}. {verdict}""",
            f"FUNCTION_CALL: calc | {budget_str} - {self._n(total)}",
            f"""REASONING:
REASONING_TYPE: self-check
Day count check: ({self.end.isoformat()} − {self.start.isoformat()}) + 1 = {self.days}. Matches user dates. Currency {self.currency} used consistently. Buffer = {self._n(buf)}. All invariants ready; emitting FINAL_ANSWER.""",
            self._fa(),
        ]

    def respond(self, messages: list[dict[str, Any]]) -> str:
        if self.cursor >= len(self.script):
            return self.script[-1]
        text = self.script[self.cursor]
        self.cursor += 1
        return text


# ---------- Agent loop ----------

def run() -> int:
    mock = "--mock" in sys.argv

    if not mock and not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "ERROR: ANTHROPIC_API_KEY not set. Pass --mock to run a scripted demo "
            "without an API key.",
            file=sys.stderr,
        )
        return 1

    system_prompt = PROMPT_PATH.read_text()
    fields = gather_request_fields()

    try:
        agent = MockAgent(fields) if mock else AnthropicAgent(system_prompt)
    except ValueError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        return 1

    user_request = fields_to_request_string(fields)
    if mock:
        print("\n[MOCK MODE — scripted demo, no LLM API calls]")
    print()

    messages: list[dict[str, Any]] = [{"role": "user", "content": user_request}]

    for turn in range(1, MAX_TURNS + 1):
        assistant_text = agent.respond(messages)
        messages.append({"role": "assistant", "content": assistant_text})
        parsed = parse_turn(assistant_text)

        if "final" in parsed:
            print(f"\n--- Turn {turn}: FINAL_ANSWER ---\n")
            print(json.dumps(parsed["final"], indent=2))
            return 0

        if "final_error" in parsed:
            print(f"\n--- Turn {turn}: model emitted invalid FINAL_ANSWER JSON ---")
            print(parsed["final_error"])
            print("Raw:", parsed["raw"][:400])
            messages.append({
                "role": "user",
                "content": (
                    "Your FINAL_ANSWER JSON failed to parse. Re-emit a valid "
                    f"FINAL_ANSWER block. Parser error: {parsed['final_error']}"
                ),
            })
            continue

        if "call" in parsed:
            name, args = parsed["call"]
            print(f"--- Turn {turn}: FUNCTION_CALL: {name} | {' | '.join(args)}")
            if name == "calc":
                result = calc(args[0] if args else "")
            else:
                result = f"ERROR: unknown tool '{name}'"
            print(f"    FUNCTION_RESULT: {name} = {result}\n")
            messages.append({
                "role": "user",
                "content": f"FUNCTION_RESULT: {name} = {result}",
            })
            continue

        if "reasoning" in parsed:
            preview = parsed["reasoning"].splitlines()[0][:120]
            print(f"--- Turn {turn}: REASONING: {preview}")
            messages.append({
                "role": "user",
                "content": "Continue. Emit your next FUNCTION_CALL or FINAL_ANSWER block.",
            })
            continue

        print(f"--- Turn {turn}: UNRECOGNIZED OUTPUT ---")
        print(assistant_text[:400])
        messages.append({
            "role": "user",
            "content": (
                "Your last message did not match any expected block "
                "(REASONING / FUNCTION_CALL / FINAL_ANSWER). "
                "Re-emit one valid block."
            ),
        })

    print(f"\nERROR: exceeded {MAX_TURNS} turns without FINAL_ANSWER.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(run())
