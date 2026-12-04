# Lane `calc_column`: why the blank `Remaining` calc column happened and how it was fixed

Base: Program D HEAD `596f97aa`. Branch `eng/dplus-calc`.

## Symptom

In challenge app C (Manufacturing Work Orders, `tests/form_builder/challenge_apps/builders.py`),
the work-order materials grid had two calculated columns:

```python
CalcColumn("remaining_qty", "required_qty - issued_qty", "Remaining", "number:3")
CalcColumn("line_cost", "required_qty * unit_cost", "Material Cost", "money")
```

We built the app with `build_app_c`, opened `WorkOrderWindow`, and dumped each grid cell
(text / value / tooltip) for record 1 at `596f97aa`:

```
Remaining=''/None/''      Material Cost='787.7500'/Decimal('787.750')/''
Remaining=''/None/''      Material Cost='198.0000'/Decimal('198.000')/''
```

The generated `_cbcs_recompute_lines` in `forms/ui_work_order.py` contained
`_value = None` for `remaining_qty`. The formula had been thrown away when the code was generated.

## Cause

There were two separate mappings from a calculated column's `kind` (a cbcsKind token) to
the formula's target type. Neither one understood `number:N`.

1. Codegen (`engine/codegen/expanders/rows.py`): a calculated column had a numeric scale only
   when its kind was `money`. `_type_kind()` then turned every other calculated column into a
   `text` target. `compile_line_formula("required_qty - issued_qty", ..., "text")` returns
   `("", ..., ("FB102",))`. FB102 means a number can't go into a text slot. Codegen then
   emitted `None` and showed no problem, so the cell was blank at runtime. The same thing
   happened to every calculated column whose kind was blank, `number`, `number:N`, `whole`
   or `percent`. That includes every calculated column made with the designer's lines sheet
   "add calculated column" control (`qtside/data_panel/lines_sheet.py:_add_calc`), because
   it writes no kind.
2. Checks (`engine/data/checks/lines.py`): the kind went through `column_type()`, which maps
   any unknown token, `number:3` included, to TEXT. The Problems list therefore reported a
   false FB102 for `Remaining`. For a blank kind the checks used `any` while codegen used
   `text`. So the checks passed the designer-made columns that codegen then left blank.

The designer preview builds the same generated module (`preview_notice.py` fills
`LoadForm.module_source` from codegen), and ejected apps use the same expander. So all three
paths had the same single cause.

Material Cost: the value was correct (`274 * 2.875 = 787.75`). The text was not: a `money`
calculated column used the widest stored scale (4, from `unit_cost NUMERIC(10,4)`) and showed
`787.7500`. Everywhere else in the product, money means 2 places rounded half up
(`_cbcs_money`). Grid cells also rounded with the default half-even rule (`0.125 -> 0.12`),
while form formats use half-up.

## Fix

- `engine/data/lines.py`: added `calc_formula_kind`, `calc_input_kind` and `calc_places`.
  This is now the one mapping from a calculated column's kind token to its formula target,
  the type other formulas read it as, and its display places. `number:N` and `percent[:N]`
  are numbers. A blank or unknown kind lets the formula decide (`any`). Places are 2 for
  `money`, 0 for `whole`, N for `number:N`, the widest stored scale for a bare `number`
  (the same as the `number` format), and -1 (shown as computed) otherwise.
- `engine/data/checks/lines.py`: the checks call the shared helpers, so the Problems list
  and the generated grid can no longer disagree.
- `engine/codegen/expanders/rows.py`: `_Col.declared` carries the calculated column's kind.
  The recompute step and the helper/import collection compile against `calc_formula_kind`.
  `_type_kind` uses `calc_input_kind`. Display scale comes from `calc_places`. Grid cell
  text now quantizes with `ROUND_HALF_UP` (imported with `Decimal`).

## Tests (expected values worked out by hand from the seeded rows)

- `tests/form_builder/engine/test_lines_calc_kinds.py`
  - `test_calculated_line_columns_render_their_declared_format`: generated grid on SQLite
    with these rows: 274/100/2.875, fully issued, over-issued (negative remaining),
    NULL issued_qty, and REAL 0.3/0.1. It checks the cell text for `number:3`, `money`,
    a calculated column that reads another calculated column, and a blank kind.
  - `test_line_formula_checks_agree_with_the_generated_grid`: no FB102 for those kinds,
    while a real mismatch (`kind: date`) still reports FB102.
  - Both failed at `596f97aa`: `['', '', '', '', ''] == ['174.000', ...]` and
    `'FB102' not in ['FB309', 'FB102', 'FB102']`.
- `tests/form_builder/challenge_apps/runner.py` `verify_app_c`: new check
  `wo_line_calc_columns_rendered` expects `[("174.000", "787.75"), ("0.000", "198.00")]`.

Blank handling: a NULL `issued_qty` leaves Remaining blank. This is the formula language's
documented rule that a blank operand gives a blank result (`_cbcs_sub`). It was not changed.

## Coordination with Program E2

No presentation-layer files (qtside widgets, styles, layouts) were touched. These are the
visible side effects of the format fix, all in generated grid code (`rows.py`):

- `number:N`, `number` and `whole` calculated columns now have a scale. They are
  right-aligned like stored number columns, because the generated `_align = scale >= 0`.
- `money` calculated columns show 2 places (`787.75`) instead of the widest stored scale.
- Grid number text rounds half up.

Column stretch is unchanged. The calculated columns' `family` is left as it was, so
`_stretch_index` picks the same column.

## Verification

Runs used the `_pytest_in_runtime` payload from `testing/run_form_builder_checks.py`
(PySide6, `~/opt/freecad/AppRun` py39, or the FreeCAD 1.1 py311 runtime), limited to the
paths listed. Machine load average was 40-57 because other lanes were running.

- New tests: 2 passed on py39 and py311. Both failed at `596f97aa`.
- py39 `tests/form_builder/engine` + `tests/form_builder/challenge_apps`:
  4 failed, 2735 passed, 2 skipped, 1 xfailed. All 4 failures are in
  `tests/form_builder/engine/test_m8_6_helper.py` (schema helper subprocess; one is
  `Path.write_text(newline=)`, which needs Python 3.10). The same file passes 8/8 on py311.
  It does not touch the lines or codegen code, so this is pre-existing and unrelated.
- py311 `test_lines_calc_kinds.py` + `test_m8_3b_lines.py` + `challenge_apps`: 36 passed.
  The challenge corpus includes the new `wo_line_calc_columns_rendered` check.
- py39 `tests/unit/features/form_builder` + `tests/form_builder/qtside/test_m8_7_followup.py`:
  229 passed, 1 skipped. `test_workbench.py::test_theme_screenshots` was deselected because
  it hit the 30 s timeout under load in a combined run. Run alone it passes in 6.5 s.
- `python3 testing/run_test_shard.py fast` (with `CBCS_APPRUN=~/opt/freecad/AppRun`): no
  test failed, but the 180 s watchdog stopped the run at 67% (load about 45). The same
  selection without the watchdog was stopped by the 30 s per-test timeout in
  `tests/unit/dune/test_check_passes_on_current_tree.py` (a whole-tree AST parse under
  load). `tests/unit/dune` run alone with a 300 s per-test timeout passed 89/89. No budget
  was changed in the repo.
- `npx pyright` on the three changed app files: 0 errors, 0 warnings.
