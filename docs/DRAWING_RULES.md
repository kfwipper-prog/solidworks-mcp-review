# Drawing rules (ASME Y14.5-2018 / Y14.1)

`check_drawing` and `fix_drawing` tag every issue with a rule ID from the project's standards
catalog (56 rules from Y14.1, Y14.5-2018, Y14.100, Y14.2, Y14.3, Y14.35), a severity and a fix.
Score = 100 - 5 per error - 2 per warning - 0.5 per info. Reminders (empty title-block fields) are
listed but not scored.

| Kind | Rule | Severity | Check |
|---|---|---|---|
| off_sheet, over_title_block, view_off_sheet | S2 | error | text or views outside the border or over the title block |
| view_overlap | V2 | error | views overlapping each other |
| text_overlap | D22 | error | text on text (unreadable) |
| text_crosses_line, text_over_part | D22 | warning | text on a dimension line or on the part outline |
| line_over_part, lines_cross | D13 | warning | dimension lines across the part, or crossing each other |
| far_from_view | D14 | info | dimension more than 35 mm from its view |
| too_close | D14 | warning | a linear dimension line on or within 5 mm of the view outline (Y14.2: 10 mm) |
| duplicate | D3 | error | the same size twice in a view, along the same axis |
| closed_chain | D3 | error | a chain of toleranced dimensions plus a toleranced overall (closed loop) |
| missing_extent, missing_hole | D2 | error | overall size or hole size with no dimension |
| small_text | S11 | warning | lettering under 2.5 mm |
| lowercase_note | S11 | warning | notes not in capitals |
| odd_scale | S7 | warning | non-standard view scale |
| odd_sheet_size | S1 | warning | sheet not ASME A-E or ISO A4-A0 |
| no_units_note, no_tolerance_block | S8 | error | units and general tolerances not stated |
| no_standard_note | N1 | warning | no INTERPRET PER ASME Y14.5 note |
| view_misaligned | V1 | error | projected view not lined up with its parent |
| pictorial_dimension | V8 | warning | dimensions on an isometric view |
| no_center_mark | V9 | warning | circle seen end-on without a centre mark |
| process_word | D7 | warning | DRILL, REAM, MILL, BORE or PUNCH in a dimension or note |
| inch_format / mm_format | D11 / D10 | error / warning | leading zero rules for inch and mm values |
| not_unidirectional | D12 | warning | non-ordinate dimension text not horizontal |
| count_mismatch | D18 | error | nX in a callout differs from the model's hole count |
| empty_title_field | S4 | reminder | title-block property empty |

Held back from the fix loop, only with `check_drawing(final=True)`:

| Kind | Rule | Severity | Check |
|---|---|---|---|
| text_mismatch | D5 | error | displayed number differs from the model value (overridden text) |
| unlocated_hole | D2 | error | a hole not located both ways by dimension lines through its centre or by a hole-table row that lands on it in its own view (a turned part's axis in an end view is exempt) |
| chain_stackup | D6 | warning | locations chained end to end, so their tolerances add up |

`fix_drawing` adds missing centre marks, then moves flagged text to the nearby spot with the fewest
problems (each spot is tried in SolidWorks and measured) and keeps a move only when the drawing's
score does not drop. Missing or duplicate dimensions are left for Claude to decide.
Not yet checked: S3-S6, S9, S10, S12, V3-V7, D1, D4, D6, D8, D9, D14 row spacing, D15-D17,
D19-D21, G1-G9, N2-N4.

## Dimensioning-method rules (DM1-DM16)

`solidworks_mcp/dimrules.py` (no SolidWorks) scores how a drawing is dimensioned, not how it looks:
datums, redundancy, sizes given directly, row spacing, true-shape views, patterns, hole tables and
the style profile. Source: the Dec 10 auto-dimensioning report, section 7. The same code checks a
dimension plan before anything is drawn (`check_plan`, also run by `dimplan.plan_dimensions` as
`self_check`) and a finished drawing once its dimensions are turned into records
(`check_dimensions`). Same weights: 5 per error, 2 per warning, 0.5 per info. "Refines" is the
catalog rule each one makes measurable. DM16 is held back (final only).

| Kind | Rule | Refines | Severity | Check |
|---|---|---|---|---|
| closed_chain | DM1 | D3 | error | in one axis, a chain plus an overall forms a loop with no REF member (same kind as drawcheck's sheet check; skipped with `with_drawcheck=True`) |
| double_location | DM2 | D3 | error | a level reached twice in one axis, from different origins or in different views |
| mixed_origins | DM3 | D6 | warning | locations in one axis and view start from more than one non-feature origin (pitch excluded) |
| origin_not_functional | DM4 | D6 | warning | the common origin is a chamfer edge, fillet tangent or a face under 10 % of the largest parallel face |
| size_by_subtraction | DM5 | D2 | error | a pocket, slot, groove, boss or notch has no direct dimension between its two walls |
| missing_overall | DM6 | D2 | warning | overall length, width or thickness (turned: length and OD) not shown, directly, as REF or as an ordinate |
| hidden_line_dim | DM7 | D8 | error | a dimension ends on a hidden edge |
| not_true_shape | DM8 | V3 | warning | a hole located or sized in a view where it is not a circle while another view shows it as one |
| row_spacing | DM9 | D14 | warning | first row under 10 mm from the part, rows under 6 mm apart, or two overlapping dimensions in one row |
| larger_inside | DM10 | D13 | warning | in a stack, a longer dimension sits closer to the part than a shorter one it overlaps |
| pattern_unrolled | DM11 | D2 | warning | 3 or more equally spaced holes (or a bolt circle) located member by member instead of once plus nX pitch or BC |
| hole_table_due | DM12 | D2 | info | holes on one face meet the hole-table thresholds but are dimensioned one by one, or a table has under 4 holes |
| ordinate_misuse | DM13 | D6 | info | ordinate with fewer than `ordinate_min_locations` locations in that axis, or on a turned part |
| turned_dia_in_end_view | DM14 | V3 | warning | a turned diameter dimensioned in the end view while a profile view exists |
| arc_type | DM15 | D17 | warning | R on an arc over 180 degrees, or Ø on an arc under 180 degrees |
| style_mismatch | DM16 | D12 | info | (final only) text not horizontal, chained locations, or rows off the style's first-row and gap spacing |

Thresholds come from the style profile (`dimplan.STYLES["house"]`): first row 10 mm, row gap
6 mm, ordinate from 6 locations, hole table from 8 holes (unless one regular grid or bolt circle)
or 3 sizes, at least 4 rows.
