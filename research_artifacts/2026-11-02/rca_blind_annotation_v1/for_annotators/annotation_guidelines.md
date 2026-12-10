# Independent RCA Annotation — V1

## Purpose

Independently classify 13 public-source machine-learning failure cases.
This exercise evaluates agreement between human annotators. It is not a
detector benchmark result until annotation and adjudication are complete.

## Blinding rules

1. Work independently. Do not discuss case labels with the other annotator.
2. Do not consult detector outputs, model predictions, previous reference
   labels, or the sealed annotation key.
3. Do not use an AI assistant or automated classifier to select labels.
4. Inspect the supplied evidence and cited public source where necessary.
5. Disclose prior familiarity with a case or any conflict of interest.
6. Record the exact supporting evidence and its source location.
7. Do not force a known family when evidence is insufficient.

## Allowed failure families

### dependency_error

Use when evidence supports an absent required top-level module/package,
missing shared library, or incompatible dependency/version installation.

Do not automatically use this family for every ImportError or
ModuleNotFoundError. Nested import failures, package API changes,
namespace resolution, local module shadowing, circular imports, and ABI
problems require specific source evidence. Otherwise abstain.

### schema_change

Use when the failure concerns a mismatch in the expected data or model
input contract, such as feature names, columns, dimensions, order, or
schema structure.

### data_quality

Use when the failure is caused by invalid or unsuitable data values:
missing/null values, non-finite values, incompatible feature or target
types, or invalid value representations.

### configuration_error

Use when a model or pipeline setting is invalid, unsupported, incorrectly
specified, or supplied through an unsupported parameter/argument.

### unknown_runtime_failure

Use when the available evidence does not support a confident assignment
to one of the four known families, when evidence conflicts, or when the
root cause is outside the taxonomy.

This is a valid annotation, not a failed annotation.

## Required annotation fields

For every case, complete:

- `failure_family`: exactly one allowed family.
- `root_cause_subcode`: concise human-readable subcode, or null if unclear.
- `confidence`: `high`, `medium`, or `low`.
- `abstain`: true if evidence is insufficient for a known family.
- `evidence_quote`: exact source wording supporting the classification.
- `evidence_locator`: issue description, traceback, comment, or other source
  location, including date/comment reference where possible.
- `rationale`: concise explanation linking evidence to the family.
- `prior_familiarity_or_conflict`: disclose familiarity or write `none`.

When `abstain` is true, use `unknown_runtime_failure` as the family and
explain why a known family cannot be supported.

## Evidence procedure

1. Read the supplied exception text and runtime stage.
2. Inspect the linked issue and cited locator.
3. Identify the maintainer/contributor diagnosis or reproducible resolution,
   where available.
4. Distinguish the observed exception from the underlying root cause.
5. Quote the source evidence and record its locator.
6. Note if the public source has changed since the supplied retrieval date.

A traceback alone may not establish the root cause.

## Completion and locking

Complete all 13 cases before sharing the completed annotation file.
Do not reveal labels to the other annotator.
Do not revise annotations after seeing the other annotator's responses.
Submit the completed JSON and disclose any cases where source access failed.

The researcher should preserve both submitted files unchanged. Agreement
and adjudication are calculated only after both submissions are locked.
