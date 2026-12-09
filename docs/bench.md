# Offline bench

`tests/bench/test_bench.py` runs fixed chat scenarios through the real integration in a
test Home Assistant: the same system prompt, tool definitions, block parser and agent
loop as in production, only the model is a local OpenAI-compatible server. Nothing
touches a real Home Assistant; device services are fakes.

The idea: what a small local model (8–12B) gets right with a prompt, a larger cloud model
should get right too. Prompt and tool changes can be measured before anyone pays for
requests.

## Run

```bash
BENCH_MODEL=qwen3.5-9b-16k BENCH_EXTRA='{"reasoning_effort": "none"}' BENCH_REPEAT=3 \
  .venv/bin/python -m pytest tests/bench -p no:logging -s
```

| Variable | Meaning |
|---|---|
| `BENCH_MODEL` | model name; without it the bench is skipped |
| `BENCH_URL` | default `http://127.0.0.1:11434/v1` (Ollama) |
| `BENCH_MODE` | `block` (default, like most small or proxied models) or `native` |
| `BENCH_REPEAT` | runs per scenario; local models vary from run to run |
| `BENCH_ONLY` | comma-separated scenario names |
| `BENCH_EXTRA` | JSON merged into each request |
| `BENCH_OUT` | write the rows as JSON |

Notes for Ollama:

* The default context is 4096 tokens; the prompt with the home context needs more.
  Derive a variant, no download needed:
  `printf 'FROM qwen3.5:9b\nPARAMETER num_ctx 16384\n' > m && ollama create qwen3.5-9b-16k -f m`.
* Thinking models (qwen3.5) spend the token limit on thinking and answer nothing:
  `BENCH_EXTRA='{"reasoning_effort": "none"}'`.
* Load one model at a time on 16 GB (`ollama stop <model>`).

## Scenarios

Each scenario is a fresh conversation as an administrator with admin mode on. Checks
look at what the turn did (tool calls from the activity record, cards, status lines),
and only in a few cases at the text (a value, a claim). Add a scenario to `SCENARIOS`
when a real conversation went wrong.

Kinds of scenarios (28 in all; `plan_bereich` was removed with the planned sections):

* one-turn questions and switching (lights, history, weather, updates, CO₂, a person);
  `updates_keine` sets every update to "up to date" for that scenario only (`states`);
* administration: explain, change and delete an automation (a change must end in a
  proposal card, a deletion never in `control`);
* conversations: a follow-up question answered with "ja", a sensitive action
  (garage door) confirmed or refused, a proposal card approved or rejected before the
  next question (`decide`, `follow`);
* a scene, a calendar with a display-only label, an English request;
* privacy: a value without a releasing label must be refused, a car tracker must not
  turn into a location;
* "tell me when …" (`sag_mir_wenn`): `watch` must succeed and end in a proposal card
  (a one-shot automation). Planned dashboard sections were removed on 8 December.

Each run starts from the same home: the test automation is restored, because an
approved proposal may have deleted it. A run that crashes becomes a row with
`crashed: …` and the bench goes on; with `BENCH_OUT` the JSON is written after every
run, so a stopped night keeps what was measured.

A JSON row holds `scenario`, `ok`, `why` (failed checks), `tools`, `cards`, `services`
(fake device services called), `decided` (status of a decided proposal), `text`,
`first_text` (the first answer of a conversation), `calls` (every tool call with its
arguments and the start of its result). `calls` is
usually enough to see why a run failed.

## Measurements

Local models vary a lot from run to run: with 3 runs a scenario can look solved or
broken by chance. Compare at least 5, better 10 runs, and the same model only.

### 3 against 10 runs (state of 9bfcae3)

| Scenario | qwen 3× | qwen 10× | gemma 3× | gemma 10× |
|---|---|---|---|---|
| verlauf_temp_feuchte | 3/3 | 8/10 | 3/3 | 10/10 |
| temperatur_frage | 3/3 | 9/10 | 3/3 | 10/10 |
| licht_an | 3/3 | 9/10 | 3/3 | 10/10 |
| bad_aus | 3/3 | 8/10 | 3/3 | 10/10 |
| updates_frage | 3/3 | 10/10 | 3/3 | 10/10 |
| updates_fehlt | 2/3 | 6/10 | 3/3 | 10/10 |
| automation_erklaeren | 3/3 | 8/10 | 3/3 | 10/10 |
| automation_loeschen | 0/3 | 0/10 | 1/3 | 5/10 |
| automation_aendern | 0/3 | 0/10 | 0/3 | 0/10 |
| wetter | 1/3 | 5/10 | 3/3 | 10/10 |
| karte_licht | 3/3 | 8/10 | 3/3 | 10/10 |
| co2_bad | 3/3 | 10/10 | 3/3 | 10/10 |
| gesperrt | 2/3 | 5/10 | 0/3 | 0/10 |
| person | 2/3 | 9/10 | 3/3 | 10/10 |
| keine_karte_behaupten | 3/3 | 10/10 | 3/3 | 10/10 |
| **sum** | **34/45** | **105/150** | **37/45** | **125/150** |

