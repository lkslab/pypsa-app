"""What the serve loop publishes.

The runtime side of serving (the ephemeral API, the daemon thread) is covered
end-to-end elsewhere; what is pinned here is the deployment table itself, since
a flow missing from it is a job that never runs and a name drift is a
`run_deployment` lookup that 404s.
"""

from pypsa_app.backend.tasks import serving

# Prefect derives a deployment's flow name from the function name.
EXPECTED_FLOW_NAMES = {
    "get-statistics-flow",
    "get-statistics-batch-flow",
    "get-plot-flow",
    "get-explore-flow",
    "create-workspace-flow",
    "register-cloned-workflow-flow",
    "import-network-from-file-flow",
    "import-network-from-url-flow",
}


def test_all_deployments_covers_every_flow() -> None:
    deployments = serving.all_deployments()

    assert len(deployments) == len(EXPECTED_FLOW_NAMES)
    assert {d.flow_name for d in deployments} == EXPECTED_FLOW_NAMES


def test_all_deployments_share_one_deployment_name() -> None:
    assert serving.DEPLOYMENT_NAME == "pypsa-app"
    assert {d.name for d in serving.all_deployments()} == {serving.DEPLOYMENT_NAME}
