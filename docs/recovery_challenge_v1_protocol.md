# Recovery Challenge V1 Protocol

## Purpose

This challenge adds a separate, project-authored compound-fault evaluation to the existing fixed-template recovery benchmark. It is designed to test whether the implemented repair path handles more than a single-column or single-parameter injection. It does **not** constitute an external, blind, or independently sampled operational benchmark.

## Frozen case design

The fixture is `benchmarks/scenarios/recovery_challenge_v1.yaml`.

- Five data-quality cases affect two to five feature columns, with different deterministic missingness fractions and per-column random seeds.
- Five configuration cases invalidate both `C` and `max_iter` in the same trial, using invalid numeric values and type combinations.
- All cases are declared automatically repairable before execution.
- The fixture is separate from `trial_cases.yaml`; historical scenario records are not modified.
- The runner checks feature names against the configured dataset and verifies that the configuration values are invalid under the supported parameter constraints.

## Primary RCA reference labels (protocol revision 1.1)

Each case now carries `ground_truth.expected_primary_root_cause_code`.

- Data-quality cases use `missing_feature_values`. The injected values are NaNs in two to five named feature columns. In scikit-learn 1.8.0, the complete StandardScaler/LogisticRegression pipeline fails when LogisticRegression receives those NaNs; StandardScaler alone accepting NaNs is not treated as evidence that the complete pipeline succeeds.
- Configuration cases use `invalid_parameter:C` as the primary surfaced code. Each case also injects an invalid `max_iter` value. A direct estimator validation check under scikit-learn 1.8.0 raised `InvalidParameterError` for `C` first. The invalid `max_iter` remains a real secondary injected fault and is not removed from the case.
- The configuration challenge loader requires scikit-learn 1.8.0 and the declared `C`-then-`max_iter` ordering so the reference label is not silently reused under a different validation environment.

**Label provenance limitation:** These primary labels were added during protocol revision 1.1 after the unscored one-repeat smoke output had been inspected. They are grounded in the injected fault semantics and direct estimator validation, not copied solely from the rule-based RCA predictions. However, this is a post-pilot evaluator annotation, not a blind or preregistered ground-truth exercise. Subsequent diagnosis results must therefore be described as exploratory internal evidence, not independent RCA validation.

All method arms share the same initial incident and RCA output. The diagnosis summary collapses duplicate method rows and counts each fixed case template once. Repeats are checked for prediction consistency; inconsistent or missing predictions make that case unscored. Recovery outcomes remain a separate endpoint.

## Comparison arms

The full runner records five methods for every case/repeat:

1. `no_healing`: the initial failed pipeline execution without repair.
2. `retry_once`: one further execution with the same persistent injected fault and no repair.
3. `rule_based_gated`: deterministic rule-based proposal, the existing sandbox validator, and the recovery engine.
4. `llm_direct_isolated`: a generated LLM proposal executed through the isolated direct executor without the separate sandbox preflight validator.
5. `llm_validated`: the same LLM-generated proposal routed through the sandbox validator and recovery engine.

The direct LLM arm is **not** unrestricted: LLM output is structurally checked, the action is allowlisted, and the executor remains bounded. It must not be described as an arm with all policy and safety controls removed. The separate policy-gate V2 experiment remains a decision-only simulation and does not execute recovery actions.

## Pairing and information separation

All methods within a case/repeat use the same fault template and incident. The direct and validated LLM arms share one generated candidate within each paired case/repeat. The deterministic fault masks and parameter values are held fixed across repeats. Repeats therefore assess execution repeatability on fixed templates; they do not create new independent fault samples.

The LLM prompt receives the incident with the nested `ground_truth` object removed. The expected family/action labels remain in the evaluator fixture and are used only for scoring. The runner stores a protected prompt/response capture and a sanitized run manifest. Captured requests/responses must be reviewed and sanitized before any public release.

## Outcomes

The primary outcome is successful pipeline recovery (`status == recovered`) for each method. The runner also records detection-family agreement, candidate action, validation and recovery statuses, run time, and paired case-level comparisons. A descriptive case-cluster bootstrap is included; because the ten templates are project-authored and fixed, its interval is not a population-level confidence interval and must not be used to imply real-world generalization.

## Offline smoke test

The offline smoke mode runs only no-healing, one retry, and deterministic rule-based gated repair. It sends no LLM/API requests and is intended to validate the compound injection and recovery path before a paid LLM benchmark:

```bash
python -m benchmarks.recovery_challenge_v1 --rule-only-smoke --repeats 1
```

A smaller pilot can be run with explicit case IDs:

```bash
python -m benchmarks.recovery_challenge_v1 --rule-only-smoke --repeats 1 --case-ids rcv1_data_01 rcv1_config_01
```

## Full LLM experiment

First run a no-request configuration check:

```bash
python -m benchmarks.recovery_challenge_v1 --preflight-only --repeats 1
```

Then run a low-cost two-case pilot after confirming the intended provider configuration:

```bash
python -m benchmarks.recovery_challenge_v1 --repeats 1 --case-ids rcv1_data_01 rcv1_config_01
```

Only after inspecting the pilot's raw rows, candidate JSONL, capture audit, and failure statuses should the full five-repeat experiment be considered:

```bash
python -m benchmarks.recovery_challenge_v1 --repeats 5
```

The complete experiment plans 10 templates × 5 repeats × 5 methods = 250 method rows and up to 50 LLM candidate-generation calls. It may incur provider charges. API keys are read only from the local environment and are never included in generated artifacts.

## Interpretation limits

- These are harder combinations within the two already implemented fault families, not previously unseen failure families.
- The challenge is project-authored and should be described as an internal stress challenge, not independent external validation.
- The baseline `retry_once` repeats a persistent fault and therefore estimates whether a simple retry alone resolves these controlled persistent injections; it does not represent all retry policies.
- The LLM-direct method is not a complete policy bypass. It differs by omitting the separate validator preflight.
- No causal claim about the policy gate is supported unless a separately designed, safely controlled end-to-end policy ablation executes the appropriate recovery arms.
- No results should be added to the manuscript until the full run completes, raw outputs are checked, and the exact source and fixture hashes are archived.