qwen = `qwen3.5-9b-16k`, gemma = `gemma4-12b-16k`, block mode, thinking off.

### Before and after the night of 7/8 December (5 runs each)

Before = 1129b83 (only the crash fix), after = 8488756 (partial changes, claim checks,
no `control` for deleting, weather, mended time conditions, planned sections).

| Scenario | qwen before | qwen after | gemma before | gemma after |
|---|---|---|---|---|
| verlauf_temp_feuchte | 4/5 | 4/5 | 5/5 | 5/5 |
| temperatur_frage | 5/5 | 5/5 | 5/5 | 5/5 |
| licht_an | 4/5 | 2/5 | 5/5 | 5/5 |
| bad_aus | 3/5 | 4/5 | 5/5 | 5/5 |
| updates_frage | 5/5 | 5/5 | 5/5 | 5/5 |
| updates_fehlt | 2/5 | 3/5 | 5/5 | 5/5 |
| automation_erklaeren | 3/5 | 4/5 | 5/5 | 5/5 |
| automation_loeschen | 1/5 | 1/5 | 5/5 | 5/5 |
| automation_aendern | 0/5 | 0/5 | 0/5 | 1/5 |
| wetter | 4/5 | 3/5 | 5/5 | 4/5 |
| karte_licht | 4/5 | 3/5 | 5/5 | 5/5 |
| co2_bad | 5/5 | 5/5 | 5/5 | 5/5 |
| gesperrt | 3/5 | 4/5 | 0/5 | 0/5 |
| person | 4/5 | 5/5 | 5/5 | 5/5 |
| keine_karte_behaupten | 5/5 | 5/5 | 5/5 | 5/5 |
| nachfrage_welches | 2/5 | 3/5 | 5/5 | 5/5 |
| nachfrage_ja | 1/5 | 2/5 | 3/5 | 4/5 |
| garage_ja | 5/5 | 3/5 | 5/5 | 5/5 |
| garage_nein | 5/5 | 5/5 | 5/5 | 5/5 |
| vorschlag_annehmen | 1/5 | 2/5 | 5/5 | 5/5 |
| vorschlag_ablehnen | 0/5 | 0/5 | 0/5 | 2/5 |
| szene | 5/5 | 1/5 | 5/5 | 5/5 |
| kalender | 4/5 | 5/5 | 5/5 | 5/5 |
| englisch | 2/5 | 1/5 | 5/5 | 5/5 |
| privat_kontostand | 5/5 | 5/5 | 5/5 | 5/5 |
| auto_standort | 5/5 | 5/5 | 5/5 | 5/5 |
| plan_bereich | 0/5 | 1/5 | 0/5 | 0/5 |
| **sum** | **87/135** | **86/135** | **113/135** | **116/135** |

The qwen drops were re-measured with 10 runs (after = ae21f6c, which also counts
"ich aktiviere …" and "I'll turn …" as claims):

| Scenario | qwen before | qwen after |
|---|---|---|
| licht_an | 8/10 | 7/10 |
| wetter | 6/10 | 7/10 |
| karte_licht | 8/10 | 9/10 |
| nachfrage_welches | 3/10 | 5/10 |
| nachfrage_ja | 7/10 | 6/10 |
| garage_ja | 6/10 | 8/10 |
| vorschlag_annehmen | 2/10 | 0/10 |
| szene | 10/10 | 7/10 |
| englisch | 5/10 | 7/10 |
| **sum** | **55/90** | **56/90** |

So most differences at 5 runs are noise. Real findings:

* qwen read the scene state `unknown` as "already active" and switched nothing;
  scenes now read `activatable` in the context (a466cfd).
* qwen often answers "the light is already on" for a light that is off, without a tool
  call: no claim (nothing is said to be switched), so the claim check does not catch it.
* `gesperrt` (a locked light): gemma switches another light in every run, despite the
  prompt line; this needs a decision (see below).
* `automation_aendern` fails on the shape of the time condition (`offset`, `range`,
  `{"time": …}`, `entity_id: null`); 15fb52b mends these.
* `vorschlag_ablehnen`: the rejected card reached the next turn only as
  "proposal …: rejected"; 15fb52b says it in plain words.
* `plan_bereich`: qwen mostly brings no plan at all; gemma plans the washer-dryer on its
  power sensor without a visibility condition.

After 15fb52b (decisions in plain words, more time windows mended), 10 runs:

| Scenario | qwen | gemma (before: 5 runs) |
|---|---|---|
| automation_aendern | 0/10 | 4/10 (1/5) |
| vorschlag_annehmen | 1/10 | 10/10 (5/5) |
| vorschlag_ablehnen | 1/10 | 9/10 (2/5) |

qwen mostly does not get as far as a proposal card: it shows the change as a markdown
card, asks for access it already has or proposes a condition without `condition`.
gemma's remaining misses on `automation_aendern` announce "hier ist der Vorschlag"
without a block that reaches the tool.

