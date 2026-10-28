"""runner's per-call execution shape: ephemeral, one call, one executor.

The counterpart of the per-job transports (`runner.transports`): one command or
script runs under an `Executor` built by
`runner.calls.runtime`, with no state surviving the call.
"""
