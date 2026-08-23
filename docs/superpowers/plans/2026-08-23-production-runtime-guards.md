# Production runtime guards implementation plan

1. Extend configuration models and environment loading; document new runtime
   controls and verify defaults/overrides with unit tests.
2. Add a transport-independent per-service admission controller with token
   bucket and concurrency gates. Test rejection, retry timing, release, and
   query/action subset limits.
3. Add `OdaService.readiness` and registry aggregation, then expose `/ready`.
   Test ready and unavailable dependency responses without leaking internals.
4. Apply explicit SQLAlchemy pool settings in `OdaService.from_config`, with
   a constructor-argument test.
5. Extend rewrite/execution contracts for static and runtime query budgets;
   add compile and integration tests for rejection/truncation details.
6. Wire REST and MCP tool handlers through admission, update docs, and run
   the full database-backed test suite plus formatting/import checks.
