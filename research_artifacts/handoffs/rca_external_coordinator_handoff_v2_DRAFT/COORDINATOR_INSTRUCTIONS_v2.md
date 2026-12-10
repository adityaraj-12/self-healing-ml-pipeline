# Independent RCA source-screening handoff — V2

## Purpose

Review and screen the 40 existing public-issue candidates and select a
defensible evaluation set for the self-healing ML pipeline research.

This worksheet is a candidate-screening tool, NOT an annotation packet
and NOT a completed independent benchmark.

The initial 40 candidate records were assembled with assistant
assistance after the RCA implementation existed. This limitation must
be disclosed. Reviewing these candidates alone does not establish
independent sampling.

## Coordinator independence

The coordinator must not have implemented or tuned the project's
FailureDetector or RuleBasedRCA.

Do not inspect the current RCA implementation, model predictions,
previous case-level predictions, or prior evaluation outputs while
selecting and screening cases.

Record your search and selection method in
selection_protocol_preregistration_template_v2.md BEFORE screening.

If the coordinator only reviews the existing candidate pool, describe
the result as independently reviewed, not independently sampled.

## Required source review

For each candidate:

1. Open and inspect the primary issue report.
2. Verify that it describes an actual ML, data-processing, model,
   deployment, or orchestration incident.
3. Decide whether the source contains sufficient evidence for a
   defensible failure-family and root-cause label.
4. Identify the underlying failure mechanism.
5. Compare mechanisms across cases, not only URLs or exact wording.
6. Exclude warnings, enhancement requests, vague reports, duplicate
   mechanisms, and cases with insufficient evidence.
7. Search independently for replacement cases under your
   preregistered protocol when needed.

Aim for at least 40 eligible incidents and at least five source
projects, consistent with the existing research protocol. Do not
retain weak cases merely to reach a target count. Report the final
number and all exclusions.

## Worksheet fields

- screening_decision: include, exclude, replace, or needs_clarification.
- exclusion_reason: mandatory for excluded candidates.
- mechanism_cluster: short, consistent mechanism identifier.
- related_case_ids: cases that may describe the same mechanism.
- source_locator: exact issue comment, section, permalink, or log location.
- source_retrieved_at_utc: date the original source was reviewed.
- canonical_evidence_excerpt: exact evidence excerpt to be frozen.
- evidence_verbatim_from_source: yes, partial, or redacted.
- exception_type: exact exception class if explicitly documented.
- runtime_stage: exact runtime stage if explicitly documented.
- runtime_stage_evidence: source text supporting that stage.
- reviewer_id and review_date_utc: coordinator audit information.

Do not infer an exception class or runtime stage. Leave the field blank
when the source does not establish it.

The exact-text-duplicate column is an automated string comparison
warning, NOT a conclusion that two incidents have the same mechanism.

## Evidence parity — critical requirement

The canonical evidence supplied to human annotators and the model
must be identical.

For every selected case, the model input will use:

1. exception_type;
2. canonical_evidence_excerpt as the error message;
3. runtime_stage, if explicitly supported by the source.

The FailureDetector uses exception type, message, and
runtime.current_stage. The RuleBasedRCA receives the externally
annotated failure family and the same error message.

Human annotators must see the same three evidence fields. They must
not browse additional issue discussion or receive source titles,
source URLs, RCA implementation, model outputs, or prior result files.

The coordinator may inspect original sources during screening.
The blind annotation packet will be prepared separately after
screening is complete.

## Privacy

Do not include API keys, credentials, private user information,
email addresses, private repositories, or unrelated personal data.

If redaction is necessary, mark the excerpt as redacted and record
what category of information was removed. Do not alter the technical
meaning of the incident.

## Return deliverables

Return all of the following:

1. Completed screening worksheet CSV.
2. Completed preregistration/search-protocol template.
3. Provenance for every included and replacement case.
4. A record of excluded cases and reasons.
5. Updated source register for replacement cases.

Do not assign final gold labels in this worksheet.

Do not distribute any annotation packet yet. The research team will
validate the selected cases, freeze the evidence, calculate hashes,
and prepare separate blind files for Annotator A and Annotator B.
