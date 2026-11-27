"""CPU-only regression tests. Run: python -m unittest test_benchmark_compatibility -v."""
import argparse
import copy
import hashlib
import logging
from pathlib import Path
import tempfile
import unittest

import yaml
import pipeline_common as pipeline
import retrieval_common as retrieval
import run_mcp_benchmark as mcp


class BenchmarkCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.rows = retrieval.synthetic_examples('edgar')
        for row in self.rows:
            row.pop('split')
        self.metadata = {
            'format_version': pipeline.PARQUET_FORMAT, 'kind': 'benchmark',
            'schema': pipeline.BENCHMARK_SCHEMA, 'domain': 'edgar',
            'evidence_schema': pipeline.EVIDENCE_SCHEMAS['edgar'],
            'item_count': len(self.rows),
            'items_sha256': hashlib.sha256(b''.join(pipeline.canonical(row) + b'\n' for row in self.rows)).hexdigest(),
            'file': '/old/server/edgar.parquet',
        }
        self.path = self.root / 'edgar.parquet'
        staged = pipeline._write_parquet_temporary(self.path, pipeline.BENCHMARK_CODEC, self.rows)
        staged.replace(self.path)
        self.write_metadata(self.metadata)

    def write_metadata(self, metadata):
        target = pipeline.metadata_path_for(self.path)
        pipeline._stage_metadata(target, {'benchmark': metadata}).replace(target)

    def parse(self, *flags):
        parser = argparse.ArgumentParser()
        retrieval.add_benchmark_arguments(parser)
        args = parser.parse_args(flags)
        retrieval.validate_benchmark_args(parser, args)
        return args

    def test_parquet_and_json_roundtrip(self):
        metadata, rows = pipeline.read_benchmark(self.path)
        self.assertEqual(rows, self.rows)
        self.assertEqual(metadata, self.metadata)
        json_path = self.root / 'edgar.json'
        pipeline.write_envelope(json_path, 'benchmark', self.metadata, self.rows)
        self.assertEqual(pipeline.read_benchmark(json_path)[1], self.rows)

    def test_checksum_and_count_are_enforced(self):
        for key, value, message in [('items_sha256', '0' * 64, 'checksum'), ('item_count', 999, 'item count')]:
            with self.subTest(key=key):
                metadata = dict(self.metadata, **{key: value})
                self.write_metadata(metadata)
                with self.assertRaisesRegex(pipeline.PipelineError, message):
                    pipeline.read_benchmark(self.path)

    def test_missing_sidecar_is_rejected(self):
        pipeline.metadata_path_for(self.path).unlink()
        with self.assertRaisesRegex(pipeline.PipelineError, 'Input file not found'):
            pipeline.read_benchmark(self.path)

    def test_unlabelled_splits_are_not_invented(self):
        logger = logging.getLogger('test')
        benchmark = retrieval.load_benchmark(self.path, 'all', 1, 42, logger)
        self.assertEqual(len(benchmark.examples), 5)
        self.assertTrue(all('split' not in row for row in benchmark.examples))
        with self.assertRaisesRegex(pipeline.PipelineError, '--split all'):
            retrieval.load_benchmark(self.path, 'test', 1, 42, logger)
        repeated = retrieval.load_benchmark(self.path, 'all', 1, 42, logger)
        self.assertEqual(benchmark.examples, repeated.examples)

    def test_cli_defaults_and_revision(self):
        args = self.parse('--smoke-test')
        self.assertEqual(args.per_level, 4)
        self.assertEqual(args.split, 'all')
        self.assertEqual(args.input, pipeline.ARTIFACTS_DIR / 'benchmarks/edgar.filtered.parquet')
        self.assertEqual(args.revision, retrieval.DEFAULT_REVISION)
        self.assertEqual(self.parse('--model', 'another/model').revision, 'main')
        self.assertEqual(self.parse('--model', 'another/model', '--revision', 'abc').revision, 'abc')

    def test_semantic_model_matches_schema_and_hides_answers(self):
        model_path = Path(__file__).parent / 'semantic_models/edgar.yaml'
        text = mcp.load_semantic_model(model_path, 'edgar')
        model = yaml.safe_load(text)
        schema = pipeline.EVIDENCE_SCHEMAS['edgar']
        self.assertEqual(set(model['columns']), set(pipeline.evidence_fields(schema)))
        self.assertEqual(model['grain']['version_history_key'], schema['history_key'])
        for field in schema['fields']:
            self.assertEqual(model['columns'][field['name']]['data_type'], mcp.SQL_TYPES[field['type']])
            self.assertEqual(model['columns'][field['name']]['nullable'], field['nullable'])
        for row in self.rows:
            self.assertNotIn(row['example_id'], text)
            for identity in row['golden_evidence_ids']:
                self.assertNotIn(identity, text)

    def test_sqlite_window_functions_and_read_only_contract(self):
        args = argparse.Namespace(sql_timeout=2.0, max_result_rows=1000)
        schema = pipeline.EVIDENCE_SCHEMAS['edgar']
        rows = self.rows[0]['evidence_list']
        sql = '''WITH versions AS (
          SELECT evidence_id, ROW_NUMBER() OVER (
            PARTITION BY cik, taxonomy, concept, unit, "start", "end"
            ORDER BY filed DESC) AS position FROM evidence
        ) SELECT evidence_id FROM versions WHERE position = 1'''
        ids, _, _ = mcp.execute_sql(sql, rows, schema, args)
        self.assertEqual(ids, [rows[-1]['evidence_id']])
        with self.assertRaises(Exception):
            mcp.execute_sql('DELETE FROM evidence', rows, schema, args)

    def test_payload_excludes_private_fields(self):
        row = copy.deepcopy(self.rows[0])
        payload = pipeline.retriever_payload(row, pipeline.EVIDENCE_SCHEMAS['edgar'])
        self.assertEqual(set(payload), {'question', 'evidence_list'})
        self.assertNotIn('golden_evidence_ids', payload)
        self.assertNotIn('private_answer', payload)


if __name__ == '__main__':
    unittest.main()
