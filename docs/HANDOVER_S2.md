# Trade Lab — Stage 2 status (closed 4 Dec 2026, S2 2.7)

Read this first, then `CLAUDE.md` (rules + learnings). Stage 2 (the tariff/subvention advisor) is done: acceptance
ran on Raymond's Ottoman save and the plain-language UI (S2 2.7) replaced the debug scorecard as the default view.

## Settled — don't revisit
- **Test on the Ottoman save only** (`tl_acc_TUR.v3`). Raymond never switches countries; no `play` runs, no SCA/UKR/USA
  matrix. Leaks after `play` switches are out of scope.
- **Logs over screenshots.** Judge with `tools/tl_accept.py`, `tl_analyze.py`, `tl_selfcheck.py`, `tl_save_vars.py`;
  ask for a screenshot only for layout/readability.
- **MVP focus.** UI wording is ELI5: no acronyms, no codes (Go/Test/G/uncal. live only behind "Show details").
- **UI = option A** (advice list in the journal entry + 3-line hover), approved by Raymond 4 Dec 2026. The S2 2.5
  table, header lines and the self-test button stay behind "Show details" (GUI variable `tl_details`, not saved).
- **Trap rule** (cell code 25): Hold, the shown candidate is L−1 (a move toward tariffs, earns money now, n0 > 0),
  its final posture is Avoid (code 40–49) and its worst case is a loss (m_w < 0). The loss (−m_w) is stored in
  `tl_<g>_ax<d>` for traps only.
- **32-bit script math.** `modulo`/`floor` wrap at 2^31: strip digits ≥ 1e9 first (`_dig`). GUI literals ≥ 1e14 fail to parse.
- **Calibration ships as "uncal."** (fit below the 0.9 bar, see table). Not a blocker.
- Hot-reload rules, commit flow and generator-only edits: see `CLAUDE.md`.

## Acceptance (design §5, Ottoman run, S2 2.6 → 2.7)
| # | Criterion | Result |
|---|---|---|
| 1 | Oracle offline, solver vs bisection | PASS — 145/0 checks, 10k property test |
| 2 | Self-test reproduces `tl_cases.json` | PASS — 60/60 (run 12, S2 2.6) |
| 3 | No recommendation on an IsValid=0 level | PASS — 0 violations (`tl_analyze.py`); pack mismatches only on truncated log lines |
| 4 | Unknown on G q0 / rates unknown / stale / no price | PASS — self-test cases |
| 5 | n0 equals the native "change vs current level" | PARTIAL — imports exact (small arms +540/−540, k = 1.00 on all imports); exports below the hub rate (tools k 0.85, grain k 0.40: native shows 0, ours ±60). Open, see below |
| 6 | Vanilla bar lines byte-identical; marker tooltip short | PASS — generator assert; 9 lines in S2 2.6, 3 plain lines from S2 2.7 |
| 7 | Variables ≤ ceiling; error.log clean; hot reload | PASS — 1,354 variables on TUR at 11 watched goods; no `tl_` errors (jomini lint ignored); reload keeps the scanner running |
| 8 | Renders without clipping | PASS for the S2 2.6 table (4K at 200 %); S2 2.7 panel awaiting Raymond's screenshot |
| 9 | Calibration separation ≥ 0.9 | FAIL (shipped "uncal.") — K 28.18, u 3.154, separation 0.8922 on 8,250 observations; P6 paper classified unlikely (pass). Weak point: "down" moves only 11 % consistent |
| 10 | First-hour check (price = world × advantage) | PASS — step 2 |

## Final hashes
- Git dir moved 2026-12-05 to `C:/Users/virtu.RAYMONDPC/git/trade_lab.git` (outside the mod folder and OneDrive); `trade_lab/.git` and `trade_lab_prod/.git` are pointer files.
- S2 2.7 code: main `27872ed`, prod `0b57c47` (pushed to `origin`).
- Acceptance fixes: main `3994e71`, prod `d020b0f`. S2 2.6: main `08abfc2`, prod `f8a5ebb`. Tools: main `6f4479e`, prod `9355e86`.

## Open
- **Watchlist vs variable budget (Raymond's call).** Recommendation: cap the watchlist at 32 goods (2,479 estimated,
  ceiling 2,500) rather than raise the ceiling. Ottoman reality is 11 watched goods / 1,354 variables, so no pressure today.
  S2 2.7 adds one global (`tl_ar_xoff`).
- **Export n0 mismatch (criterion 5).** Exports book below the hub rate (grain k 0.40, tools 0.85). Optional test: set
  grain exports to High for 2 weeks and compare `tx`. Until then export advice money figures are rough.
- **Calibration** below 0.9: needs more "down" move observations; rerun `tools/tl_desire_fit.py` on a longer save.
- **S2 2.7 panel review:** Raymond to judge the journal panel and hover after one in-game week (traps appear only after
  the first weekly check on 2.7).
- GUI size: `gui/tl_widgets.gui` is ~2.8 MB (hard-coded cards per good × direction). Invisible cards are not evaluated;
  if reload or panel lag shows, move per-good values to global variables (measure first).
- Settings/mute apply at the next weekly check (re-running the advisor on click would wipe stale marks).
- Cosmetic: S2 2.0 commit subjects start with a UTF-8 BOM (not rewritten).

## Key formats
- Codes: posture 0 Unknown/1 Blocked/2 Go/3 Test/4 Avoid; plausibility 0 n/a/1 likely/2 possible/3 unlikely; code = posture×10 + plausibility; 40 = Avoid "no fiscal effect" (r1 = r0). Verb 1 Cut/2 Try/3 Raise. Levels 0 max_tariffs … 3 none … 6 max_subventions.
- Persisted per good × direction (player vars): `tl_<g>_ap<i|e>` pack, `tl_<g>_an<i|e>` n0 (treasury change per week of the shown candidate), `tl_<g>_ax<i|e>` pessimistic x (−1 none; for a trap: worst-case weekly loss).
  `pack = rec + 10·shown + 100·cm + 10000·cp + 1e6·verb + 1e7·mode + 1e9..1e10·cell code + 1e11·stale` (rec 7 = Hold; cm/cp 99 = no candidate; mode 0 required rise x*, 1 tolerance x†).
  Cell code: 0 none/blocked, 1 Hold, 2..23 = 2 + 2·target + (Test ? 1 : 0) + {Raise 0, Cut 4, Try 8}, 25 trap, 99 muted.
- Settings: player var `tl_set` = cap code (0 = 1 % default, 1 = 0.5 %, 2 = 2 %, 3 = 5 %) + 4·Raise + 8·export-advice-off. Mute: player variable list `tl_mute_list`.
  Counts `tl_adv_pk` = Go + 100·Test + 10000·traps (exports not counted while export advice is off); `tl_svx15` Go, `tl_svx16` Test; traps derived in the GUI.
- Log tags: SCANROW, DES, HUB/HUBS, SPLIT, ADV, ADVSUM, STALE, MUTE, SET, SELF/SELFNUM/SELFEND (main build only; prod strips debug_log).
