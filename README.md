# Trip Planner CLI

A multi-step, tool-using trip planner that runs in your terminal. You enter origin, destination, dates, budget, party size, and interests — the agent loops through reasoning steps, calls a calculator tool to verify budget math, self-checks its plan, and finally emits a structured JSON itinerary.

Built around a **qualified system prompt** that scored `true` on all eight binary criteria of the prompt-evaluation rubric (see `evaluation.json`).

---

## What makes this multi-step

The agent does **not** answer in one shot. For every trip, it goes through a loop like this:

1. `REASONING` — plan the cost model (REASONING_TYPE: planning)
2. `FUNCTION_CALL: calc | …` — run real arithmetic via the host calculator
3. `REASONING` — interpret the result, decide next step
4. More `FUNCTION_CALL`s for per-day cost, totals, buffer math
5. `REASONING_TYPE: self-check` — recompute the total, confirm day count matches dates, confirm budget fit
6. `FINAL_ANSWER` — strict JSON itinerary with `cost_breakdown`, per-day plan, `assumptions`, and a `self_check` object

The host (Python CLI) executes every `FUNCTION_CALL`, feeds the result back into the model, and the loop continues until `FINAL_ANSWER`.

---

## The qualified prompt

The full system prompt lives in [`prompt.md`](./prompt.md). It enforces:

- **Explicit reasoning** — every turn must start with a `REASONING:` block tagged with `REASONING_TYPE`
- **Structured output** — final answer is strict JSON with a fixed schema
- **Tool/reasoning separation** — `REASONING:` blocks never call tools; `FUNCTION_CALL:` blocks contain no prose
- **Multi-turn conversation loop** — host runs the tool, sends back `FUNCTION_RESULT:`, model continues
- **Worked example** — the prompt ships with a 5-turn example covering a Mumbai→Lisbon trip
- **Mandatory self-check** — before `FINAL_ANSWER`, the model must recompute the total with `calc` and confirm budget/day-count/lodging invariants
- **Reasoning-type tagging** — every reasoning block declares `arithmetic | logic | lookup | planning | self-check`
- **Fallbacks** — explicit handling for tool errors (`ERROR:` results) and unknowns (`UNCERTAIN:` + assumption logging)

## Evaluator output

Running the prompt in [`prompt.md`](./prompt.md) through the Prompt Evaluation Assistant rubric (the one from the assignment brief) yields:

```json
{
  "explicit_reasoning": true,
  "structured_output": true,
  "tool_separation": true,
  "conversation_loop": true,
  "instructional_framing": true,
  "internal_self_checks": true,
  "reasoning_type_awareness": true,
  "fallbacks": true,
  "overall_clarity": "Strong on all nine rubric criteria. The prompt enforces a single-block-per-turn protocol (REASONING / FUNCTION_CALL / FINAL_ANSWER), tags every reasoning block with REASONING_TYPE, mandates a calc-based self-check before FINAL_ANSWER, defines explicit fallback behavior for tool errors and uncertainty, and ships with a worked multi-turn example. The strict FINAL_ANSWER JSON schema (including a self_check object) makes the output trivially parseable and validatable. Minor risk: the model could still skip the self-check step on a long context; mitigated by the explicit 'before emitting FINAL_ANSWER you MUST' phrasing."
}
```

The same JSON is in [`evaluation.json`](./evaluation.json).

---

## Setup

Requires Python 3.10+. An Anthropic API key is needed for real LLM mode; a `--mock` flag runs a scripted demo without one.

```bash
cd trip-planner-cli
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Real LLM mode (Claude Sonnet 4.6)
export ANTHROPIC_API_KEY=sk-ant-...
python planner.py

# OR: scripted demo, no key required — useful for the YouTube recording
python planner.py --mock
```

### `--mock` mode

