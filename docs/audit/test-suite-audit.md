# Karu Test Suite Audit & Cleanup Plan (`v0.2.0`)

> A dated record. Its version numbers are from before the numbering restarted at 0.0.1.

> **Status (`v0.2.0`):** Completed the domain-based `tests/` taxonomy migration, standardized `require_postgres()` / `require_redis()` skips, switched CI PostgreSQL to `pgvector/pgvector:pg17` with live Postgres/pgvector coverage, expanded driver contract suites (`FailoverStore`, `PgVectorSearchEngine`), added Playwright browser E2E (`tests/e2e/`) + CI `e2e` job and `--cov=karu` reporting, expanded utility module unit tests and optional-extra isolation tests, and expanded `release.yml` with bare-wheel, `_starter_template`, and `pytest` verification gates. Sections 1–3 below record the original `v0.0.2` baseline findings and completed checklist items.

Baseline audit of the original **110 `test_*.py` files** (**939 test functions**, **36,191 LOC**) in `tests/`.

## 1. Naming Anti-Patterns

### File Names: 103 / 110 (93.6%) Named Chronologically Instead of by Subsystem

| Category | Count | Share | Examples |
| --- | ---: | ---: | --- |
| `test_phase*` | 33 | 30.0% | `test_phase1_http.py`, `test_phase2a_regressions.py`, `test_phase5a_queue.py` |
| `test_fix_*` / `test_fix_round3_*` | 25 | 22.7% | `test_fix_agent_dx_docs.py`, `test_fix_round3_web.py`, `test_fix_queue_durability.py` |
| `test_dx_round*` (`round4` + `round5`) | 23 | 20.9% | `test_dx_round4_fixes.py`, `test_dx_round5_cli_console.py`, `test_dx_round5_web_auth.py` |
| `test_dx_<sampleapp>_*` | 15 | 13.6% | `test_dx_blog_seo_fixes.py`, `test_dx_vault_files_fixes.py`, `test_dx_ops_api_fixes.py` |
| `test_ship_*` | 4 | 3.6% | `test_ship_round1_regressions.py`, `test_ship_tx_and_boot_regressions.py` |
| `test_issue*` | 3 | 2.7% | `test_issue20_websockets_and_reverb.py`, `test_issue21_enhancements.py` |
| Domain / architectural | 7 | 6.4% | `test_benchmarks.py`, `test_contracts.py`, `test_maintainability_invariants.py`, `test_typing_contracts.py` |

### Test Function Names: 208 / 939 (22.2%) Encode Ticket/App/Round IDs

- Sample-app ticket IDs: `test_hub001_*`, `test_api001_*`, `test_help002_*`, `test_vault001_*`, `test_sync001_*`, `test_blog001_*`, `test_board002_*`, `test_disp001_*`, `test_ssr001_*`, `test_media001_*`, `test_wiki001_*`, `test_shop001_*`, `test_ledger001_*`.
- Round/finding IDs: `test_dx006_*`, `test_r01_*`, `test_f1_*`, `test_m1_*`, `test_h1_*`, `test_l1_*`, `test_sso001_*`, `test_cli001_*`, `test_batch001_*`, `test_live01_*`, `test_pass3_*`.
- Over-broad grab-bag names bundling 4–6 unrelated behaviors (e.g. `test_pass3_cookie_domain_isolation_range_digits_etag_disconnect_and_factory_pk`).

---

## 2. Test Quality & Usefulness Findings

### A. Missing Assertion Bug
- [x] `tests/test_dx_round5_data_uploads.py:112` (`test_file_rule_accepts_docx_by_content`): calls `await validate(...)` and discards the return value with zero assertions.

### B. Trivial / `isinstance`-Only / Duplicate Checks
- [x] `tests/test_smoke.py:9` (`test_version_is_defined`): redundant with `test_version_is_consistent` in `test_phase8_docs_and_packaging.py`; delete `test_smoke.py`.
- [x] `tests/test_dx_round5_data_uploads.py:39` (`test_upload_file_is_the_starlette_class`): single-line `assert UploadFile is StarletteUploadFile`; merge or replace with behavioral upload check.
- [x] `tests/test_dx_round4_fixes.py:571` (`test_batch004_failover_cache_with_and_without_redis`): 9 `isinstance` assertions on private `_primary`/`_fallback` without exercising `get`/`set` failover behavior — upgrade to round-trip behavioral test.
- [x] `tests/test_systemic_dx_hardening.py:219-291` (6 tests): only assert `isinstance(app.<svc>.use()..., cls)` without calling the booted driver — upgrade to real round-trip behavior checks.

