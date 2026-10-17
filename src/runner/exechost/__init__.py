"""The exec-host process: runner's job and call surfaces served over HTTP.

Only this process holds `/dev/kvm`; the agent and the run flow reach it with
a bearer secret.
"""
