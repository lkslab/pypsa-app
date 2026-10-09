"""runner's per-call execution shape: ephemeral, one call, one executor.

The counterpart of the per-job transports (`runner.transports`), which run a
named, detached job to completion. Here a single command, script or report
cell run executes under an `Executor` (unconfined host process or one
throwaway microVM) built by `runner.percall.runtime`, with no state surviving
the call. Consumers (the assistant and the app's figure and cell features) import
from these modules directly.
"""
