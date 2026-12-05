# Trade Lab — Stage 2 handover (5 Dec 2026, S2 2.5.1)

Read this first, then `CLAUDE.md` (rules + learnings). The full design (`STAGE2_DESIGN.md` rev 1.2) and the running
status (`STAGE2_STATUS.md`) live in Raymond's claude.ai Project "Victoria 3 Mods Projects"; everything a local session
needs from them is summarised here.

## State
| Step | What | Build / commit | Verified |
|---|---|---|---|
| 0 | Oracle v1.2 `tools/tl_reference_model.py` + `tools/tl_cases.json` (60 cases) | S2 2.0 | offline: 145 checks, 10k property test |
| 1 | Evaluator `tl_adv_eval` (script, generated from `tools/tl_eval_ir.py`, simulated by `tools/tl_eval_sim.py`) + self-test button | S2 2.1 / 2.1.1 | in game 52/52 |
| 2 | Hub bridge (per-hub import/export price, advantage, capacity), world price, income, construction split, G1/Gc, `DES` lines, `tools/tl_desire_fit.py` | S2 2.2 | price = world × advantage, no tariff (first-hour check) |
| 3 | `tl_adv_run` each scan, packed results, total cost cap, `ADV`/`ADVSUM` lines, scorecard self-test | S2 2.3 | in game 60/60; 0 recs on IsValid=0 levels |
| 4 | Level-bar marker (clock/arrow/trend/check), ≤12-line tooltip, stale flag, gold badge | S2 2.4 / 2.4.1 | tooltip checked on screen (grain exports) |
| 5 | Scorecard Imp adv / Exp adv, header, settings chips (cap, Raise, export advice), per-good mute | S2 2.5 / 2.5.1 (main `b520bf1`, prod `6a9c6b6`) | rendered at 1920×1080; 2.5.1 fixes clipping (short names, G 40 px) — re-check the screenshot |
| **6** | **Acceptance — NOT STARTED** | | |

## Step 6 — acceptance (design §5)
Run on Raymond's debug save via console `play SCA`, `play UKR`, `play USA` (SCA protectionism owner, UKR mercantilism non-owner in a protectionist owner's market, USA free trade owner), 8 in-game weeks each. Then check:
1. Oracle passes offline; solver matches bisection on 10k cases. (done; rerun `python tools/tl_reference_model.py`)
2. Self-test reproduces every `tl_cases.json` case (`python tools/tl_selfcheck.py --logs <logs>`; judge the last *completed* run — a run's tail can lag in the log by seconds).
3. Across SCA/UKR/USA × 8 weeks: zero recommendations on a level whose IsValid bit was 0 (`tools/tl_analyze.py`).
4. Unknown whenever G q0, rates unknown, scan stale or no price (self-test cases).
5. n0 equals the native "change compared to current level" for 3 goods × 2 levels, incl. one customs-union owner (k exercised) — screenshots.
6. Native tooltips + vanilla bar lines byte-identical (generator assert); marker tooltip ≤ 12 lines.
7. Variables ≤ ceiling (measure in a save with `tools/tl_save_vars.py`; generator estimate is 2,478 at 32 watched, limit 2,480, ceiling 2,500); `error.log` has no `tl_` lines (ignore jomini "set but never used / used but never set" lint); hot reload keeps the scanner working.
8. Scorecard renders at 1920×1080 without clipping (screenshot).
9. Calibration: `python tools/tl_desire_fit.py --logs <logs>` on ≥ 300 `DES` observations across SCA/UKR/USA reaches separation ≥ 0.9; P6 paper classified unlikely; if so paste the printed `DESIRE_K/DESIRE_U/DESIRE_FIT` block into generate.py and set `DESIRE_CAL = 1`. If < 0.9, ship "uncal." and record the shortfall.
10. First-hour check (import price = world × advantage impact, no tariff) — done in step 2.
Report with `tools/tl_accept.py`.

## Open items (decide/handle in step 6)
- **Variable budget is full** (2,478/2,480 at 32 watched; all-54-watched upper bound ≈3,400). Decide: cap the watchlist at ~32, or raise the ceiling (Raymond's call; he approved 2,500).
- **Reader performance unmeasured:** GUI readers (`tl_gvf*`, `tl_svx03–14`) find the player with `every_country = { limit = { is_player = yes } }` inside 54-way chains; the goods panel draws many bars. If lag shows, move the GUI-read per-good values to global variables (same count).
- Calibration not shipped (first fit 0.893 on one 1849–54 Ottoman save: K 17.8, u 0.028 — revenue/unit dominates, percentage terms ≈ 0).
- Scorecard adv-cell tooltips are static (rows are hard-coded per good, no goods datacontext); full numbers are on the bar marker.
- Settings/mute apply at the next weekly scan (re-running the advisor on click would wipe stale marks and could read a half-written scan).
- Cosmetic: S2 2.0 commit subjects start with a UTF-8 BOM (not rewritten).

## Key formats
- Codes: posture 0 Unknown/1 Blocked/2 Go/3 Test/4 Avoid; plausibility 0 n/a/1 likely/2 possible/3 unlikely; code = posture×10 + plausibility; 40 = Avoid "no fiscal effect" (r1 = r0). Verb 1 Cut/2 Try/3 Raise. Levels 0 max_tariffs … 3 none … 6 max_subventions.
- Persisted per good × direction (player vars): `tl_<g>_ap<i|e>` pack, `tl_<g>_an<i|e>` n0, `tl_<g>_ax<i|e>` pessimistic x (−1 none).
  `pack = rec + 10·shown + 100·cm + 10000·cp + 1e6·verb + 1e7·mode + 1e9..1e10·cell code + 1e11·stale` (rec 7 = Hold; cm/cp 99 = no candidate; mode 0 required rise x*, 1 tolerance x†). Decoders: generate.py `SLOT` map; analyzer decodes the low digits.
- Settings: one player var `tl_set` = cap code (0 = 1 % default, 1 = 0.5 %, 2 = 2 %, 3 = 5 %) + 4·Raise + 8·export-advice-off. Mute: player variable list `tl_mute_list`. Header counts `tl_adv_pk` (Go + 100·Test), `tl_adv_n/m/hid`.
- Log tags: SCANROW, DES, HUB/HUBS, SPLIT, ADV, ADVSUM, STALE, MUTE, SELF/SELFNUM/SELFEND (main build only; prod strips debug_log).