### C. Brittle Static Prose-Grep Tests
Keep functional doc checks (code-fence compilation, link existence, documented CLI command checks like `tests/test_fix_round3_docs.py:43`, skill parity between `starter/` and `_starter_template/`), and remove or trim brittle English-sentence grep assertions:
- [x] `tests/test_dx_round4_fixes.py:770` (`test_round4_docs_updated`)
- [x] `tests/test_fix_agent_dx_docs.py:86,95` (`test_reason_codes_documented`, `test_ops_docs_cover_graceful_shutdown_and_exec`)
- [x] `tests/test_fix_round3_docs.py:55,62` (remove prose-grep at line 55; trim prose-grep in line 62 while preserving the `python main.py list` / `python -m karu.cli list` subprocess checks)
- [x] `tests/test_dx_media_pipeline_fixes.py:406` (`test_media007_docs_and_scaffold_readme_order` — trim README prose-grep assertions while preserving the `scaffold_app(...)` and `__all__` export checks on lines 420–426)
- [x] `tests/test_dx_ops_api_fixes.py:413` (`test_api013_skill_matches_sometimes_unset_export`)

### D. Inconsistent External-Service Skips & Localhost Port Fallbacks
- [x] Standardize on `require_postgres()`, `require_redis()`, and add `require_s3()` / `require_mailpit()` helpers.
- [x] Remove hardcoded `127.0.0.1:55432` / `56379` fallback URLs that attempt local TCP connections and rely on `conftest.py`'s `is_connection_refused` hook to skip post-failure instead of skipping upfront via `require_postgres()` / `require_redis()` in:
  - `test_phase3_auth.py`, `test_phase3_cache_rate_hash.py`, `test_phase3_regressions.py`, `test_phase3_session_and_validation.py`, `test_phase5a_queue.py`, `test_phase5a_regressions.py`, `test_fix_rate_redis.py`, `test_fix_realtime_broadcast.py`.
- [x] Replace silent fixture omission of Postgres in `test_dx_round5_data_query.py:36` with explicit skip or contract fixture.

### E. Excessive Private-Attribute Coupling (23 tests)
- [x] Review and decouple tests directly mutating private internals (`app._cache`, `app._redis`, `._real`, `._writer`, `_apply_lookup`, `_import_obstore`) where public APIs or fakes suffice. The shutdown and readiness tests now go through `app.cache`, `app.redis` and a real refused connection, the S3 test talks to a local HTTP server, and the upsert race test uses two PostgreSQL connections. What is left of `._real` and `._writer` are attributes of the tests' own stand-in classes, not Karu internals.

### F. Coverage Blind Spots & Thinly Covered Branches
- [x] Expand edge-case and direct behavioral tests for:
  - [x] `karu.inertia.devtools` (untested edge cases such as `clear()`, `ssr_used`, IPv6 `[::1]:port` host stripping)
  - [x] `karu.auth.social` (`tests/auth/test_social_errors.py`: bad state, denied logins, token exchange and provider errors, `id_token` checks). Karu keeps the `refresh_token` a provider returns but does not refresh tokens, so there is no refresh branch to test.
  - [x] `karu.runner` & `karu.finish` (`KARU_TRACEBACK=1` / `--traceback`, `on_finish` error paths outside `UnitScope`)
  - [x] `karu.mail.auth_emails` (`template=` HTML rendering and `_extract_user_email` error paths)
  - [x] Thinly covered utility packages (`str`, `numeric`, `inspiring`, `once`, `lottery`, `number`, `urls`)

---

## 3. Target Domain-Based Test Taxonomy (110 files → ~44 files)

```text
tests/
├── conftest.py
├── core/
│   ├── test_app_boot_and_lifecycle.py
│   ├── test_scope_and_isolation.py
│   ├── test_config_and_env.py
│   ├── test_crypt_and_hash.py
│   ├── test_logging_and_errors.py
│   └── test_utilities.py
├── http/
│   ├── test_kernel_and_asgi.py
│   ├── test_routing_and_urls.py
│   ├── test_request_response_and_files.py
│   ├── test_middleware_and_security.py
│   ├── test_session_and_csrf.py
│   ├── test_validation_and_uploads.py
│   └── test_rate_limiting.py
├── db/
│   ├── test_connection_and_query.py
│   ├── test_transactions_and_retry.py
│   ├── test_schema_and_migrations.py
│   └── test_contracts_db.py
├── orm/
│   ├── test_models_and_crud.py
│   ├── test_relations_and_eager.py
│   ├── test_pagination_factory_seed.py
│   └── test_contracts_model.py
├── auth/
│   ├── test_guards_and_middleware.py
│   └── test_social_oauth.py
├── frontend/
│   ├── test_views_head_and_vite.py
│   ├── test_inertia_protocol_and_ssr.py
│   └── test_starter_app.py
├── queue/
│   ├── test_queue_drivers_and_workers.py
│   ├── test_queue_batches_and_chains.py
│   ├── test_events_and_tasks.py
│   └── test_schedule.py
├── realtime/
│   ├── test_broadcast_drivers.py
│   └── test_reverb_ws_and_presence.py
├── integrations/
│   ├── test_cache_and_redis.py
│   ├── test_storage.py
│   ├── test_httpclient.py
│   ├── test_mail.py
│   └── test_process.py
├── cli/
│   ├── test_console_and_commands.py
│   └── test_scaffold_and_make.py
├── testing_harness/
│   ├── test_client_and_assertions.py
│   └── test_fakes_and_refresh_db.py
└── quality/
    ├── test_benchmarks.py
    ├── test_maintainability_and_typing.py
    └── test_docs_and_packaging.py
```
