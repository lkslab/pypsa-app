"""The microVM substrate, the one package importing `microsandbox`.

Consumers drive `Vm` handles and never name `Sandbox`. One `VmHost` per exec
host hands out `Vm` handles sized by `VmSpec`, all counted by one `VmCap`. Only
`runner.exechost.app` and `runner.exechost.settings` import this package.
"""

from runner.vm.executor import MicroVMRuntime
from runner.vm.handle import Vm
from runner.vm.host import KIND_CALL, KIND_RUN, VmCap, VmHost
from runner.vm.spec import JobClass, VmSpec
from runner.vm.transport import MicroVMTransport

__all__ = [
    "KIND_CALL",
    "KIND_RUN",
    "JobClass",
    "MicroVMRuntime",
    "MicroVMTransport",
    "Vm",
    "VmCap",
    "VmHost",
    "VmSpec",
]