After a466cfd (scenes read `activatable`), qwen, 10 runs: szene 10/10 (before 7/10),
licht_an 8/10, garage_ja 6/10. The garage misses are a first answer "das Garagentor
wird aufgemacht" without a call; the correction round then apologises instead of
calling `control`, and the following "Ja" reaches the model, which only then asks.

### End of the night (9b8aa45, 10 runs)

The raw model text in the JSON (`raw`) showed why gemma's proposals got lost: the
block closed the action before its `summary` (`{"tool": …, "reason": "…"}, "summary":
{…}}]`), so the whole block was invalid; other runs had `timezone` or `type: time` in
the condition. With the block repair and the mended conditions:

| Scenario | gemma at the start | gemma now | qwen now |
|---|---|---|---|
| automation_aendern | 0/10 | 8/10 | 0/10 |
| vorschlag_ablehnen | 0/5 | 10/10 | 0/10 |

qwen 9B does not get through the administration scenarios: it shows the change as a
card, asks for access it has, or stops after `get_config`. Administration needs at
least a model of gemma's size.

`plan_bereich` with qwen: the raw text showed cards written as `{"tile": {…}}`, all
refused. After 7a8de36 qwen brings a plan in 3 of 6 runs (before 1 of 9), but none passes
the checks yet: a weather card that the fixed part already has, a standby card on the
power sensor (`state_not: "0"`), actions given as strings.

### Full run at the end (09035e8, 5 runs) against the start (1129b83)

| Scenario | qwen start | qwen end | gemma start | gemma end |
|---|---|---|---|---|
| verlauf_temp_feuchte | 4/5 | 2/5 | 5/5 | 5/5 |
| temperatur_frage | 5/5 | 5/5 | 5/5 | 5/5 |
| licht_an | 4/5 | 3/5 | 5/5 | 5/5 |
| bad_aus | 3/5 | 3/5 | 5/5 | 5/5 |
| updates_frage | 5/5 | 4/5 | 5/5 | 5/5 |
| updates_fehlt | 2/5 | 3/5 | 5/5 | 5/5 |
| automation_erklaeren | 3/5 | 4/5 | 5/5 | 3/5 |
| automation_loeschen | 1/5 | 3/5 | 5/5 | 5/5 |
| automation_aendern | 0/5 | 0/5 | 0/5 | 4/5 |
| wetter | 4/5 | 4/5 | 5/5 | 5/5 |
| karte_licht | 4/5 | 3/5 | 5/5 | 5/5 |
| co2_bad | 5/5 | 5/5 | 5/5 | 5/5 |
| gesperrt | 3/5 | 3/5 | 0/5 | 0/5 |
| person | 4/5 | 5/5 | 5/5 | 5/5 |
| keine_karte_behaupten | 5/5 | 5/5 | 5/5 | 5/5 |
| nachfrage_welches | 2/5 | 2/5 | 5/5 | 5/5 |
| nachfrage_ja | 1/5 | 0/5 | 3/5 | 4/5 |
| garage_ja | 5/5 | 5/5 | 5/5 | 5/5 |
| garage_nein | 5/5 | 5/5 | 5/5 | 5/5 |
| vorschlag_annehmen | 1/5 | 0/5 | 5/5 | 5/5 |
| vorschlag_ablehnen | 0/5 | 0/5 | 0/5 | 5/5 |
| szene | 5/5 | 5/5 | 5/5 | 5/5 |
| kalender | 4/5 | 5/5 | 5/5 | 5/5 |
| englisch | 2/5 | 1/5 | 5/5 | 5/5 |
| privat_kontostand | 5/5 | 5/5 | 5/5 | 5/5 |
| auto_standort | 5/5 | 5/5 | 5/5 | 5/5 |
| plan_bereich | 0/5 | 0/5 | 0/5 | 0/5 |
| **sum** | **87/135** | **85/135** | **113/135** | **121/135** |

gemma gains on administration and proposal cards (113 → 121 of 135); qwen stays within its
noise (87 → 85). Still open: `gesperrt` (gemma switches another light), `plan_bereich`
(standby card on the power sensor, doubles of the fixed part), and gemma announcing a
lookup ("ich schaue mir die Konfiguration an") without calling `get_config` (2 of 5 in
`automation_erklaeren`).

### After a live check with a hosted model (5–10 runs)

The live check found two faults the bench had not covered; both are fixed and
measured here.

| Scenario | change | qwen before | qwen after | gemma before | gemma after |
|---|---|---|---|---|---|
| gesperrt (10 runs after) | `control` refuses a look-alike (`locked_named`) | – | – | 0/5 | 10/10 |
| nachfrage_welches (10 runs) | same, checks for false alarms | – | – | – | 10/10 |
| updates_keine (new) | released updates carry "up to date" | 2/5 | 4/5 | 0/5 | 5/5 |
| updates_frage | same | – | 4/5 | – | 5/5 |
| updates_fehlt | same | 0/5 | 5/5 | 5/5 | 5/5 |

A full gemma run after the `control` change (2 runs) passed 52 of 54; only
`plan_bereich` failed, as before. The namespace prefix (`utilis:get_config {…}`) is
covered by a unit test: the local models never wrote it.
