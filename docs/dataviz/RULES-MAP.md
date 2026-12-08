# INTERNAL SET — developer documentation. Not for publication or distribution
# outside the house (documentation-sets ruling, 2026-12-06).

# DataViz Playbook — rules map for the RA chart surface

Disposition of all 48 Playbook rules against `research_analyst/reports/`
(the seven `svg_charts.py` builders and the `figlint.py` linter):

- **LINTER** — enforced mechanically by the named figlint check.
- **CODE** — satisfied (or fixed) in `svg_charts.py`, at the place named.
- **STANDARD** — authoring guidance for whoever writes or reviews charts;
  the one line after the tag is the guidance.
- **NOT-APPLICABLE** — does not bind this surface; the reason is stated.

Source of the rules: `~/workspace/dataviz-study/PLAYBOOK.md` (house
DataViz Playbook). Findings referenced: `docs/dataviz/FINDINGS-2026-12-08.md`.

| # | Rule (short name) | Disposition |
|---|---|---|
| 1 | Chart footer contract | **LINTER** — checks `title-period`, `title-entity`, `source-line`, `processing-line`, `limitation-line`. Title period span also **CODE**: trends/dividends compose titles with the span via the shared `_title` path. Source/processing/limitation lines are open findings on all builders (FINDINGS). |
| 2 | Substitution notice, OWID sentence shape | **LINTER** — check `substitution-notice`: each declared substitution must appear as "Where X is unavailable, Y is shown instead." in the figure's visible text. |
| 3 | Scale and transform honesty | **LINTER** — checks `bars-zero`, `transform-announced`. The log/linear reader-toggle half is **NOT-APPLICABLE**: this surface is static server-rendered SVG; no reader scale toggle exists to share. |
| 4 | Attribution precision | **LINTER** in part — `source-line` and `processing-line` encode "credit only what was actually produced/computed". The empty-attribution and semicolon-separation halves are **STANDARD**: when source lines are written, separate multiple producers with semicolons and never let a missing credit default to our brand. |
| 5 | Data travels with the chart | **LINTER** — checks `data-travels` (payload present) and `data-table-embed` (static file embeds its table; open finding on all builders). |
| 6 | Long-window default, short-window honesty | **LINTER** in part — `title-period` forces the window actually shown into the title. Choosing the longest honest window is **STANDARD**: window selection happens in the data layer above the builders; a short window must carry its count in the limitation line. |
| 7 | One question per chart | **LINTER** in part — `title-present`. Direct-labelling series instead of legends is **STANDARD**: prefer direct labels; the current builders still use legends (noted, not linted). |
| 8 | Annotations state the takeaway | **STANDARD** — captions and annotations argue "this matters because…", never describe the axes. |
| 9 | The interactivity gate | **STANDARD** — Foster's three questions are answered in design review before any panel gains filters or scrubbing; the static builders add none. |
| 10 | Highlight-and-mute colour discipline | **STANDARD** — one focal series in the accent colour, reference periods muted; colour is never the sole encoding (the thesis bars also carry count labels, which is why red/green passes there). |
| 11 | Numbers formatted on the chart | **CODE** — `_int` in `svg_charts.py` is the one compact formatter (B/M/K suffixes) and axis titles carry the units; keep all number formatting in that helper. |
| 12 | One idea per view | **STANDARD** — narrative reports advance one insight per step; not a property of a single static chart. |
| 13 | Function tag on every chart | **LINTER** — check `function-tag` (closed tag set; open finding on all builders). |
| 14 | "What it hides" clause per chart type | **LINTER** — check `hides-clause` for the chart types the Playbook names (range, heatmap, pie, marimekko, box). |
| 15 | Uncertainty is a labelled type | **LINTER** — check `uncertainty-label` (armed; no current builder draws uncertainty, so it is vacuous today). |
| 16 | Bullet graph for KPI vs target | **NOT-APPLICABLE** — none of the seven builders is a KPI-vs-target or gauge chart. The pattern binds the first future KPI panel: feature bar + target tick + at most 5 background bands, never a gauge. |
| 17 | Heatmaps ship legend + cell values | **LINTER** in part — `scale-declared` covers the declaration half for the risk matrix (a probability×impact scatter, whose values are position-encoded and annotated). The cell-values half is **NOT-APPLICABLE**: no cell-grid heatmap builder exists in this surface. |
| 18 | Position > length > angle > area | **STANDARD** — encodings are chosen at design time in that order; a weak encoding (angle, area) must name its reason in the limitation line. Current builders comply by construction (position and length only). |
| 19 | Graph footer (scene is a query result) | **NOT-APPLICABLE** — no graph/node-link charts in `svg_charts.py`; diagrams live in `reports/diagrams.py`, outside this change's surface. |
| 20 | Data funnel before layout | **NOT-APPLICABLE** — graph views only; same reason as 19. |
| 21 | Layout is a named choice | **NOT-APPLICABLE** — graph/diagram layouts only; same reason as 19. |
| 22 | Aggregate edges carry their count | **NOT-APPLICABLE** — graph views only; same reason as 19. |
| 23 | Rule-based styling declares its scale | **LINTER** — check `scale-declared`: every data-bound encoding (size, colour) must be declared in words in the caption/title/footer. |
| 24 | Anchor-and-expand | **NOT-APPLICABLE** — graph views only; same reason as 19. |
| 25 | SVG-first under an element budget | **LINTER** — checks `element-budget` (default 2,000) and `real-text`. |
| 26 | viewBox discipline | **LINTER** — check `viewbox` bans `preserveAspectRatio` values `none`/`slice`. The non-scaling-stroke half is not verified: matplotlib output does not carry `vector-effect`, so reference strokes scale with the viewBox — recorded here honestly rather than claimed. |
| 27 | Accessible-SVG pattern is the template | **LINTER** — checks `a11y`, `real-text`. **CODE** — `_to_svg` injects role/title/desc with per-chart unique ids; the module sets `svg.fonttype = "none"` so labels are real text. |
| 28 | Our generator owns its gaps | **CODE** — the builders plot margin series containing `np.nan`; the renderer breaks the line at each gap and nothing in the chart layer interpolates. Any future bridging must dash the segment and emit the Rule 2 notice (guarded by `substitution-notice`). |
| 29 | Motion ends at the truth | **NOT-APPLICABLE** — the builders emit no animation of any kind; there is no motion to gate. |
| 30 | Export and optimisation fidelity | **LINTER** — check `svg-parse` (the file must be well-formed XML) plus the `--svg` mode re-running the structural checks on the exported file. **CODE** — `_to_svg` preserves `xmlns:xlink` and drops its own duplicate `xmlns` (both defects found by the first findings run). No SVG optimiser runs in this pipeline. |
| 31 | Declare the default view | **NOT-APPLICABLE** — static SVG has no reader state to default; the `interactive` payload is data for a separate view, not a rendered interactive chart in this layer. |
| 32 | Hover is lookup, not storage | **NOT-APPLICABLE** — no hover layer ships in the static surface. Note: the `svg_charts.py` module docstring claims per-mark native `<title>` tooltips; matplotlib output does not contain them — the claim does not hold and is flagged in the change report. |
| 33 | Axis breaks and gap-bridging are transforms | **CODE** — no gap-bridging or range-break equivalent exists in the builders; missing periods stay missing (see 28), so there is no unnamed break to declare. |
| 34 | Uncertainty as trace data, labelled | **LINTER** — check `uncertainty-label` is the enforcement arm for the first builder that draws uncertainty geometry; none does today. |
| 35 | Renderer budget, interactive edition | **NOT-APPLICABLE** — no Plotly/WebGL renderer in this surface; the static analogue is the Rule 25 element budget, which is linted. |
| 36 | The figure spec is the artefact | **LINTER** — figlint itself is this rule's enforcement arm for the SVG surface: the rendered artefact plus its declared facts are linted before release, and the builders' `interactive` payloads are the stored, diffable data form of each figure. |
| 37 | Layout engine named in the footer (Graphviz) | **NOT-APPLICABLE** — no Graphviz diagrams in `svg_charts.py`; the diagram surface (`reports/diagrams.py`, D2-based) is outside this change. |
| 38 | Ranks are declared semantics | **NOT-APPLICABLE** — same reason as 37. |
| 39 | Scaffolding and merging are not data | **NOT-APPLICABLE** — same reason as 37. |
| 40 | Pin force layouts; freeze published diagrams | **NOT-APPLICABLE** — same reason as 37. |
| 41 | Patchwork area bound, labelled, or absent | **NOT-APPLICABLE** — no treemap/patchwork builder exists in this surface. |
| 42 | DOT is the diagram artefact — lint before rendering | **NOT-APPLICABLE** — no DOT in this surface; figlint is the same discipline applied to the SVG artefact (see 36). |
| 43 | Datasets are named artefacts | **STANDARD** — builders receive named model objects, never private per-chart queries; a new chart reuses the existing data objects so two panels over the same data cannot silently diverge. |
| 44 | Publish the render budget | **LINTER** in part — `element-budget` enforces the cap mechanically, and the cap is a named constant (`DEFAULT_ELEMENT_BUDGET` in `figlint.py`). The on-chart badge half is **STANDARD**: state rendered rows vs cap in the limitation line when a chart is truncated. |
| 45 | Two-tier scale — name the computing tier | **NOT-APPLICABLE** — server-rendered static SVG has no client/engine tier split; every number is computed before render, in the pipeline that produced the inputs. |
| 46 | Formatting is spec; conditional colour is a claim | **CODE** in part — number formatting lives in one code place (`_int`, Rule 11). Conditional-colour rules do not exist as spec fields in this surface; adding one is **STANDARD**: state its threshold and direction in text beside the chart. |
| 47 | The counter contract | **NOT-APPLICABLE** — no KPI counter builder among the seven; the first one must name its value field, its comparison basis, and its window, or it does not ship (see 16). |
| 48 | One artefact, environment bound at deploy | **STANDARD** — the builders take environment (currency, ticker) as call parameters and hold no environment state of their own; keep it that way — never bake a venue, universe, or as-of into a builder. |
