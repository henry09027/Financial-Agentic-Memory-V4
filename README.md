# Financial Agentic Memory: evidence-retrieval benchmarks

This pipeline builds two rule-based benchmarks for testing retrieval methods (for example a
knowledge graph or a semantic layer) on financial evidence:

* **EDGAR**: reported values of 50 metric families from SEC filings, including later revisions
  of the same number.
* **Broker**: analyst price-target reports from Yahoo Finance.

Each example gives a method a **question** and an **evidence list**. The method must return the
IDs of exactly the records needed to answer the question; scoring is exact set match. How the
questions are designed is explained in [QUESTION_DESIGN.md](QUESTION_DESIGN.md).

## Files

| File | Step | Purpose |
|---|---|---|
| `pipeline_common.py` | shared | Paths, file formats, determinism helpers, evidence schemas, Parquet I/O, filtering. Imported by every script. |
| `build_universe.py` | 0 | Builds the company list shared by both downloaders. |
| `download_edgar.py` | 1a | Downloads SEC Company Facts for the 50 metric families. |
| `download_broker.py` | 1b | Downloads Yahoo Finance analyst actions (and stock splits, archived only). |
| `generate_edgar_benchmark.py` | 2a | Generates the EDGAR benchmark, then its balanced subset. |
| `generate_broker_benchmark.py` | 2b | Generates the broker benchmark, then its balanced subset. |
| `filter_benchmark.py` | 2c | Re-filters a generated benchmark with other settings, without regenerating. |
| `QUESTION_DESIGN.md` | | Design of every template, gold rule, context and quality check. |
| `requirements.txt` | | Python dependencies. |

Keep all `.py` files in one directory. Outputs go to `./artifacts/` beside the scripts.

## Setup

Python 3.10 or newer on Linux or macOS (file locking uses `fcntl`).

```bash
pip install -r requirements.txt
```

`pyarrow` is needed only by step 2. The SEC requires a contact in the User-Agent of every
request; set it once:

```bash
export SEC_USER_AGENT="Your Name your.email@example.com"
```

Before a long run you can check every script offline:

```bash
for script in build_universe download_edgar download_broker generate_edgar_benchmark \
              generate_broker_benchmark filter_benchmark; do
  python $script.py --self-test || break
done
```

## Running the pipeline

```bash
# Step 0: company universe (current S&P 500 from Wikipedia)
python build_universe.py

# Step 1: raw data (resumable; both read artifacts/raw/universe.json)
python download_edgar.py
python download_broker.py

# Step 2: benchmarks (each also writes its balanced subset)
python generate_edgar_benchmark.py
python generate_broker_benchmark.py
```

Other universe sources: `--source notebook` (the fixed 500-CIK research list) or
`--source file --input companies.csv` (columns `ticker` and/or `cik`).

### If a download is interrupted or partial

Downloads are checkpointed per company. Exit code 2 means some companies failed; re-run with
`--resume` to retry only those. If the same companies keep failing (delisted or unsupported
symbols), generate anyway with `--allow-partial`; the gap is recorded in the metadata.

```bash
python download_edgar.py --resume
python generate_edgar_benchmark.py --allow-partial
```

### Replacing existing outputs

No script overwrites an existing output unless you pass `--overwrite`.

## Outputs

```
artifacts/
├── raw/                                    fam-envelope-v1 JSON
│   ├── universe.json
│   ├── edgar_facts.json
│   ├── broker_revisions.json
│   └── broker_splits.json                  archived; not applied to targets
└── benchmarks/                             Parquet
    ├── edgar.parquet                       all examples
    ├── edgar.audit.parquet                 logged candidates and rejection outcomes
    ├── edgar.metadata.parquet              run information for the two files above
    ├── edgar.filtered.parquet              balanced subset of edgar.parquet
    ├── edgar.filtered.metadata.parquet     run information for the subset
    └── broker.*                            the same five files for the broker domain
```

* **Full benchmark** (`<name>.parquet`): every valid question at every natural context size,
  from 2 up to 60 evidence records. There are no quotas, so sizes and levels are uneven.
* **Balanced subset** (`<name>.filtered.parquet`): up to 30 examples for every difficulty
  (L1 to L5) and every context size from 5 to 50, one size at a time: at most
  5 × 46 × 30 = 6,900 examples. A level and size with fewer than 30 examples keeps all it has;
  `filter_report` in the subset's metadata shows available versus selected for each.
