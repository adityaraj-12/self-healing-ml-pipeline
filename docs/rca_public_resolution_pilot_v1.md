# Public-issue resolution-grounded RCA pilot V1

## Status

Exploratory diagnostic pilot. This dataset is not independently sampled,
not blinded, and not annotated by two independent human reviewers.

## Provenance

Six public issue reports from Hugging Face Transformers, PyTorch,
Apache Arrow, and Keras were selected purposively after inspecting the
existing detector and RCA implementation. Reference labels were
derived by the assistant from source issue evidence and issue-reporter,
contributor, collaborator, or maintainer explanations and resolution
records.

The labels are source-grounded, but they are not human-adjudicated gold
labels. No inter-rater agreement or Cohen's kappa is available.

## Evaluation levels

1. Failure-family detection: `FailureDetector` receives exception class,
   message, and the recorded runtime stage.
2. Conditional subcode mapping: `RuleBasedRCA` receives the reference
   family and the same message.
3. Combined two-stage diagnosis: the detector's predicted family is
   passed to `RuleBasedRCA`.

The three scores must be reported separately. Conditional subcode
performance is not end-to-end RCA performance.

## Limitations

The cases are few, purposively selected, and may overlap conceptually
with error patterns known to the implementation. They are not a random
sample of production incidents and do not support population-level
claims. Descriptive Wilson intervals are included only for transparency.

The source issue URLs and label rationale are included in the JSON
dataset. No original RCA or detector source files are modified.
