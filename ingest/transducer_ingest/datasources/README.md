"""Datasource connector/transform dry-run and load.

Examples:
  transducer-ingest source validate --config ingest/config/datasources/mace_webcomm.example.yaml
  transducer-ingest source test-connection --config ingest/config/datasources/mace_webcomm.example.yaml --window-start 2026-04-01T00:00:00Z --window-end 2026-04-02T00:00:00Z
  transducer-ingest source dry-run --config ingest/config/datasources/solsat_rdiws.example.yaml --runtime-json '{"window":{"start":"2011-07-26 13:27:00","end":"2011-07-26 13:30:00"}}'
  transducer-ingest source load --config ingest/config/datasources/mace_webcomm.example.yaml --artifacts-dir ./_artifacts

No real credentials are required for validation. Connection/load commands require
secret refs (env/file/docker_secret/cred) to resolve at runtime.

HTTP pull connectors may send templated JSON request bodies (for example GraphQL POST
payloads) with {window.*}/{cursor.*}/{runtime.now} placeholders. Request metadata
captures redacted body shape only (no body values).
"""