* **Metadata** (`*.metadata.parquet`): one row per `(artifact, key)` with a JSON `value`:
  configuration, coverage, template mix, source provenance, rejection counts, and the row count
  and content checksum (`item_count`, `items_sha256`) of each data file.

Nested fields that vary by template (`evidence_list`, `parameters`, `golden_conditions`,
`private_answer`, `diagnostics`) are stored as JSON text columns.

## Main options

Both generators:

| Option | Default | Meaning |
|---|---|---|
| `--max-context-size` | 60 | Largest context kept; larger neighbourhoods are rejected, never trimmed. |
| `--radii` | 0 7 14 30 60 90 180 365 730 | Neighbourhood radii in days; each distinct neighbourhood is one context variant. |
| `--max-candidates-per-level` | EDGAR 0 (no cap), broker 400,000 | Candidates tried per difficulty; lower it for quick runs. For EDGAR it counts only candidates that pass the pre-screen (section 3.4 of the design guide), so nearly each one becomes a question. |
| `--filter-per-size` | 30 | Subset: examples per difficulty × context size. |
| `--filter-min-size` | 5 | Subset: smallest context size. |
| `--filter-max-size` | 50 | Subset: largest context size (at most `--max-context-size`). |
| `--filter-size-step` | 1 | Subset: gap between context sizes. |
| `--allow-partial` | off | Accept a partial raw download. |

Quick trial run:

```bash
python generate_broker_benchmark.py --max-candidates-per-level 2000 \
    --output artifacts/benchmarks/broker_trial.parquet
```

Re-filter an existing benchmark (the full file is never modified):

```bash
python filter_benchmark.py --input artifacts/benchmarks/edgar.parquet --filter-per-size 20 --overwrite
python filter_benchmark.py --input artifacts/benchmarks/edgar.parquet --filter-size-step 5 \
    --output artifacts/benchmarks/edgar.every5.parquet
```

Run any script with `--help` for its full options.

## Using a benchmark

```python
from pipeline_common import EVIDENCE_SCHEMAS, read_benchmark, retriever_payload

metadata, examples = read_benchmark("artifacts/benchmarks/edgar.filtered.parquet")
schema = EVIDENCE_SCHEMAS[metadata["domain"]]

for example in examples:
    payload = retriever_payload(example, schema)   # {"question": ..., "evidence_list": [...]}
    predicted = my_retriever(payload)               # your method: returns a list of evidence_id
    correct = set(predicted) == set(example["golden_evidence_ids"])
```

`read_benchmark` checks the row count and checksum against the metadata file and returns each
example exactly as the generator produced it. **Send a method only `retriever_payload(...)`**:
the example also contains the gold IDs, the private answer and the gold rule.

Useful fields for analysis: `difficulty`, `template_id`, `context_size`, `base_id` (shared by
all context variants of one question; cluster statistics by it) and `private_answer` (the
answer the gold evidence implies, for error analysis).

Without Python, any Parquet reader works, for example `pandas.read_parquet(...)`, with
`json.loads` on the JSON text columns.

## Reproducibility

The generators and the filter use no random numbers. Every choice that would otherwise be random
is derived from a SHA-256 hash of the data, so the same raw files give the same benchmark and the
same subset on any machine, operating system, Python version or `PYTHONHASHSEED`. Run
information (timestamps, platform, paths) is kept only in the metadata files.

To check that two runs match, compare `items_sha256` in their metadata files. It is computed from
the decoded rows, so it does not depend on the pyarrow version. Byte-identical Parquet files also
require the same pyarrow version.

The downloads themselves reflect SEC and Yahoo on the day you fetch them, so archive
`artifacts/raw/` if you need to regenerate the same benchmark later.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Error (message in the log) |
| 2 | Partial download; re-run with `--resume` |
| 130 | Interrupted; completed work is kept |

## Notes and limitations

* The data are today's snapshot of SEC and Yahoo, not what was available on each question's
  cutoff date.
* Broker price targets are not split-adjusted, and firm-name aliases are not merged.
* `yfinance` is an unofficial client; respect Yahoo's terms of use. It is pinned because empty
  responses are detected from its exception text.
* Respect the SEC fair-access policy: the EDGAR downloader enforces at most 10 requests per
  second.
* Full runs can take hours and produce millions of examples; examples are written to disk as
  they are generated, so memory use stays flat.

See section 7 of [QUESTION_DESIGN.md](QUESTION_DESIGN.md) for the biases to keep in mind when
analysing results.
