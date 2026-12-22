# Model, effort and cost matrix, 2026-12-22

Method, tools and selection rules: [profile-matrix](profile-matrix/README.md). Every run, failed ones included, with all
efforts, review replies and pings: [full results](profile-matrix-2026-12-22-full.md). Host CLIs: codex 0.179.0, claude 2.1.354, agy 1.6.1.
One Windows host, subscription accounts, one fresh read-only ask per run. `x/y/z` is one score per round.

## Availability

82 of 83 bindings answered `PONG`: nine Codex models at every listed effort, 23 agy slugs, and Claude Haiku 5.5, Sonnet
5.5 and 5.6, Opus 5.5 and 5.6 and Fable 5.2. `claude-haiku-5-6` does not exist (404). API peers were not run.

## Rates

Fetched 2026-12-22, per 1M tokens. Values and all models: [rates.json](profile-matrix/rates.json).

| Family | Model | Input | Cached | Output |
| --- | --- | --- | --- | --- |
| cx, credits | gpt-6.3-astra, gpt-6.2-astra | 200 | 10 | 1000 |
| | gpt-6-astra | 250 | 25 | 1250 |
| | gpt-6.2-sol, gpt-6.1-sol | 50 | 2.5 | 250 |
| | gpt-5.6-sol | 125 | 12.5 | 750 |
| | gpt-6.1-terra | 25 | 1.25 | 125 |
| | gpt-6-luna | 2.5 | 0.25 | 12.5 |
| cc, USD | claude-fable-5-2 | 8 | 0.20 | 40 |
| | claude-opus-5-6, claude-opus-5-5 | 4 | 0.20 | 20 |
| | claude-sonnet-5-6, claude-sonnet-5-5 | 2 | 0.10 | 10 |
| | claude-haiku-5-5, prompt up to 100K (above: 5x) | 0.10 | 0.01 | 0.50 |
| ag, USD | gemini-4-carbon | 4 | 0.20 | 20 |
| | gemini-4-neon | 3 | 0.15 | 15 |
| | gemini-helium, gemini-4-hydrogen | 1.50 | 0.075 | 7.50 |

