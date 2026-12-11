import pytest
from app.android_network_policy import AndroidNetworkPolicy
from app.android_network_guard import NetworkObservation, network_readiness


def test_network_stays_bound_until_session_release():
    policy = AndroidNetworkPolicy()
    policy.bind("guest", "lease-a", "profile-a")
    with pytest.raises(RuntimeError):
        policy.bind("guest", "lease-a", "profile-b")
    assert not policy.release("guest", "lease-b")
    assert policy.release("guest", "lease-a")
    assert policy.bind("guest", "lease-b", "profile-b") == "profile-b"


@pytest.mark.parametrize("observation,expected", [
    (None, "network_unverified"),
    (NetworkObservation("other", "vpn", True, True, 100), "network_assignment_mismatch"),
    (NetworkObservation("guest", "vpn", True, True, 80), "network_observation_stale"),
    (NetworkObservation("guest", "vpn", False, True, 100), "vpn_disconnected"),
    (NetworkObservation("guest", "vpn", True, False, 100), "vpn_route_unverified"),
    (NetworkObservation("guest", "vpn", True, True, 100), "network_ready"),
])
def test_network_readiness(observation, expected):
    assert network_readiness("guest", "vpn", observation, 100) == expected
