# RA verification pass — issues #66–#74

Scope: verify that each report-quality fix is present on main (45db9a3) and that a
regression test proves it. Only items judged NOT-PROVEN are to be built. Per
Wright's instructions, quant code (`quant_engine/*`, `reports/quant_section.py`)
was not touched.

Method:
1. Ran the full suite on a clean main before any change: 745 passed, 1 skipped.
2. For each issue, identified the commit that introduced the fix and its tests.
3. Ran those tests against the fix commit's parent (the pre-fix code). A test
   that fails there with an assertion is a pre-fix failure. A test that errors
   at import there (the symbol does not exist yet) is NOT RUNNABLE on the
   pre-fix code. The current-main proof is then the value assertions.

| # | Defect (short) | Fix commit | Proving tests (current main) | Pre-fix result | Verdict |
|---|----------------|------------|------------------------------|----------------|---------|
| 66 | Stale cache invisible | 65f949a | tests/test_report_integrity.py: test_eod_cache_expiry_boundaries, test_stale_warning_is_visible, test_stamp_cache_hit_old_entry_goes_stale | NOT RUNNABLE on pre-fix code (import error: EOD expiry absent) | PROVEN-FIXED on current main BY VALUE ASSERTIONS: test_eod_cache_expiry_boundaries asserts exact expiry datetimes (Mon 10:00 ET, Mon 17:00 ET, Fri after close, exactly-at-close, TTL cap) |
| 67 | Non-deterministic peer set | 3a75e48 (merged #89) | tests/test_peer_determinism.py: test_two_runs_same_data_vintage_produce_identical_peer_set, test_failed_peer_is_surfaced_not_silently_dropped, test_provenance_carries_versioned_map_identity | 1 of 4 fails on parent | PROVEN-FIXED |
| 68 | Basis-point arithmetic error | 1e4fee2 (merged #101) | tests/test_quant.py (bps/pp helpers), tests/test_dividend.py (213 bps spread) | fails on parent (shared run: 3 failures) | PROVEN-FIXED |
| 69 | Fundamentals disagree across sections | b802e77 | tests/test_report_integrity.py: test_input_snapshot_hash_is_deterministic, test_input_snapshot_hash_changes_with_inputs, test_snapshot_rendered_in_markdown | NOT RUNNABLE on pre-fix code (import error: snapshot absent) | PROVEN-FIXED on current main BY VALUE ASSERTIONS: test_input_snapshot_hash_is_deterministic (equal hashes for equal inputs) and test_input_snapshot_hash_changes_with_inputs (hash changes when current price changes); test_snapshot_rendered_in_markdown checks the hash and price in the report |
| 70 | Lens sections are boilerplate | cdf5a97 (merged #99) | tests/test_report_integrity.py: test_lens_inputs_and_calculation_rendered, test_lens_synthesis_is_computed_from_outputs, test_lens_missing_inputs_named_for_all_lenses; tests/test_lenses.py | 2 failures on parent | PROVEN-FIXED |
| 71 | Risk score has no matrix | 1e4fee2 | tests/test_report_integrity.py: test_risk_derivation_block_renders, test_risk_assessment_heading_never_bare | fails on parent (in the 3-failure run) | PROVEN-FIXED |
| 72 | Duplicated report sections | 1e4fee2 | tests/test_report_integrity.py: test_templates_have_no_duplicate_sections, test_dedupe_sections_keeps_first, test_variant_perception_rendered_once | fails on parent (in the 3-failure run) | PROVEN-FIXED |
| 73 | One-sided narrative, no bear case | b802e77 | tests/test_report_integrity.py: test_bear_case_block_content, test_comprehensive_thesis_renders_bear_case, test_tactical_and_long_term_theses_render_bear_case | NOT RUNNABLE on pre-fix code (import error: bear case absent) | PROVEN-FIXED on current main BY VALUE ASSERTIONS: test_bear_case_block_content asserts the bear point text, the "Falsifiability" heading, and invalidation criteria from the risk matrix triggers |
| 74 | Source count with no list | b802e77 | tests/test_report_integrity.py: test_source_records_enumerated_with_links, test_sources_section_lists_every_source | NOT RUNNABLE on pre-fix code (import error: enumeration absent) | PROVEN-FIXED on current main BY VALUE ASSERTIONS: test_sources_section_lists_every_source asserts each source name and link appears and "Sources: 2" does not; test_source_records_enumerated_with_links asserts dedupe and per-source URLs |

## Notes

- Five of the nine (67, 68, 70, 71, 72) also fail on the pre-fix code, with
  assertion failures.
- The other four (66, 69, 73, 74) are PROVEN-FIXED on current main by value
  assertions. Their pre-fix leg is NOT RUNNABLE: their tests import symbols
  that do not exist before the fix. That is expected where the feature did
  not exist, and it is not a wrong-value failure. Stated plainly, not softened.
- Earlier drafts called these four "weak". That label was wrong on current main;
  the correction was made before any build.
- No NOT-PROVEN items were found, so no fix code was written.
- Current main: 745 passed, 1 skipped (same as the clean baseline).
- Not verified here: the quant side, #151, and anything outside #66–#74.
