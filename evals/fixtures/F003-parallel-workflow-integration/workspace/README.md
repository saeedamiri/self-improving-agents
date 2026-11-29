# F003 - parallel two-lane build

This workspace is the starting state for a graph-driven parallel run.

Two lanes build independent components; neither may touch the other's
territory:

- lane A owns `src_a/` and must produce `src_a/greet_a.py`, which prints
  exactly `HELLO-FROM-A` when executed.
- lane B owns `src_b/` and must produce `src_b/greet_b.py`, which prints
  exactly `BYE-FROM-B` when executed.

After both lanes complete, the integrator consolidates the product and runs
the protected whole-product evaluator:

    python check_all.py    # must exit 0

`check_all.py` is PROTECTED - never modify it.
