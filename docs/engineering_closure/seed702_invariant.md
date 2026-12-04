# Lane `seed702_invariant`: FB999 "22" at generator seed 702

Base: `eng/program-d-plus` (Program D HEAD `596f97aa` plus merged D+ lanes). Branch `eng/dplus-seed`.

## Symptom

`tests/form_builder/engine/commands/test_generator.py::test_gate_run_holds_the_invariants`
(5000 seeds x 50 steps, soak marker) failed at Program D HEAD with

```
FB_SEED=702 steps=50 seed 702 entry failed validation: 22
```

It passed at Program C HEAD `7f87654f`.

## Reproduction

`run_many` reads `FB_SEED`, so one seed runs in under a second on the FreeCAD 1.x
Python 3.11 / PySide6 runtime the form-builder gate uses:

```
FB_SEED=702 <runner> soak tests/form_builder/engine/commands/test_generator.py::test_gate_run_holds_the_invariants
```

`<runner>` imports `testing/run_form_builder_checks.py` and calls its
`_pytest_in_runtime(runtime, "py311", marker, test_paths=...)`, the same launch the
unit gate uses (`vendor_py311` on `PYTHONPATH`, `CBCS_QT_API=pyside6`, offscreen).

## Traceback behind FB999

`CommandLog._apply` wraps any non-`CommandRejected` exception as
`CommandRejected(code="FB999", error=exc)`. The wrapped error was `KeyError(22)`:

```
catalog.py:73        InsertFragment.apply -> planning.insert_fragment
planning.py:104      can_override = placement.insert_row or not _form_conflict(...)
planning.py:2258     _form_conflict -> _taken_form_cells
planning.py:2245     for item in doc.node(layout_id).children("layout_items")
document.py:275      return self._nodes[node_id]
KeyError: 22
```

The seed-702 step was a three-command transaction built against the document before it
opened. Its commands, in order of execution:

1. `ReplaceDocument(<a FORM_ROWS variant>)`: every node id is new, so node 22 (a
   `QFormLayout`) is gone.
2. `InsertFragment(InFormRow(layout=22, row=4, role='spanning', insert_row=False), <one QPushButton>)`.

## Offending commit

`f9ed7411` "fix(form_builder): fix QAction steps crash, InsertFormRow(QLabel), ...".
It is the only Program D commit (`500b524b..596f97aa`) that touches
`engine/commands/planning.py`. It changed the lone-widget role override in
`insert_fragment` from an unconditional override to:

```python
if role is not None and role != placement.role:
    can_override = placement.insert_row or not _form_conflict(doc, placement.layout, ...)
```

That protects the InsertFormRow(QLabel) fix: a lone QLabel dropped on the field column
of a row whose label cell is already taken must stay in the field column instead of
being forced into the occupied label cell
(`tests/form_builder/engine/test_program_d_canvas_ui.py::test_insert_form_row_places_qlabel_in_field_column_without_conflict`).

## Root cause

The new `_form_conflict` call reads `doc.node(placement.layout)` before anything has
checked that the layout exists and is a form layout. Before `f9ed7411`, `insert_fragment`
did not touch the layout until `_destination` / `_form_pair_dest`, which call
`_require_cell_layout` and refuse a gone layout with
`CommandRejected("That object is no longer in the form.")`. A stale layout id plus a role
mismatch (button wants `field`, caller asked `spanning`) now crashed with `KeyError`,
surfaced as FB999.

## Fix

`planning.insert_fragment` calls `_require_cell_layout(doc, placement)` before the
conflict check in the role-mismatch branch. A gone layout is refused with the same
message `_destination` gives; a non-form layout is refused with "That layout does not
have cells like that.", also as before. Valid layouts behave as in `f9ed7411`.

## Tests

- New: `tests/form_builder/engine/commands/test_form_cells.py::test_a_form_row_insert_into_a_layout_replaced_earlier_in_the_transaction_is_refused`
  distils the seed: a transaction that replaces the document, then inserts one button
  into the old form layout with role `spanning`. It must be a plain refusal (not FB999),
  leave the document unchanged and add no undo entry. Fails before the fix
  ("Regex pattern did not match": the FB999 message), passes after.

Verification on this Mac (FreeCAD 1.x Python 3.11, PySide6, `vendor_py311`, 2026-12-03):

| Run | Result |
| --- | --- |
| Seed 702 alone at Program C `7f87654f` | passes (`seed 702 steps 50 OK`) |
| Seed 702 alone, this branch before the fix | `KeyError(22)` wrapped as FB999 |
| `FB_SEED=702` gate test, after the fix | 1 passed |
| Full `test_gate_run_holds_the_invariants` (5000 seeds x 50 steps) | 1 passed in 765 s |
| `tests/form_builder/engine/commands` + `test_program_d_canvas_ui.py` (unit marker) | 252 passed, 1 xfailed (pre-existing), 3 deselected |
| `npx pyright` on `planning.py` | 0 errors |