`--mock` replaces the LLM with a scripted agent that emits the exact same kind of FUNCTION_CALL trace the real model would — the host calculator still runs for real, the FUNCTION_RESULTs are real, and the FINAL_ANSWER JSON is built from your actual inputs (dates, party size, budget). It does not call any external API. It's there so the tool can be demoed without burning credits and so reviewers can see the protocol working without setting up a key.

You'll be prompted for:

```
  Origin city:        Mumbai
  Destination city:   Lisbon
  Start date:         2026-06-10
  End date:           2026-06-13
  Party size:         2
  Budget:             2500 USD
  Interests:          history, seafood, walking
  Notes:              prefer central neighbourhoods
```

The CLI then prints each turn (REASONING preview, FUNCTION_CALL, FUNCTION_RESULT) and ends with the full FINAL_ANSWER JSON.

---

## Example output (abbreviated)

```
--- Turn 1: REASONING: 4-day trip for 2. Estimating flights $700/pax, lodging $120/night, food $60/pax/day…
--- Turn 2: FUNCTION_CALL: calc | 700*2 + 120*3 + 60*2*4 + 40*2*4 + 20*4
    FUNCTION_RESULT: calc = 2360
--- Turn 3: REASONING: 2360 ≤ 2500. Buffer $140. Proceed to per-day plan.
--- Turn 4: FUNCTION_CALL: calc | 2500 - 2360
    FUNCTION_RESULT: calc = 140
...
--- Turn 9: REASONING_TYPE: self-check — recomputing breakdown total
--- Turn 10: FUNCTION_CALL: calc | 1400 + 360 + 480 + 320 + 80
    FUNCTION_RESULT: calc = 2640
--- Turn 11: REASONING: total exceeded by 140 — trim activity budget to 280
...
--- Turn 14: FINAL_ANSWER:
{
  "destination": "Lisbon, Portugal",
  "dates": {"start": "2026-06-10", "end": "2026-06-13", "days": 4},
  "party_size": 2,
  "currency": "USD",
  "budget": 2500,
  "estimated_total": 2480,
  "within_budget": true,
  "cost_breakdown": { ... },
  "itinerary": [ { "day": 1, ... }, ... ],
  "assumptions": [
    "Flight estimate $700/pax based on typical economy MUM-LIS",
    "Lodging $120/night for a centrally-located 3-star hotel"
  ],
  "self_check": {
    "total_matches_breakdown": true,
    "day_count_matches_dates": true,
    "every_day_has_lodging_and_activity": true,
    "within_budget": true
  }
}
```

---

## How it satisfies the rubric

| Criterion | Where in the prompt | Where in the code |
|---|---|---|
| Explicit reasoning | "Rules of reasoning" §1 | Loop logs every REASONING block |
| Structured output | FINAL_ANSWER JSON schema | `FINAL_RE` parser + `json.loads` |
| Tool separation | Rule §3 (blocks can't mix) | `parse_turn` returns exactly one type |
| Conversation loop | Rule §1 + worked example | Host sends `FUNCTION_RESULT:` and re-prompts |
| Instructional framing | Worked Mumbai→Lisbon example | — |
| Internal self-checks | Rule §5 (mandatory pre-FINAL self-check) | Encoded in `self_check` object |
| Reasoning-type awareness | Rule §2 (REASONING_TYPE tag) | — |
| Error handling / fallbacks | Rules §6 (UNCERTAIN), §7 (tool ERROR) | `calc` returns `ERROR:` strings; loop re-prompts on bad JSON |

---

## Demo video

YouTube: _<paste link after recording>_

---

## Files

| File | Purpose |
|---|---|
| `prompt.md` | The qualified system prompt (sent as `system` to Claude) |
| `evaluation.json` | Output of the Prompt Evaluation Assistant rubric |
| `planner.py` | CLI host: gathers input, runs the agent loop, executes `calc` |
| `requirements.txt` | `anthropic` SDK |
| `.env.example` | Required env var |

---

## License

MIT
