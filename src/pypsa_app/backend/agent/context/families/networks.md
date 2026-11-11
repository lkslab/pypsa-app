`list_networks` lists the project's networks; `describe_network` profiles one (solved, periods, horizon, step, bus carriers, storage, CO₂ bus and limit) and lists chart entries, each a definition or a skip reason: copy or edit a definition into `create_chart`. Open a network as `pypsa.Network("<path>")`, where `<path>` is the project-relative record path `list_networks` returns. The code runs in the project directory, so that path resolves as written, not as a filesystem path of your own.

Network names follow one rule on conversion: when a name clashes across
component types, the first type in the order Bus, Carrier, Line,
Transformer, Link, Process, Generator, Load, StorageUnit, Store,
ShuntImpedance, GlobalConstraint keeps it and each later one carries a
`-<Type>` suffix (`AT0 0` the load becomes `AT0 0-Load`, or `AT0 0-Load-2`,
`-3` if that is taken too), so bus names never change.
A network's rename note says how many per type. Map the user's own names to
the record's through that rule, and back, in answers and in scripts.
