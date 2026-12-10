# Public-source RCA evaluation V2 — assistant-curated post-hoc diagnostic

## Status

This is a **source-grounded diagnostic evaluation, not an independent or blind benchmark**. The assistant prepared labels after inspecting the current detector/RCA implementation and V1 outputs. No independent human annotators participated. These are reference labels for a post-hoc diagnostic run, not gold-standard labels. No Cohen's kappa or inter-rater agreement is available.

## Corpus composition

- 13 primary scored exception-driven cases:
  - 6 legacy V1 overlaps, retained for a within-project longitudinal comparison;
  - 7 newly added public-source cases.
- 1 diagnostic-only case (scikit-learn #29856) whose intended behavior remains unresolved; it is run and emitted for inspection but excluded from headline metrics.
- 5 public-source silent-correctness manifestations are registered separately and excluded from exception-based detector accuracy.

The dataset and source register are under `benchmarks/data/`. The runner is `benchmarks/public_source_posthoc_rca_v2.py`.

## Reproduction

From the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python -B -m pytest -q -p no:cacheprovider tests/unit/test_public_source_posthoc_rca_v2.py
PYTHONDONTWRITEBYTECODE=1 python -B -m benchmarks.public_source_posthoc_rca_v2 --output /tmp/rca_public_source_posthoc_v2.json
```

The runner verifies the dataset SHA-256 and the frozen `RuleBasedRCA` and `FailureDetector` source hashes. It refuses to overwrite an existing output file and stops if either implementation source changed from the V1 frozen hashes.

## Evaluation protocol

Each primary case is passed through:
1. `FailureDetector.detect(exception, context)` using the source-supported exception type, evidence excerpt, and recorded runtime stage;
2. conditional `RuleBasedRCA.analyze()` using the source-grounded failure family;
3. combined `RuleBasedRCA.analyze()` using the detector-predicted family.

Metrics are reported for all 13 primary cases, the six legacy overlaps, and the seven newly added cases separately. The diagnostic-only case is preserved in the output report but is not passed through the detector and does not contribute to accuracy. Silent/non-exception events are not converted into synthetic exceptions.

## Labeling and taxonomy notes

Labels are assistant assistant-authored source-grounded reference labels based on issue bodies, reproductions, and maintainer/contributor discussion. Each case carries a source URL, locator, source status, confidence, and rationale.

Families follow the current project taxonomy: `dependency_error`, `configuration_error`, `schema_change`, `data_quality`, and `unknown_runtime_failure`.

Where the source demonstrates a cause not represented by the taxonomy (for example, dynamic module namespace generation or fork/import-lock corruption), `unknown_runtime_failure` is retained rather than forcing a misleading dependency label. Root-cause descriptions preserve the underlying public-source diagnosis even when the taxonomy code is `unknown`.

## Silent-correctness coverage gap

The out-of-scope register includes:
- MLflow #22596: dependency resolver conflict blocks model logging, represented by resolver diagnostics rather than a reliably captured Python exception object;
- TensorFlow Lite #120306: NaN is converted to zero by TFLite SIGN while eager Keras preserves NaN;
- TensorFlow XLA #119438: `top_k` differs between eager and XLA on NaN input;
- PyTorch #81659: CUDA `nn.Linear` accepted an invalid input shape without raising.
- Apache Arrow #50503: dictionary-encoded Parquet round-trip on Graviton3 with pyarrow 25.0.0 silently returned only 84 unique values from 300; the reproducer passed with `ARROW_USER_SIMD_LEVEL=NONE` and with pyarrow 24.0.0. This entry covers only the wrong-value manifestation; the issue also records separate SIGSEGV and `ArrowInvalid` execution modes.

These cases show a limitation of exception-only monitoring: semantically incorrect outputs can escape detection unless the pipeline also checks output invariants, numerical behavior, and model/data contracts.

## Interpretation rules

- Do not use these 13 cases as a population estimate.
- Do not claim independent sampling, human gold labels, or inter-rater reliability.
- Do not combine the six legacy cases and seven newly added cases without also reporting their separate metrics.
- The seven newly added cases came from the already assistant-assisted candidate pool; they are not independently sampled.
- A low score is evidence about this small source-grounded diagnostic set, not a general estimate of production performance.
- Do not tune the detector/RCA against this dataset and continue calling it held out. Any tuning requires a new versioned evaluation set.
- Open or ambiguous issue reports are not treated as confirmed resolutions.

## Primary public sources

- Transformers #30908: https://github.com/huggingface/transformers/issues/30908
- Transformers #40496: https://github.com/huggingface/transformers/issues/40496
- PyTorch #167996: https://github.com/pytorch/pytorch/issues/167996
- Apache Arrow #44224: https://github.com/apache/arrow/issues/44224
- Keras #19282: https://github.com/keras-team/keras/issues/19282
- Keras #21529: https://github.com/keras-team/keras/issues/21529
- Airflow #65942: https://github.com/apache/airflow/issues/65942
- PyTorch #182560: https://github.com/pytorch/pytorch/issues/182560
- scikit-learn #25073: https://github.com/scikit-learn/scikit-learn/issues/25073
- scikit-learn #17675: https://github.com/scikit-learn/scikit-learn/issues/17675
- scikit-learn #29355: https://github.com/scikit-learn/scikit-learn/issues/29355
- scikit-learn #29856 (diagnostic-only): https://github.com/scikit-learn/scikit-learn/issues/29856
- Keras #19303: https://github.com/keras-team/keras/issues/19303
- Apache Arrow #50503 (ArrowInvalid exception and silent corruption manifestation): https://github.com/apache/arrow/issues/50503
- MLflow #22596 (non-exception event): https://github.com/mlflow/mlflow/issues/22596
- TensorFlow #120306 (silent semantic mismatch): https://github.com/tensorflow/tensorflow/issues/120306
- TensorFlow #119438 (silent numerical mismatch): https://github.com/tensorflow/tensorflow/issues/119438
- PyTorch #81659 (silent shape-contract violation): https://github.com/pytorch/pytorch/issues/81659
