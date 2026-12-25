# Phase 1 run with real models

Run on 2026-12-25 against [more-itertools](https://github.com/more-itertools/more-itertools).

| | Model (OpenRouter, free tier) |
|---|---|
| Weak | `liquid/lfm-3-1.7b:free` (1.7B parameters) |
| Strong | `nvidia/nemotron-3.5-super-vl:free` (120B, 12B active) |

**How each result was checked.** Every issue was run from the commit before its fix (`--ref`). The test printed by `kulp run` was then run on the commit with the real fix. A test is **right** if it passes there and **wrong** if it still fails.

## Results

All 22 runs ended "reproduced". The table says whether the printed test was right. Model calls are in brackets.

| Issue | Before the fix (`--ref`) | With the fix | Weak, first | Strong, first | Weak, after change | Strong, after change |
|---|---|---|---|---|---|---|
| [#1192](https://github.com/more-itertools/more-itertools/issues/1192) `interleave_evenly([])` raises | `5d946b3590bf` | `b363d6b82c70` | right (1) | right (1) | right (1) | right (1) |
| [#1308](https://github.com/more-itertools/more-itertools/issues/1308) `bucket` ignores a falsey validator | `1ea82a711c69` | `67fcf640477c` | **wrong** (18) | right (13) | **wrong** (13) | right (13) |
| [#1252](https://github.com/more-itertools/more-itertools/issues/1252) `split_*` with `maxsplit=0` | `d92f081a0897` | `3e87c08ac878` | right (13) | right (13) | right (13) | right (13) |
| [#1407](https://github.com/more-itertools/more-itertools/issues/1407) `relative_seek` past the end | `38a26e64cb45` | `dee080e17b6f` | **wrong** (20) | right (15) | right (19) | right (14) |
| [#1374](https://github.com/more-itertools/more-itertools/issues/1374) slicing `seekable.elements()` | `b891e1ff2f13` | `b5cbdc3cf012` | not run | not run | right (12) | right (13) |
| [#1215](https://github.com/more-itertools/more-itertools/issues/1215) `iter_index` with `range` | `f9cdcb990dbb` | `516f0a80fb7c` | cannot check (4) | cannot check (7) | cannot check (4) | cannot check (5) |

#1215 was closed by a documentation change only, so there is no fixed code to check against. All four runs found the reported `TypeError`. #1374 was added to take its place.

**Checkable issues right:** weak 2 of 4 before the change and 4 of 5 after; strong 4 of 4 and 5 of 5.

## What was wrong, and the change

The model writing the test saw only the title and three one-line summaries. The reporter's own text and example code were dropped as soon as the summaries existed, so the weak model guessed how to use the code. The prompts that write and judge tests now include the issue body. #1407 became right for the weak model after this.

## Still not good enough

- **The weak model's #1308 test is wrong.** It reads `list(bucket(...))[1]` as if it were `bucket(...)[1]`. It fails before the fix and also after it, for a different reason. The second and third candidates it kept are right.
- **The model judge approves almost everything.** Weak: 58 of 59 votes were YES. Strong: 60 of 60. In these runs it did not remove one wrong test. What filtered tests was running them.
- **The extra candidates are less reliable than the first.** Several failed with the fix applied, for both models. A later step must not require all of them to pass.

## Limits of this run

- The table is from before the final review's fixes to the test checks; it was not rerun.
- One run per issue and model, from one small project. Results vary between runs; treat the counts as a first look, not a rate.
- No Langfuse keys were set, so **there are no traces**. The plan asks for one per run.
- No run ended "could not reproduce", so that ending was not seen with a real model.
- Free models may keep what is sent to them. Everything sent here was public.
- 230 free requests, no money spent.
