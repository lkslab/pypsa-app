"""runner's per-call execution shape: ephemeral, one call, one executor.

The counterpart of the per-job transports (`runner.transports`): one command,
script or report cell runs under an `Executor` built by
`runner.percall.runtime`, with no state surviving the call.
"""
