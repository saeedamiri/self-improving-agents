"""Fine-tuned role models as governed policy candidates (PHASE_2_PLAN.md §13).

Submodules:
  dataset.py    - governed training-record datasets (verified episodes only,
                  consent/licensing/redaction/decontamination,
                  project/time separation, reproducible sha256 builds)
  registries.py - dataset / base-model / tokenizer / trainer / adapter /
                  serving / evaluation registries (YAML) + active-policy store
  adapters.py   - governed adapter builds: registry-validated builds through
                  pluggable backends (deterministic | peft), method guards
                  (dpo needs preference pairs; rl needs a calibrated grader)
  comparison.py - champion/challenger arms over the frozen suite with an
                  identical prompt/tool/budget envelope, role-route override

Plan rule honored end-to-end: a well-supported NO-GO is a valid outcome; an
unvalidated model promotion is not. Weight training itself is a pluggable
backend (AdapterBackend) - governance never depends on a trainer being
installed.
"""
