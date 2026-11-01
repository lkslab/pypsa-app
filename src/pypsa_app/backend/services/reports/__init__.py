"""Reports: the report document, its cells, and the runs that execute them.

`document` owns the report row and file and the one lock on the row. `cells`
owns the `{python}` fences and the outputs sidecar. `runs` owns the run rows.
The worker side (`cell_job`, `cell_run`, `cell_driver`, `cell_events`,
`run_sink`) executes a claimed run and reports into its row.
"""