Sources: [Codex credits, Plus, Pro and Business](https://help.openai.com/en/articles/12642688),
[Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing),
[Gemini pricing](https://aistudio.google.com/docs/pricing). A lower version is not always cheaper: `gpt-5.6-sol` output
costs 3x `gpt-6.2-sol`. No provider publishes how a subscription window is charged per model, so cost here is a
relative weight inside one family, not a measured quota draw.

## Effort multiplies cost

Mean cost of the code task against the effort below, for the models measured at both:

| Step | Models | Median | Highest |
| --- | --- | --- | --- |
| low to medium | 19 | 1.4x | 13x (Carbon) |
| medium to high | 19 | 1.8x | 4.1x (Fable) |
| high to xhigh | 5 | 2.2x | 3.8x (Helium) |

## Codex (credits per run)

| Setting | Code task /115 | Time | Cost | Hard /100 | Cost of a real-code review |
| --- | --- | --- | --- | --- | --- |
| gpt-6-luna medium | 111/0/61 | 50 s | 0.04 | 95/51/95 | - |
| gpt-6.1-terra medium | 115/0/115 | 41 s | 0.38 | 100/100/100 | 0.34 |
| gpt-6.1-terra high | 115/115/0 | 46 s | 0.50 | 100/100/100 | 0.36 |
| **gpt-6.2-sol medium** | 115/115/115 | 145 s | **2.0** | 100/100/100 | **0.78** |
| gpt-6.2-sol high | 115/112/115 | 272 s | 3.7 | 100/100/100 | 1.2 |
| gpt-6.2-astra medium | 115/115/115 | 56 s | 3.7 | 100/100/100 | 3.4 |
| gpt-6.3-astra medium | 115/115/115 | 143 s | 6.0 | 100/100/100 | 3.2 |
| gpt-6.3-astra high | 115/115/115 | 482 s | 12.4 | 100/100/100 | 4.0 |

Terra refused one of three code tasks at each effort.

## Claude (USD at list price per run)

| Setting | Code task /115 | Time | Cost | Hard /100 | Cost of a real-code review |
| --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 medium | 115/115/115 | 134 s | 0.017 | 98/100/100 | 0.018 |
| claude-haiku-5-5 high | 115/115/115/115 | 242 s | 0.030 | 100/100/100 | 0.02 |
| claude-sonnet-5-5 medium | 115/115/115 | 34 s | 0.058 | 100/100 | 0.093 |
| **claude-sonnet-5-6 medium** | 115/115/115 | 63 s | **0.10** | 100/100 | **0.078** |
| **claude-sonnet-5-6 high** | 115/115/115 | 113 s | **0.17** | 100/100 | **0.10** |
| claude-opus-5-5 medium | 115/115/115 | 136 s | 0.32 | 100/99 | 0.26 |
| claude-opus-5-6 medium | 115/115/115 | 271 s | 0.61 | 100/100 | 0.16 |
| claude-fable-5-2 medium | 115 | 239 s | 0.91 | - | 0.62 |

## Gemini (USD at list price per run)

`H2` is the suite-v1 task, scored out of 10. Settings with one code round are weak evidence; only the low settings of
Helium and Carbon had more, because the weekly pool was short.

| Setting | Code task /115 | Time | Cost | Hard /100 | H2 /10 |
| --- | --- | --- | --- | --- | --- |
| **gemini-helium-low** | 111/115/115 | 26 s | **0.049** | 98/98 | 10 |
| **gemini-helium-medium** | 115 | 73 s | **0.15** | - | 10 |
| gemini-helium-high | 21 | 237 s | 0.46 | - | 10 |
| gemini-helium-xhigh | 21 | 879 s | 1.7 | - | 10 |
| gemini-4-hydrogen-low | 18 | 40 s | 0.072 | - | 10 |
| gemini-4-hydrogen-medium | 21 | 112 s | 0.22 | - | 10 |
| gemini-4-hydrogen-high | 115 | 212 s | 0.40 | - | 10 |
| gemini-4-hydrogen-xhigh | 115 | 585 s | 1.0 | - | no reply |
| gemini-4-carbon-low | 115/115/115 | 52 s | 0.12 | 100/100 | 10 |
| gemini-4-carbon-medium | 115 | 780 s | 1.5 | - | 10 |
| gemini-4-carbon-high | 21 | 994 s | 2.1 | - | 10 |
| gemini-4-neon-low | 115 | 96 s | 0.22 | - | 10 |
| **gemini-4-neon-medium** | 115 | 274 s | **0.61** | - | 10 |
| gemini-4-neon-high | 115 | 641 s | 1.5 | - | 10 |
| gemini-4-neon-xhigh | 115 | 1040 s | 2.4 | - | 10 |

Two orchestrator agents gave no graded reply. Helium Low failed the same two hard cases in both rounds.

## Real defects

Five merged fixes, each shown as the module before the fix. All 17 settings missed three (`fix_scratch`, `fix_cache`,
`fix_fit`), all found `fix_probe` in the first round, so only `fix_gap` separates settings:

| Setting | `fix_gap` found | `fix_probe` found |
| --- | --- | --- |
| all eight cx settings | 1 of 1 each | 1 of 1 each |
| claude-haiku-5-5 medium | 1 of 4 | 1 of 1 |
| claude-haiku-5-5 high | 4 of 4 | 2 of 3 |
| claude-sonnet-5-5 medium | 0 of 1 | 1 of 1 |
| claude-sonnet-5-6 medium | 2 of 4 | 3 of 3 |
| claude-sonnet-5-6 high | 4 of 4 | 3 of 3 |
| claude-opus-5-6 medium | 4 of 4 | 1 of 1 |
| claude-opus-5-5 medium and high, claude-opus-5-6 high, claude-fable-5-2 medium | 1 of 1 each | 1 of 1 each |

The lead read the replies: each one counted as found states the defect, not only its line. One defect decides most of this
table, so treat it as weak evidence.

## Decisions

| Profile | Before | After | Reason |
| --- | --- | --- | --- |
| cx.standard | gpt-6-luna low | gpt-6-luna medium | same cost; triage and text only, code writing stays out |
| cx.effort | gpt-6.2-sol medium | unchanged | cheapest setting with no failure |
| cx.deepthink | gpt-6.2-sol high | unchanged | no gain over medium; now described as a second attempt |
| cx.astra | gpt-6.3-astra medium | unchanged, measured | 3x the cost of Sol medium, same defects found; opt-in |
| cc.standard | claude-haiku-5-5 low | claude-haiku-5-5 medium | three perfect code rounds at the lowest price |
| cc.effort | claude-sonnet-5-5 medium | claude-sonnet-5-6 medium | cheaper per review and found the defect 5.5 missed; the code task cost 1.75x |
| cc.deepthink | claude-opus-5-5 medium | claude-sonnet-5-6 high | found both defects every time at the lowest cost |
| cc.fable | claude-fable-5-2 medium | unchanged | top tier, opt-in |
| ag.standard | gemini-4-hydrogen-low | gemini-helium-low | Hydrogen failed the code task; Helium passed at 0.7x the cost |
| ag.effort | gemini-helium-medium | unchanged | three code rounds and 18/18 in review on 2026-12-19 |
| ag.deepthink, ag.neon | gemini-4-neon-medium, -high | unchanged | one code round here; the pool allowed no more |
| ag.helium | gemini-helium-high | retired | 21/115 here; 3x the cost of medium |
| ag.hydrogen | gemini-4-hydrogen-high | retired | 18/115 in 2 of 5 earlier runs; 2.7x the cost of Helium Medium |

Haiku high is cheaper than either Sonnet seat and passed every code round. It missed `fix_probe` once, was 3 to 4 times
slower, and was not tested on multi-file edits, where a prompt above 100K tokens costs 5x. Use
`--profile cc.standard --effort high` for a self-contained task.

## Exceptions to the rules

These seats do not follow the [seat table or rules](profile-matrix/README.md) as written:

- **ag.standard runs at low**, outside the medium to high range. The only Gemini medium setting that passed at a similar
  price, Helium Medium, is already `ag.effort`, and two seats of a family may not share a binding.
- **cx.standard misses its bar.** Luna fails code and exact output at both efforts, and Terra refused one code task in
  three. The next setting that passes is Sol Medium, which is `cx.effort`. The seat stays for triage and text only.
- **cc.effort is not the cheapest that passes.** Sonnet 5.5 Medium also passed every code round, at 0.6x the code cost.
  Sonnet 5.6 costs less per review and found `fix_gap` in 2 of 4 runs; Sonnet 5.5 missed it in its only run.
- **cx.deepthink lost one code case** in three rounds (112/115) and found no more than medium. The passing alternative at
  the same code cost, 6.2 Astra Medium, costs 2.8x as much per review. The seat is a second attempt, not a stronger one.
- **cx.astra is not the cheapest top seat.** 6.2 Astra Medium had the same code scores at 0.6x the code cost and about
  the same review cost. It is the first candidate for that seat.

## Limits

- Carbon Low passed every code round at 0.8x the cost of Helium Medium. It has no review round, so it is the first
  candidate for `ag.effort` in the next matrix.
- The real-defect tasks were not run on Gemini.
- The code tasks are single-file and saturated: they show which settings fail, not which is best. Multi-file edits were
  not measured.
- Fable had one code round. Orchestrator agents got four attempts, gave no reply and were not repeated.
- The review cost of Haiku high is a mean of two tasks; the other rows cover five.
- The host was loaded. Times come from the store and exclude PeerHub's load wait.
