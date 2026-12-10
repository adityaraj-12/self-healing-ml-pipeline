# RCA Public-source Post-hoc V2 package

Copy the enclosed relative paths into the repository root. This adds a new versioned evaluation dataset, runner, source register, documentation and one test. It does not modify FailureDetector, RuleBasedRCA, the V1 dataset, or V1 result.

Read `docs/rca_public_source_posthoc_v2.md` first. This is assistant-curated and post-hoc, not independent or blinded.

Run from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python -B -m pytest -q -p no:cacheprovider tests/unit/test_public_source_posthoc_rca_v2.py
PYTHONDONTWRITEBYTECODE=1 python -B -m benchmarks.public_source_posthoc_rca_v2 --output /tmp/rca_public_source_posthoc_v2.json
```

The runner checks the new dataset SHA-256 and frozen V1 detector/RCA hashes. If either implementation source changed, it stops and requires a new evaluation version.
